"""Favori çubuğundaki site simgeleri (favicon).

Simgeler önce diske (config dizini altındaki önbelleğe) yazılır; önbellekte yoksa
arka planda indirilir. İndirme başarısız olursa ya da simge geçersizse
`fallback_icon()` ile harf rozeti üretilir — ağ olmadan da her zaman bir simge görünür.
"""

import os
import hashlib

from PyQt6.QtCore import QObject, QThread, QUrl, pyqtSignal, Qt
from PyQt6.QtGui import QIcon, QImage, QPixmap, QPainter, QColor, QFont

from gem_browser.paths import config_path, log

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
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            pass
    return _cache_dir


def host_of(url: str) -> str:
    """URL'den site host'u (favicon servisi ve harf rozeti için)."""
    try:
        host = QUrl(url).host().lower()
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return ""
    return host[4:] if host.startswith("www.") else host


def duckduckgo_icon_url(url: str) -> str:
    """Yeni sekme sayfasının kullandığı favicon kaynağı.

    İki yüzey (favori çubuğu ve yeni sekme ızgarası) BİREBİR aynı
    simgeyi göstermeli; önce yalnızca sitenin kendi /favicon.ico adresi
    deneniyordu, o da çoğu sitede 404 döndüğü için çubukta boş gri
    kutular çıkıyordu. Bu URL, new_tab.py'deki <img src> ile birebir aynı.
    """
    host = host_of(url)
    if not host:
        return ""
    from urllib.parse import quote
    return "https://icons.duckduckgo.com/ip3/%s.ico" % quote(host, safe="")


def _icon_sources(url: str):
    """Denenecek aday simge adresleri.

    ÖNCE DuckDuckGo (yeni sekme sayfasıyla aynı kaynak → iki yüzey
    birebir aynı simgeyi gösterir), SONRA sitenin kendi
    /favicon.ico adresi (yedek)."""
    try:
        q = QUrl(url)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return ()
    if q.scheme().lower() not in ("http", "https"):
        return ()
    origin = "%s://%s" % (q.scheme().lower(), q.authority())
    sources = []
    ddg = duckduckgo_icon_url(url)
    if ddg:
        sources.append(ddg)
    sources.append("%s/favicon.ico" % origin)
    return tuple(sources)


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
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return os.path.join(_cache_dir_path(), digest + ".ico")


def _is_image(data: bytes) -> bool:
    if not data or len(data) > MAX_ICON_BYTES:
        return False
    return not QImage.fromData(data).isNull()


def _letter_colors() -> tuple:
    """Yeni sekme sayfasının `gemFaviconFallback` tonlarıyla BİREBİR aynı.

    Sayfadaki JS: ['#4a4a52', '#5c5c64', '#3d3d44', '#6b6b74',
    '#45454c', '#77777f'] — sıra ve değerler aynen korunur, seçim de
    aynı formülle (harf kodlarının toplamı % len) yapılır; böylece simge
    gelemediğinde iki yüzeyde aynı renkli rozet çıkar."""
    return ("#4a4a52", "#5c5c64", "#3d3d44", "#6b6b74", "#45454c", "#77777f")


def fallback_icon(name: str = "", size: int = ICON_SIZE) -> QIcon:
    """Ağ gerekmez: host'un ilk harfinden renkli yuvarlak rozet.

    Ölçüler ve renkler yeni sekme sayfasındaki `.bookmark-icon-wrap` /
    `.bookmark-fallback` ile eşleşir: ~%26 köşe yarıçapı, harf rengi
    `readable_text_color` ile zeminin kontrastından seçilir (CSS'teki
    `var(--on-accent)` gibi)."""
    from gem_browser.theme import readable_text_color
    char = (name or "?").strip()[:1].upper() or "?"
    colors = _letter_colors()
    color = colors[sum(ord(c) for c in (name or "?")) % len(colors)]
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.PenStyle.NoPen)
    # Sayfadaki kutu 34px ve köşe yarıçapı 9px → ~%26.
    margin = max(1, size // 8)
    radius = (size - 2 * margin) * 0.26
    painter.drawRoundedRect(margin, margin, size - 2 * margin, size - 2 * margin,
                            radius, radius)
    painter.setPen(QColor(readable_text_color(color)))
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
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return QIcon()
    icon = QIcon(path)
    return icon if not icon.isNull() else QIcon()


def legible_on_dark(icon: QIcon, size: int = ICON_SIZE) -> QIcon:
    """Siyah, tek renkli simgeleri (GitHub gibi) koyu zemin için beyazlatır."""
    image = icon.pixmap(size, size).toImage().convertToFormat(QImage.Format.Format_ARGB32)
    opaque = [c for y in range(image.height()) for x in range(image.width())
              if (c := image.pixelColor(x, y)).alpha() > 128]
    if not opaque or any(c.lightness() > 90 or c.saturation() > 90 and c.lightness() > 40
                         for c in opaque):
        return icon
    image.invertPixels(QImage.InvertMode.InvertRgb)
    return QIcon(QPixmap.fromImage(image))


def has_cached_icon(url: str) -> bool:
    path = _cache_file(url)
    try:
        return os.path.exists(path) and os.path.getsize(path) > 0
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return False


# shutdown() sırasında parent'tan ayrılıp bitmeyi bekleyen thread'ler.
# downloads.py'deki _DETACHED_URL_THREADS ile aynı desen.
_DETACHED_FAVICON_THREADS = set()


def _forget_detached_favicon_thread(thread):
    try:
        _DETACHED_FAVICON_THREADS.discard(thread)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass
    try:
        thread.deleteLater()
    except (RuntimeError, AttributeError):
        log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        pass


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
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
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
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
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
            log.debug("ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        from gem_browser import downloads as gem_downloads
        gem_downloads.safe_delete_thread(thread)
        self._pump()

    def shutdown(self):
        """Pencere kapanırken çağrılmalı.

        ZORUNLU: FaviconLoader QObject çocuğudur ve thread'leri onun
        çocuklarıdır. Pencere kapanırken parent zinciri thread'i de yok
        eder; thread hâlâ çalışıyorsa Qt "QThread: Destroyed while
        thread is still running" qFatal'ı verir ve SÜREÇ SERBEST BIRAKILIR
        (açık sekmeler/oturum kaybolur).

        Bekleyen istekler düşürülür, çalışan thread'lere iptal
        verilir ve bitene kadar modül seviyesinde tutulur (bkz.
        downloads.DownloadManager.shutdown için aynı desen)."""
        self._pending.clear()
        threads = list(self._threads)
        for thread in threads:
            try:
                thread.requestInterruption()
                thread.wait(600)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        for thread in threads:
            try:
                if not thread.isRunning():
                    continue
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                continue
            try:
                thread.setParent(None)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                continue
            _DETACHED_FAVICON_THREADS.add(thread)
            try:
                thread.finished.connect(
                    lambda th=thread: _forget_detached_favicon_thread(th))
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                _DETACHED_FAVICON_THREADS.discard(thread)
        self._threads = [t for t in self._threads
                         if t in _DETACHED_FAVICON_THREADS]