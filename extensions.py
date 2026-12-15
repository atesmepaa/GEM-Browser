"""Tarayıcı uzantıları (Manifest V3, Qt 6.10+).

PROFİL YOLU: uzantı sistemi profil OLUŞTURULURKEN o anki klasöre bağlanır.
setPersistentStoragePath() sonradan çağrılırsa uzantı etkinleştirmek süreci
çökertiyor (ölçüldü, Qt 6.11). Yolu baştan veren QWebEngineProfileBuilder
PyQt6'da örneklenemediği için Qt'nin varsayılan konumuna, kullanıcının mevcut
profil klasörünü gösteren bir sembolik bağ konur; veri TAŞINMAZ.
"""

import json
import os
import shutil
import struct
import tempfile
import zipfile

from PyQt6.QtCore import QObject, QStandardPaths, QTimer, QUrl, pyqtSignal
from PyQt6.QtWebEngineCore import QWebEngineProfile

from gem_browser.paths import atomic_write_text, config_path, log

# Eski kurulumlarda kullanılan "gem_browser_profile" adıyla Qt aynı yerde
# gerçek bir klasör açmıştı; çakışmasın diye ad farklıdır.
_LINKED_NAME = "gem_browser_linked"
_STATE_FILE = config_path("gem_extensions.json")
_START_MARKER = config_path("extensions_starting")
_START_OK_MS = 8000


class ExtensionError(Exception):
    """Kullanıcıya gösterilecek hata; args[0] bir i18n anahtarıdır."""


def create_profile(storage_dir: str):
    """(profil, uzantı desteği var mı). Veri her durumda storage_dir'dedir."""
    if (hasattr(QWebEngineProfile, "extensionManager")
            # Düşük RAM modu uzantıları Chromium bayrağıyla kapatır.
            and "--disable-extensions" not in os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")):
        base = os.path.join(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppDataLocation), "QtWebEngine")
        link = os.path.join(base, _LINKED_NAME)
        try:
            os.makedirs(base, exist_ok=True)
            if os.path.islink(link) and os.readlink(link) != storage_dir:
                os.unlink(link)
            if not os.path.islink(link):
                os.symlink(storage_dir, link, target_is_directory=True)
            profile = QWebEngineProfile(_LINKED_NAME)
            if os.path.realpath(profile.persistentStoragePath()) == os.path.realpath(storage_dir):
                return profile, True
            log.warning("profil beklenen klasörde değil: %s", profile.persistentStoragePath())
        except OSError:
            log.exception("profil bağı kurulamadı; uzantı desteği kapalı")
    profile = QWebEngineProfile("gem_browser_profile")
    profile.setPersistentStoragePath(storage_dir)
    return profile, False


def _crx_to_zip(path: str, target: str) -> None:
    """.crx = "Cr24" başlığı + imza bloğu + zip."""
    with open(path, "rb") as src, open(target, "wb") as dst:
        magic, version, size = struct.unpack("<4sII", src.read(12))
        if magic != b"Cr24" or version != 3:
            raise ExtensionError("ext.err_invalid")
        src.seek(size, os.SEEK_CUR)
        shutil.copyfileobj(src, dst)


def _read_manifest(path: str) -> dict:
    try:
        if os.path.isdir(path):
            with open(os.path.join(path, "manifest.json"), encoding="utf-8-sig") as f:
                manifest = json.load(f)
        else:
            with zipfile.ZipFile(path) as z:
                manifest = json.loads(z.read("manifest.json").decode("utf-8-sig"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise ExtensionError("ext.err_invalid") from exc
    if not isinstance(manifest, dict):
        raise ExtensionError("ext.err_invalid")
    if manifest.get("manifest_version") != 3:
        raise ExtensionError("ext.err_mv2")
    return manifest


def _permissions(manifest: dict) -> list:
    found = list(manifest.get("permissions") or []) + list(manifest.get("host_permissions") or [])
    for script in manifest.get("content_scripts") or []:
        found += script.get("matches") or []
    return list(dict.fromkeys(str(p) for p in found))


class ExtensionService(QObject):
    """Ortak (gizli olmayan) profilin uzantıları."""

    changed = pyqtSignal()
    failed = pyqtSignal(str)             # i18n anahtarı ya da Qt'nin hata metni

    def __init__(self, profile):
        super().__init__()
        self._manager = profile.extensionManager()
        self._temp_dirs = []
        self._to_enable = set()
        self.recovered_from_crash = os.path.exists(_START_MARKER)
        self._manager.installFinished.connect(self._on_installed)
        self._manager.uninstallFinished.connect(self._on_removed)
        enabled = self._load_enabled()
        if self.recovered_from_crash:
            # Son açılış uzantılar etkinleşirken çöktü: döngüye girmemek için
            # hepsi kapalı başlar, kullanıcı tek tek açabilir.
            log.warning("önceki açılış uzantılarla çöktü; uzantılar kapatıldı")
            os.unlink(_START_MARKER)
            self._save_enabled(set())
        elif enabled:
            atomic_write_text(_START_MARKER, "1")
            QTimer.singleShot(_START_OK_MS, self._start_succeeded)
            # Qt kurulu uzantıları eşzamansız yükler ve hep KAPALI başlatır.
            self._to_enable = enabled
            self._manager.loadFinished.connect(
                lambda _info: QTimer.singleShot(0, self._enable_saved))
            self._enable_saved()

    def _enable_saved(self) -> None:
        for info in self._installed():
            key = self._key(info)
            if key in self._to_enable:
                self._to_enable.discard(key)
                self._manager.setExtensionEnabled(info, True)
                self.changed.emit()

    @staticmethod
    def _start_succeeded() -> None:
        if os.path.exists(_START_MARKER):
            os.unlink(_START_MARKER)

    shutdown = _start_succeeded          # normal kapanış çökme sayılmasın

    @staticmethod
    def _key(info) -> str:
        """Kurulum klasörünün adı: uzantı kimliğinden farklı olarak kalıcı."""
        return os.path.basename(info.path().rstrip("/"))

    def _installed(self) -> list:
        # Qt'nin yerleşik uzantıları (PDF, Hangouts) isInstalled() değildir.
        return [e for e in self._manager.extensions() if e.isInstalled()]

    def _find(self, key: str):
        return next((e for e in self._installed() if self._key(e) == key), None)

    def _load_enabled(self) -> set:
        try:
            with open(_STATE_FILE, encoding="utf-8") as f:
                return {k for k in json.load(f)["enabled"] if isinstance(k, str)}
        except FileNotFoundError:
            return set()
        except (OSError, ValueError, KeyError, TypeError):
            log.exception("uzantı durumu okunamadı")
            return set()

    @staticmethod
    def _save_enabled(keys: set) -> None:
        atomic_write_text(_STATE_FILE, json.dumps({"enabled": sorted(keys)}))

    def items(self) -> list:
        return [{"key": self._key(e), "name": e.name(), "description": e.description(),
                 "enabled": e.isEnabled(), "has_popup": not e.actionPopupUrl().isEmpty()}
                for e in self._installed()]

    def popup_url(self, key: str) -> QUrl:
        info = self._find(key)
        return info.actionPopupUrl() if info is not None and info.isEnabled() else QUrl()

    def inspect(self, path: str) -> dict:
        """Kurmadan önce: {"path", "name", "permissions"} (ExtensionError)."""
        if path.lower().endswith(".crx"):
            folder = tempfile.mkdtemp(prefix="gem_ext_")
            self._temp_dirs.append(folder)
            target = os.path.join(
                folder, os.path.splitext(os.path.basename(path))[0] + ".zip")
            try:
                _crx_to_zip(path, target)
            except (OSError, struct.error) as exc:
                raise ExtensionError("ext.err_invalid") from exc
            path = target
        manifest = _read_manifest(path)
        name = str(manifest.get("name") or "")
        return {"path": path, "permissions": _permissions(manifest),
                # "__MSG_…__": çeviri dosyasındaki ad; dosya adı daha anlaşılır.
                "name": name if name and not name.startswith("__MSG_")
                else os.path.splitext(os.path.basename(path))[0]}

    def install(self, path: str) -> None:
        self._manager.installExtension(path)

    def discard_temp(self) -> None:
        for folder in self._temp_dirs:
            shutil.rmtree(folder, ignore_errors=True)
        self._temp_dirs = []

    def set_enabled(self, key: str, enabled: bool) -> None:
        info = self._find(key)
        if info is None:
            return
        self._manager.setExtensionEnabled(info, enabled)
        self._to_enable.discard(key)     # kullanıcının son kararı geçerli
        keys = self._load_enabled()
        keys.add(key) if enabled else keys.discard(key)
        self._save_enabled(keys)
        self.changed.emit()

    def remove(self, key: str) -> None:
        info = self._find(key)
        if info is not None:
            self._manager.uninstallExtension(info)

    def _on_installed(self, info) -> None:
        self.discard_temp()
        if info.error():
            self.failed.emit(info.error())
            return
        # Sinyal yuvasının içinde etkinleştirme yapılmaz.
        QTimer.singleShot(0, lambda key=self._key(info): self.set_enabled(key, True))

    def _on_removed(self, info) -> None:
        if info.error():
            self.failed.emit(info.error())
        self._save_enabled(self._load_enabled() - {self._key(info)})
        self.changed.emit()
