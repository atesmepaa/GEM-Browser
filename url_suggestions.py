"""
Adres çubuğu (url_bar) için diğer tarayıcılardaki gibi yazarken açılan
öneri listesi.

Üç kaynaktan öneri toplanır:
  1) Favoriler (bookmarks.json)               -> isim/URL alt-dize eşleşmesi.
  2) Bu oturumun gezinme geçmişi (session_history) -> URL alt-dize eşleşmesi.
  3) Arama motoru canlı önerileri              -> Brave Search'ün herkese
     açık, anahtar (API key) gerektirmeyen "autocomplete" uç noktası
     (search.brave.com/api/suggest — Brave'in kendi OpenSearch tanımında
     yayınladığı, diğer tarayıcıların da Brave'i arama motoru olarak
     eklerken kullandığı aynı uç nokta). Gerçek arama sorguları da zaten
     Brave Search'e gittiği için (bkz. router.py) öneriler artık aynı
     motordan geliyor — ayrı bir üçüncü tarafa (eskiden DuckDuckGo)
     sorgu sızdırılmıyor.

ÖNEMLİ (gizlilik): 3. madde, kullanıcı yazdıkça Brave Search'e SADECE o an
yazılan metni içeren bir istek gönderir (başka hiçbir kişisel veri
gönderilmez). Yine de bir üçüncü tarafa ağ isteği olduğu için
`settings.py`'deki "search_suggestions" anahtarıyla kapatılabilir.

Ağ isteği her tuş vuruşunda değil, kısa bir "debounce" (150ms) süresinden
sonra ve varsa önceki bitmemiş istek iptal edilerek yapılır.
"""

import html
import json

from PyQt6.QtCore import Qt, QObject, QTimer, QUrl, QSize, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QGraphicsDropShadowEffect, QFrame
)
from PyQt6.QtGui import QColor

from gem_browser import icons as gem_icons
from gem_browser import theme as gem_theme
from gem_browser.styles import palette as _palette

from gem_browser.paths import log  # noqa: E402

MAX_LOCAL_SUGGESTIONS = 4
MAX_REMOTE_SUGGESTIONS = 4
DEBOUNCE_MS = 150
_SUGGEST_ENDPOINTS = {
    "brave": "https://search.brave.com/api/suggest?q=",
    "duckduckgo": "https://duckduckgo.com/ac/?q=",
    # Google'ın herkese açık öneri ucu. AYARLARDA KULLANILAN HER MOTOR
    # İÇİN UÇ NOKTASI OLMAK ZORUNDA: `suggest_url_for()` boş string
    # döndürürse `_fire_request` erkenden çıkıyor ve uzak öneri HİÇ
    # istenmiyor. Kullanıcı da bunu "öneri özelliği bozuk" sanıyor —
    # oysa motoru Google seçmiş olmak tek başına yeterli bir açıklamayla
    # tüm öneri hattını susturuyordu (düzeltildi: yalnız geçmiş/favoriler
    # görünüyordu). Canlı doğrulandı: cevap OpenSearch biçiminde
    # ["sorgu", ["oneri1", ...]] ve _extract_suggestions bunu zaten
    # ayrıştırıyor.
    "google": "https://suggestqueries.google.com/complete/search?client=firefox&q=",
    # Başka bir motorun ucuna BİLEREK yönlendirme yapılmıyor. Modülün
    # gizlilik notu bunu bilerek kaldırmıştı: kullanıcı Google'da arama
    # yaparken yazdığı her harfi Brave'e göndermek, seçmediği bir üçüncü
    # tarafa sızıntı demek. Ucuz "çözüm" bu yüzden yanlış.
    #
    # startpage: herkese açık JSON öneri ucu YOK (suggestions yolu boş
    # yanıt veriyor, arama sayfası anti-bot duvarının arkasında), bu yüzden
    # uç noktası da eklenmedi. custom: kullanıcının kendi URL'inde bir
    # öneri API'si olması beklenemez. Bu iki motor için uzak öneri yoktur
    # ve durum kullanıcıya AÇIKÇA söylenir (bkz. window.py
    # _render_suggestions).
}


def suggest_url_for(engine: str) -> str:
    """Motor için öneri uç noktası; desteklenmiyorsa boş string."""
    return _SUGGEST_ENDPOINTS.get(engine, "")


def _extract_suggestions(data) -> list:
    """Her iki biçimi de ayrıştırıp düz string listesi döndürür."""
    if not isinstance(data, list):
        return []
    if len(data) >= 2 and isinstance(data[0], str) and isinstance(data[1], list):
        return [s for s in data[1] if isinstance(s, str) and s]
    out = []
    for s in data:
        if isinstance(s, str) and s:
            out.append(s)
        elif isinstance(s, dict) and isinstance(s.get("phrase"), str) and s["phrase"]:
            out.append(s["phrase"])
    return out


def _popup_colors(theme: str, accent: str = None) -> dict:
    """Popup renk paleti. Vurguya bağlı renkler (seçili satır bandı,
    birincil satır tint'i, satır ikonları) kullanıcının Ayarlar'dan
    seçtiği vurgu renginden TÜRETİLİR — accent verilmezse temanın
    varsayılanına düşer."""
    pal = _palette(theme)
    return {"bg": pal["raised"], "border": pal["border"], "text": pal["text"],
            "muted": pal["text_muted"], "hover": pal["surface"], "sel": pal["surface_hover"],
            "accent": accent or gem_theme.default_accent_for_theme(theme)}


# ---------------------------------------------------------------- yerel ----

def _prepare_suggest_request(req) -> None:
    """Öneri isteğini hazırlar: yönlendirmeler ELLE izlenir.

    SÜRÜM UYUMLULUĞU: PyQt6'nın yeni sürümlerinde enum üyesi
    "ManualRedirectPolicy" olarak adlandırıldı; eski adı
    ("ManualRedirectAttribute") kullanılırsa AttributeError oluşuyor ve bu
    slot HER tuş vuruşunda çalıştığı için adres çubuğu önerileri tüm
    uygulamayı çökertiyordu. Ad yoksa öznitelik hiç ayarlanmaz.
    """
    req.setRawHeader(b"User-Agent", b"Mozilla/5.0 (X11; Linux x86_64) GEM-Browser/1.0")
    req.setRawHeader(b"Accept", b"application/json")
    manual = getattr(QNetworkRequest.RedirectPolicy, "ManualRedirectPolicy", None)
    if manual is None:
        manual = getattr(QNetworkRequest.RedirectPolicy, "ManualRedirectAttribute", None)
    if manual is not None:
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, manual)


def gather_local_suggestions(text: str, bookmarks: list, history: list) -> list:
    """
    Favoriler ve oturum geçmişinden basit alt-dize eşleşmesiyle öneri
    toplar. Dönen her öge: {"kind": "bookmark"|"history", "title": str,
    "subtitle": str, "url": str}
    """
    text_l = text.strip().lower()
    if not text_l:
        return []

    results = []
    seen_urls = set()

    for bm in bookmarks:
        # Bozuk/eskiden kalma favori girdisi (dict olmayan öge) listeyi
        # DÖNGÜSÜZ kırmazdı: `bm.get(...)` AttributeError veriyordu ve bu
        # fonksiyon adres çubuğunun her tuş vuruşunda çağrıldığı için tek
        # bozuk kayıt tüm öneri sistemini kilitliyordu. Defter, JSON'dan
        # okunduğu için bu düşük olasılıklı ama maliyeti sıfır olan savunma.
        if not isinstance(bm, dict):
            continue
        name = bm.get("name") if isinstance(bm.get("name"), str) else ""
        url = bm.get("url") if isinstance(bm.get("url"), str) else ""
        if text_l in name.lower() or text_l in url.lower():
            if url not in seen_urls:
                results.append({"kind": "bookmark", "title": name or url, "subtitle": url, "url": url})
                seen_urls.add(url)
        if len(results) >= MAX_LOCAL_SUGGESTIONS:
            return results

    for url in reversed(history):
        if not isinstance(url, str) or url in seen_urls:
            continue
        if text_l in url.lower():
            results.append({"kind": "history", "title": url, "subtitle": "Geçmiş", "url": url})
            seen_urls.add(url)
        if len(results) >= MAX_LOCAL_SUGGESTIONS:
            break

    return results


# --------------------------------------------------------------- uzak -----

class RemoteSuggester(QObject):
    """
    Seçili arama motorunun öneri uç noktasından öneri çeker. Her yeni
    `request()` çağrısı önceki debounce/isteği iptal eder — böylece yalnızca
    en son yazılan metnin sonucu işlenir, geç gelen eski cevaplar güncel
    metnin üzerine yazmaz. Motor Ayarlar'dan değiştirilince `set_engine()`
    ile uç nokta da değişir; önerisi desteklenmeyen motorlarda (google/
    startpage/custom) uzak istek hiç yapılmaz.
    """

    suggestions_ready = pyqtSignal(str, list)  # (query, [str, ...])

    def __init__(self, parent=None, engine: str = "brave"):
        super().__init__(parent)
        self._manager = QNetworkAccessManager(self)
        self._reply = None
        self._pending_query = ""
        self._engine = engine
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(DEBOUNCE_MS)
        self._debounce.timeout.connect(self._fire_request)

    def set_engine(self, engine: str):
        if engine != self._engine:
            self._engine = engine
            self.cancel()

    def request(self, query: str):
        self._pending_query = query
        # Uçuşta olan isteği TİMEN HEMEN iptal et. Yoksa önceki yanıt
        # _fire_request içinde, yani DEBOUNCE SÜRESİ SONUNDA iptal
        # ediliyordu: normal yazma hızında (harf başına ~150-300 ms) her tuş
        # vuruşu gerçek bir HTTPS isteği üretiyor ve tam TLS el sıkışması
        # ortasından kesiliyordu. Modül docstring'inin vaat ettiği
        # "önceki bitmemiş istek iptal edilerek" davranışı buydu.
        self.cancel()
        self._debounce.start()

    def _abort_reply(self, reply: "QNetworkReply"):
        try:
            reply.finished.disconnect()
        except (TypeError, RuntimeError):
            log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        try:
            reply.abort()
            reply.deleteLater()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def cancel(self):
        self._debounce.stop()
        if self._reply is not None:
            reply, self._reply = self._reply, None
            self._abort_reply(reply)

    def _fire_request(self):
        query = self._pending_query
        if not query.strip():
            return
        endpoint = suggest_url_for(self._engine)
        if not endpoint:
            return
        if self._reply is not None:
            old, self._reply = self._reply, None
            self._abort_reply(old)

        encoded = QUrl.toPercentEncoding(query).data().decode("ascii")
        req = QNetworkRequest(QUrl(endpoint + encoded))
        req.setRawHeader(b"User-Agent", b"Mozilla/5.0 (X11; Linux x86_64) GEM-Browser/1.0")
        req.setRawHeader(b"Accept", b"application/json")
        _prepare_suggest_request(req)
        req.setTransferTimeout(5000)
        reply = self._manager.get(req)
        self._reply = reply
        reply.finished.connect(
            lambda q=query, r=reply, u=endpoint: self._on_finished(q, r, u, 3))

    def _on_finished(self, query: str, reply: "QNetworkReply", endpoint: str = "",
                     redirects_left: int = 3):
        if self._reply is reply:
            self._reply = None
        try:
            redirect = reply.attribute(
                QNetworkRequest.Attribute.RedirectionTargetAttribute)
            if redirect is not None:
                if redirects_left <= 0:
                    self.suggestions_ready.emit(query, [])
                    return
                red_url = redirect if isinstance(redirect, QUrl) else QUrl(str(redirect))
                base_url = reply.url() if not reply.url().isEmpty() else QUrl(endpoint)
                target = base_url.resolved(red_url)
                current = QUrl(endpoint) if endpoint else base_url
                if (target.scheme() != current.scheme()
                        or target.host() != current.host()
                        or target.port(-1) != current.port(-1)):
                    return
                follow = QNetworkRequest(target)
                follow.setRawHeader(b"User-Agent", b"Mozilla/5.0 (X11; Linux x86_64) GEM-Browser/1.0")
                follow.setRawHeader(b"Accept", b"application/json")
                _prepare_suggest_request(follow)
                follow.setTransferTimeout(5000)
                new_reply = self._manager.get(follow)
                self._reply = new_reply
                new_reply.finished.connect(
                    lambda q=query, r=new_reply, u=endpoint, rl=redirects_left - 1:
                    self._on_finished(q, r, u, rl))
                return

            if reply.error() == QNetworkReply.NetworkError.NoError:
                raw = bytes(reply.readAll())
                data = json.loads(raw.decode("utf-8", errors="ignore"))
                items = _extract_suggestions(data)
                self.suggestions_ready.emit(query, items[:MAX_REMOTE_SUGGESTIONS])
            else:
                self.suggestions_ready.emit(query, [])
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            self.suggestions_ready.emit(query, [])
        finally:
            reply.deleteLater()


# --------------------------------------------------------------- arayüz ---

_KIND_ICON_NAME = {"bookmark": "star-outline", "history": "history", "search": "search"}


def _highlight_match(text: str, query: str) -> str:
    query = (query or "").strip()
    if not query:
        return html.escape(text)

    idx = text.lower().find(query.lower())
    if idx < 0:
        return html.escape(text)

    before = html.escape(text[:idx])
    match = html.escape(text[idx:idx + len(query)])
    after = html.escape(text[idx + len(query):])
    return f"{before}<b>{match}</b>{after}"


def _elide(text: str, font, max_width: int) -> str:
    if max_width <= 0:
        return text
    from PyQt6.QtGui import QFontMetrics
    fm = QFontMetrics(font)
    return fm.elidedText(text, Qt.TextElideMode.ElideRight, max_width)


class _SuggestRow(QWidget):
    def __init__(self, popup, is_primary: bool):
        super().__init__()
        self._popup = popup
        self._is_primary = is_primary
        self._selected = False
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("primaryRow" if is_primary else "suggestRow")
        self._restyle()

    @property
    def is_primary(self) -> bool:
        return self._is_primary

    def set_selected(self, selected: bool):
        if self._selected != selected:
            self._selected = selected
            self._restyle()

    def _restyle(self):
        colors = self._popup._colors
        if self._selected:
            bg = colors["sel"]
        elif self._hovered:
            bg = colors["hover"]
        else:
            bg = "transparent"
        self.setStyleSheet(
            f"QWidget#{self.objectName()} {{ background-color: {bg}; "
            "border-radius: 6px; }"
        )

    def enterEvent(self, event):
        self._hovered = True
        self._restyle()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._restyle()
        super().leaveEvent(event)


class SuggestionPopup(QWidget):
    ICON_W = 18
    ROW_SPACING = 10
    ROW_MARGIN_H = 10

    item_chosen = pyqtSignal(str, str)  # (kind, value)

    def __init__(self, parent, theme: str = "dark", accent: str = None):
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._colors = _popup_colors(theme, accent)
        self._entries = []  # [(kind, value)]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        card = QFrame(self)
        card.setObjectName("suggestCard")
        outer.addWidget(card)
        card.setStyleSheet(f"""
            QFrame#suggestCard {{
                background-color: {self._colors['bg']};
                border: 1px solid {self._colors['border']};
                border-radius: 10px;
            }}
            QListWidget {{ background: transparent; border: none; outline: none; padding: 0px; }}
            QListWidget::item {{ border: none; margin: 0px; padding: 0px; }}
            QListWidget::item:hover, QListWidget::item:selected {{ background: transparent; }}
        """)

        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(5, 5, 5, 5)

        self.list_widget = QListWidget(card)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.setMouseTracking(True)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        self.list_widget.currentRowChanged.connect(self._sync_row_selection)
        self._rows = []
        card_layout.addWidget(self.list_widget)

        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(24)
        shadow.setXOffset(0)
        shadow.setYOffset(6)
        shadow.setColor(QColor(0, 0, 0, 110 if theme == "dark" else 50))
        card.setGraphicsEffect(shadow)

    def _kind_icon_pixmap(self, kind: str, primary: bool):
        colors = self._colors
        name = _KIND_ICON_NAME.get(kind, "search")
        color = colors["muted"]
        return gem_icons.get_icon(name, color, size=16).pixmap(QSize(16, 16))

    def set_entries(self, entries: list, query: str = ""):
        self.list_widget.clear()
        self._entries = []
        self._rows = []
        colors = self._colors

        popup_width = self.width() if self.width() > 40 else 380
        avail_text_w = max(
            popup_width - 8 - (2 * self.ROW_MARGIN_H) - self.ICON_W - self.ROW_SPACING - 12,
            60,
        )

        title_font = self.font()
        title_font.setPointSize(max(title_font.pointSize(), 10))
        sub_font = self.font()

        for e in entries:
            is_primary = bool(e.get("primary"))

            item = QListWidgetItem(self.list_widget)
            row = _SuggestRow(self, is_primary)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(self.ROW_MARGIN_H, 7, self.ROW_MARGIN_H, 7)
            row_layout.setSpacing(self.ROW_SPACING)

            icon_lbl = QLabel()
            icon_lbl.setPixmap(self._kind_icon_pixmap(e["kind"], is_primary))
            icon_lbl.setFixedSize(self.ICON_W, 18)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon_lbl.setStyleSheet("background: transparent;")
            row_layout.addWidget(icon_lbl)

            text_col = QVBoxLayout()
            text_col.setSpacing(0)

            elided_title = _elide(e["title"], title_font, avail_text_w)
            title_html = _highlight_match(elided_title, query)
            title_lbl = QLabel(title_html)
            title_lbl.setTextFormat(Qt.TextFormat.RichText)
            title_lbl.setWordWrap(False)
            title_lbl.setStyleSheet(f"color: {colors['text']}; font-size: 13px; background: transparent;")
            title_lbl.setContentsMargins(0, 0, 0, 0)
            text_col.addWidget(title_lbl)

            if e.get("subtitle") and e["kind"] != "search":
                elided_sub = _elide(e["subtitle"], sub_font, avail_text_w)
                sub_lbl = QLabel(elided_sub)
                # Başlık _highlight_match() ile HTML kaçışından geçiriliyor;
                # altyazı ise ham metin olarak konuyordu ve QLabel varsayılan
                # olarak AutoText kullandığı için "<b>" gibi bir dizgeyi
                # ETİKET olarak yorumluyordu. Altyazı hiçbir zaman zengin
                # metin olmamalı: düz metin olarak sabitleniyor.
                sub_lbl.setTextFormat(Qt.TextFormat.PlainText)
                sub_lbl.setWordWrap(False)
                sub_lbl.setStyleSheet(f"color: {colors['muted']}; font-size: 11px; background: transparent;")
                text_col.addWidget(sub_lbl)
            row_layout.addLayout(text_col, 1)

            row_h = row.sizeHint().height()
            item.setSizeHint(QSize(10, row_h))
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, row)
            self._entries.append((e["kind"], e["value"]))
            self._rows.append(row)

        self.list_widget.setCurrentRow(-1)
        # Yükseklik TÜM satırların gerçek yüksekliğinden toplanmalı.
        # Satır 0 her zaman altyazısız "ara" satırıdır; favori/geçmiş
        # satırları ~11px altyazı + boşluk kadar daha yüksektir. Yalnız
        # 0. satır yüksekliği * sayı ile çarpıldığında gerçek içerik
        # gereğinden kısa hesaplanıyordu; yükseklik setFixedHeight ile
        # kilitlendiği ve dikey kaydırma çubuğu KAPALI olduğu için alttaki
        # öneriler erişilemez şekilde kırpılıyordu.
        total_h = 15
        for i in range(self.list_widget.count()):
            try:
                total_h += self.list_widget.sizeHintForRow(i)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                break
        if self.list_widget.count():
            total_h = min(total_h, 360)
            if self.list_widget.count() * self.list_widget.sizeHintForRow(0) > 360:
                # Sığmayan durumda kaydırma çubuğunu aç: kırpma yerine
                # gezinilebilir olsun.
                self.list_widget.setVerticalScrollBarPolicy(
                    Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setFixedHeight(max(total_h, 1))
        self.adjustSize()

    def _sync_row_selection(self, index: int):
        for i, row in enumerate(self._rows):
            try:
                row.set_selected(i == index)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                continue

    def _on_item_clicked(self, item):
        idx = self.list_widget.row(item)
        if 0 <= idx < len(self._entries):
            kind, value = self._entries[idx]
            self.item_chosen.emit(kind, value)

    def move_selection(self, delta: int):
        count = self.list_widget.count()
        if count == 0:
            return
        row = self.list_widget.currentRow()
        row = (row + delta) if row >= 0 else (0 if delta > 0 else count - 1)
        row = max(0, min(count - 1, row))
        self.list_widget.setCurrentRow(row)

    def current_entry(self):
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def position_below(self, anchor_widget):
        bottom_left = anchor_widget.mapToGlobal(anchor_widget.rect().bottomLeft())
        self.setFixedWidth(anchor_widget.width())
        self.move(bottom_left.x(), bottom_left.y() + 6)
