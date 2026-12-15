"""Wayland'de ekran paylaşımını TEK masaüstü penceresiyle sordurur.

Masaüstünün seçicisi ekranları ve pencereleri aynı listede gösterebilir, ama
Chromium her istekte yalnız tek tür ister ve Qt'de bunun ayarı yoktur. İstek
süreç içindeki ortak GDBus bağlantısından çıkar; buraya geçici bir süzgeç
takılıp yalnız kullanıcının başlattığı isteğin `types` alanı genişletilir.

Aynı süzgeç sonucu da okur: Chromium, seçicide iptal edilse bile siteye
çalışan bir akış verir; site iptali ancak buradan öğrenebilir.

`persist_mode` sıfırlanır: aksi halde masaüstü, sonraki paylaşımın SORULMADAN
başlamasını sağlayan bir anahtar verir.

Süzgeç GLib'in iş parçacığında çalışır; yalnız istek sürerken takılıdır.
"""

import ctypes
import re

from PyQt6.QtCore import QCoreApplication, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtDBus import QDBus, QDBusConnection, QDBusMessage

from gem_browser.paths import log

_SCREEN_AND_WINDOW = 1 | 2
_ARM_MS = 30_000          # bu sürede istek çıkmadıysa sayfa vazgeçmiştir
_SESSION_BUS = 2
_P = ctypes.c_void_p
_FILTER = ctypes.CFUNCTYPE(_P, _P, _P, ctypes.c_int, _P)


def available_types() -> int:
    """Masaüstünün sunduğu türler (1 ekran, 2 pencere); 0: paylaşım yok."""
    call = QDBusMessage.createMethodCall(
        "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
        "org.freedesktop.DBus.Properties", "Get")
    call.setArguments(["org.freedesktop.portal.ScreenCast", "AvailableSourceTypes"])
    reply = QDBusConnection.sessionBus().call(call, QDBus.CallMode.Block, 3000)
    if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
        log.warning("ekran paylaşımı: masaüstü seçicisi yok: %s", reply.errorMessage())
        return 0
    value = reply.arguments()[0]
    value = value.variant() if hasattr(value, "variant") else value
    return int(value) & _SCREEN_AND_WINDOW


class _GLib:
    def __init__(self):
        gio = ctypes.CDLL("libgio-2.0.so.0")
        glib = ctypes.CDLL("libglib-2.0.so.0")
        gobject = ctypes.CDLL("libgobject-2.0.so.0")

        def bind(lib, name, result, *args):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, args
            return function
        text = ctypes.c_char_p
        self.bus = bind(gio, "g_bus_get_sync", _P, ctypes.c_int, _P, _P)
        self.add_filter = bind(gio, "g_dbus_connection_add_filter",
                               ctypes.c_uint, _P, _FILTER, _P, _P)
        self.remove_filter = bind(gio, "g_dbus_connection_remove_filter",
                                  None, _P, ctypes.c_uint)
        self.member = bind(gio, "g_dbus_message_get_member", text, _P)
        self.path = bind(gio, "g_dbus_message_get_path", text, _P)
        self.body = bind(gio, "g_dbus_message_get_body", _P, _P)
        self.set_body = bind(gio, "g_dbus_message_set_body", None, _P, _P)
        self.copy = bind(gio, "g_dbus_message_copy", _P, _P, _P)
        self._print = bind(glib, "g_variant_print", _P, _P, ctypes.c_int)
        self.parse = bind(glib, "g_variant_parse", _P, _P, text, _P, _P, _P)
        self.variant_unref = bind(glib, "g_variant_unref", None, _P)
        self._free = bind(glib, "g_free", None, _P)
        self.unref = bind(gobject, "g_object_unref", None, _P)

    def body_text(self, message) -> str:
        body = self.body(message)
        if not body:
            return ""
        raw = self._print(body, 1)
        try:
            return ctypes.string_at(raw).decode("utf-8", "replace")
        finally:
            self._free(raw)


class PortalCapture(QObject):
    """`request()` bir sonraki paylaşım isteğini genişletir; sonuç `on_result`a
    ana iş parçacığında bir kez bildirilir (True: kullanıcı kaynak seçti)."""
    _finished = pyqtSignal(object, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._glib = None
        self._connection = None
        self._filter_id = 0
        self._types = 0
        self._armed = None            # isteği henüz çıkmamış olan
        self._sessions = {}           # oturum yolu -> istek
        self._starts = {}             # Start isteğinin belirteci -> istek
        self._waiting = {}            # istek -> on_result
        # Süzgeç çağrısı sökülürken bile sürüyor olabilir: nesne hep yaşamalı.
        self._callback = _FILTER(self._on_message)
        self._finished.connect(self._finish, Qt.ConnectionType.QueuedConnection)
        QCoreApplication.instance().aboutToQuit.connect(self._uninstall)

    def request(self, types: int, on_result) -> bool:
        try:
            self._install()
        except (OSError, AttributeError):
            log.warning("ekran paylaşımı: GDBus süzgeci takılamadı", exc_info=True)
            return False
        if not self._filter_id:
            return False
        if self._armed is not None:
            self._finish(self._armed, False)
            self._install()
        key = object()
        self._waiting[key] = on_result
        self._types = types
        self._armed = key
        QTimer.singleShot(_ARM_MS, lambda: self._armed is key and self._finish(key, False))
        return True

    def _install(self):
        if self._filter_id:
            return
        if self._glib is None:
            self._glib = _GLib()
            self._connection = self._glib.bus(_SESSION_BUS, None, None)
        if self._connection:
            self._filter_id = self._glib.add_filter(
                self._connection, self._callback, None, None)

    def _uninstall(self):
        if self._filter_id:
            filter_id, self._filter_id = self._filter_id, 0
            self._glib.remove_filter(self._connection, filter_id)

    def _finish(self, key, shared):
        on_result = self._waiting.pop(key, None)
        if self._armed is key:
            self._armed = None
        for table in (self._sessions, self._starts):
            for name in [n for n, k in list(table.items()) if k is key]:
                table.pop(name, None)
        if not self._waiting:
            self._uninstall()
        if on_result is not None:
            on_result(shared)

    # ---- GLib iş parçacığı ----
    def _on_message(self, _connection, message, incoming, _data):
        # İstisna ctypes'ta NULL döndürür, yani mesajı YUTAR: hep mesajı dön.
        try:
            return self._inspect(message, bool(incoming)) or message
        except Exception:
            log.warning("ekran paylaşımı: D-Bus mesajı işlenemedi", exc_info=True)
            return message

    def _inspect(self, message, incoming):
        member = self._glib.member(message)
        if incoming:
            if member == b"Response":
                token = (self._glib.path(message) or b"").decode().rpartition("/")[2]
                key = self._starts.pop(token, None)
                if key is not None:
                    shared = self._glib.body_text(message).startswith("(uint32 0,")
                    self._finished.emit(key, shared)
            return None
        if member == b"SelectSources" and self._armed is not None:
            text = self._glib.body_text(message)
            key, self._armed = self._armed, None
            self._sessions[_session(text)] = key
            return self._widen(message, text)
        if member == b"Start":
            text = self._glib.body_text(message)
            key = self._sessions.pop(_session(text), None)
            token = re.search(r"'handle_token': <'([^']+)'>", text)
            if key is not None and token:
                self._starts[token.group(1)] = key
        return None

    def _widen(self, message, text):
        text = re.sub(r"('types': <uint32) \d+>", r"\1 %d>" % self._types, text)
        text = re.sub(r"('persist_mode': <uint32) \d+>", r"\1 0>", text)
        body = self._glib.parse(None, text.encode(), None, None, None)
        if not body:
            return None
        changed = self._glib.copy(message, None)     # gönderilen mesaj kilitlidir
        if changed:
            self._glib.set_body(changed, body)
            self._glib.unref(message)
        self._glib.variant_unref(body)
        return changed


def _session(text: str) -> str:
    match = re.match(r"\(objectpath '([^']+)'", text)
    return match.group(1) if match else ""
