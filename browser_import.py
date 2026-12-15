"""Diğer tarayıcılardan favori, geçmiş ve parola okuma.

Yalnız OKUR: kaynak dosyalara dokunulmaz. Tarayıcı açıkken veritabanları kilitli
olabildiği için geçici (0700) bir kopya üzerinden çalışılır. Arayüzden ve Qt'den
bağımsızdır; arka plan iş parçacığında çağrılır.

PAROLALAR
  * Chromium ailesi: "v10" kayıtları sabit, "v11" kayıtları masaüstünün anahtar
    deposundaki (Secret Service / KWallet) anahtarla şifrelidir. Depo kilitliyse
    masaüstü kullanıcıya kendi penceresiyle sorar.
  * Firefox ailesi: anahtar key4.db içindedir. Ana parola koyulmuşsa çözülemez,
    `PrimaryPasswordSet` ile bildirilir.
Çözülen parolalar hiçbir zaman diske ya da günlüğe yazılmaz.
"""

from __future__ import annotations

import base64
import configparser
import contextlib
import ctypes
import glob
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import tempfile
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from gem_browser.paths import log

KINDS = ("bookmarks", "history", "passwords")
HISTORY_LIMIT = 5000
_WEB = ("http://", "https://")


class PrimaryPasswordSet(Exception):
    """Firefox parolaları kullanıcının ana parolasıyla korunuyor."""


class KeyUnavailable(Exception):
    """Chromium anahtarı anahtar deposundan alınamadı."""


# ---------------------------------------------------------------- bulma ----

# (ad, ~/.config altı, flatpak kimliği, snap yolu, anahtar deposu adı)
_CHROMIUM = (
    ("Google Chrome", "google-chrome", "com.google.Chrome", "", "Chrome"),
    ("Chromium", "chromium", "org.chromium.Chromium", "chromium/common/chromium", "Chromium"),
    ("Brave", "BraveSoftware/Brave-Browser", "com.brave.Browser",
     "brave/current/.config/BraveSoftware/Brave-Browser", "Brave"),
    ("Microsoft Edge", "microsoft-edge", "com.microsoft.Edge", "", "Chromium"),
    ("Vivaldi", "vivaldi", "com.vivaldi.Vivaldi", "", "Chrome"),
    ("Opera", "opera", "com.opera.Opera", "", "Chromium"),
    ("Ungoogled Chromium", "", "io.github.ungoogled_software.ungoogled_chromium", "", "Chromium"),
)
# (ad, ev dizinine göre kök klasörler)
_FIREFOX = (
    ("Firefox", (".config/mozilla/firefox", ".mozilla/firefox",
                 ".var/app/org.mozilla.firefox/config/mozilla/firefox",
                 ".var/app/org.mozilla.firefox/.mozilla/firefox",
                 "snap/firefox/common/.mozilla/firefox")),
    ("Zen", (".config/zen", ".zen", ".var/app/app.zen_browser.zen/config/zen",
             ".var/app/app.zen_browser.zen/.zen")),
    ("LibreWolf", (".config/librewolf/librewolf", ".librewolf",
                   ".var/app/io.gitlab.librewolf-community/.librewolf")),
    ("Waterfox", (".waterfox", ".var/app/net.waterfox.waterfox/.waterfox")),
    ("Floorp", (".floorp", ".var/app/one.ablaze.floorp/.floorp")),
)


def _has(folder: str, *names) -> bool:
    for name in names:
        try:
            if os.path.getsize(os.path.join(folder, name)) > 0:
                return True
        except OSError:
            continue
    return False


def _chromium_profiles(root: str):
    """(klasör, görünen ad) çiftleri; Opera profili kökte tutar."""
    names = {}
    try:
        with open(os.path.join(root, "Local State"), encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
        names = {k: str(v.get("name") or k) for k, v in cache.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        pass
    for path in sorted(glob.glob(os.path.join(glob.escape(root), "Default"))
                       + glob.glob(os.path.join(glob.escape(root), "Profile *"))):
        base = os.path.basename(path)
        yield path, names.get(base, base)
    if _has(root, "Bookmarks", "History"):
        yield root, ""


def _firefox_profiles(root: str):
    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read(os.path.join(root, "profiles.ini"), encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return
    for section in parser.sections():
        if not section.lower().startswith("profile"):
            continue
        path = parser.get(section, "Path", fallback="")
        if not path:
            continue
        if parser.get(section, "IsRelative", fallback="1") != "0":
            path = os.path.join(root, path)
        yield path, parser.get(section, "Name", fallback="")


def _last_used(source: dict) -> float:
    newest = 0.0
    for name in ("places.sqlite", "places.sqlite-wal", "History", "Bookmarks"):
        try:
            newest = max(newest, os.path.getmtime(os.path.join(source["path"], name)))
        except OSError:
            continue
    return newest


def detect(home: str = None) -> list:
    """Verisi olan profiller, en son kullanılan başta."""
    home = home or os.path.expanduser("~")
    config = os.environ.get("XDG_CONFIG_HOME") if home == os.path.expanduser("~") else None
    config = config or os.path.join(home, ".config")
    found, seen = [], set()

    def add(name, family, path, profile, kinds, keyring=""):
        real = os.path.realpath(path)
        if not kinds or real in seen:
            return
        seen.add(real)
        found.append({"name": name, "family": family, "path": path, "profile": profile,
                      "kinds": kinds, "keyring": keyring})

    for name, sub, flatpak, snap, keyring in _CHROMIUM:
        roots = [os.path.join(config, sub)] if sub else []
        if flatpak:
            roots.append(os.path.join(home, ".var/app", flatpak, "config", sub or "chromium"))
        if snap:
            roots.append(os.path.join(home, "snap", snap))
        for root in roots:
            if not os.path.isdir(root):
                continue
            for path, profile in _chromium_profiles(root):
                kinds = [k for k, files in (
                    ("bookmarks", ("Bookmarks",)), ("history", ("History",)),
                    ("passwords", ("Login Data", "Login Data For Account"))) if _has(path, *files)]
                add(name, "chromium", path, profile, kinds, keyring)
    for name, subs in _FIREFOX:
        for sub in subs:
            root = os.path.join(home, sub)
            for path, profile in _firefox_profiles(root):
                kinds = ["bookmarks", "history"] if _has(path, "places.sqlite") else []
                if _has(path, "logins.json") and _has(path, "key4.db"):
                    kinds.append("passwords")
                add(name, "firefox", path, profile, kinds)
    found.sort(key=_last_used, reverse=True)
    # Profil adı yalnız aynı tarayıcıdan birden çok varsa anlamlıdır.
    names = [s["name"] for s in found]
    for index, source in enumerate(found):
        source["id"] = str(index)
        if names.count(source["name"]) == 1:
            source["profile"] = ""
    return found


# --------------------------------------------------------------- okuma -----

@contextlib.contextmanager
def _database(folder: str, name: str):
    """Veritabanının geçici kopyasını açar (asıl dosya kilitli olabilir)."""
    tmp = tempfile.mkdtemp(prefix="gem_import_")
    try:
        target = os.path.join(tmp, "db")
        shutil.copyfile(os.path.join(folder, name), target)
        for suffix in ("-wal", "-journal"):
            with contextlib.suppress(OSError):
                shutil.copyfile(os.path.join(folder, name) + suffix, target + suffix)
        conn = sqlite3.connect(target)
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        try:
            yield conn
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_bookmarks(source: dict) -> list:
    """bookmarks.import_items() biçiminde liste.

    Yer imi çubuğu köke, geri kalanı `None` adlı klasöre konur; çağıran bu
    klasörü kullanıcının diliyle adlandırır."""
    if source["family"] == "firefox":
        return _firefox_bookmarks(source["path"])
    with open(os.path.join(source["path"], "Bookmarks"), encoding="utf-8") as f:
        roots = json.load(f).get("roots", {})
    items = []

    def walk(node, path, depth=0):
        for child in (node.get("children") or []) if depth < 40 else []:
            if not isinstance(child, dict):
                continue
            name = str(child.get("name") or "")
            if child.get("type") == "folder":
                walk(child, path + [name or "?"], depth + 1)
            elif str(child.get("url") or "").startswith(_WEB):
                items.append({"kind": "bookmark", "path": path, "name": name or child["url"],
                              "url": child["url"], "added": _chromium_time(child.get("date_added"))})
    walk(roots.get("bookmark_bar") or {}, [])
    for key in ("other", "synced"):
        walk(roots.get(key) or {}, [None])
    return items


def _firefox_bookmarks(folder: str) -> list:
    with _database(folder, "places.sqlite") as conn:
        rows = conn.execute(
            "SELECT b.id, b.type, b.parent, b.title, b.dateAdded, b.guid, p.url"
            " FROM moz_bookmarks b LEFT JOIN moz_places p ON p.id = b.fk"
            " ORDER BY b.parent, b.position").fetchall()
    children = {}
    roots = {}
    for row in rows:
        children.setdefault(row[2], []).append(row)
        roots[row[5]] = row[0]
    items = []

    def walk(parent, path, depth=0):
        for ident, kind, _parent, title, added, _guid, url in children.get(parent, ()):
            if kind == 2 and depth < 40:
                walk(ident, path + [title or "?"], depth + 1)
            elif kind == 1 and str(url or "").startswith(_WEB):
                items.append({"kind": "bookmark", "path": path, "name": title or url,
                              "url": url, "added": int((added or 0) / 1_000_000) or None})
    # "tags________" kökü bilerek yok: etiketler aynı adresleri yineler.
    for guid, path in (("toolbar_____", []), ("menu________", [None]),
                       ("unfiled_____", [None]), ("mobile______", [None])):
        if guid in roots:
            walk(roots[guid], path)
    return items


def _chromium_time(value) -> int | None:
    """1601'den beri mikrosaniye -> Unix saniyesi."""
    try:
        seconds = int(value) / 1_000_000 - 11_644_473_600
    except (TypeError, ValueError):
        return None
    return int(seconds) if seconds > 0 else None


def read_history(source: dict) -> list:
    """[{"url", "title", "timestamp"}], eskiden yeniye."""
    if source["family"] == "firefox":
        name, query = "places.sqlite", (
            "SELECT url, title, last_visit_date / 1000000.0 FROM moz_places"
            " WHERE hidden = 0 AND last_visit_date IS NOT NULL"
            " ORDER BY last_visit_date DESC LIMIT ?")
    else:
        name, query = "History", (
            "SELECT url, title, last_visit_time / 1000000.0 - 11644473600 FROM urls"
            " WHERE hidden = 0 AND last_visit_time > 0"
            " ORDER BY last_visit_time DESC LIMIT ?")
    with _database(source["path"], name) as conn:
        rows = conn.execute(query, (HISTORY_LIMIT,)).fetchall()
    now = time.time()
    return [{"url": url, "title": title or url, "timestamp": min(float(when), now)}
            for url, title, when in reversed(rows) if str(url).startswith(_WEB)]


def read_passwords(source: dict) -> tuple:
    """([(site, kullanıcı, parola)], çözülemeyen sayısı)"""
    if source["family"] == "firefox":
        return _firefox_passwords(source["path"])
    return _chromium_passwords(source["path"], source["keyring"])


# ---------------------------------------------------- Chromium parolaları ----

def _aes_cbc(key: bytes, iv: bytes, data: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def _unpad(data: bytes) -> bytes:
    count = data[-1] if data else 0
    if not 1 <= count <= 16 or data[-count:] != bytes([count]) * count:
        raise ValueError("dolgu hatalı")
    return data[:-count]


def _chromium_passwords(folder: str, keyring: str) -> tuple:
    rows = []
    for name in ("Login Data", "Login Data For Account"):
        if not _has(folder, name):
            continue
        with _database(folder, name) as conn:
            rows += conn.execute(
                "SELECT origin_url, username_value, password_value FROM logins"
                " WHERE blacklisted_by_user = 0").fetchall()
    rows = [r for r in rows if r[2] and str(r[0]).startswith(_WEB)]

    def derive(secret: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha1", secret, b"saltysalt", 1, 16)
    keys = {b"v10": [derive(b"peanuts")]}
    if any(bytes(r[2][:3]) == b"v11" for r in rows):
        secret = _keyring_secret(keyring)
        if secret is None and all(bytes(r[2][:3]) == b"v11" for r in rows):
            raise KeyUnavailable(keyring)
        keys[b"v11"] = [derive(secret)] if secret is not None else []

    out, failed = [], 0
    for site, user, blob in rows:
        blob = bytes(blob)
        for key in keys.get(blob[:3], ()):
            try:
                out.append((site, user, _unpad(_aes_cbc(key, b" " * 16, blob[3:])).decode("utf-8")))
                break
            except ValueError:
                continue
        else:
            failed += 1
    return out, failed


class _Bus:
    """Oturum veri yolunda eşzamanlı çağrı.

    PyQt, Secret Service'in döndürdüğü yapıları açamadığı için GDBus doğrudan
    kullanılır. Parametreler GVariant metniyle verilir."""

    def __init__(self):
        ptr, text, i32 = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
        gio, glib = ctypes.CDLL("libgio-2.0.so.0"), ctypes.CDLL("libglib-2.0.so.0")

        def bind(lib, name, result, *args):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, args
            return function
        self._call = bind(gio, "g_dbus_connection_call_sync", ptr, ptr, text, text, text, text,
                          ptr, ptr, i32, i32, ptr, ptr)
        self._parse = bind(glib, "g_variant_parse", ptr, ptr, text, ptr, ptr, ptr)
        self._unref = bind(glib, "g_variant_unref", None, ptr)
        self._sink = bind(glib, "g_variant_ref_sink", ptr, ptr)
        self._type = bind(glib, "g_variant_get_type_string", text, ptr)
        self._count = bind(glib, "g_variant_n_children", ctypes.c_size_t, ptr)
        self._child = bind(glib, "g_variant_get_child_value", ptr, ptr, ctypes.c_size_t)
        self._string = bind(glib, "g_variant_get_string", text, ptr, ptr)
        self._numbers = {
            "b": bind(glib, "g_variant_get_boolean", i32, ptr),
            "y": bind(glib, "g_variant_get_byte", ctypes.c_ubyte, ptr),
            "i": bind(glib, "g_variant_get_int32", ctypes.c_int32, ptr),
            "x": bind(glib, "g_variant_get_int64", ctypes.c_int64, ptr)}
        bus_get = bind(gio, "g_bus_get_sync", ptr, i32, ptr, ptr)
        self._bus = bus_get(2, None, None)
        if not self._bus:
            raise OSError("oturum veri yolu yok")

    def _python(self, variant):
        kind = self._type(variant).decode()
        if kind in "sog":
            return self._string(variant, None).decode("utf-8", "replace")
        if kind in self._numbers:
            return self._numbers[kind](variant)
        if kind[0] not in "a(v{":
            return None
        values = []
        for index in range(self._count(variant)):
            child = self._child(variant, index)
            values.append(self._python(child))
            self._unref(child)
        if kind == "ay":
            return bytes(values)
        return values[0] if kind == "v" else values

    def call(self, dest, path, interface, method, args="()", timeout_ms=5000):
        """Yanıt değerleri (liste); servis yoksa ya da reddederse None."""
        params = self._parse(None, args.encode(), None, None, None)
        if not params:
            raise ValueError("geçersiz D-Bus parametresi")
        params = self._sink(params)
        try:
            reply = self._call(self._bus, dest.encode(), path.encode(), interface.encode(),
                               method.encode(), params, None, 0, timeout_ms, None, None)
        finally:
            self._unref(params)
        if not reply:
            return None
        try:
            return self._python(reply)
        finally:
            self._unref(reply)


_PROMPT_S = 90           # kullanıcının depo parolasını yazması için


def _keyring_secret(name: str) -> bytes | None:
    """Tarayıcının anahtar deposundaki şifreleme anahtarı."""
    try:
        bus = _Bus()
        return _secret_service(bus, name) or _kwallet(bus, name)
    except (OSError, AttributeError, ValueError):
        log.warning("içe aktarma: anahtar deposuna ulaşılamadı", exc_info=True)
        return None


def _secret_service(bus: _Bus, name: str) -> bytes | None:
    dest, root = "org.freedesktop.secrets", "/org/freedesktop/secrets"
    api = "org.freedesktop.Secret."
    session = bus.call(dest, root, api + "Service", "OpenSession", "('plain', <''>)")
    if not session:
        return None
    found = bus.call(dest, root, api + "Service", "SearchItems",
                     "({'application': '%s'},)" % name.lower())
    items = (found[0] + found[1]) if found else []
    if not items:
        return None
    item = items[0]
    if not found[0]:
        unlocked = bus.call(dest, root, api + "Service", "Unlock", "([objectpath '%s'],)" % item)
        if unlocked and unlocked[1] != "/":
            bus.call(dest, unlocked[1], api + "Prompt", "Prompt", "('',)")
            deadline = time.monotonic() + _PROMPT_S
            while time.monotonic() < deadline:
                locked = bus.call(dest, item, "org.freedesktop.DBus.Properties", "Get",
                                  "('%sItem', 'Locked')" % api)
                if not locked or not locked[0]:
                    break
                time.sleep(0.4)
    secret = bus.call(dest, item, api + "Item", "GetSecret", "(objectpath '%s',)" % session[1])
    return secret[0][2] if secret else None


def _kwallet(bus: _Bus, name: str) -> bytes | None:
    for version in ("6", "5"):
        dest, path = "org.kde.kwalletd" + version, "/modules/kwalletd" + version
        api = "org.kde.KWallet"
        wallet = bus.call(dest, path, api, "networkWallet")
        if not wallet:
            continue
        opened = bus.call(dest, path, api, "open",
                          "('%s', int64 0, 'GEM Browser')" % wallet[0].replace("'", ""),
                          _PROMPT_S * 1000)
        if not opened or opened[0] < 0:
            continue
        secret = bus.call(dest, path, api, "readPassword",
                          "(%d, '%s Keys', '%s Safe Storage', 'GEM Browser')"
                          % (opened[0], name, name))
        if secret and secret[0]:
            return secret[0].encode("utf-8")
    return None


# ----------------------------------------------------- Firefox parolaları ----

def _der(data: bytes):
    """Küçük DER okuyucu: SEQUENCE -> liste, OID/OCTET/INTEGER -> bytes."""
    values, pos = [], 0
    while pos < len(data):
        tag, length, pos = data[pos], data[pos + 1], pos + 2
        if length & 0x80:
            size = length & 0x7F
            length, pos = int.from_bytes(data[pos:pos + size], "big"), pos + size
        body = data[pos:pos + length]
        if len(body) != length:
            raise ValueError("DER verisi eksik")
        values.append(_der(body) if tag == 0x30 else body)
        pos += length
    return values


_OID_PBES2 = bytes.fromhex("2a864886f70d01050d")
_OID_SHA1_3DES = bytes.fromhex("2a864886f70d010c050103")
_OID_AES256 = bytes.fromhex("60864801650304012a")
_OID_3DES = bytes.fromhex("2a864886f70d0307")


def _triple_des(key: bytes, iv: bytes, data: bytes) -> bytes:
    try:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    except ImportError:                      # eski cryptography sürümleri
        TripleDES = algorithms.TripleDES
    decryptor = Cipher(TripleDES(key[:24]), modes.CBC(iv)).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def _nss_decrypt(blob: bytes, salt: bytes) -> bytes:
    """key4.db kaydını BOŞ ana parolayla çözer."""
    (algorithm, params), cipher_text = _der(blob)[0]
    base = hashlib.sha1(salt).digest()
    if algorithm == _OID_PBES2:
        (_kdf, kdf_params), (_cipher, iv) = params
        key = hashlib.pbkdf2_hmac("sha256", base, kdf_params[0],
                                  int.from_bytes(kdf_params[1], "big"), 32)
        # NSS, IV olarak OCTET STRING'in başlığını da (04 0e) kullanır.
        return _aes_cbc(key, b"\x04\x0e" + iv if len(iv) == 14 else iv, cipher_text)
    if algorithm == _OID_SHA1_3DES:
        entry = params[0]
        padded = entry.ljust(20, b"\0")
        chained = hashlib.sha1(base + entry).digest()

        def mac(value):
            return hmac.new(chained, value, "sha1").digest()
        first = mac(padded + entry)
        key = first + mac(mac(padded) + entry)
        return _triple_des(key[:24], key[-8:], cipher_text)
    raise ValueError("bilinmeyen NSS şifrelemesi")


def _nss_keys(folder: str) -> dict:
    with _database(folder, "key4.db") as conn:
        salt, check = conn.execute(
            "SELECT item1, item2 FROM metadata WHERE id = 'password'").fetchone()
        rows = conn.execute("SELECT a102, a11 FROM nssPrivate WHERE a11 IS NOT NULL").fetchall()
    try:
        valid = _nss_decrypt(bytes(check), bytes(salt)).startswith(b"password-check")
    except ValueError:
        valid = False
    if not valid:
        raise PrimaryPasswordSet
    keys = {}
    for ident, blob in rows:
        try:
            keys[bytes(ident)] = _unpad(_nss_decrypt(bytes(blob), bytes(salt)))
        except (ValueError, TypeError):
            log.debug("NSS anahtarı atlandı", exc_info=True)
    return keys


def _firefox_passwords(folder: str) -> tuple:
    with open(os.path.join(folder, "logins.json"), encoding="utf-8") as f:
        logins = json.load(f).get("logins") or []
    logins = [e for e in logins if str(e.get("hostname") or "").startswith(_WEB)]
    if not logins:
        return [], 0
    keys = _nss_keys(folder)

    def decrypt(value: str) -> str:
        ident, (algorithm, iv), cipher_text = _der(base64.b64decode(value))[0]
        key = keys[ident]
        if algorithm == _OID_AES256:
            return _unpad(_aes_cbc(key, iv, cipher_text)).decode("utf-8")
        if algorithm == _OID_3DES:
            return _unpad(_triple_des(key, iv, cipher_text)).decode("utf-8")
        raise ValueError("bilinmeyen kayıt şifrelemesi")

    out, failed = [], 0
    for entry in logins:
        try:
            out.append((entry["hostname"], decrypt(entry["encryptedUsername"]),
                        decrypt(entry["encryptedPassword"])))
        except (KeyError, ValueError, TypeError, IndexError):
            failed += 1
    return out, failed
