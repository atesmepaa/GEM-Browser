"""
Sekme çubuğu ve yardımcı sekme arayüzü parçaları: özel sekme çubuğu
(ilerleme çubuğu, sabitleme, hover önizleme, açılış/kapanış animasyonu),
dikey kenar çubuğu, hover önizleme kartı, + düğmesi, sekme arama ve
favori diyaloğu. (window.py'den ayrıldı — bkz. 2026-09 modülerleşmesi.)
"""

from PyQt6.QtCore import Qt, QTimer, QSize, QPoint, QRect, QEvent, pyqtSignal, QVariantAnimation, QEasingCurve
from PyQt6.QtWidgets import (
    QWidget, QTabBar, QTabWidget, QStackedWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QToolButton, QScrollArea, QMenu, QDialog, QLineEdit,
    QApplication, QFrame, QListWidget, QListWidgetItem, QProxyStyle
)
from PyQt6.QtGui import QPainter, QColor, QPixmap

from gem_browser.browser_tab import BrowserTab
from gem_browser.i18n import t as _t  # noqa: E402
from gem_browser.modern_popup import ModernPopup, _popup_theme, _popup_accent

from gem_browser.paths import log  # noqa: E402


class _LeftAlignedTabStyle(QProxyStyle):
    def drawItemText(self, painter, rect, flags, pal, enabled, text, textRole=None):
        flags &= ~int(Qt.AlignmentFlag.AlignHCenter)
        flags &= ~int(Qt.AlignmentFlag.AlignRight)
        flags |= int(Qt.AlignmentFlag.AlignLeft)
        if textRole is None: super().drawItemText(painter, rect, flags, pal, enabled, text)
        else: super().drawItemText(painter, rect, flags, pal, enabled, text, textRole)


class _PlusToolButton(QToolButton):
    """"+" düğmesi; diğer düğmelerle aynı simge setinden ve aynı boyutta."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setIconSize(QSize(16, 16))

    def setPlusColor(self, color: str):     # noqa: N802
        from gem_browser import icons as _icons
        self.setIcon(_icons.get_icon("plus", color, size=16))


class TabStack(QWidget):
    """Sekme çubuğu ile sekme içeriklerinin AYRI yerlerde yaşamasını sağlar.

    NEDEN QTabWidget DEĞİL
    ---------------------
    Chrome düzeni için sekme çubuğu pencerenin en üst satırında,
    içerik ise altında durmalı. `QTabWidget` ikisini TEK widget'ta
    birleştirir ve sekme şeridini kendi İÇ QTabLayout'u ile konumlandırır.
    Şeridi başka bir düzende `addWidget()` ile taşımak işe YARAMAZ:
    yeniden parent alınsa bile QTabWidget'in iç düzeni onu konumlandırmaya
    devam eder (ölçüldü: şerit pencere düğmelerinin altına uzandı, çünkü
    QTabWidget onu kendi genişliğinde konumlandırıyordu). `QWidget::layout()`
    QTabWidget'te None döndüğü için bu iç düzene müdahale etmek de mümkün
    değil.

    Bu sınıf QTabWidget'ın KULLANILAN API'sini taklit eder, arkada
    `QTabBar` + `QStackedWidget` tutar. Böylece window.py'deki
    `self.tab_widget.*` çağrılarının tamamı olduğu gibi çalışmaya devam
    eder; yalnızca iki parça farklı yerlere konur.
    """

    tabCloseRequested = pyqtSignal(int)
    currentChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        # İçerik yığını — pencerenin alt bölümünde durur.
        self._stack = QStackedWidget(self)
        self._layout.addWidget(self._stack)

        # Sekme şeridi — İÇERİK YIĞININ DIŞINDA, ayrı bir satırda
        # gösterilecek. İç düzen bu şeride HİÇ dokunmaz.
        self.bar = ProgressTabBar(self, self)
        self.bar.tabCloseRequested.connect(self.tabCloseRequested)
        self.bar.currentChanged.connect(self._on_bar_current_changed)
        self.bar.tabMoved.connect(self._on_tab_moved)
        # İçerik yığınından gelen değişiklik de şeride yansıtılır; QTabWidget
        # her iki yönü de senkron tutardı.
        self._stack.currentChanged.connect(self._on_stack_current_changed)

        self._syncing = False

    # ---- QTabWidget API taklidi ----
    def tabBar(self):                       # noqa: N802
        return self.bar

    def count(self):
        return self._stack.count()

    def widget(self, index):
        return self._stack.widget(index)

    def indexOf(self, widget):               # noqa: N802
        return self._stack.indexOf(widget)

    def addTab(self, widget, label):        # noqa: N802
        # SIRA ÖNEMLİ: önce içerik yığını. Şeride eklemek, aradaki
        # herhangi bir düzen turunda ProgressTabBar.tabSizeHint'in
        # `widget(i)` çağıracağı ama yığında henüz o indeks bulunmayacak
        # bir an yaratıyordu (widget None dönüyordu).
        index = self._stack.addWidget(widget)
        self.bar.addTab(label)
        return index

    def removeTab(self, index):             # noqa: N802
        widget = self._stack.widget(index)
        self.bar.removeTab(index)
        if widget is not None:
            self._stack.removeWidget(widget)
            widget.setParent(None)

    def setTabText(self, index, text):      # noqa: N802
        self.bar.setTabText(index, text)

    def tabText(self, index):               # noqa: N802
        return self.bar.tabText(index)

    def setTabIcon(self, index, icon):      # noqa: N802
        self.bar.setTabIcon(index, icon)

    def tabIcon(self, index):               # noqa: N802
        return self.bar.tabIcon(index)

    def setTabToolTip(self, index, tip):    # noqa: N802
        self.bar.setTabToolTip(index, tip)

    def tabToolTip(self, index):            # noqa: N802
        return self.bar.tabToolTip(index)

    def setTabsClosable(self, closable):    # noqa: N802
        self.bar.setTabsClosable(closable)

    def setMovable(self, movable):          # noqa: N802
        self.bar.setMovable(movable)

    def setDocumentMode(self, enabled):     # noqa: N802
        self.bar.setDocumentMode(enabled)

    def setCurrentIndex(self, index):       # noqa: N802
        self._syncing = True
        try:
            self._stack.setCurrentIndex(index)
            self.bar.setCurrentIndex(index)
        finally:
            self._syncing = False
        self.currentChanged.emit(index)

    def currentIndex(self):                 # noqa: N802
        return self._stack.currentIndex()

    def currentWidget(self):                # noqa: N802
        return self._stack.currentWidget()

    def setCurrentWidget(self, widget):     # noqa: N802
        index = self._stack.indexOf(widget)
        if index != -1:
            self.setCurrentIndex(index)

    # ---- senkronizasyon ----
    def _on_bar_current_changed(self, index):
        if self._syncing:
            return
        self._syncing = True
        try:
            self._stack.setCurrentIndex(index)
        finally:
            self._syncing = False
        self.currentChanged.emit(index)

    def _on_stack_current_changed(self, index):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.bar.setCurrentIndex(index)
        finally:
            self._syncing = False
        self.currentChanged.emit(index)

    def _on_tab_moved(self, _from_index, to_index):
        """Sekme şeridi sürüklenince içerik yığını da aynı sıraya alır."""
        widget = self._stack.widget(to_index)
        if widget is None:
            return
        self._syncing = True
        try:
            self._stack.removeWidget(widget)
            self._stack.insertWidget(to_index, widget)
            self._stack.setCurrentWidget(widget)
        finally:
            self._syncing = False


_PREVIEW_THUMB_W = 220
_PREVIEW_THUMB_H = 124


class _TabPreviewPopup(QWidget):
    def apply_palette(self, pal: dict):
        """Temanın renkleri (eskiden açık temada da koyu görünüyordu)."""
        if getattr(self, "_pal", None) is pal:
            return
        self._pal = pal
        self._card.setStyleSheet(
            f"#gemTabPreviewCard {{ background-color: {pal['raised']};"
            f" border: 1px solid {pal['border']}; border-radius: 10px; }}")
        self._thumb_label.setStyleSheet(
            f"background-color: {pal['field']}; border: none; border-radius: 6px;"
            f" color: {pal['text_muted']}; font-size: 11px;")
        self._title_label.setStyleSheet(
            f"color: {pal['text_strong']}; font-size: 13px; background: transparent;")
        self._status_label.setStyleSheet(
            f"color: {pal['text_muted']}; font-size: 11px; background: transparent;")

    def __init__(self):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._card = QWidget(self)
        self._card.setObjectName("gemTabPreviewCard")
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(8, 8, 8, 10)
        card_layout.setSpacing(6)

        self._thumb_label = QLabel(self._card)
        self._thumb_label.setFixedSize(_PREVIEW_THUMB_W, _PREVIEW_THUMB_H)
        self._thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb_label.setWordWrap(True)

        self._title_label = QLabel(self._card)

        self._status_label = QLabel(self._card)
        self._status_label.hide()

        # YENİ: Başlık ve durum yazısını yan yana dizmek için yatay layout
        title_layout = QHBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(6)
        title_layout.addWidget(self._title_label)
        title_layout.addWidget(self._status_label)
        title_layout.addStretch() # Sola yasla

        card_layout.addWidget(self._thumb_label)
        card_layout.addLayout(title_layout) # Alt alta yerine yan yana layout'u ekle
        outer.addWidget(self._card)

    def show_for(self, tab, title: str, anchor_global_pos: QPoint, is_sidebar: bool = False):
        lang = getattr(tab, "lang", "tr") if tab is not None else "tr"
        is_suspended = bool(getattr(tab, "is_suspended", False))
        thumbnail = tab.get_thumbnail() if tab is not None and hasattr(tab, "get_thumbnail") else None

        # Önizleme Görselini Ayarlama (Kırpma düzeltmesi dahil)
        if thumbnail is not None and not thumbnail.isNull():
            scaled = thumbnail.scaled(
                _PREVIEW_THUMB_W, _PREVIEW_THUMB_H,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
            x = max(0, (scaled.width() - _PREVIEW_THUMB_W) // 2)
            y = 0
            self._thumb_label.setPixmap(scaled.copy(x, y, _PREVIEW_THUMB_W, _PREVIEW_THUMB_H))
        else:
            self._thumb_label.setPixmap(QPixmap())
            if is_suspended:
                self._thumb_label.setText(_t("tab_widgets.sleeping", lang))
            elif tab is not None and hasattr(tab, "is_page_loading") and tab.is_page_loading():
                self._thumb_label.setText(_t("tab_widgets.loading", lang))
            else:
                self._thumb_label.setText(_t("tab_widgets.no_preview_yet", lang))

        # Durum Yazısını Güncelleme ve Başlık Genişliğini Ayarlama
        if is_suspended and thumbnail is not None and not thumbnail.isNull():
            self._status_label.setText(_t("tab_widgets.sleeping", lang))
            self._status_label.show()
            available_w = _PREVIEW_THUMB_W - 65 # Uykuda yazısı için boşluk bırak
        else:
            self._status_label.hide()
            available_w = _PREVIEW_THUMB_W - 4

        fm = self._title_label.fontMetrics()
        self._title_label.setText(fm.elidedText(title or "", Qt.TextElideMode.ElideRight, available_w))

        self.adjustSize()

        # Popup'ı imlecin BULUNDUĞU ekrana göre konumlandır. Önceden
        # primaryScreen() kullanılıyordu; ikinci bir monitöre geçildiğinde
        # kırpma yanlış ekrana göre yapılıp popup ekran dışına/ilgisiz bir
        # köşeye sıçrayabiliyordu.
        try:
            screen = QApplication.screenAt(anchor_global_pos) or self.screen()
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            screen = None
        if screen is None:
            screen = QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else None

        if is_sidebar:
            x = anchor_global_pos.x() + 8
            y = anchor_global_pos.y() - self.height() // 2
        else:
            x = anchor_global_pos.x() - self.width() // 2
            y = anchor_global_pos.y()

        if geo is not None:
            x = max(geo.left() + 4, min(x, geo.right() - self.width() - 4))
            # Alt kenar da KIRPILIYOR: yalnız bir kez yukarı kaydırmak
            # sığmayan durumlarda (uzun başlık, büyük önizleme) taşma
            # kalıyordu.
            y = max(geo.top() + 4, min(y, geo.bottom() - self.height() - 4))

        # Negatif koordinatlı ekran kurulumlarında (örn. soldaki monitör
        # -1920'de) max(0, …) kırpma pencereni ekran dışına taşıyordu.
        self.move(x if geo is not None else max(0, x),
                  y if geo is not None else max(0, y))
        self.show()


class ProgressTabBar(QTabBar):
    _ANIM_IN_MS = 170
    _ANIM_OUT_MS = 130
    _MIN_TAB_WIDTH = 84
    _MAX_TAB_WIDTH = 240
    _PINNED_TAB_WIDTH = 40
    _BTN_RESERVED = 34
    pin_toggle_requested = pyqtSignal(object)

    def __init__(self, tab_widget, parent=None):
        super().__init__(parent)
        self.tab_widget_ref = tab_widget
        self.progress_map = {}
        self.accent_color = "#3daee9"
        self._anim_scale = {}
        self._anims = {}
        self.tabMoved.connect(lambda *_: self._update_btn_pos())

        # Sekmeler KAPSAYICI olmalı: QTabBar varsayılan olarak boş alanı
        # doldurup sekmeleri orantılı GERİP tabSizeHint'taki üst sınırı
        # (240px) geçersiz kılıyordu — 3000px'lik pencerede tek sekme
        # 1432px'e çıkıyordu. Expanding kapalıyken sekmeler kendi
        # genişliğini kullanır, artı alan "+" düğmesinin sağındaki
        # sürükleme alanı olarak kalır.
        self.setExpanding(False)
        # Sekme çubuğu artık pencere genişliğince esner (Chrome düzeni),
        # bu yüzden taşan sekmelerde kaydırma oku gerekli.
        self.setUsesScrollButtons(True)

        # Başlıklar elle kesilmez ("…" iki kez eklenip yer israf
        # ediliyordu); sığmayan başlığı Qt, gerçek genişliğe göre kısaltır.
        self.setElideMode(Qt.TextElideMode.ElideRight)

        # Sekmeler arası ince ayraç ve yükleme halkası renkleri (tema).
        self._separator_color = QColor("#2A2C34")
        self._spinner_track = QColor(0, 0, 0, 0)
        self._spinner_angle = 0
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(40)
        self._spinner_timer.timeout.connect(self._advance_spinner)
        self.currentChanged.connect(lambda *_: self.sync_close_buttons())

        self.setMouseTracking(True)
        self._hover_index = -1
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(450)
        self._hover_timer.timeout.connect(self._show_hover_preview)

    def set_accent_color(self, color: str):
        self.accent_color = color or "#3daee9"
        self.update()

    def set_theme_colors(self, separator: str):
        self._separator_color = QColor(separator)
        self.update()

    def set_progress(self, widget, value):
        if value is None: self.progress_map.pop(widget, None)
        else: self.progress_map[widget] = value
        if self.progress_map and not self._spinner_timer.isActive():
            self._spinner_timer.start()
        elif not self.progress_map:
            self._spinner_timer.stop()
        self.update()

    def is_loading(self, widget) -> bool:
        return widget in self.progress_map

    def _advance_spinner(self):
        self._spinner_angle = (self._spinner_angle + 24) % 360
        if not self.progress_map:
            self._spinner_timer.stop()
        self.update()

    # Kapat düğmesi görünürlüğü: sekmeler genişken HER sekmede, daraldığında
    # (yer kazanmak ve yanlışlıkla kapatmayı önlemek için) yalnız aktif ve
    # fare altındaki sekmede görünür — Chrome/Edge davranışı.
    _CLOSE_ALWAYS_MIN_WIDTH = 132

    def sync_close_buttons(self):
        current = self.currentIndex()
        for i in range(self.count()):
            btn = self.tabButton(i, QTabBar.ButtonPosition.RightSide)
            if btn is None:
                continue
            wide = self.tabRect(i).width() >= self._CLOSE_ALWAYS_MIN_WIDTH
            visible = wide or i == current or i == self._hover_index
            # setVisible yerine saydamlık: gizli düğmenin yeri korunur, başlık
            # zıplamaz.
            if btn.property("gemHidden") != (not visible):
                btn.setProperty("gemHidden", not visible)
                btn.setEnabled(visible)
                eff = btn.graphicsEffect()
                if eff is None:
                    from PyQt6.QtWidgets import QGraphicsOpacityEffect
                    eff = QGraphicsOpacityEffect(btn)
                    btn.setGraphicsEffect(eff)
                eff.setOpacity(1.0 if visible else 0.0)

    # Sekme satırıyla aynı yükseklik: aktif sekme araç çubuğuna değmeli.
    tab_height = 34

    def tabSizeHint(self, index):
        size = super().tabSizeHint(index)
        widget = self.tab_widget_ref.widget(index)
        scale = self._anim_scale.get(widget, 1.0)
        pinned = bool(widget.property("pinned")) if widget is not None else False

        count = self.count()
        if pinned:
            width = self._PINNED_TAB_WIDTH
        elif count > 0 and self.width() > 0:
            # Yığın ile şerit her zaman aynı uzunlukta olmalı; geçici bir
            # uyumsuzlukta (ör. ekleme sırasında) None'a düşmemek için
            # yalnız gerçek widget'lar sayılır.
            widgets = [self.tab_widget_ref.widget(i) for i in range(count)]
            pinned_count = sum(1 for w in widgets if w is not None and bool(w.property("pinned")))
            normal_count = max(1, count - pinned_count)
            reserved = self._BTN_RESERVED + pinned_count * self._PINNED_TAB_WIDTH
            available = max(0, self.width() - reserved)
            ideal = available // normal_count
            width = max(self._MIN_TAB_WIDTH, min(self._MAX_TAB_WIDTH, ideal))
        else:
            width = size.width()

        if scale < 1.0:
            width = max(1, int(width * scale))
        return QSize(width, self.tab_height)

    def _relayout(self):
        app = QApplication.instance()
        if app is not None: app.sendEvent(self, QEvent(QEvent.Type.StyleChange))
        else: self.update()
        self._update_btn_pos()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_btn_pos()
        self.sync_close_buttons()

    def tabLayoutChange(self):
        super().tabLayoutChange()
        self._update_btn_pos()
        self.sync_close_buttons()

    def _update_btn_pos(self):
        if not (hasattr(self, 'new_tab_btn') and self.new_tab_btn): return
        btn_w, btn_h = self.new_tab_btn.width(), self.new_tab_btn.height()
        if self.count() > 0:
            rect = self.tabRect(self.count() - 1)
            y = rect.top() + (rect.height() - btn_h) // 2
            x = rect.right() + 6
        else:
            x, y = 6, (self.height() - btn_h) // 2
        max_x = max(0, self.width() - btn_w - 6)
        self.new_tab_btn.move(min(x, max_x), max(0, y))
        self.new_tab_btn.raise_()

    def animate_tab_in(self, widget):
        old = self._anims.pop(widget, None)
        if old is not None: old.stop()
        self._anim_scale[widget] = 0.0
        self._relayout()

        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(self._ANIM_IN_MS)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _step(value, w=widget):
            self._anim_scale[w] = value
            self._relayout()
        def _done(w=widget):
            self._anim_scale.pop(w, None)
            self._anims.pop(w, None)
            self._relayout()

        anim.valueChanged.connect(_step)
        anim.finished.connect(_done)
        self._anims[widget] = anim
        anim.start()

    def animate_tab_out(self, widget, on_finished):
        old = self._anims.pop(widget, None)
        if old is not None: old.stop()

        anim = QVariantAnimation(self)
        anim.setStartValue(self._anim_scale.get(widget, 1.0))
        anim.setEndValue(0.0)
        anim.setDuration(self._ANIM_OUT_MS)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)

        def _step(value, w=widget):
            self._anim_scale[w] = value
            self._relayout()
        def _done(w=widget):
            self._anim_scale.pop(w, None)
            self._anims.pop(w, None)
            on_finished()

        anim.valueChanged.connect(_step)
        anim.finished.connect(_done)
        self._anims[widget] = anim
        anim.start()

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        index = self.tabAt(pos)
        if index != self._hover_index:
            self._hover_index = index
            self._hide_hover_preview()
            if index != -1: self._hover_timer.start()
            self.sync_close_buttons()
            self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover_index = -1
        self._hover_timer.stop()
        self._hide_hover_preview()
        self.sync_close_buttons()
        self.update()

    def mousePressEvent(self, event):
        self._hover_timer.stop()
        self._hide_hover_preview()
        super().mousePressEvent(event)

    def _show_hover_preview(self):
        if self._hover_index == -1 or self._hover_index >= self.count(): return

        # YENİ EKLENEN SATIR: Eğer üzerine gelinen sekme zaten açık olan (aktif) sekme ise hiçbir şey yapma
        if self._hover_index == self.currentIndex(): return

        widget = self.tab_widget_ref.widget(self._hover_index)
        main_win = self.tab_widget_ref.window()
        if widget is None or not hasattr(main_win, "show_hover_preview"): return

        title = getattr(widget, "_gem_full_title", None) or self.tabToolTip(self._hover_index) or self.tabText(self._hover_index)
        rect = self.tabRect(self._hover_index)
        anchor = self.mapToGlobal(QPoint(rect.center().x(), rect.bottom() + 8))
        main_win.show_hover_preview(widget, title, anchor, is_sidebar=False)

    def _hide_hover_preview(self):
        main_win = self.tab_widget_ref.window()
        if hasattr(main_win, "hide_hover_preview"):
            main_win.hide_hover_preview()

    def contextMenuEvent(self, event):
        index = self.tabAt(event.pos())
        if index == -1: return
        widget = self.tab_widget_ref.widget(index)
        main_win = self.tab_widget_ref.window()
        lang = getattr(main_win, "lang", "tr")
        pinned = bool(widget.property("pinned")) if widget is not None else False

        menu = QMenu(self)
        pin_action = menu.addAction(("Sabitlemeyi Kaldır" if pinned else "Sekmeyi Sabitle") if lang == "tr" else ("Unpin Tab" if pinned else "Pin Tab"))
        muted = bool(getattr(widget, "_muted", False))
        mute_action = menu.addAction(("Sesi Aç" if muted else "Sesi Kapat") if lang == "tr" else ("Unmute Tab" if muted else "Mute Tab"))
        dup_action = menu.addAction(_t("tab_widgets.duplicate_tab", lang))
        menu.addSeparator()
        close_action = menu.addAction(_t("tab_widgets.close_tab", lang))

        chosen = menu.exec(event.globalPos())
        if chosen == pin_action: self.pin_toggle_requested.emit(widget)
        elif chosen == mute_action and hasattr(main_win, "_toggle_tab_mute"): main_win._toggle_tab_mute(widget)
        elif chosen == dup_action and hasattr(main_win, "_duplicate_tab"): main_win._duplicate_tab(widget)
        elif chosen == close_action and hasattr(main_win, "close_tab"): main_win.close_tab(index)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bar_color = QColor(self.accent_color)
        current = self.currentIndex()
        hover = self._hover_index

        # 1) Sekmeler arası ince dikey ayraç. Aktif ve fare altındaki
        #    sekmenin iki yanında çizilmez (o sekmeler zaten zeminle ayrılır).
        sep_pen = painter.pen()
        sep_pen.setColor(self._separator_color)
        sep_pen.setWidthF(1.0)
        painter.setPen(sep_pen)
        for i in range(self.count() - 1):
            if i in (current, hover) or (i + 1) in (current, hover):
                continue
            widget = self.tab_widget_ref.widget(i)
            if widget is not None and widget in self._anim_scale:
                continue
            r = self.tabRect(i)
            x = r.right() + 1
            h = int(r.height() * 0.45)
            y = r.top() + (r.height() - h) // 2
            painter.drawLine(x, y, x, y + h)

        # 2) Yüklenen sekmeler: favicon yerine dönen halka. (Aktif sekme
        #    QSS'te araç çubuğunun rengiyle dolar; ayrıca işaretlenmez.)
        if self.progress_map:
            from PyQt6.QtGui import QPen
            pen = QPen(bar_color)
            pen.setWidthF(2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for index in range(self.count()):
                widget = self.tab_widget_ref.widget(index)
                if widget not in self.progress_map:
                    continue
                r = self.icon_rect(index)
                arc = r.adjusted(1, 1, -1, -1)
                painter.drawArc(arc, -self._spinner_angle * 16, 270 * 16)
        painter.end()

    def icon_rect(self, index) -> QRect:
        """Sekmedeki favicon'un dikdörtgeni (16×16).

        Qt'nin kendi yerleşimi kullanılır (QStyle::SE_TabBarTabText'in
        solu); böylece QSS dolgusu değişse de halka ikonun tam üstüne
        oturur."""
        from PyQt6.QtWidgets import QStyle, QStyleOptionTab
        opt = QStyleOptionTab()
        self.initStyleOption(opt, index)
        text_rect = self.style().subElementRect(QStyle.SubElement.SE_TabBarTabText, opt, self)
        size = self.iconSize()
        w, h = size.width(), size.height()
        tab = self.tabRect(index)
        y = tab.top() + (tab.height() - h) // 2
        if not opt.text:
            x = tab.left() + (tab.width() - w) // 2
        else:
            x = text_rect.left() - w - 4
        return QRect(x, y, w, h)


class _SidebarResizeHandle(QWidget):
    """Kenar çubuğunun sağ kenarındaki 5px'lik sürükleme tutamağı."""

    def __init__(self, sidebar):
        super().__init__(sidebar)
        self._sidebar = sidebar
        self._drag_start_x = None
        self._start_width = 0
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setFixedWidth(5)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background: transparent;")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = event.globalPosition().x()
            self._start_width = self._sidebar.width()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_start_x is None:
            return
        delta = event.globalPosition().x() - self._drag_start_x
        self._sidebar.set_expanded_width(int(self._start_width + delta), live=True)

    def mouseReleaseEvent(self, event):
        if self._drag_start_x is not None:
            self._drag_start_x = None
            self._sidebar.width_committed.emit(self._sidebar.expanded_width())

    def mouseDoubleClickEvent(self, event):
        # Çift tık: varsayılan genişliğe dön.
        self._sidebar.set_expanded_width(self._sidebar.DEFAULT_WIDTH, live=True)
        self._sidebar.width_committed.emit(self._sidebar.expanded_width())


class _CollapsibleSidebar(QScrollArea):
    """Dikey sekme kenar çubuğu.

    Kapalıyken 10px'lik GÖRÜNMEZ bir şerit yerine 46px'lik bir İKON
    RAYI kalır (Edge/Arc): sekmelerin favicon'ları görünür, tıklanabilir;
    fare üstüne gelince tam genişliğe açılır. Açık genişlik sağ kenardan
    sürüklenerek 150–420px arası ayarlanır ve ayarlara kaydedilir.
    """

    DEFAULT_WIDTH = 220
    MIN_WIDTH = 150
    MAX_WIDTH = 420
    RAIL_WIDTH = 46

    width_committed = pyqtSignal(int)   # kullanıcı sürüklemeyi bıraktı
    rail_mode_changed = pyqtSignal(bool)  # True: ikon rayı (dar)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._expanded_width = self.DEFAULT_WIDTH
        self._collapsed_width = self.RAIL_WIDTH
        self._pinned = False  # sabitlenince hover'a bağlı açılma/kapanma durur
        self._rail = None
        self.setFixedWidth(self._collapsed_width)
        self.setMouseTracking(True)

        self.anim = QVariantAnimation(self)
        self.anim.setDuration(140)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.valueChanged.connect(self._set_width)

        self._handle = _SidebarResizeHandle(self)
        self._handle.hide()
        self._sync_rail_mode()

    # -- genişlik --------------------------------------------------------
    def expanded_width(self) -> int:
        return self._expanded_width

    def set_expanded_width(self, width: int, live: bool = False):
        width = max(self.MIN_WIDTH, min(self.MAX_WIDTH, int(width)))
        self._expanded_width = width
        content = self.widget()
        if content is not None and not self._rail:
            content.setMinimumWidth(width)
        if live or self._pinned or self.width() > self._collapsed_width:
            self.anim.stop()
            self._set_width(width)

    def _set_width(self, value):
        self.setFixedWidth(int(value))
        self._sync_rail_mode()

    def _sync_rail_mode(self):
        rail = self.width() < 100
        if rail != self._rail:
            self._rail = rail
            # Rayda içerik de dar: seçili satırın zemini kenardan kesilmesin.
            if self.widget() is not None:
                self.widget().setMinimumWidth(
                    self._collapsed_width if rail else self._expanded_width)
            self.rail_mode_changed.emit(rail)
        # Tutamak yalnız sabitlenmiş ve açık çubukta (hover ile açılan
        # geçici çubukta sürükleme kafa karıştırırdı).
        show_handle = self._pinned and not rail
        self._handle.setVisible(show_handle)
        if show_handle:
            self._handle.setGeometry(self.width() - 5, 0, 5, self.height())
            self._handle.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_rail_mode()

    def _animate_to(self, target):
        self.anim.stop()
        self.anim.setStartValue(self.width())
        self.anim.setEndValue(target)
        self.anim.start()

    # -- durum -----------------------------------------------------------
    def set_pinned(self, pinned: bool):
        """Sidebarı sabitler (açık kalır) veya hover moduna döndürür."""
        self._pinned = bool(pinned)
        target = self._expanded_width if self._pinned else (
            self._expanded_width if self.underMouse() else self._collapsed_width)
        self._animate_to(target)
        self._sync_rail_mode()

    def set_open(self, open_now: bool = True, animate: bool = True):
        """Sidebarı açık genişliğe ya da ikon rayına götürür."""
        target = self._expanded_width if open_now else self._collapsed_width
        if not animate:
            self.anim.stop()
            self._set_width(target)
            return
        self._animate_to(target)

    def enterEvent(self, event):
        if not self._pinned:
            self._animate_to(self._expanded_width)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self._pinned:
            self._animate_to(self._collapsed_width)
        super().leaveEvent(event)


class _ElidedLabel(QLabel):
    """Metni KENDİ genişliğine göre "…" ile kısaltan etiket."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""

    def setFullText(self, text: str):        # noqa: N802
        self._full = text or ""
        self._refresh()

    def _refresh(self):
        w = self.width()
        if w <= 4:
            super().setText(self._full)
            return
        super().setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, w))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()


class _SidebarTabRow(QWidget):
    activated = pyqtSignal()
    close_requested = pyqtSignal()
    pin_toggle_requested = pyqtSignal()

    def __init__(self, tab, title: str, icon, pinned: bool, selected: bool, is_light: bool,
                 lang: str = "tr", accent: str = "#3daee9", parent=None):
        super().__init__(parent)
        self._tab = tab
        self._title = title
        self._pinned = pinned
        self._lang = lang
        self._accent = accent or "#3daee9"
        self._progress = None  # yükleme çizgisi: 0..100 veya None
        self._is_light = is_light
        self._title_label = None
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        # Simge merkezi panelin solundan 23px: daraltılmış panelin (46px)
        # ortası; üstteki "+" ve alttaki düğmeler de aynı eksende.
        layout.setContentsMargins(9, 4, 6, 4)
        layout.setSpacing(8)

        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(16, 16)
        self.icon_label.setStyleSheet("background: transparent;")
        layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if icon is not None and not icon.isNull():
            self.icon_label.setPixmap(icon.pixmap(16, 16))

        from gem_browser.styles import palette as _palette
        from gem_browser import icons as _icons
        from gem_browser.i18n import t as _t
        self._pal = _palette("light" if is_light else "dark")
        self._close_btn = None
        if not pinned:
            title_label = _ElidedLabel(self)
            title_label.setMinimumWidth(10)
            from PyQt6.QtWidgets import QSizePolicy
            title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            layout.addWidget(title_label, 1)
            self._title_label = title_label
            self._restyle_title(selected)

            close_btn = QToolButton(self)
            close_btn.setIcon(_icons.get_icon("close", self._pal["icon_muted"], size=14))
            close_btn.setIconSize(QSize(12, 12))
            close_btn.setFixedSize(20, 20)
            close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            close_btn.setToolTip(_t("tab.close", lang))
            close_btn.setStyleSheet(
                "QToolButton { background: transparent; border: none; border-radius: 5px; } "
                f"QToolButton:hover {{ background-color: {self._pal['close_hover_bg']}; }}"
            )
            close_btn.clicked.connect(self.close_requested.emit)
            # Yalnız aktif ve fare altındaki satırda görünür (yanlışlıkla
            # kapatmayı önler, başlığa yer açar).
            close_btn.setVisible(selected)
            layout.addWidget(close_btn)
            self._close_btn = close_btn
        else:
            layout.addStretch(1)

        self._selected = selected
        self._rail = False
        self.setObjectName("gemSidebarRow")
        # Düz QWidget'ta QSS arka planı ancak bu öznitelikle çizilir; yoksa
        # seçili satırın vurgusu hiç görünmüyordu.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._restyle_bg(selected, hover=False)

    def set_rail(self, rail: bool):
        """İkon rayında yalnız favicon görünür (başlık harf ortasından
        kırpılmasın)."""
        self._rail = rail
        if self._title_label is not None:
            self._title_label.setVisible(not rail)
        if self._close_btn is not None:
            self._close_btn.setVisible((not rail) and (self._selected or self.underMouse()))
        lay = self.layout()
        if lay is not None:
            # Rayda başlık gizliyken ikon satırın ortasına kaymasın.
            lay.setAlignment(self.icon_label, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def set_progress(self, value):
        """Yükleme çizgisi durumu (0..100); None = yükleme yok. Yatay
        sekme çubuğundaki göstergenin birebir karşılığıdır."""
        if self._progress != value:
            self._progress = value
            self.update()

    def _restyle_title(self, selected: bool):
        if self._title_label is None:
            return
        text_col = self._pal["text_strong"] if selected else self._pal["text_muted"]
        self._title_label.setStyleSheet(
            f"color: {text_col}; font-size: 13px; background: transparent;"
        )
        self._elide_title()

    def _restyle_bg(self, selected: bool, hover: bool):
        if selected:
            bg = self._pal["toolbar"]
        elif hover:
            bg = self._pal["close_hover_bg"]
        else:
            bg = "transparent"
        self.setStyleSheet(f"#gemSidebarRow {{ background-color: {bg}; border-radius: 6px; }}")

    def _elide_title(self):
        """Başlık, etiketin GERÇEK genişliğine göre kısaltılır (önceden
        sabit 125px'e göre kesiliyordu; çubuk genişletilince boşa yer
        kalıyordu)."""
        if self._title_label is not None:
            self._title_label.setFullText(self._title or "")

    def set_title(self, title: str):
        """Başlığı tüm sidebar'ı yeniden kurmadan yerinde günceller."""
        self._title = title
        self._elide_title()

    def set_selected(self, selected: bool):
        """Seçim vurgusunu yerinde günceller (arka plan + başlık rengi)."""
        self._selected = selected
        self._restyle_bg(selected, hover=self.underMouse())
        self._restyle_title(selected)
        if self._close_btn is not None:
            self._close_btn.setVisible(not self._rail and (selected or self.underMouse()))

    def set_icon(self, icon):
        """Ses durumu değiştiğinde satır ikonunu yeniden çizmeden güncelle."""
        if icon is not None and not icon.isNull():
            self.icon_label.setPixmap(icon.pixmap(16, 16))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._progress is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        bar_height = 3
        bar_width = max(2, int(rect.width() * (self._progress / 100.0)))
        painter.fillRect(rect.x(), rect.bottom() - bar_height + 1,
                         bar_width, bar_height, QColor(self._accent))
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton: self.activated.emit()
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        from gem_browser.i18n import t as _t
        L = self._lang
        menu = QMenu(self)
        pin_action = menu.addAction(_t("tab.unpin" if self._pinned else "tab.pin", L))
        # Sesi Kapat/Aç: sekmenin GÜNCEL durumuna göre dinamik etiket
        muted = bool(getattr(self._tab, "_muted", False))
        mute_action = menu.addAction(_t("tab.unmute" if muted else "tab.mute", L))
        dup_action = menu.addAction(_t("tab.duplicate", L))
        menu.addSeparator()
        close_action = menu.addAction(_t("tab.close", L))
        chosen = menu.exec(event.globalPos())
        main_win = self.window()
        if chosen == pin_action: self.pin_toggle_requested.emit()
        elif chosen == mute_action and hasattr(main_win, "_toggle_tab_mute"):
            main_win._toggle_tab_mute(self._tab)
        elif chosen == dup_action and hasattr(main_win, "_duplicate_tab"):
            main_win._duplicate_tab(self._tab)
        elif chosen == close_action: self.close_requested.emit()

    def enterEvent(self, event):
        main_win = self.window()
        self._restyle_bg(self._selected, hover=True)
        if self._close_btn is not None:
            self._close_btn.setVisible(not self._rail)

        if hasattr(main_win, "current_tab") and main_win.current_tab() == self._tab:
            super().enterEvent(event)
            return

        if hasattr(main_win, "show_hover_preview"):
            rect = self.rect()
            pos = self.mapToGlobal(QPoint(rect.right() + 4, rect.center().y()))
            main_win.show_hover_preview(self._tab, self._title, pos, is_sidebar=True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        main_win = self.window()
        self._restyle_bg(self._selected, hover=False)
        if self._close_btn is not None:
            self._close_btn.setVisible(self._selected and not self._rail)
        if hasattr(main_win, "hide_hover_preview"):
            main_win.hide_hover_preview()
        super().leaveEvent(event)


class BookmarkDialog(ModernPopup):
    def __init__(self, parent=None, name="", url="", editing=False):
        lang = parent.lang if parent else "tr"
        if editing:
            title = _t("tab_widgets.edit_bookmark", lang)
        else:
            title = _t("tab_widgets.add_bookmark", lang)

        form = QWidget()
        form_layout = QVBoxLayout(form)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setSpacing(8)

        self.name_input = QLineEdit(name)
        self.name_input.setPlaceholderText(_t("tab_widgets.site_name", lang))
        form_layout.addWidget(self.name_input)

        self.url_input = QLineEdit(url)
        self.url_input.setPlaceholderText(
            _t("tab_widgets.url_e_g_https", lang))
        form_layout.addWidget(self.url_input)

        if editing:
            ok_text = _t("tab_widgets.save", lang)
        else:
            ok_text = _t("window.add", lang)

        super().__init__(
            parent, title, "",
            [(_t("tab_widgets.cancel", lang), "secondary"),
             (ok_text, "primary")],
            icon_glyph="✏️" if editing else "⭐",
            theme=_popup_theme(parent),
            accent=_popup_accent(parent),
            extra_widget=form,
            width=420,
        )
        self.setWindowTitle(title)
        self.name_input.returnPressed.connect(self._accept_primary)
        self.url_input.returnPressed.connect(self._accept_primary)
        self.name_input.setFocus()

    def _accept_primary(self):
        btn = self.card.button_for_role("primary")
        if btn is not None:
            btn.click()

    def get_data(self):
        return self.name_input.text().strip(), self.url_input.text().strip()


class TabSearchDialog(QDialog):
    """Ctrl+Shift+A: açık sekmeler arasında başlık/URL araması.

    Komut paleti tasarımı (Chrome'un sekme arama baloncuğu / VS Code):
    çerçevesiz, pencerenin üst ortasında yüzen bir kart; her satırda
    favicon, VURGULU eşleşmeyle başlık, soluk alan adı ve uyuyan sekmeler
    için "uykuda" etiketi. Eskiden düz bir QListWidget içinde
    "🌙 Başlık  —  https://…" tek satır metin olarak listeleniyordu.

    Klavye: yazmaya devam ederken ↑/↓ seçimi gezer, Enter geçer, Esc kapatır.
    """

    ROW_H = 46

    def __init__(self, mainwin):
        from PyQt6.QtWidgets import QGraphicsDropShadowEffect
        from gem_browser.styles import palette as _palette
        from gem_browser.i18n import t as _t
        from gem_browser import theme as _theme
        super().__init__(mainwin)
        self.mainwin = mainwin
        self.lang = getattr(mainwin, "lang", "tr")
        self._t = _t
        theme = mainwin.settings.current.get("ui_theme", "dark")
        self._pal = _palette(theme)
        self._accent = _theme.get_accent_color(mainwin.settings.current)
        self._entries = []   # (index, title, url, suspended, icon)
        self._query = ""

        self.setWindowTitle(_t("tabsearch.title", self.lang))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        card = QFrame(self)
        card.setObjectName("tabSearchCard")
        outer.addWidget(card)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 110))
        card.setGraphicsEffect(shadow)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(6)

        self.search_input = QLineEdit(card)
        self.search_input.setObjectName("tabSearchInput")
        self.search_input.setPlaceholderText(_t("tabsearch.placeholder", self.lang))
        from gem_browser import icons as _icons
        self.search_input.addAction(_icons.get_icon("search", self._pal["icon_muted"], size=16),
                                    QLineEdit.ActionPosition.LeadingPosition)
        self.search_input.textChanged.connect(self._filter)
        self.search_input.returnPressed.connect(self._activate_current)
        self.search_input.installEventFilter(self)
        lay.addWidget(self.search_input)

        self.list_widget = QListWidget(card)
        self.list_widget.setObjectName("tabSearchList")
        self.list_widget.setFrameShape(QFrame.Shape.NoFrame)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.itemClicked.connect(self._activate)
        self.list_widget.currentRowChanged.connect(self._sync_selection)
        lay.addWidget(self.list_widget, 1)

        self.empty_label = QLabel(_t("tabsearch.empty", self.lang), card)
        self.empty_label.setObjectName("tabSearchEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.hide()
        lay.addWidget(self.empty_label)

        foot = QHBoxLayout()
        foot.setContentsMargins(6, 2, 6, 0)
        self.count_label = QLabel(card)
        self.count_label.setObjectName("tabSearchHint")
        hint = QLabel(_t("tabsearch.hint", self.lang), card)
        hint.setObjectName("tabSearchHint")
        foot.addWidget(self.count_label)
        foot.addStretch(1)
        foot.addWidget(hint)
        lay.addLayout(foot)

        p = self._pal
        card.setStyleSheet(
            f"QFrame#tabSearchCard {{ background: {p['raised']};"
            f" border: 1px solid {p['border']}; border-radius: 10px; }}"
            f"QLineEdit#tabSearchInput {{ background: {p['field']}; color: {p['text']};"
            f" border: 1px solid {p['border']}; border-radius: 6px; padding: 9px 10px; margin: 0;"
            f" font-size: 14px; }}"
            f"QLineEdit#tabSearchInput:focus {{ border: 1px solid {self._accent}; }}"
            "QListWidget#tabSearchList { background: transparent; border: none; padding: 0; outline: 0; }"
            "QListWidget#tabSearchList::item { padding: 0; margin: 0; border: none; background: transparent; }"
            "QListWidget#tabSearchList::item:selected { background: transparent; }"
            f"QLabel#tabSearchHint {{ background: transparent; color: {p['text_subtle']}; font-size: 11px; }}"
            f"QLabel#tabSearchEmpty {{ background: transparent; color: {p['text_muted']}; padding: 22px; }}"
        )

        self._collect()
        self._populate()
        self._place()
        self.search_input.setFocus()

    # -- veri --------------------------------------------------------------
    def _collect(self):
        mw = self.mainwin
        for i in range(mw.tab_widget.count()):
            tab = mw.tab_widget.widget(i)
            if not isinstance(tab, BrowserTab):
                continue
            title = getattr(tab, "_gem_full_title", None) or mw.tab_widget.tabText(i)
            if tab.is_suspended:
                url = tab.saved_url.toString()
            elif tab.view is not None:
                url = tab.view.url().toString()
            else:
                url = ""
            icon = getattr(tab, "_gem_base_icon", None) or mw.tab_widget.tabIcon(i)
            self._entries.append((i, title or "", url, bool(tab.is_suspended), icon,
                                  i == mw.tab_widget.currentIndex()))

    @staticmethod
    def _display_url(url: str) -> str:
        if url.startswith("file://") and "gem_browser_new_tab" in url:
            return ""
        for prefix in ("https://", "http://"):
            if url.startswith(prefix):
                url = url[len(prefix):]
                break
        if url.startswith("www."):
            url = url[4:]
        return url.rstrip("/")

    def _matches(self, entry, q: str) -> bool:
        if not q:
            return True
        _, title, url, *_ = entry
        return q in title.lower() or q in url.lower()

    # -- satırlar ----------------------------------------------------------
    def _make_row(self, entry) -> QWidget:
        import html as _html
        index, title, url, suspended, icon, is_current = entry
        p = self._pal
        row = QWidget()
        row.setObjectName("tsRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 5, 10, 5)
        h.setSpacing(10)

        ic = QLabel(row)
        ic.setFixedSize(16, 16)
        ic.setStyleSheet("background: transparent;")
        if icon is not None and not icon.isNull():
            ic.setPixmap(icon.pixmap(16, 16))
        h.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(1)
        col.setContentsMargins(0, 0, 0, 0)

        def _hl(text):
            q = self._query
            if not q:
                return _html.escape(text)
            pos = text.lower().find(q)
            if pos < 0:
                return _html.escape(text)
            return (_html.escape(text[:pos])
                    + "<span style='font-weight:700'>"
                    + _html.escape(text[pos:pos + len(q)]) + "</span>"
                    + _html.escape(text[pos + len(q):]))

        fm_w = 420
        t_lbl = QLabel(row)
        t_lbl.setTextFormat(Qt.TextFormat.RichText)
        shown_title = t_lbl.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, fm_w)
        t_lbl.setText(_hl(shown_title))
        t_lbl.setStyleSheet(f"background: transparent; color: {p['text_strong']}; font-size: 13px;"
                            f" font-weight: {'600' if is_current else '500'};")
        col.addWidget(t_lbl)
        disp = self._display_url(url)
        if disp:
            u_lbl = QLabel(row)
            u_lbl.setTextFormat(Qt.TextFormat.RichText)
            u_lbl.setText(_hl(u_lbl.fontMetrics().elidedText(disp, Qt.TextElideMode.ElideRight, fm_w)))
            u_lbl.setStyleSheet(f"background: transparent; color: {p['text_subtle']}; font-size: 11px;")
            col.addWidget(u_lbl)
        h.addLayout(col, 1)

        if suspended:
            badge = QLabel(self._t("tabsearch.sleeping", self.lang), row)
            badge.setStyleSheet(
                f"background: transparent; color: {p['text_muted']}; border: 1px solid {p['border']};"
                " border-radius: 9px; padding: 1px 8px; font-size: 11px;")
            h.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        row._gem_selected = False
        return row

    def _style_row(self, row, selected: bool):
        bg = self._pal["surface_hover"] if selected else "transparent"
        row.setStyleSheet(f"QWidget#tsRow {{ background: {bg}; border-radius: 6px; }}")

    def _populate(self):
        self.list_widget.clear()
        q = self._query
        shown = 0
        for entry in self._entries:
            if not self._matches(entry, q):
                continue
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, entry[0])
            item.setSizeHint(QSize(0, self.ROW_H))
            self.list_widget.addItem(item)
            row = self._make_row(entry)
            self._style_row(row, False)
            self.list_widget.setItemWidget(item, row)
            shown += 1
        self.empty_label.setVisible(shown == 0)
        self.list_widget.setVisible(shown > 0)
        self.count_label.setText(self._t("tabsearch.count", self.lang, n=len(self._entries)))
        if shown:
            # Boş sorguda aktif sekme seçili başlar; aramada ilk eşleşme.
            start = 0
            if not q:
                for r in range(self.list_widget.count()):
                    idx = self.list_widget.item(r).data(Qt.ItemDataRole.UserRole)
                    if idx == self.mainwin.tab_widget.currentIndex():
                        start = r
                        break
            self.list_widget.setCurrentRow(start)
            self._sync_selection(start)
        rows = min(max(shown, 1), 8)
        self.list_widget.setFixedHeight(rows * self.ROW_H + 4)
        # Sonuç sayısı azalınca kart da küçülsün (boş alan kalmasın).
        card = self.findChild(QFrame, "tabSearchCard")
        if card is not None and card.layout() is not None:
            card.layout().activate()
        if self.layout() is not None:
            self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())

    def _sync_selection(self, current_row: int):
        for r in range(self.list_widget.count()):
            w = self.list_widget.itemWidget(self.list_widget.item(r))
            if w is not None:
                self._style_row(w, r == current_row)

    def _place(self):
        mw = self.mainwin
        width = min(620, max(420, mw.width() - 80))
        self.setFixedWidth(width)
        self.adjustSize()
        top_left = mw.mapToGlobal(mw.rect().topLeft())
        x = top_left.x() + (mw.width() - width) // 2
        y = top_left.y() + 56
        self.move(x, y)

    # -- etkileşim -----------------------------------------------------------
    def _filter(self, text):
        self._query = (text or "").strip().lower()
        self._populate()

    def eventFilter(self, obj, event):
        if obj is self.search_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            n = self.list_widget.count()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and n:
                step = 1 if key == Qt.Key.Key_Down else -1
                self.list_widget.setCurrentRow((self.list_widget.currentRow() + step) % n)
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, event)

    def _activate_current(self):
        item = self.list_widget.currentItem()
        if item is not None:
            self._activate(item)

    def _activate(self, item):
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is not None and index < self.mainwin.tab_widget.count():
            self.mainwin.tab_widget.setCurrentIndex(index)
        self.accept()

    # Kartın dışına tıklanınca kapan (komut paleti davranışı).
    def mousePressEvent(self, event):
        card = self.findChild(QFrame, "tabSearchCard")
        if card is not None and not card.geometry().contains(event.position().toPoint()):
            self.reject()
            return
        super().mousePressEvent(event)
