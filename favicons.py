"""Favori çubuğundaki site simgeleri (favicon).

Simgeler önce diske (config dizini altındaki önbelleğe) yazılır; önbellekte yoksa
arka planda indirilir. İndirme başarısız olursa ya da simge geçersizse
`fallback_icon()` ile harf rozeti üretilir — ağ olmadan da her zaman bir simge görünür.
"""

import os
import hashlib

from PyQt6.QtCore import QObject, QThread, QUrl, pyqtSignal, Qt
from PyQt6.QtGui import QIcon, QImage, QPixmap, QPainter, QColor, QFont

from gem_browser.paths import config_path

ICON_SIZE = 16
MAX_ICON_BYTES = 512 * 1024
_MAX_PARALLEL = 4
FETCH_TIMEOUT = 6

_cache_dir = None


def _cache_dir_path() -> str:
    global _cache_dir
    if _cache_dir is None:
        _cache_dir = os.path.join(config_path("favicons"), "v1")
        try:
            os.makedirs(_cache_dir, exist_ok=True)
        except OSError:
            pass
    return _cache_dir


def host_of(url: str) -> str:
    """URL'den site host'u (favicon servisi ve harf rozeti için)."""
    try:
        host = QUrl(url).host().lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _icon_sources(url: str):
    """Denenecek aday simge adresleri: önce sitenin kendi /favicon.ico adresi."""
    try:
        q = QUrl(url)
    except Exception:
        return ()
    if q.scheme().lower() not in ("http", "https"):
        return ()
    origin = "%s://%s" % (q.scheme().lower(), q.authority())
    return ("%s/favicon.ico" % origin,)


def _cache_file(url: str) -> str:
    """Önbellek dosyası yolu.

    Anahtar ORIJİN olmalı, tam sayfa URL'i değil: indirilen kaynak zaten
    site başına TEK olan <scheme>://<authority>/favicon.ico (bkz.
    _icon_sources). Tam URL ile anahtarlanınca site.com/a?x=1,
    site.com/b?x=1 ve site.com/a#frag her biri ayrı dosya indiriyor ve
    diskteki önbellek ziyaretilen SAYFA sayısıyla sınırsız büyüyordu.
    Aynı zamanda başarısız bir indirme, URL _requested içinde kalıcı
    işaretlendiği için tekrar denenmiyordu (sonsuza kadar boş)."""
    key = url or ""
    try:
        q = QUrl(url)
        if q.scheme().lower() in ("http", "https") and q.authority():
            key = "%s://%s" % (q.scheme().lower(), q.authority())
    except Exception:
        pass
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return os.path.join(_cache_dir_path(), digest + ".ico")


def _is_image(data: bytes) -> bool:
    if not data or len(data) > MAX_ICON_BYTES:
        return False
    return not QImage.fromData(data).isNull()


def _letter_colors() -> tuple:
    return ("#3daee9", "#2f8fc4", "#1f6fa5", "#4dbef9", "#1c5a82", "#59c3f0",
            "#e5534b", "#3fb950", "#d29922", "#a371f7")


def fallback_icon(name: str = "", size: int = ICON_SIZE) -> QIcon:
    """Ağ gerekmez: host'un ilk harfinden renkli yuvarlak rozet (yeni sekme sayfasıyla aynı dil)."""
    char = (name or "?").strip()[:1].upper() or "?"
    colors = _letter_colors()
    color = colors[sum(ord(c) for c in (name or "?")) % len(colors)]
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.PenStyle.NoPen)
    margin = max(1, size // 8)
    painter.drawRoundedRect(margin, margin, size - 2 * margin, size - 2 * margin,
                            size / 3.0, size / 3.0)
    painter.setPen(QColor("#ffffff"))
    font = QFont()
    font.setBold(True)
    font.setPixelSize(max(7, int(size * 0.62)))
    painter.setFont(font)
    painter.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, char)
    painter.end()
    icon = QIcon()
    icon.addPixmap(pm)
    return icon


def cached_icon(url: str, size: int = ICON_SIZE) -> QIcon:
    """Önbellekteki simgeyi döndürür; yoksa boş QIcon (henüz yüklenmemiş demektir)."""
    path = _cache_file(url)
    try:
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return QIcon()
    except OSError:
        return QIcon()
    icon = QIcon(path)
    return icon if not icon.isNull() else QIcon()


def has_cached_icon(url: str) -> bool:
    path = _cache_file(url)
    try:
        return os.path.exists(path) and os.path.getsize(path) > 0
    except OSError:
        return False


class _FaviconThread(QThread):
    """Tek bir aday favicon adresini indirip diske yazar."""

    saved = pyqtSignal(str, bool)

    def __init__(self, url, target, sources, parent=None):
        super().__init__(parent)
        self._url = url
        self._target = target
        self._sources = list(sources)

    def run(self):
        from gem_browser import downloads as gem_downloads
        for source in self._sources:
            try:
                # Kısa zaman aşımı: erişilemeyen site bir slotu uzun süre tıkamasın.
                data, _mime = gem_downloads.fetch_url_bytes(
                    source, self._url, timeout=FETCH_TIMEOUT)
            except Exception:
                continue
            if not _is_image(data):
                continue
            tmp = "%s.tmp%d" % (self._target, os.getpid())
            try:
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, self._target)
                self.saved.emit(self._url, True)
                return
            except OSError:
                continue
        self.saved.emit(self._url, False)


class FaviconLoader(QObject):
    """Eksik favori simgelerini arka planda sırayla indirir (thread başına tek istek)."""

    icon_ready = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._threads = []
        self._requested = set()
        self._pending = []

    def request(self, url: str):
        url = (url or "").strip()
        if not url or url in self._requested or has_cached_icon(url):
            return
        if not _icon_sources(url):
            return
        self._requested.add(url)
        self._pending.append(url)
        self._pump()

    def _pump(self):
        """Bekleyen istekleri sınırlı eşzamanlılıkla başlatır."""
        while self._pending and len(self._threads) < _MAX_PARALLEL:
            url = self._pending.pop(0)
            thread = _FaviconThread(url, _cache_file(url), _icon_sources(url), self)
            thread.saved.connect(self._on_saved)
            thread.finished.connect(self._cleanup)
            self._threads.append(thread)
            thread.start()

    def _on_saved(self, url: str, ok: bool):
        if not ok:
            # Başarısız indirmeyi işaretten KALDIR: aksi halde süreç
            # boyunca tekrar denenmez ve geçici bir ağ hatası (site çöktü,
            # VPN açılıyordu) favicon'u kalıcı olarak eksik bırakıyordu.
            self._requested.discard(url)
        self.icon_ready.emit(url)

    def _cleanup(self):
        thread = self.sender()
        if thread is None:
            return
        try:
            self._threads.remove(thread)
        except ValueError:
            pass
        from gem_browser import downloads as gem_downloads
        gem_downloads.safe_delete_thread(thread)
        self._pump()