"""Pencere arayüzünün YERLEŞİM yardımcı widget'ları."""

import time

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QHBoxLayout, QLineEdit, QSizePolicy, QToolButton, QWidget

from gem_browser.paths import log


class _LayoutRow(QWidget):
    """Üç çubuk satırından biri. Sadece bir yatay düzen kabı."""

    def __init__(self, object_name: str, parent=None):
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.hbox = QHBoxLayout(self)
        # Kenar boşlukları piksel bazında temiz bir hiza sağlar
        self.hbox.setContentsMargins(4, 0, 4, 0)
        self.hbox.setSpacing(4)


class _TitleRow(_LayoutRow):
    """Başlık satırı: yalnızca sekme çubuğu."""

    def __init__(self, parent=None):
        super().__init__("titleRow", parent)
        self._tab_bar = None
        self._relayout_done = False
        self.hbox.setContentsMargins(6, 2, 6, 0)

    def set_tab_bar(self, bar):
        self._tab_bar = bar

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._relayout_done:
            return
        self._relayout_done = True
        relayout = getattr(self._tab_bar, "_relayout", None)
        if callable(relayout):
            relayout()


class _TitleDragFilter(QObject):
    """Sekme çubuğundaki BOŞ alanı pencere sürükleme alanına çevirir."""

    _DOUBLE_CLICK_SEC = 0.4

    def __init__(self, win):
        super().__init__(win)
        self._win = win
        self._last_press = 0.0

    def _in_drag_zone(self, bar, pos) -> bool:
        if bar.tabAt(pos) != -1:
            return False
        btn = getattr(bar, "new_tab_btn", None)
        if btn is not None and btn.isVisible() and btn.geometry().contains(pos):
            return False
        return True

    def eventFilter(self, obj, event):
        try:
            etype = event.type()
        except AttributeError:
            log.debug("AttributeError — beklenen durum", exc_info=True)
            return False
        if etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if not self._in_drag_zone(obj, pos):
                return False
            now = time.monotonic()
            if now - self._last_press < self._DOUBLE_CLICK_SEC:
                self._last_press = 0.0
                self._win._toggle_maximize()
                return True
            self._last_press = now
            try:
                self._win.window().startSystemMove()
            except (RuntimeError, AttributeError):
                log.debug("AttributeError, RuntimeError — sessizce yutuldu", exc_info=True)
                return False
            return True
        return False


class _DragStrip(QWidget):
    """Sekme şeridinin üstündeki boşluk; pencereyi sürükler."""

    _DOUBLE_CLICK_SEC = _TitleDragFilter._DOUBLE_CLICK_SEC

    def __init__(self, win, height=None, parent=None):
        super().__init__(parent)
        self._win = win
        self._last_press = 0.0
        self.setObjectName("dragStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        if height is None:
            self.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        else:
            # 16px yerine 8-10px daha kompakt bir başlık üstü alanı bırakır
            self.setFixedHeight(height)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        now = time.monotonic()
        if now - self._last_press < self._DOUBLE_CLICK_SEC:
            self._last_press = 0.0
            self._win._toggle_maximize()
            event.accept()
            return
        self._last_press = now
        try:
            self._win.window().startSystemMove()
            event.accept()
        except (RuntimeError, AttributeError):
            log.debug("AttributeError, RuntimeError — sessizce yutuldu", exc_info=True)
            super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        event.accept()


class _ToolbarShim:
    """Eski `self.toolbar.addWidget(...)` çağrılarını gezinme satırına yönlendirir."""

    def __init__(self, row_layout):
        self._layout = row_layout

    def addWidget(self, widget):
        self._layout.addWidget(widget)

    def addStretch(self):
        self._layout.addStretch()


class MenuZoomRow(QWidget):
    """Ana menüdeki tek satırlık yakınlaştırma denetimi.

    Eskiden menüde "Yakınlaştır / Uzaklaştır / Yakınlaştırmayı Sıfırla /
    Tam Ekran" dört ayrı satırdı ve her tıklama menüyü kapatıyordu. Bu
    satır Chrome'daki gibi:  Yakınlaştırma   −  100%  +  │ ⛶
    Düğmeler QWidgetAction içinde olduğu için tıklama menüyü KAPATMAZ;
    kullanıcı yüzdeyi canlı görerek birkaç kez basabilir. Yüzde etiketine
    tıklamak yakınlaştırmayı sıfırlar.
    """

    def __init__(self, on_out, on_in, on_reset, on_fullscreen, parent=None):
        from PyQt6.QtWidgets import QLabel, QFrame
        from PyQt6.QtCore import QSize
        super().__init__(parent)
        self.setObjectName("menuZoomRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(40, 2, 8, 2)
        lay.setSpacing(2)

        self.label = QLabel(self)
        self.label.setObjectName("menuZoomLabel")
        lay.addWidget(self.label)
        lay.addStretch(1)

        def _btn(cb):
            b = QToolButton(self)
            b.setObjectName("menuZoomBtn")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIconSize(QSize(16, 16))
            b.setFixedSize(30, 28)
            b.setAutoRaise(True)
            b.clicked.connect(cb)
            return b

        self.out_btn = _btn(on_out)
        lay.addWidget(self.out_btn)

        self.pct_btn = QToolButton(self)
        self.pct_btn.setObjectName("menuZoomPct")
        self.pct_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pct_btn.setFixedSize(52, 28)
        self.pct_btn.setAutoRaise(True)
        self.pct_btn.clicked.connect(on_reset)
        lay.addWidget(self.pct_btn)

        self.in_btn = _btn(on_in)
        lay.addWidget(self.in_btn)

        sep = QFrame(self)
        sep.setObjectName("menuZoomSep")
        sep.setFixedSize(1, 18)
        lay.addSpacing(4)
        lay.addWidget(sep)
        lay.addSpacing(4)

        self.fs_btn = _btn(on_fullscreen)
        lay.addWidget(self.fs_btn)

    def set_percent(self, pct: int):
        self.pct_btn.setText(f"{int(round(pct))}%")

    def apply_style(self, pal: dict, accent: str):
        self.setStyleSheet(
            "QWidget#menuZoomRow { background: transparent; }"
            f"QLabel#menuZoomLabel {{ background: transparent; color: {pal['text']}; font-size: 13px; }}"
            "QToolButton#menuZoomBtn, QToolButton#menuZoomPct { background: transparent; border: none;"
            f" border-radius: 6px; color: {pal['text']}; font-size: 12px; }}"
            f"QToolButton#menuZoomBtn:hover, QToolButton#menuZoomPct:hover {{ background: {pal['surface_hover']}; }}"
            f"QFrame#menuZoomSep {{ background: {pal['border']}; border: none; }}"
        )


class AddressBar(QLineEdit):
    """Adres çubuğu: odakta DEĞİLKEN alan adı vurgulanır.

    Chrome/Firefox'taki gibi:
      * Odak dışında `https://` gizlenir; alan adı normal renkte, yolun
        geri kalanı ve şema soluk renkte çizilir — kullanıcı hangi sitede
        olduğunu bir bakışta görür (kimlik avı adreslerini fark etmek
        için önemli).
      * Odaklanınca TAM adres geri gelir ve tümü seçilir (tek tıkla
        kopyala/üzerine yaz).
      * Kullanıcı metni düzenlediyse odak kaybında düzenlemesi korunur.

    Kısmi renklendirme QLineEdit'te doğrudan desteklenmez; bilinen
    yöntem, boş bir QInputMethodEvent ile TextFormat öznitelikleri
    göndermektir (metni değiştirmez, yalnız çizimi biçimlendirir).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""
        self._display = ""
        self._text_color = "#E2E4E9"
        self._muted_color = "#8A8F9B"
        self._select_on_focus = False
        self.setTextMargins(0, 0, self.ICON_INSET, 0)

    # Qt, kenar simgelerini alanın en ucuna dizer ve bunu her boyut/aksiyon
    # değişiminde yineler; ardından içeri kaydırılırlar.
    ICON_INSET = 6

    def _inset_icons(self):
        for btn in self.findChildren(QToolButton):
            x = btn.x()
            middle = self.width() // 2
            if x < middle:
                btn.move(4 + self.ICON_INSET, btn.y())
            else:
                btn.move(self.width() - 4 - self.ICON_INSET - btn.width(), btn.y())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._inset_icons()

    def actionEvent(self, event):
        super().actionEvent(event)
        self._inset_icons()

    def showEvent(self, event):
        super().showEvent(event)
        self._inset_icons()

    # -- dış API -----------------------------------------------------------
    def set_colors(self, text: str, muted: str):
        self._text_color, self._muted_color = text, muted
        if not self.hasFocus():
            self._show_display()

    def set_url(self, url: str):
        self._full = url or ""
        self._display = self._make_display(self._full)
        if self.hasFocus():
            self.setText(self._full)
            self.setCursorPosition(0)
        else:
            self._show_display()

    def full_url(self) -> str:
        return self._full

    def clear(self):                         # noqa: D401
        self._full = self._display = ""
        self._clear_formats()
        super().clear()

    # -- iç ----------------------------------------------------------------
    @staticmethod
    def _make_display(url: str) -> str:
        if url.startswith("https://"):
            rest = url[len("https://"):]
            # Yalnız kök yolsa sondaki "/" da gizlenir (example.com).
            if rest.count("/") == 1 and rest.endswith("/"):
                rest = rest[:-1]
            return rest
        return url

    @staticmethod
    def _host_span(display: str):
        """display içinde alan adının (başlangıç, uzunluk) aralığı."""
        start = 0
        idx = display.find("://")
        if idx != -1:
            start = idx + 3
        end = len(display)
        for sep in "/?#":
            j = display.find(sep, start)
            if j != -1:
                end = min(end, j)
        return start, end - start

    def _show_display(self):
        super().setText(self._display)
        self.setCursorPosition(0)
        self._apply_formats()

    def _clear_formats(self):
        from PyQt6.QtCore import QCoreApplication
        from PyQt6.QtGui import QInputMethodEvent
        QCoreApplication.sendEvent(self, QInputMethodEvent("", []))

    def _apply_formats(self):
        from PyQt6.QtCore import QCoreApplication
        from PyQt6.QtGui import QInputMethodEvent, QTextCharFormat, QTextFormat, QColor
        text = self.text()
        if not text or self.hasFocus():
            self._clear_formats()
            return
        # Yalnız gerçek bir web/dosya adresi renklendirilir; arama metni
        # ya da gem:// adresi olduğu gibi kalır.
        if not (self._full.startswith(("http://", "https://"))):
            self._clear_formats()
            return
        start, length = self._host_span(text)
        muted = QTextCharFormat()
        muted.setForeground(QColor(self._muted_color))
        strong = QTextCharFormat()
        strong.setForeground(QColor(self._text_color))
        Attr = QInputMethodEvent.Attribute
        T = QInputMethodEvent.AttributeType.TextFormat
        cur = self.cursorPosition()
        # NOT: değer QTextFormat'a sarılmalı; PyQt6 QTextCharFormat'ı
        # kendi tipinde QVariant'a koyuyor ve Qt onu yok sayıyor.
        attrs = [Attr(T, -cur, len(text), QTextFormat(muted)),
                 Attr(T, start - cur, length, QTextFormat(strong))]
        QCoreApplication.sendEvent(self, QInputMethodEvent("", attrs))

    def setText(self, text):                 # noqa: N802
        # Dışarıdan doğrudan setText çağrılırsa (ör. öneri seçimi) tam
        # metin olarak kabul edilir ve biçim temizlenir.
        self._clear_formats()
        super().setText(text)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._clear_formats()
        if self._full and self.text() == self._display and self._display != self._full:
            super().setText(self._full)
        # Fare tıklaması seçimi sıfırlar; tümünü seçmeyi olay döngüsüne
        # bırak (Chrome: ilk tıkta tüm adres seçili).
        from PyQt6.QtCore import QTimer
        if event.reason() in (Qt.FocusReason.MouseFocusReason, Qt.FocusReason.TabFocusReason,
                              Qt.FocusReason.ShortcutFocusReason, Qt.FocusReason.OtherFocusReason):
            QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self._full and self.text() == self._full:
            self._show_display()
