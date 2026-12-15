"""
Toolbar ve ana menü için, sistem temasından (ikon fontu vb.) bağımsız,
her zaman aynı görünen; ince çizgili (stroke-based), tek renkli SVG ikonlar.

Neden bu yaklaşım: metin karakterleriyle (←, →, ↻, ⋮) çizilen "ikonlar"
platforma/fonta göre kalınlık ve hizalama farkı gösterir, yüksek DPI
ekranlarda pikselli görünebilir. Burada üretilen ikonlar vektörel
(QSvgRenderer ile render edilir) olduğu için her boyutta net kalır ve
rengi (açık/koyu tema vurgu rengiyle birebir eşleşecek şekilde) kod
tarafında ayarlanabilir.

Her ikon normal ve "disabled" (soluk) olmak üzere iki pixmap ile QIcon'a
eklenir; Qt bir QAction/QToolButton devre dışı bırakıldığında otomatik
olarak disabled pixmap'i kullanır (ör. geri/ileri gidilecek geçmiş yokken).
"""

import os

from PyQt6.QtCore import Qt, QByteArray, QSize
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor
from PyQt6.QtSvg import QSvgRenderer

from gem_browser.paths import log  # noqa: E402

_STROKE_HEAD = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round">'
)
_FILL_HEAD = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="currentColor" stroke="none">'
)
_TAIL = "</svg>"

# TÜM ikonlar aynı kalınlıkta (1.5px) ve `currentColor` kullanır; boyama
# `_render_pixmap` içinde verilen renkle yapılır. Bu sayede vurgu rengi
# değiştiğinde ikonların rengi değişmek için ayrı bir yol yoktur —
# çağıran yalnızca `color` parametresini günceller.

_ICONS = {
    "back": _STROKE_HEAD + '<polyline points="15 5 8 12 15 19"/>' + _TAIL,
    "forward": _STROKE_HEAD + '<polyline points="9 5 16 12 9 19"/>' + _TAIL,
    "reload": _STROKE_HEAD + (
        '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3L19.5 9"/>'
        '<polyline points="19.5 4 19.5 9 14.5 9"/>'
    ) + _TAIL,
    "check": _STROKE_HEAD.replace('stroke-width="1.5"', 'stroke-width="3"')
             + '<polyline points="5 12.5 10 17.5 19 7"/>' + _TAIL,
    "up": _STROKE_HEAD + '<polyline points="5 15 12 8 19 15"/>' + _TAIL,
    "down": _STROKE_HEAD + '<polyline points="5 9 12 16 19 9"/>' + _TAIL,
    "star-outline": _STROKE_HEAD + (
        '<polygon points="12 3 14.8 8.8 21.1 9.7 16.6 14.1 17.6 20.4 12 17.4 '
        '6.4 20.4 7.4 14.1 2.9 9.7 9.2 8.8"/>'
    ) + _TAIL,
    "dots": _FILL_HEAD + (
        '<circle cx="12" cy="5" r="2"/>'
        '<circle cx="12" cy="12" r="2"/>'
        '<circle cx="12" cy="19" r="2"/>'
    ) + _TAIL,
    "plus": _STROKE_HEAD + (
        '<line x1="12" y1="5" x2="12" y2="19"/>'
        '<line x1="5" y1="12" x2="19" y2="12"/>'
    ) + _TAIL,
    "undo": _STROKE_HEAD + (
        '<polyline points="9 14 4 9 9 4"/>'
        '<path d="M4 9h10a6 6 0 0 1 0 12h-3"/>'
    ) + _TAIL,
    "window": _STROKE_HEAD + (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<line x1="3" y1="9" x2="21" y2="9"/>'
    ) + _TAIL,
    "incognito": _STROKE_HEAD + (
        '<circle cx="7" cy="13" r="3"/>'
        '<circle cx="17" cy="13" r="3"/>'
        '<line x1="10" y1="13" x2="14" y2="13"/>'
        '<path d="M4 13l-1.5-4"/>'
        '<path d="M20 13l1.5-4"/>'
        '<path d="M8 8h8"/>'
    ) + _TAIL,
    "download": _STROKE_HEAD + (
        '<path d="M12 3v12"/>'
        '<polyline points="7 10 12 15 17 10"/>'
        '<line x1="5" y1="21" x2="19" y2="21"/>'
    ) + _TAIL,
    "history": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="9"/>'
        '<polyline points="12 7 12 12 16 14"/>'
    ) + _TAIL,
    "lock": _STROKE_HEAD + (
        '<rect x="5" y="11" width="14" height="9" rx="2"/>'
        '<path d="M8 11V7a4 4 0 0 1 8 0v4"/>'
    ) + _TAIL,
    "shield": _STROKE_HEAD + (
        '<path d="M12 3l7 3v6c0 5-3.2 8.5-7 9.5-3.8-1-7-4.5-7-9.5V6l7-3z"/>'
    ) + _TAIL,
    "search": _STROKE_HEAD + (
        '<circle cx="10.5" cy="10.5" r="6.5"/>'
        '<line x1="20.5" y1="20.5" x2="15.3" y2="15.3"/>'
    ) + _TAIL,
    "star": _FILL_HEAD + (
        '<polygon points="12 2.5 14.9 8.6 21.7 9.4 16.8 14.1 18 20.8 '
        '12 17.5 6 20.8 7.2 14.1 2.3 9.4 9.1 8.6"/>'
    ) + _TAIL,
    "zoom-in": _STROKE_HEAD + (
        '<circle cx="11" cy="11" r="8"/>'
        '<line x1="21" y1="21" x2="16.65" y2="16.65"/>'
        '<line x1="11" y1="8" x2="11" y2="14"/>'
        '<line x1="8" y1="11" x2="14" y2="11"/>'
    ) + _TAIL,
    "zoom-out": _STROKE_HEAD + (
        '<circle cx="11" cy="11" r="8"/>'
        '<line x1="21" y1="21" x2="16.65" y2="16.65"/>'
        '<line x1="8" y1="11" x2="14" y2="11"/>'
    ) + _TAIL,
    "zoom-reset": _STROKE_HEAD + (
        '<rect x="3" y="3" width="18" height="18" rx="2"/>'
        '<text x="12" y="16" font-size="10" text-anchor="middle" font-family="sans-serif" fill="currentColor" stroke="none">1:1</text>'
    ) + _TAIL,
    "settings": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="3.2"/>'
        '<line x1="12" y1="2.5" x2="12" y2="5.5"/>'
        '<line x1="12" y1="18.5" x2="12" y2="21.5"/>'
        '<line x1="2.5" y1="12" x2="5.5" y2="12"/>'
        '<line x1="18.5" y1="12" x2="21.5" y2="12"/>'
        '<line x1="5.1" y1="5.1" x2="7.2" y2="7.2"/>'
        '<line x1="16.8" y1="16.8" x2="18.9" y2="18.9"/>'
        '<line x1="5.1" y1="18.9" x2="7.2" y2="16.8"/>'
        '<line x1="16.8" y1="7.2" x2="18.9" y2="5.1"/>'
    ) + _TAIL,
    "pin": _STROKE_HEAD + (
        '<path d="M12 17v5"/>'
        '<path d="M8 3h8l-1 6 3 3v2H6v-2l3-3-1-6z"/>'
    ) + _TAIL,
    "sidebar": _STROKE_HEAD + (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<line x1="9" y1="4" x2="9" y2="20"/>'
    ) + _TAIL,
    "pip": _STROKE_HEAD + (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<rect x="12" y="12" width="7" height="5" rx="1" fill="currentColor" stroke="none"/>'
    ) + _TAIL,
    "moon": _FILL_HEAD + (
        '<path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z"/>'
    ) + _TAIL,
    "globe": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="10"/>'
        '<line x1="2" y1="12" x2="22" y2="12"/>'
        '<path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>'
    ) + _TAIL,
    "volume": _STROKE_HEAD + (
        '<polygon points="11 5 6 9 3 9 3 15 6 15 11 19 11 5"/>'
        '<path d="M15.5 8.5a5 5 0 0 1 0 7"/>'
        '<path d="M18.5 5.5a9 9 0 0 1 0 13"/>'
    ) + _TAIL,
    "volume-off": _STROKE_HEAD + (
        '<polygon points="11 5 6 9 3 9 3 15 6 15 11 19 11 5"/>'
        '<line x1="23" y1="9" x2="17" y2="15"/>'
        '<line x1="17" y1="9" x2="23" y2="15"/>'
    ) + _TAIL,
    "camera": _STROKE_HEAD + (
        '<path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/>'
        '<circle cx="12" cy="13" r="4"/>'
    ) + _TAIL,
    "printer": _STROKE_HEAD + (
        '<polyline points="6 9 6 2 18 2 18 9"/>'
        '<path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/>'
        '<rect x="6" y="14" width="12" height="8"/>'
    ) + _TAIL,
    # Yeni sekme sayfasındaki sağ tık menüsü ve ayarlar bölümü için.
    "pencil": _STROKE_HEAD + (
        '<path d="M12 20h9"/>'
        '<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/>'
    ) + _TAIL,
    "trash": _STROKE_HEAD + (
        '<polyline points="3 6 5 6 21 6"/>'
        '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>'
        '<line x1="10" y1="11" x2="10" y2="17"/>'
        '<line x1="14" y1="11" x2="14" y2="17"/>'
    ) + _TAIL,
    "palette": _STROKE_HEAD + (
        '<path d="M12 2a10 10 0 0 0 0 20c1.1 0 2-.9 2-2 0-.5-.2-1-.6-1.4-.3-.3-.4-.7-.4-1.1'
        ' 0-.8.7-1.5 1.5-1.5H16a6 6 0 0 0 6-6c0-4.4-4.5-8-10-8z"/>'
        '<circle cx="7.5" cy="11.5" r="1"/>'
        '<circle cx="10.5" cy="7.5" r="1"/>'
        '<circle cx="15" cy="8.5" r="1"/>'
    ) + _TAIL,
    # gem://error sekmesi: üçgen içinde ünlem.
    "warning": _STROKE_HEAD + (
        '<path d="M10.3 3.6L1.9 18a2 2 0 0 0 1.7 3h16.8a2 2 0 0 0 1.7-3L13.7 3.6a2 2 0 0 0-3.4 0z"/>'
        '<line x1="12" y1="9" x2="12" y2="13.5"/>'
        '<line x1="12" y1="17" x2="12.01" y2="17"/>'
    ) + _TAIL,
    # gem://shortcuts sekmesi: klavye.
    "keyboard": _STROKE_HEAD + (
        '<rect x="2" y="6" width="20" height="12" rx="2"/>'
        '<path d="M6 10h.01M9.5 10h.01M13 10h.01M16.5 10h.01M8 14h8"/>'
    ) + _TAIL,
    # Favoriler yöneticisi (gem://bookmarks) için klasör glyph'i.
    "folder": _STROKE_HEAD + (
'<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'
    ) + _TAIL,
    # --- Menü/araç çubuğu için ek ikonlar: aynı ikon birden çok eylemde
    # kullanılmasın diye her eylemin kendine ait bir glyph'i var. ---
    "stop": _STROKE_HEAD + (
        '<line x1="6" y1="6" x2="18" y2="18"/>'
        '<line x1="18" y1="6" x2="6" y2="18"/>'
    ) + _TAIL,
    "close": _STROKE_HEAD.replace('stroke-width="1.5"', 'stroke-width="2"') + (
        '<line x1="7" y1="7" x2="17" y2="17"/>'
        '<line x1="17" y1="7" x2="7" y2="17"/>'
    ) + _TAIL,
    "minus": _STROKE_HEAD + '<line x1="5" y1="12" x2="19" y2="12"/>' + _TAIL,
    "fullscreen": _STROKE_HEAD + (
        '<polyline points="4 9 4 4 9 4"/>'
        '<polyline points="15 4 20 4 20 9"/>'
        '<polyline points="20 15 20 20 15 20"/>'
        '<polyline points="9 20 4 20 4 15"/>'
    ) + _TAIL,
    "new-window": _STROKE_HEAD + (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<line x1="3" y1="9" x2="21" y2="9"/>'
        '<line x1="12" y1="12" x2="12" y2="18"/>'
        '<line x1="9" y1="15" x2="15" y2="15"/>'
    ) + _TAIL,
    "copy": _STROKE_HEAD + (
        '<rect x="8" y="8" width="13" height="13" rx="2"/>'
        '<path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>'
    ) + _TAIL,
    "code": _STROKE_HEAD + (
        '<polyline points="16 18 22 12 16 6"/>'
        '<polyline points="8 6 2 12 8 18"/>'
    ) + _TAIL,
    "terminal": _STROKE_HEAD + (
        '<rect x="2.5" y="4" width="19" height="16" rx="2"/>'
        '<polyline points="7 9 10 12 7 15"/>'
        '<line x1="12.5" y1="15" x2="17" y2="15"/>'
    ) + _TAIL,
    "save": _STROKE_HEAD + (
        '<path d="M5 3h11l5 5v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/>'
        '<polyline points="7 3 7 8 15 8"/>'
        '<rect x="7" y="13" width="10" height="8"/>'
    ) + _TAIL,
    "file": _STROKE_HEAD + (
        '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/>'
        '<polyline points="14 3 14 9 20 9"/>'
    ) + _TAIL,
    "pdf": _STROKE_HEAD + (
        '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/>'
        '<polyline points="14 3 14 9 20 9"/>'
        '<line x1="8" y1="13" x2="16" y2="13"/>'
        '<line x1="8" y1="17" x2="13" y2="17"/>'
    ) + _TAIL,
    "eraser": _STROKE_HEAD + (
        '<path d="M20 20H8.5L3.6 15.1a2 2 0 0 1 0-2.8l9.2-9.2a2 2 0 0 1 2.8 0l5 5a2 2 0 0 1 0 2.8L12 19.5"/>'
        '<line x1="7.5" y1="10" x2="14.5" y2="17"/>'
    ) + _TAIL,
    "tabs": _STROKE_HEAD + (
        '<rect x="3" y="7" width="18" height="13" rx="2"/>'
        '<path d="M3 11h18"/>'
        '<path d="M7 7V5a1 1 0 0 1 1-1h5a1 1 0 0 1 1 1v2"/>'
    ) + _TAIL,
    "bookmark-bar": _STROKE_HEAD + (
        '<rect x="3" y="4" width="18" height="16" rx="2"/>'
        '<line x1="3" y1="9" x2="21" y2="9"/>'
        '<line x1="6" y1="6.5" x2="9" y2="6.5"/>'
        '<line x1="11" y1="6.5" x2="14" y2="6.5"/>'
    ) + _TAIL,
    "check-circle": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="9"/>'
        '<polyline points="8 12.5 11 15.5 16 9.5"/>'
    ) + _TAIL,
    "find": _STROKE_HEAD + (
        '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5"/>'
        '<circle cx="16.5" cy="15.5" r="3.5"/>'
        '<line x1="21" y1="20" x2="19" y2="18"/>'
        '<line x1="8" y1="8" x2="14" y2="8"/>'
    ) + _TAIL,
    "more-tools": _STROKE_HEAD + (
        '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z"/>'
    ) + _TAIL,
    "clock": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="9"/>'
        '<polyline points="12 7 12 12 15.5 14"/>'
    ) + _TAIL,
    # --- Emoji yerine kullanılan glyph'ler (popup, izin kartı, iç sayfalar)
    "pause": _STROKE_HEAD + (
        '<line x1="9" y1="5" x2="9" y2="19"/><line x1="15" y1="5" x2="15" y2="19"/>'
    ) + _TAIL,
    "play": _STROKE_HEAD + '<polygon points="7 4 19 12 7 20 7 4"/>' + _TAIL,
    "key": _STROKE_HEAD + (
        '<circle cx="7.5" cy="15.5" r="4"/>'
        '<path d="M10.5 12.5L20 3"/><path d="M16 7l3 3"/><path d="M14 9l2 2"/>'
    ) + _TAIL,
    "eye": _STROKE_HEAD + (
        '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/>'
        '<circle cx="12" cy="12" r="3"/>'
    ) + _TAIL,
    "external": _STROKE_HEAD + (
        '<path d="M14 4h6v6"/><line x1="20" y1="4" x2="11" y2="13"/>'
        '<path d="M19 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h4"/>'
    ) + _TAIL,
    "folder-open": _STROKE_HEAD + (
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2V10"/>'
        '<path d="M3 7v11a2 2 0 0 0 2 2h12.5a2 2 0 0 0 1.9-1.4L21.8 12a1.5 1.5 0 0 0-1.4-2H7.6a2 2 0 0 0-1.9 1.4L3 18"/>'
    ) + _TAIL,
    "info": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="9"/><line x1="12" y1="11" x2="12" y2="16.5"/>'
        '<line x1="12" y1="7.5" x2="12.01" y2="7.5"/>'
    ) + _TAIL,
    "help": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M9.5 9.2a2.6 2.6 0 0 1 5 .8c0 1.7-2.5 2.3-2.5 3.8"/>'
        '<line x1="12" y1="17" x2="12.01" y2="17"/>'
    ) + _TAIL,
    "map-pin": _STROKE_HEAD + (
        '<path d="M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z"/>'
        '<circle cx="12" cy="9.5" r="2.5"/>'
    ) + _TAIL,
    "mic": _STROKE_HEAD + (
        '<rect x="9" y="3" width="6" height="11" rx="3"/>'
        '<path d="M5 11a7 7 0 0 0 14 0"/><line x1="12" y1="18" x2="12" y2="21"/>'
    ) + _TAIL,
    "puzzle": _STROKE_HEAD + (
        '<path d="M4 8h4.2a2.3 2.3 0 1 1 4.6 0H17v4.2a2.3 2.3 0 1 1 0 4.6V21H4z"/>' + _TAIL),
    "bell": _STROKE_HEAD + (
        '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/>'
        '<path d="M10 20.5a2 2 0 0 0 4 0"/>'
    ) + _TAIL,
    "mouse": _STROKE_HEAD + (
        '<rect x="6" y="3" width="12" height="18" rx="6"/>'
        '<line x1="12" y1="7" x2="12" y2="10"/>'
    ) + _TAIL,
    "monitor": _STROKE_HEAD + (
        '<rect x="3" y="4" width="18" height="12" rx="2"/>'
        '<line x1="8" y1="20" x2="16" y2="20"/><line x1="12" y1="16" x2="12" y2="20"/>'
    ) + _TAIL,
    "crash": _STROKE_HEAD + (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M8 16.5c1-1.3 2.4-2 4-2s3 .7 4 2"/>'
        '<path d="M8 8.5l2 2m0-2l-2 2"/><path d="M14 8.5l2 2m0-2l-2 2"/>'
    ) + _TAIL,
    # NOT: Pencere düğmesi simgeleri (win-minimize / win-maximize /
    # win-restore / win-close) BİLEREK burada YOK. Pencere artık
    # çerçevesiz değil; küçült/büyüt/kapat düğmeleri işletim sisteminin
    # pencere yöneticisi tarafından çizilir, uygulama kendi simge
    # kütüphanesinden beslenmez.
}

_pixmap_cache = {}


def _render_pixmap(name: str, size: int, color: str) -> QPixmap:
    cache_key = (name, size, color)
    cached = _pixmap_cache.get(cache_key)
    if cached is not None:
        return cached

    svg = _ICONS[name].replace("currentColor", color)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))

    pixmap = QPixmap(QSize(size, size))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()

    _pixmap_cache[cache_key] = pixmap
    return pixmap


def get_icon(name: str, color: str, disabled_color: str = None, size: int = 20) -> QIcon:
    """
    `name`: yukarıdaki _ICONS anahtarlarından biri (ör. "back", "settings").
    `color`: normal (etkin) durumdaki çizgi/dolgu rengi, tema vurgu rengiyle
    eşleşmesi için çağıran taraf (window.py) mevcut temaya göre seçer.
    `disabled_color`: verilirse, QAction/QToolButton devre dışı bırakıldığında
    Qt'nin otomatik kullanacağı soluk pixmap için kullanılır (ör. geri/ileri
    gidilecek geçmiş yokken).
    """
    icon = QIcon()
    icon.addPixmap(_render_pixmap(name, size, color), QIcon.Mode.Normal)
    if disabled_color:
        icon.addPixmap(_render_pixmap(name, size, disabled_color), QIcon.Mode.Disabled)
    return icon


# ---------------------------------------------------------------------------
# Marka logosu (logo.png) — kullanıcının Ayarlar'dan seçtiği vurgu rengine
# göre yeniden boyanması.
#
# logo.png, saydam arkaplanlı tek-renkli (siluet) bir işaret olarak
# tasarlandı. Bu yüzden her yerde AYNI dosyayı kullanıp yalnızca dolu
# (saydam olmayan) piksellerini QPainter'ın SourceIn birleşim modüyle
# vurgu rengine boyuyoruz — şeklin kendisi ve saydamlığı hiç değişmez,
# sadece rengi değişir. Kullanıcı Ayarlar'dan farklı bir renk seçtiğinde
# pencere ikonu, sekme ikonu ve yeni sekme sayfasındaki logo hepsi aynı
# anda o renge döner.
# ---------------------------------------------------------------------------

_LOGO_ICON_SIZES = (16, 20, 24, 32, 48, 64, 128, 256)
_tinted_logo_pixmap_cache = {}


def _logo_source_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")


def tinted_logo_pixmap(color: str, size: int = None) -> QPixmap:
    """`logo.png`'nin, saydamlığı korunmuş, tüm dolu pikselleri `color` ile
    boyanmış halini döndürür. `size` verilirse önce o boyuta (oranı koruyarak,
    yumuşak ölçekleme ile) küçültülür. Sonuçlar (renk, boyut) başına
    önbelleklenir. Kaynak logo dosyası yoksa boş bir QPixmap döner."""
    cache_key = (color, size)
    cached = _tinted_logo_pixmap_cache.get(cache_key)
    if cached is not None:
        return cached

    source_path = _logo_source_path()
    if not os.path.exists(source_path):
        return QPixmap()

    source = QPixmap(source_path)
    if source.isNull():
        return QPixmap()

    if size:
        source = source.scaled(
            size, size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    tinted = QPixmap(source.size())
    tinted.fill(Qt.GlobalColor.transparent)

    painter = QPainter(tinted)
    painter.drawPixmap(0, 0, source)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), QColor(color))
    painter.end()

    _tinted_logo_pixmap_cache[cache_key] = tinted
    return tinted


def tinted_logo_icon(color: str, sizes=_LOGO_ICON_SIZES) -> QIcon:
    """Pencere/sekme ikonu olarak kullanılmak üzere, verilen renge boyanmış
    logonun birden çok çözünürlükte QIcon'unu döndürür (bkz. tinted_logo_pixmap)."""
    icon = QIcon()
    for size in sizes:
        pixmap = tinted_logo_pixmap(color, size)
        if not pixmap.isNull():
            icon.addPixmap(pixmap)
    return icon


def tinted_logo_file(color: str, size: int = 128) -> str:
    """Boyanmış logoyu PNG olarak diske yazıp dosya yolunu döndürür — HTML
    <img> etiketi (file:// URL) gibi bir dosya yolu gerektiren yerler için
    (bkz. gem_browser/new_tab.py). Aynı renk/boyut için tekrar tekrar diske
    yazmamak adına gem_browser config dizininde önbelleklenir. Kaynak logo
    yoksa/boşsa "" döner."""
    from gem_browser.paths import config_path

    pixmap = tinted_logo_pixmap(color, size)
    if pixmap.isNull():
        return ""

    safe_color = (color or "").lstrip("#").lower() or "default"
    file_path = config_path(f"gem_logo_tinted_{safe_color}_{size}.png")

    # Don't trust mere existence: a previous run may have crashed or been
    # interrupted mid-write and left a 0-byte / truncated PNG behind. Treat
    # a missing OR empty/invalid file as "needs (re)generating".
    needs_write = True
    if os.path.exists(file_path):
        try:
            needs_write = os.path.getsize(file_path) == 0
        except OSError:
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            needs_write = True

    if needs_write:
        # Write atomically: save to a temp file in the same directory, then
        # rename over the destination. This avoids ever leaving a half
        # written/corrupt PNG at file_path if the process is interrupted
        # mid-save (rename is atomic on the same filesystem).
        tmp_path = f"{file_path}.tmp{os.getpid()}"
        if pixmap.save(tmp_path, "PNG") and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
            os.replace(tmp_path, file_path)
        else:
            # Save failed outright; clean up any partial temp file and
            # don't leave a bad file behind for next time to misdetect.
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                    pass
            return ""

    return file_path


# Eski kodda ikon olarak emoji/metin glyph'i geçiren çağrılar (ModernPopup,
# izin kartları) için eşleme. Emoji her platformda farklı çizilir (renkli,
# farklı boyut, bazen kutu); bunun yerine aynı çizgi kalınlığındaki SVG
# ikon, vurgu renginde kullanılır.
GLYPH_TO_ICON = {
    "🌐": "globe", "⚠️": "warning", "⚠": "warning", "❔": "help", "ℹ️": "info",
    "🔑": "key", "🔐": "lock", "🔒": "lock", "📍": "map-pin", "🎤": "mic",
    "🎥": "camera", "🔔": "bell", "🖱️": "mouse", "🖥️": "monitor",
    "✏️": "pencil", "⭐": "star", "💤": "moon", "🌙": "moon",
}


def svg_markup(name: str, cls: str = "i") -> str:
    """HTML'e gömülecek satır içi SVG (renk CSS `currentColor`'dan gelir)."""
    svg = _ICONS.get(name)
    if not svg:
        return ""
    return svg.replace("<svg ", '<svg class="%s" aria-hidden="true" ' % cls, 1)
