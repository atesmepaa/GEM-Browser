"""Web bildirimlerini masaüstü bildirimi olarak gösterir.

QWebEngineProfile'a bir "presenter" verilmezse site izni alınsa bile hiçbir
bildirim GÖRÜNMEZ. Burada freedesktop bildirim servisi (KDE/GNOME/…) D-Bus
üzerinden kullanılır; servis yoksa pencere içi karta düşülür.
"""

import html
import os

from PyQt6.QtCore import QMetaType, QObject, pyqtSlot
from PyQt6.QtDBus import (
    QDBusArgument, QDBusConnection, QDBusMessage, QDBusPendingCallWatcher,
    QDBusPendingReply,
)

from gem_browser.paths import log

_SERVICE = "org.freedesktop.Notifications"
_PATH = "/org/freedesktop/Notifications"
_TIMEOUT_MS = 5000          # servis yanıt vermezse pencere içi karta düş


def _typed(value, kind) -> QDBusArgument:
    """PyQt int'i INT32, [] i tipsiz gönderir; servis uint32/as bekler."""
    arg = QDBusArgument()
    arg.add(value, kind.value)
    return arg


class NotificationCenter(QObject):
    """Tüm profillerin ortak bildirim göstericisi."""

    def __init__(self, on_activate, fallback):
        """on_activate(origin: QUrl): bildirimin sitesini öne getir.
        fallback(başlık, metin, on_click): servis yoksa pencere içi kart."""
        super().__init__()
        self._on_activate = on_activate
        self._fallback = fallback
        # servis kimliği -> QWebEngineNotification (referans tutulmalı)
        self._active = {}
        self._watchers = set()
        self._bus = QDBusConnection.sessionBus()
        for name, slot in (("ActionInvoked", self._on_action),
                           ("ActivationToken", self._on_token),
                           ("NotificationClosed", self._on_closed)):
            self._bus.connect(_SERVICE, _PATH, _SERVICE, name, slot)

    def present(self, notification) -> None:
        origin = notification.origin().host()
        # Servis gövdeyi işaretleme dili sayabilir; içerik siteden geliyor.
        # Site adı her zaman yazılır: site kendini başkası gibi tanıtamasın.
        body = html.escape(notification.message(), quote=False)
        replaces = next((key for key, old in self._active.items()
                         if notification.tag() and notification.matches(old)), 0)
        msg = QDBusMessage.createMethodCall(_SERVICE, _PATH, _SERVICE, "Notify")
        msg.setArguments([
            "GEM Browser", _typed(replaces, QMetaType.Type.UInt), "gem-browser",
            notification.title(), "%s\n%s" % (origin, body) if body else origin,
            _typed(["default", ""], QMetaType.Type.QStringList),
            {"desktop-entry": "gem-browser"}, -1,
        ])
        watcher = QDBusPendingCallWatcher(self._bus.asyncCall(msg, _TIMEOUT_MS), self)
        self._watchers.add(watcher)
        watcher.finished.connect(
            lambda w, n=notification: self._on_sent(w, n))

    def _on_sent(self, watcher, notification) -> None:
        self._watchers.discard(watcher)
        reply = QDBusPendingReply(watcher).reply()
        watcher.deleteLater()
        try:
            if reply.type() != QDBusMessage.MessageType.ReplyMessage:
                log.info("masaüstü bildirimi gönderilemedi: %s", reply.errorMessage())
                self._fallback(
                    "%s — %s" % (notification.origin().host(), notification.title()),
                    notification.message(), lambda: self._activate(notification))
            else:
                key = int(reply.arguments()[0])
                self._active[key] = notification
                notification.closed.connect(lambda k=key: self._withdraw(k))
            notification.show()
        except RuntimeError:
            log.debug("bildirim gösterilmeden kapandı", exc_info=True)

    def _activate(self, notification) -> None:
        try:
            origin = notification.origin()
            notification.click()
        except RuntimeError:
            log.debug("bildirimin sayfası kapanmış", exc_info=True)
            return
        self._on_activate(origin)

    def _withdraw(self, key: int) -> None:
        """Site bildirimi kendisi kapattı (ör. mesaj başka cihazda okundu)."""
        if self._active.pop(key, None) is None:
            return
        msg = QDBusMessage.createMethodCall(_SERVICE, _PATH, _SERVICE, "CloseNotification")
        msg.setArguments([_typed(key, QMetaType.Type.UInt)])
        self._bus.asyncCall(msg)

    @pyqtSlot(QDBusMessage)
    def _on_token(self, msg) -> None:
        # Wayland'de pencere ancak bu jetonla öne gelebilir; Qt ortam
        # değişkeninden okur. ActionInvoked'dan hemen önce gelir.
        if int(msg.arguments()[0]) in self._active:
            os.environ["XDG_ACTIVATION_TOKEN"] = str(msg.arguments()[1])

    @pyqtSlot(QDBusMessage)
    def _on_action(self, msg) -> None:
        # Sinyal tüm uygulamaların bildirimleri için gelir.
        notification = self._active.get(int(msg.arguments()[0]))
        if notification is not None:
            self._activate(notification)

    @pyqtSlot(QDBusMessage)
    def _on_closed(self, msg) -> None:
        notification = self._active.pop(int(msg.arguments()[0]), None)
        if notification is not None:
            try:
                notification.close()
            except RuntimeError:
                log.debug("bildirimin sayfası kapanmış", exc_info=True)
