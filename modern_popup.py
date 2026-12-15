"""
Uygulama genelinde kullanılan modern bildirim/onay kartları.

TEK MİMARİ:
- PopupCard: bütün pop-up'ların görsel iskeleti. Başlık, mesaj, ikon,
  isteğe bağlı ek içerik (onay kutusu, ilerleme çubuğu...) ve butonlar
  tek yerden kurulur; tema ve vurgu rengi burada çözülür.
- OverlayPopup: ana pencere içine yerleşen CHILD OVERLAY. Bilgi, onay,
  izin ve indirme bildirimlerinin tamamı bunu kullanır. Konum, yığın
  sırası ve açılış animasyonu merkezîdir.
- ModernPopup (QDialog): yalnızca diyalog içi bağlamlar için aynı kartı
  modal pencere olarak gösterir.

Böylece permissions.py ve downloads.py kendi kart stillerini/konum
mantığını taşımaz; yalnızca kartın içeriğini tanımlar. Form diyalogları
(MasterPasswordDialog, BookmarkDialog) da ModernPopup'ı subclass ederek
aynı görsel iskeleti ve QLineEdit stilini kullanır.
"""

from PyQt6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QGraphicsDropShadowEffect,
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QEventLoop, QTimer, QPoint, QPropertyAnimation,
    QEasingCurve, QEvent,
)
from PyQt6.QtGui import QColor, QFontMetrics

from gem_browser.i18n import t as _t  # noqa: E402
from gem_browser import theme as gem_theme
from gem_browser.styles import check_image as _check_image
from gem_browser.styles import palette as _palette

from gem_browser.paths import log  # noqa: E402



def _card_colors(theme: str) -> dict:
    pal = _palette(theme)
    return {"bg": pal["raised"], "border": pal["border"], "border_strong": pal["border_strong"],
            "text": pal["text_strong"], "muted": pal["text_muted"], "field": pal["field"],
            "button": pal["surface"], "hover": pal["surface_hover"],
            "pressed": pal["surface_pressed"], "icon": pal["icon"], "icon_muted": pal["icon_muted"],
            "warning": pal["warning"], "danger": pal["danger"]}


_OVERLAY_WATCHDOG_MS = 60000
_OVERLAY_MARGIN = 16
_OVERLAY_GAP = 8

_OVERLAY_STACKS_ATTR = "_gem_popup_stacks"


def _popup_theme(widget) -> str:
    """
    Açık/koyu temayı üç farklı çağıran şekli için de doğru tespit eder:
    - MainWindow: `self.settings` bir BrowserSettings nesnesi (`.current` dict'i var).
    - PasswordManagerDialog: `self.settings` zaten doğrudan dict'in kendisi.
    - DownloadsDialog: `self.settings` hiç yok, sadece `self.parent_window` (MainWindow) var.
    """
    settings = getattr(widget, "settings", None)
    if settings is None:
        candidate = getattr(widget, "parent_window", None)
        if candidate is None and hasattr(widget, "window"):
            candidate = widget.window()
        settings = getattr(candidate, "settings", None)

    current = getattr(settings, "current", settings) if settings is not None else None
    if isinstance(current, dict) and current.get("ui_theme") == "light":
        return "light"
    return "dark"


def _is_tr(widget) -> bool:
    """Ana pencerenin dili TR mi? (_popup_theme ile aynı zincirleme.)"""
    for attr in ("lang",):
        value = getattr(widget, attr, None)
        if value:
            return value == "tr"
    parent = widget.parentWidget() if hasattr(widget, "parentWidget") else None
    return getattr(parent, "lang", "tr") == "tr"


def _popup_accent(widget) -> str:
    """`_popup_theme` ile aynı ebeveyn-zinciri mantığıyla en yakın
    `settings` kaynağını bulup oradaki (varsa) özel vurgu rengini,
    yoksa temaya göre varsayılanı döndürür."""
    settings = getattr(widget, "settings", None)
    if settings is None:
        candidate = getattr(widget, "parent_window", None)
        if candidate is None and hasattr(widget, "window"):
            candidate = widget.window()
        settings = getattr(candidate, "settings", None)

    current = getattr(settings, "current", settings) if settings is not None else None
    if isinstance(current, dict):
        return gem_theme.get_accent_color(current)
    return gem_theme.default_accent_for_theme(_popup_theme(widget))


class PopupCard(QWidget):
    """Bütün pop-up'ların paylaştığı görsel kart.

    Buton tıklamalarını rol adıyla yayınlar; hangi rolün pencereyi
    kapatacağına OverlayPopup/ModernPopup karar verir."""

    button_clicked = pyqtSignal(str)
    dismiss_clicked = pyqtSignal()

    def __init__(self, parent, title, message, buttons, icon_glyph="", theme="dark",
                 accent=None, extra_widget=None, dismissible=True):
        super().__init__(parent)
        colors = _card_colors(theme)
        accent = accent or gem_theme.default_accent_for_theme(theme)
        accent_hover = gem_theme.accent_hover(accent, theme)
        accent_text = gem_theme.readable_text_color(accent)
        danger = colors["danger"]
        danger_hover = gem_theme.accent_hover(danger, theme)
        danger_text = gem_theme.readable_text_color(danger)

        self.setObjectName("popupCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            QWidget#popupCard {{
                background-color: {colors['bg']};
                border: 1px solid {colors['border']};
                border-radius: 10px;
            }}
            QLabel {{ background: transparent; color: {colors['text']}; font-size: 13px; }}
            QLabel#popupTitle {{ font-size: 14px; font-weight: 600; }}
            QLabel#popupMessage {{ color: {colors['muted']}; }}
            QLabel#popupIcon {{ font-size: 17px; }}
            QLineEdit {{
                background-color: {colors['field']};
                color: {colors['text']};
                border: 1px solid {colors['border']};
                border-radius: 6px;
                padding: 7px 10px;
                font-size: 13px;
                selection-background-color: {accent};
                selection-color: {accent_text};
            }}
            QLineEdit:focus {{ border-color: {accent}; }}
            QPushButton {{
                background-color: {colors['button']};
                color: {colors['text']};
                border: 1px solid {colors['border']};
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 13px;
                min-height: 18px;
            }}
            QPushButton:hover {{ background-color: {colors['hover']}; }}
            QPushButton:pressed {{ background-color: {colors['pressed']}; }}
            QPushButton:focus {{ border-color: {accent}; }}
            QPushButton#popupPrimary {{
                background-color: {accent};
                color: {accent_text};
                border-color: {accent};
            }}
            QPushButton#popupPrimary:hover {{
                background-color: {accent_hover};
                border-color: {accent_hover};
            }}
            QPushButton#popupPrimary:focus {{ border-color: {colors['text']}; }}
            QPushButton#popupDanger {{
                background-color: {danger};
                color: {danger_text};
                border-color: {danger};
            }}
            QPushButton#popupDanger:hover {{
                background-color: {danger_hover};
                border-color: {danger_hover};
            }}
            QPushButton#popupDanger:focus {{ border-color: {colors['text']}; }}
            QPushButton#popupClose {{
                background: transparent;
                border: none;
                border-radius: 5px;
                padding: 0px;
                min-height: 0px;
            }}
            QPushButton#popupClose:hover {{ background-color: {colors['hover']}; }}
            QCheckBox {{
                background: transparent;
                color: {colors['muted']};
                font-size: 13px;
                spacing: 8px;
            }}
            QCheckBox::indicator {{
                width: 16px;
                height: 16px;
                border-radius: 4px;
                border: 1px solid {colors['border_strong']};
                background: {colors['field']};
            }}
            QCheckBox::indicator:hover {{ border-color: {accent}; }}
            QCheckBox::indicator:checked {{
                background-color: {accent};
                border-color: {accent};
                image: url("{_check_image(accent_text)}");
            }}
            QProgressBar {{
                background-color: {colors['field']};
                border: none;
                border-radius: 2px;
                min-height: 4px;
                max-height: 4px;
            }}
            QProgressBar::chunk {{ background-color: {accent}; border-radius: 2px; }}
        """)

        content = QVBoxLayout(self)
        content.setContentsMargins(16, 14, 16, 14)
        content.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)
        if icon_glyph:
            icon_lbl = QLabel()
            icon_lbl.setObjectName("popupIcon")
            icon_lbl.setFixedSize(20, 20)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            # Emoji yerine ikon setinden SVG (bkz. icons.GLYPH_TO_ICON).
            from gem_browser import icons as _gem_icons
            icon_name = _gem_icons.GLYPH_TO_ICON.get(icon_glyph, icon_glyph
                                                     if icon_glyph in _gem_icons._ICONS else None)
            if icon_name:
                color = colors["warning"] if icon_name == "warning" else colors["icon"]
                icon_lbl.setPixmap(_gem_icons.get_icon(icon_name, color, size=20).pixmap(20, 20))
            else:
                icon_lbl.setText(icon_glyph)
            top_row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        self.title_label = None
        if title:
            title_lbl = QLabel(title)
            title_lbl.setObjectName("popupTitle")
            # Metinlerde site/uzantı adı geçebiliyor; HTML olarak yorumlanmasın.
            title_lbl.setTextFormat(Qt.TextFormat.PlainText)
            title_lbl.setWordWrap(True)
            text_col.addWidget(title_lbl)
            self.title_label = title_lbl
        self.message_label = QLabel(message)
        self.message_label.setObjectName("popupMessage")
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setWordWrap(True)
        if message:
            text_col.addWidget(self.message_label)
        text_col.addStretch(1)
        top_row.addLayout(text_col, 1)

        if dismissible:
            close_btn = QPushButton("", self)
            from gem_browser import icons as _gem_icons_c
            close_btn.setIcon(_gem_icons_c.get_icon("close", colors["icon_muted"], size=14))
            close_btn.setObjectName("popupClose")
            close_btn.setFixedSize(22, 22)
            close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            close_btn.setToolTip("Kapat" if _is_tr(self) else "Close")
            close_btn.clicked.connect(self.dismiss_clicked.emit)
            top_row.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
        content.addLayout(top_row)

        if extra_widget is not None:
            content.addWidget(extra_widget)

        self._buttons = {}
        if buttons:
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            btn_row.addStretch()
            for text, role in buttons:
                btn = QPushButton(text)
                if role == "primary":
                    btn.setObjectName("popupPrimary")
                elif role == "danger":
                    btn.setObjectName("popupDanger")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(
                    lambda checked=False, r=role: self.button_clicked.emit(r))
                btn_row.addWidget(btn)
                self._buttons[role] = btn
            content.addLayout(btn_row)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setXOffset(0)
        shadow.setYOffset(6)
        shadow.setColor(QColor(0, 0, 0, 110 if theme == "dark" else 50))
        self.setGraphicsEffect(shadow)

    def button_for_role(self, role):
        return self._buttons.get(role)


def _stack_for(parent, placement):
    stacks = getattr(parent, _OVERLAY_STACKS_ATTR, None)
    if stacks is None:
        stacks = {}
        setattr(parent, _OVERLAY_STACKS_ATTR, stacks)
    return stacks.setdefault(placement, [])


def _restack_overlays(parent, placement):
    if parent is None:
        return
    try:
        stack = _stack_for(parent, placement)
        for index, popup in enumerate(list(stack)):
            popup._apply_position(index)
    except RuntimeError:
        log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)


def _auto_complete(overlay, role, delay_ms):
    timer = QTimer(overlay)
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: overlay.complete(role))
    timer.start(delay_ms)


class OverlayPopup(QWidget):
    """Ana pencere içine yerleşen, non-modal pop-up kartı.

    `completed(role)` sinyali kullanıcı kararını bildirir. Kapatma
    yolları: butonlar, ESC/Enter, kart üzerindeki X ve güvenlik ağı
    zamanlayıcısı. `close_behavior="hide"` olan kartlarda X yalnızca
    gizler (indirme bildirimi gibi)."""

    completed = pyqtSignal(str)

    def __init__(self, parent, title, message, buttons, icon_glyph="", theme="dark",
                 accent=None, placement="anchor", extra_widget=None, dismissible=True,
                 close_role="dismissed", close_behavior="dismiss", focusable=False,
                 role_keeps_open=(), min_width=340, max_width=400):
        super().__init__(parent)
        self._done = False
        self._disposed = False
        self._registered = False
        self._completed_role = None
        self._placement = placement
        self._anchor_widget = None
        self._close_role = close_role
        self._close_behavior = close_behavior
        self._focusable = bool(focusable)
        self._keep_open_roles = set(role_keeps_open or ())
        self._animations = []
        self._pos_anim = None
        self._owner_filter = None

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus if self._focusable else Qt.FocusPolicy.NoFocus)

        fm = QFontMetrics(self.font())
        msg_w = fm.horizontalAdvance(message) if message else 0
        title_w = fm.horizontalAdvance(title) if title else 0
        width = max(min_width, min(max(msg_w, title_w) + 88, max_width))
        self.setFixedWidth(width)

        self.card = PopupCard(
            self, title, message, buttons, icon_glyph, theme, accent,
            extra_widget=extra_widget, dismissible=dismissible)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.card)

        self.card.button_clicked.connect(self._on_button_clicked)
        self.card.dismiss_clicked.connect(self._on_dismiss_clicked)

        self._install_owner_filter()

    def _install_owner_filter(self):
        owner = self.parentWidget()
        if owner is not None and self._owner_filter is None:
            owner.installEventFilter(self)
            self._owner_filter = owner

    def _remove_owner_filter(self):
        owner = self._owner_filter
        self._owner_filter = None
        if owner is not None:
            try:
                owner.removeEventFilter(self)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)

    def eventFilter(self, obj, event):
        if obj is self._owner_filter and not self._disposed:
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                _restack_overlays(obj, self._placement)
        return super().eventFilter(obj, event)

    def _on_button_clicked(self, role):
        if role in self._keep_open_roles:
            return
        self.complete(role)

    def _on_dismiss_clicked(self):
        if self._close_behavior == "hide":
            self._unregister()
            self.hide()
            return
        self.complete(self._close_role)

    def keyPressEvent(self, event):
        if not self._focusable:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.complete(self._close_role)
            return
        if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            primary = self.card.button_for_role("primary") or \
                self.card.button_for_role("danger")
            if primary is not None:
                primary.click()
            else:
                self.complete(self._close_role)
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.complete(self._close_role)
        super().closeEvent(event)

    def _register(self):
        parent = self.parentWidget()
        if parent is None:
            return
        stack = _stack_for(parent, self._placement)
        if self not in stack:
            stack.append(self)
        self._registered = True
        self._install_owner_filter()
        _restack_overlays(parent, self._placement)

    def _unregister(self):
        was_registered = self._registered
        self._registered = False
        if was_registered:
            parent = self.parentWidget()
            if parent is not None:
                try:
                    stack = _stack_for(parent, self._placement)
                    if self in stack:
                        stack.remove(self)
                    _restack_overlays(parent, self._placement)
                except RuntimeError:
                    log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        self._remove_owner_filter()

    def adjustSize(self):
        """Qt'nin adjustSize'ı satır kaydırmayı hesaba katmaz; çok satırlı
        metinler kartta kesiliyor, tek satırlılarda ise boşluk kalıyordu."""
        super().adjustSize()
        needed = self.layout().heightForWidth(self.width())
        if needed > 0:
            self.resize(self.width(), needed)

    def refresh_layout(self):
        self.adjustSize()
        parent = self.parentWidget()
        if parent is not None and self._registered:
            _restack_overlays(parent, self._placement)

    def _apply_position(self, index):
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        if self._pos_anim is not None:
            self._pos_anim.stop()
            self._pos_anim = None
        if self._placement == "top_right":
            anchor = getattr(parent, "url_bar", None)
            if anchor is not None:
                bottom = anchor.mapTo(parent, anchor.rect().bottomLeft())
                y = bottom.y() + _OVERLAY_GAP + index * (self.height() + _OVERLAY_GAP)
            else:
                y = _OVERLAY_MARGIN + index * (self.height() + _OVERLAY_GAP)
            x = parent.width() - self.width() - _OVERLAY_MARGIN
        else:
            anchor = self._anchor_widget
            if anchor is not None:
                top = anchor.mapTo(parent, anchor.rect().topLeft())
                bottom = anchor.mapTo(parent, anchor.rect().bottomLeft())
                x = top.x() + 34
                y = bottom.y() + 6 + index * (self.height() + _OVERLAY_GAP)
            else:
                x = 40
                y = 96 + index * (self.height() + _OVERLAY_GAP)
        x = max(0, min(int(x), parent.width() - self.width()))
        y = max(0, min(int(y), parent.height() - self.height()))
        self.move(x, y)

    def position_at_url_bar(self, anchor_widget, stack_index: int = 0):
        self._placement = "anchor"
        self._anchor_widget = anchor_widget
        self.adjustSize()
        self._register()

    def position_top_right(self, parent=None, stack_index: int = 0):
        self._placement = "top_right"
        self.adjustSize()
        self._register()

    def _show_animated(self):
        self.show()
        self.raise_()
        if self._focusable:
            self.setFocus(Qt.FocusReason.PopupFocusReason)

        end = self.pos()
        start = QPoint(end.x(), end.y() + 8)
        self.move(start)

        anim_pos = QPropertyAnimation(self, b"pos", self)
        anim_pos.setDuration(140)
        anim_pos.setStartValue(start)
        anim_pos.setEndValue(end)
        anim_pos.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pos_anim = anim_pos

        self._animations = [anim_pos]
        anim_pos.start()

    def show_at(self, anchor_widget, stack_index: int = 0):
        self.position_at_url_bar(anchor_widget, stack_index)
        self._show_animated()

    def show_top_right(self, parent=None):
        self.position_top_right(parent)
        self._show_animated()

    def complete(self, role: str):
        if self._done:
            return
        self._done = True
        self._completed_role = role
        self.completed.emit(role)
        self._dispose()

    def _dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self._unregister()
        for anim in self._animations:
            anim.stop()
        self._animations = []
        self.hide()
        self.deleteLater()


def _uses_overlay(parent) -> bool:
    """Ana pencere bağlamı mı? (url_bar + tab_widget sahibi) — öyleyse
    pop-up'lar child overlay olarak adres çubuğu altında açılır."""
    return parent is not None and hasattr(parent, "url_bar") and hasattr(parent, "tab_widget")


def _run_overlay(parent, title, message, buttons, icon_glyph, auto_close_ms=None):
    """Overlay pop-up'ı gösterip karar gelene kadar senkron bekler."""
    overlay = OverlayPopup(
        parent, title, message, buttons, icon_glyph,
        _popup_theme(parent), _popup_accent(parent))
    overlay.show_at(parent.url_bar)

    loop = QEventLoop()
    overlay.completed.connect(loop.quit)
    overlay.destroyed.connect(loop.quit)
    if auto_close_ms:
        auto_role = buttons[0][1] if buttons else "primary"
        _auto_complete(overlay, auto_role, auto_close_ms)
    else:
        _auto_complete(overlay, "dismissed", _OVERLAY_WATCHDOG_MS)
    loop.exec()
    return getattr(overlay, "_completed_role", None)


class ModernPopup(QDialog):
    """Diyalog içi bağlamlar için modal kart. Ana pencere pop-up'ları
    OverlayPopup kullanır; görsel iskelet ikisinde de aynıdır."""

    def __init__(self, parent, title, message, buttons, icon_glyph="", theme="dark",
                 accent=None, extra_widget=None, width=380):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.setFixedWidth(width)
        self._result_role = None

        self.card = PopupCard(
            self, title, message, buttons, icon_glyph, theme, accent,
            extra_widget=extra_widget, dismissible=True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.card)

        self.card.button_clicked.connect(self._on_button)
        self.card.dismiss_clicked.connect(self.reject)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            primary = self.card.button_for_role("primary") or \
                self.card.button_for_role("danger")
            if primary is not None:
                primary.click()
                return
        super().keyPressEvent(event)

    def _on_button(self, role):
        self._result_role = role
        if role in ("secondary", "cancel", "dismissed"):
            self.reject()
        else:
            self.accept()

    def result_role(self):
        return self._result_role


def _popup_ok_text(lang: str) -> str:
    return _t("modern_popup.ok", lang)


_LIVE_OVERLAYS = {}


def _drop_live(key):
    def _handler(*_a):
        _LIVE_OVERLAYS.pop(key, None)
    return _handler


def show_modern_info(parent, message: str, title: str = "", lang: str = "tr",
                     warning: bool = False, non_blocking: bool = False,
                     coalesce_key: str = None):
    """Bilgi kartı — ana pencerede NON-BLOKLAYAN overlay (5 sn sonra
    kendiliğinden kapanır), diyaloğun içindeyse modal kart."""
    icon = "⚠️" if warning else "ℹ️"
    ok_text = _popup_ok_text(lang)
    if _uses_overlay(parent):
        if not non_blocking:
            _run_overlay(parent, title, message, [(ok_text, "primary")], icon,
                         auto_close_ms=5000)
            return None
        if coalesce_key is not None:
            alive = _LIVE_OVERLAYS.get(coalesce_key)
            if alive is not None:
                try:
                    if alive.isVisible():
                        return alive
                except RuntimeError:
                    log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    _LIVE_OVERLAYS.pop(coalesce_key, None)
        overlay = OverlayPopup(parent, title, message, [(ok_text, "primary")],
                               icon, _popup_theme(parent), _popup_accent(parent))
        overlay.show_at(parent.url_bar)
        if coalesce_key is not None:
            _LIVE_OVERLAYS[coalesce_key] = overlay
            overlay.destroyed.connect(_drop_live(coalesce_key))
        _auto_complete(overlay, "primary", 5000)
        return overlay
    dlg = ModernPopup(
        parent, title, message,
        buttons=[(ok_text, "primary")],
        icon_glyph=icon, theme=_popup_theme(parent), accent=_popup_accent(parent),
    )
    dlg.exec()
    return None


def show_modern_confirm(parent, message: str, title: str = "", lang: str = "tr",
                        danger: bool = False) -> bool:
    """Evet/Hayır onay kartı. Ana pencerede NON-BLOKLAYAN overlay olarak
    açılır (dönüş QEventLoop ile senkron); diyaloğun içindeyse modal."""
    yes_text = _t("modern_popup.yes", lang)
    no_text = _t("modern_popup.no", lang)
    buttons = [(no_text, "secondary"), (yes_text, "danger" if danger else "primary")]
    if _uses_overlay(parent):
        role = _run_overlay(parent, title, message, buttons, "❔")
        return role in ("primary", "danger")
    dlg = ModernPopup(
        parent, title, message,
        buttons=buttons,
        icon_glyph="❔", theme=_popup_theme(parent), accent=_popup_accent(parent),
    )
    dlg.exec()
    return dlg.result_role() in ("primary", "danger")


def show_modern_choice(parent, title: str, message: str, buttons, icon_glyph="") -> str:
    """Senkron seçim kartı: tıklanan butonun rolünü döndürür."""
    if _uses_overlay(parent):
        return _run_overlay(parent, title, message, buttons, icon_glyph)
    dlg = ModernPopup(
        parent, title, message, buttons=buttons, icon_glyph=icon_glyph,
        theme=_popup_theme(parent), accent=_popup_accent(parent))
    dlg.exec()
    return dlg.result_role()


def show_modern_action(parent, title: str, message: str, buttons,
                       icon_glyph="", on_role=None):
    """Non-modal eylem kartı; seçilen rol `on_role(role)` ile bildirilir."""
    overlay = OverlayPopup(
        parent, title, message, buttons, icon_glyph,
        _popup_theme(parent), _popup_accent(parent))
    if on_role is not None:
        overlay.completed.connect(on_role)
    overlay.show_at(parent.url_bar)
    return overlay
