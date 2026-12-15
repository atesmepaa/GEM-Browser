"""Uygulama GÖRÜNÜMÜ: Qt stil sayfası (QSS) ve uygulama simgesi.

window.py'den AYRILDI. İçerik tamamen VERİ + saf bir simge önbelleğidir;
MainWindow'in hiçbir davranışına bağlı değildir, dolayısıyla taşınması
hiçbir akışı değiştirmez.
"""

import os
from string import Template

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QPixmap

from gem_browser import icons as gem_icons


_ICON_SIZES = (16, 20, 24, 32, 48, 64, 128, 256)
_logo_icon_cache = {}

def _load_app_icon(accent_color: str = None) -> QIcon:
    cache_key = accent_color or ""
    cached = _logo_icon_cache.get(cache_key)
    if cached is not None: return cached

    if accent_color:
        icon = gem_icons.tinted_logo_icon(accent_color)
    else:
        logo_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")
        icon = QIcon()
        if os.path.exists(logo_path):
            source = QPixmap(logo_path)
            if not source.isNull():
                for size in _ICON_SIZES:
                    icon.addPixmap(source.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    if not icon.isNull():
        _logo_icon_cache[cache_key] = icon
    return icon

# ---------------------------------------------------------------------------
# Renk belirteçleri (design tokens)
# ---------------------------------------------------------------------------
# TEK KAYNAK: QSS, yeni sekme sayfası, gem:// sayfaları, kartlar ve öneri
# listesi renklerini buradan okur.
#
# Griler nötrdür; arayüzdeki tek renk vurgu rengidir ve yalnız DURUM anlatır
# (odak, seçim, açık anahtar, birincil düğme). Sıradan ikonlar boyanmaz.
#
# Yüzeyler: chrome_bg (sekme şeridi, kenar çubuğu) < toolbar (araç çubuğu ve
# onunla birleşen aktif sekme) ve sayfanın kendisi (window_bg). Yüzeyler
# tonla ayrılır; aralarına çizgi çekilmez.
_PALETTES = {
    "dark": {
        "window_bg": "#1f1f20",
        "chrome_bg": "#171718",
        "toolbar": "#2a2a2b",
        "field": "#1c1c1d",
        "raised": "#2a2a2b",
        "surface": "#2e2e2f",
        "surface_hover": "#383839",
        "surface_pressed": "#434345",
        "border": "#363637",
        "border_strong": "#4e4e50",
        "separator": "#39393a",
        "text": "#e6e6e7",
        "text_strong": "#f7f7f8",
        "text_muted": "#a8a8ab",
        "text_subtle": "#939396",
        "icon": "#c9c9cc",
        "icon_muted": "#a0a0a3",
        "icon_disabled": "#59595b",
        "close_hover_bg": "rgba(255, 255, 255, 0.12)",
        "warning": "#e39a4f",
        "danger": "#ee7a74",
    },
    "light": {
        "window_bg": "#ffffff",
        "chrome_bg": "#dedee1",
        "toolbar": "#f8f8f9",
        "field": "#e9e9eb",
        "raised": "#ffffff",
        "surface": "#ededef",
        "surface_hover": "#e3e3e6",
        "surface_pressed": "#d4d4d8",
        "border": "#dcdcdf",
        "border_strong": "#b4b4b9",
        "separator": "#c3c3c8",
        "text": "#232326",
        "text_strong": "#111113",
        "text_muted": "#5a5a5f",
        "text_subtle": "#66666b",
        "icon": "#47474b",
        "icon_muted": "#66666b",
        "icon_disabled": "#b2b2b7",
        "close_hover_bg": "rgba(0, 0, 0, 0.10)",
        "warning": "#a85a08",
        "danger": "#c2352f",
    },
}


def palette(theme: str) -> dict:
    """Temanın renk belirteçleri (bilinmeyen tema → koyu)."""
    return _PALETTES["light" if theme == "light" else "dark"]


def css_font_family() -> str:
    """Web sayfaları (yeni sekme, gem://) için arayüz yazı tipi.

    Qt widget'ları sistem yazı tipini kendiliğinden kullanır; Chromium'un
    `system-ui`si ise her masaüstünde aynı aileyi vermez. Aile adı buradan
    geçirilir ki sekme çubuğu ile altındaki sayfa aynı yazıyla çizilsin."""
    from PyQt6.QtGui import QGuiApplication
    family = QGuiApplication.font().family() if QGuiApplication.instance() else ""
    family = "".join(ch for ch in family if ch.isalnum() or ch in " -_")
    return ("'%s', system-ui, sans-serif" % family) if family else "system-ui, sans-serif"


def check_image(color: str) -> str:
    """Onay kutusu işaretinin PNG yolu (QSS `image: url()` dosya ister)."""
    from gem_browser.paths import config_path, log
    path = config_path("gem_check_%s.png" % (color or "").lstrip("#").lower())
    try:
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            tmp = "%s.tmp%d" % (path, os.getpid())
            if not gem_icons.get_icon("check", color, size=32).pixmap(32, 32).save(tmp, "PNG"):
                return ""
            os.replace(tmp, path)
    except OSError:
        log.warning("onay işareti yazılamadı", exc_info=True)
        return ""
    return path.replace("\\", "/")


# Yarıçap iki tanedir: denetimler 6px, yüzen kartlar/menüler 10px.
# font-family bilerek yok: masaüstünün kendi yazı tipi kullanılır.
_STYLE = Template("""
    QMainWindow { background-color: $window_bg; }
    QMainWindow::separator { width: 0px; height: 0px; border: none; }
    QWidget { background-color: $toolbar; color: $text; }
    QToolTip {
        background-color: $raised; color: $text;
        border: 1px solid $border; padding: 4px 6px;
    }

    /* Çerçeve */
    QWidget#tabsContainer, QWidget#titleRow, QWidget#dragStrip { background-color: $chrome_bg; }
    QWidget#navRow, QWidget#bookmarksRow { background-color: $toolbar; }
    QWidget#contentRow { background-color: $window_bg; }

    /* Araç çubuğu düğmeleri */
    QWidget#navGroup { background: transparent; }
    QWidget#navRow QToolButton {
        background: transparent; border: none; border-radius: 6px;
        padding: 7px; color: $text_muted; font-size: 12px;
    }
    QWidget#navRow QToolButton:hover { background-color: $surface_hover; }
    QWidget#navRow QToolButton:pressed,
    QWidget#navRow QToolButton[active="true"] { background-color: $surface_pressed; }
    QWidget#navRow QToolButton:disabled { background: transparent; }
    QWidget#navRow QToolButton::menu-indicator { image: none; width: 0px; }

    QToolButton#bookmarkBarBtn {
        background: transparent; border: none; border-radius: 6px;
        padding: 4px 8px; color: $text; font-size: 12px;
        max-width: 180px; text-align: left;
    }
    QToolButton#bookmarkBarBtn:hover { background-color: $surface_hover; }
    QToolButton#bookmarkBarBtn::menu-indicator { image: none; width: 0px; }

    QToolButton#chromeBtn {
        background: transparent; border: none; border-radius: 6px; padding: 0px; margin: 0px;
    }
    QToolButton#chromeBtn:hover { background-color: $surface_hover; }
    QToolButton#chromeBtn:pressed { background-color: $surface_pressed; }

    QScrollArea { background-color: $toolbar; border: none; }

    /* Metin alanları */
    QLineEdit {
        background-color: $field; color: $text_strong;
        border: 1px solid $border; border-radius: 6px;
        padding: 7px 10px; font-size: 13px;
        selection-background-color: ACCENT_PLACEHOLDER;
        selection-color: ACCENT_TEXT_PLACEHOLDER;
    }
    QLineEdit:hover { border-color: $border_strong; }
    QLineEdit:focus { border-color: ACCENT_PLACEHOLDER; }
    QLineEdit:disabled { color: $text_subtle; }
    QLineEdit#addressBar {
        border-color: $field; border-radius: 8px;
        padding: 6px 6px 6px 4px; margin: 0px 6px;
    }
    QLineEdit#addressBar:hover { border-color: $border_strong; }
    QLineEdit#addressBar:focus { border-color: ACCENT_PLACEHOLDER; }

    /* Sekmeler: aktif sekme altındaki araç çubuğuyla aynı yüzeydir. */
    QTabWidget::pane { border: none; background: $window_bg; }
    QTabBar { qproperty-drawBase: 0; border: none; background: transparent; }
    QTabBar::tab {
        background: transparent; color: $text_muted; border: none;
        border-top-left-radius: 8px; border-top-right-radius: 8px;
        padding: 0px 10px; margin: 0px;
        min-width: 60px; max-width: 240px; font-size: 13px;
    }
    QTabBar::tab:selected { background: $toolbar; color: $text_strong; }
    QTabBar::tab:hover:!selected { background: $tab_hover; color: $text; }
    QTabBar QToolButton { background: $chrome_bg; border: none; border-radius: 6px; }
    QTabBar QToolButton:hover { background: $surface_hover; }

    /* Menüler */
    QMenu {
        background-color: $raised; color: $text;
        border: 1px solid $border; border-radius: 10px; padding: 5px;
    }
    QMenu::item { padding: 7px 22px 7px 10px; border-radius: 6px; font-size: 13px; }
    QMenu::icon { padding-left: 8px; }
    QMenu::item:selected { background-color: $surface_hover; color: $text_strong; }
    QMenu::item:disabled { color: $text_subtle; }
    QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }

    /* Pencereler, listeler, seçim kutuları */
    QDialog { background-color: $raised; }
    QListWidget {
        background-color: $field; color: $text;
        border: 1px solid $border; border-radius: 6px; padding: 4px; outline: 0;
    }
    QListWidget::item { padding: 8px 10px; border-radius: 4px; }
    QListWidget::item:hover { background-color: $surface_hover; }
    QListWidget::item:selected {
        background-color: ACCENT_PLACEHOLDER; color: ACCENT_TEXT_PLACEHOLDER;
    }
    QComboBox {
        background-color: $surface; color: $text;
        border: 1px solid $border; border-radius: 6px; padding: 6px 10px;
    }
    QComboBox:hover { border-color: $border_strong; }
    QComboBox:focus { border-color: ACCENT_PLACEHOLDER; }
    QComboBox QAbstractItemView {
        background-color: $raised; color: $text; border: 1px solid $border;
        selection-background-color: $surface_hover; selection-color: $text_strong;
    }

    QPushButton {
        background-color: $surface; color: $text;
        border: 1px solid $border; border-radius: 6px; padding: 7px 14px; font-size: 13px;
    }
    QPushButton:hover { background-color: $surface_hover; }
    QPushButton:pressed { background-color: $surface_pressed; }
    QPushButton:focus { border-color: ACCENT_PLACEHOLDER; }
    QPushButton:disabled { color: $text_subtle; }

    QCheckBox { spacing: 8px; background: transparent; }
    QCheckBox::indicator {
        width: 16px; height: 16px; border-radius: 4px;
        border: 1px solid $border_strong; background: $field;
    }
    QCheckBox::indicator:hover { border-color: ACCENT_PLACEHOLDER; }
    QCheckBox::indicator:checked {
        background: ACCENT_PLACEHOLDER; border-color: ACCENT_PLACEHOLDER;
        image: url("CHECK_IMAGE_PLACEHOLDER");
    }

    QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
    QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
    QScrollBar::handle { background: $surface_pressed; border-radius: 3px; margin: 2px; }
    QScrollBar::handle:vertical { min-height: 30px; }
    QScrollBar::handle:horizontal { min-width: 30px; }
    QScrollBar::handle:hover { background: $border_strong; }
    QScrollBar::add-line, QScrollBar::sub-line { height: 0px; width: 0px; }
    QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

    QHeaderView::section {
        background-color: $raised; color: $text_muted; padding: 6px;
        border: none; border-bottom: 1px solid $border;
    }
    QTableWidget { gridline-color: $border; border: 1px solid $border; border-radius: 6px; }
""")


def build_style(theme: str, accent: str) -> str:
    """Ana pencerenin QSS'i. QSS `color-mix()` bilmediği için vurguya bağlı
    renkler burada yerine konur."""
    from gem_browser import theme as gem_theme
    on_accent = gem_theme.readable_text_color(accent)
    tab_hover = "rgba(0, 0, 0, 0.06)" if theme == "light" else "rgba(255, 255, 255, 0.06)"
    return (_STYLE.substitute(palette(theme), tab_hover=tab_hover)
            .replace("CHECK_IMAGE_PLACEHOLDER", check_image(on_accent))
            .replace("ACCENT_TEXT_PLACEHOLDER", on_accent)
            .replace("ACCENT_PLACEHOLDER", accent))
