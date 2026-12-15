import base64
import json
import os
import secrets
import tempfile
import time
from urllib.parse import unquote

from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QHBoxLayout, QPushButton, QLineEdit, QDialog, QGraphicsDropShadowEffect, QApplication, QMenu
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import (
    QWebEngineCertificateError, QWebEngineLoadingInfo, QWebEnginePage,
    QWebEngineScript, QWebEngineSettings,
)
from PyQt6.QtCore import QUrl, pyqtSignal, Qt, QTimer, QEvent, QThread
from PyQt6.QtGui import QIcon, QPixmap, QColor, QImage, QGuiApplication

from gem_browser.i18n import t as _t  # noqa: E402
from gem_browser.permissions import PermissionPopup
from gem_browser import icons as gem_icons
from gem_browser import theme as gem_theme
from gem_browser import pdf_viewer
from gem_browser import internal_pages as gem_internal_pages
from gem_browser.internal_actions import _INTERNAL_PAGE_ACTIONS
from gem_browser import downloads as gem_downloads
from gem_browser import screen_share as gem_screen_share
from gem_browser.proxy_guard import vpn_proxy_active

from gem_browser.paths import log  # noqa: E402

# Web/iç şemalar: bunlar tarayıcı içinde işlenir. Bu listede OLMAYAN bir
# şema (spotify://, mailto:, tg://, zoommtg:// vb.) harici protokoldür ve
# işletim sisteminin varsayılan işleyicisine devredilir (QDesktopServices).
# Spotify/Zoom/Discord gibi uygulamaların OAuth geri dönüşleri ve masaüstü
# uygulaması başlatma bağlantıları bu sayede çalışır.
_WEB_SCHEMES = (
    "http", "https", "file", "about", "data", "blob", "view-source",
    "javascript", "gemaction", "chrome", "qrc",
    # gem:// iç sayfaları (Ayarlar/İndirmeler/Geçmiş/Şifreler). Bunlar
    # tarayıcı içinde işlenir; "harici protokol" akışına düşmemeleri şart.
    gem_internal_pages.SCHEME,
)

ZOOM_MIN = 0.25
ZOOM_MAX = 3.0
ZOOM_STEP = 0.1

# gemaction kanalından kabul edilen eylem adları. Yeni sekme sayfası ve
# gem:// iç sayfaları dışında HİÇBİR kaynak bu listeye giremez; liste dışı
# ad sessizce yoksayılır (window.py'de de ayrıca doğrulanır).
_GEM_ACTIONS = frozenset({
    # yeni sekme sayfası
    "request_add_bookmark",
    "request_remove_bookmark",
    "request_edit_bookmark",
    "reorder_bookmarks",
    "open_accent_settings",
    "omnibox_handoff",
}) | _INTERNAL_PAGE_ACTIONS


_TRUSTED_ROOTS_CACHE = None


def _trusted_temp_roots():
    """Güvenilir geçici dizinlerin ÇÖZÜLMÜŞ listesi (önbellekli).

    `_is_trusted_temp_file_url` HER sayfa gezinmesinde ve HER konsol
    mesajında çağrılır. Bu yüzden burada os.path.realpath() her seferinde
    yeniden çalıştırılırsa (iki modül için iki kez) çağrı başına iki
    bileşenlik readlink/lstat zinciri oluşuyor: ölçümde 2.7µs -> 15.5µs,
    yani 5.8 kat. Mutlak yollar çalışma boyunca değişmediğinden bir kez
    çözüp saklamak güvenli: dizinleri silen tek şey uygulamanın kendi
    atexit temizliğidir (bkz. pdf_viewer._purge_temp_dir) ve o da çıkışta
    çalışır."""
    global _TRUSTED_ROOTS_CACHE
    if _TRUSTED_ROOTS_CACHE is None:
        from gem_browser import new_tab as _nt, pdf_viewer as _pv
        roots = []
        for provider in (_nt, _pv):
            getter = getattr(provider, "_temp_dir", None)
            if callable(getter):
                try:
                    roots.append(os.path.realpath(getter()))
                except Exception:
                    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                    pass
        _TRUSTED_ROOTS_CACHE = tuple(dict.fromkeys(roots))
    return _TRUSTED_ROOTS_CACHE


def _is_trusted_temp_file_url(url_str: str) -> bool:
    """Verilen URL, bu kullanıcıya ait özel geçici dizinlerde bizim
    ürettiğimiz yeni sekme veya PDF görüntüleyici dosyalarından biri mi?

    DİKKAT: bu dosya adlarına dayalı güven, dosyanın İÇERİĞİNİ doğrulamaz.
    Güvenilir kabul edilen bir dosya, tam gemaction yetkisi kazanır
    (parola kasasını dışa aktarma, tarama verilerini silme...). Bu yüzden
    kabul dizini mümkün olduğunca dar tutulur: tempfile.gettempdir()
    (/tmp, 1777) BİLEREK kabul EDİLMEZ — oraya yazılmış
    "gem_browser_new_tab_evil.html" adlı bir dosya, gem// yönlendirmesi
    olmadan tam yetki kazanırdı. Yalnızca new_tab._temp_dir() ve
    pdf_viewer._temp_dir() gibi 0700'lik özel dizinler tanınır."""
    if not url_str:
        return False
    # QUrl kurmak bu fonksiyonun maliyetinin büyük kısmıdır ve bu fonksiyon
    # HER konsol/görüntü olayında çağrılır. Şemayı elle ayrıştırıyoruz:
    #   file:[// otorite][/yol]
    # RFC 3986'ya göre şema büyük/küçük harf duyarsızdır, bu yüzden
    # karşılaştırma lower() ile yapılır (QUrl da öyle davranıyordu).
    if url_str[:5].lower() != "file:":
        return False
    rest = url_str[5:]
    # Otorite (file://sunucu/paylasim) KESİNLİKLE kabul edilmez; yalnız
    # boş ya da "localhost" olabilir. Aksi halde uzak bir konuk "file://"
    # kaynağı gibi görünüp gemaction kanalına erişirdi.
    if rest[:2] == "//":
        rest = rest[2:]
        slash = rest.find("/")
        if slash < 0:
            return False                     # "file://host" -> yol yok
        host = rest[:slash]
        if host.lower() not in ("", "localhost"):
            return False
        rest = rest[slash:]
    # Sorgu/çapa bizim dosya adlarımızda olamaz; tutarlılık için atılır.
    for sep in ("?", "#"):
        q = rest.find(sep)
        if q >= 0:
            rest = rest[:q]
    if not rest:
        return False
    try:
        path = os.path.realpath(unquote(rest))
    except Exception:
        # Bu try/except BİLEREK var: girdi tamamen keyfi (sayfa, dosya
        # yöneticisi, bağlantı) ve %00 gibi bozuk karakterler
        # os.path.realpath'i ValueError ile patlatıyor. Güvenilmeyen
        # sayfa False döndürmek zorunda; bu bir hata DEĞİLDİR. Günlükte
        # DEBUG seviyesinde görünür (varsayılan INFO'da sessiz), çünkü
        # her gezinmede birden çok kez tetiklenebiliyor.
        log.debug("geçersiz yerel yol (güvenilmeyen sayfa olarak reddedildi)",
                  exc_info=True)
        return False

    for root in _trusted_temp_roots():
        if path == root or path.startswith(root + os.sep):
            name = os.path.basename(path)
            return (name.startswith("gem_browser_new_tab")
                    or name.startswith("gem_pdf_viewer_"))
    return False


def _is_trusted_gem_source(source_id: str) -> bool:
    """console.log("gemaction:…") mesajının BİZİM sayfamızdan geldiğini doğrular.

    İki güvenilir kaynak vardır:

    1) gem:// İÇ SAYFALARI — şema TAM OLARAK "gem" ve host, iç sayfa
       listesindeki bir ad olmalı.
    2) file:// GEÇİCİ DOSYALAR (yeni sekme / PDF görüntüleyici) —
       `_is_trusted_temp_file_url` ile doğrulanır.
    """
    if not source_id:
        return False
    try:
        u = QUrl(source_id)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return False
    scheme = u.scheme().lower()
    if scheme == gem_internal_pages.SCHEME:
        return (u.host() or "").lower() in gem_internal_pages.PAGES
    return _is_trusted_temp_file_url(source_id)

# Hatırlanmayan (her seferinde sorulan) izin özellikleri
_NO_REMEMBER_FEATURES = {"DesktopVideoCapture", "DesktopAudioVideoCapture"}

# Sekme küçük resimleri (hover önizlemeleri) bellekte BU boyutta saklanır:
# önizleme kutusunun (220x124) 2 katı — hidpi ekranlarda netlik için.
# Tam çözünürlüklü grab (~4 MB, 4K'da ~14 MB / sekme) saklamak, 20+ sekmeli
# kullanımda yüzlerce MB RAM yiyordu; önizleme bunun yalnızca ~%1'i.
_THUMB_STORE_W = 440
_THUMB_STORE_H = 248

_WEB_CONTEXT_MENU_TR = {
    "back": "Geri",
    "forward": "İleri",
    "reload": "Yenile",
    "reload and bypass cache": "Yenile (önbelleği atla)",
    "stop": "Durdur",
    "save page as...": "Sayfayı farklı kaydet...",
    "save page": "Sayfayı kaydet",
    "print page": "Sayfayı yazdır",
    "view page source": "Sayfa kaynağını görüntüle",
    "cut": "Kes",
    "copy": "Kopyala",
    "paste": "Yapıştır",
    "paste and match style": "Yapıştır ve biçimi eşleştir",
    "undo": "Geri al",
    "redo": "Yinele",
    "delete": "Sil",
    "select all": "Tümünü seç",
    "copy link address": "Bağlantı adresini kopyala",
    "save link": "Bağlantıyı kaydet",
    "save link as...": "Bağlantıyı farklı kaydet...",
    "open link in new tab": "Bağlantıyı yeni sekmede aç",
    "open link in new window": "Bağlantıyı yeni pencerede aç",
    "open link in new background tab": "Bağlantıyı arka planda yeni sekmede aç",
    "copy image": "Görseli kopyala",
    "copy image address": "Görsel adresini kopyala",
    "save image": "Görseli kaydet",
    "save image as...": "Görseli farklı kaydet...",
    "open image in new tab": "Görseli yeni sekmede aç",
    "copy media address": "Ortam adresini kopyala",
    "save media as...": "Ortamı farklı kaydet...",
    "toggle play/pause": "Oynat / duraklat",
    "toggle mute": "Sesi kapat / aç",
    "toggle loop": "Döngüyü aç / kapat",
    "toggle controls": "Denetimleri göster / gizle",
    "toggle fullscreen": "Tam ekranı aç / kapat",
    "exit full screen": "Tam ekrandan çık",
    "inspect": "İncele",
    "inspect element": "Öğeyi incele",
    "no spelling suggestions found": "Yazım önerisi bulunamadı",
    "add to dictionary": "Sözlüğe ekle",
    "spelling and grammar": "Yazım ve dilbilgisi",
    "check spelling while typing": "Yazarken yazımı denetle",
    "download": "İndir",
    "download link": "Bağlantıyı indir",
    "download image": "Görseli indir",
    "download media": "Ortamı indir",
}


# --- Web içerik bağlam menüsü (sağ tık) ---------------------------------
# NEDEN ELLE KURULUYOR (ölçülmüş, tahmin değil):
#   * Bu kurulumun QtWebEngine'i PyQt'ye `contextMenuRequested` sinyalini
#     SUNMUYOR: QWebEnginePage meta-object'inde 45 sinyal var, içlerinde
#     hiçbiri contextMenu* değil; hasattr(contextMenuRequested)=False.
#   * `contextMenuData()` da kaldırılmış (hasattr=False).
#   * Qt'nin kendi `createStandardContextMenu()` yardımcısı bu yüzden
#     bağlam verisini ALAMIYOR ve BOŞ bir menü döndürüyor (düz metin,
#     bağlantı, görsel, bağlantı içindeki görsel — dördünde de boş).
#     Kullanıcının "sağ tık menüsü hiç çıkmıyor" şikâyetinin sebebi bu.
#     (Aynı yardımcı ikinci kez çağrıldığında ayrıca SEGFAULT veriyor.)
#   * Aynı eksiklik yüzünden BAĞLAMA BAĞLI standart WebAction'lar da
#     çalışmıyor (ölçüldü): CopyImageToClipboard panoya görsel
#     koymuyor, DownloadImageToDisk indirme başlatmıyor,
#     OpenLinkInNewTab sekme açmıyor, SelectAll+Copy panoya yazmıyor.
#   * QWebEngineProfile.download() da bu bağlamlarda sunulmuyor.
# Bu yüzden hem menü hem de görsel/bağlantı eylemleri burada uygulanır.
# Yalnızca BAĞLAM VERİSİNE İHTİYAÇ DUYMAYAN sayfa düzeyi eylemler
# (Geri/İleri/Yenile/Durdur ve "Sayfa kaynağını görüntüle") Qt'nin kendi
# WebAction'larıyla bırakıldı — bunlar ölçüldüğü gibi çalışıyor ve
# projenin kendi gezinme politikası/devtools akışıyla bütünleşiyor.
_CTX_EN = {
    "open_image_in_new_tab": "Open image in new tab",
    "save_image_as": "Save image as...",
    "copy_image": "Copy image",
    "copy_image_address": "Copy image address",
    "open_link_in_new_tab": "Open link in new tab",
    "save_link_as": "Save link as...",
    "copy_link_address": "Copy link address",
    "back": "Back",
    "forward": "Forward",
    "reload": "Reload",
    "stop": "Stop",
    "view_source": "View page source",
    "inspect": "Inspect",
    "cut": "Cut",
    "copy": "Copy",
    "paste": "Paste",
    "select_all": "Select all",
}


def _ctx_label(key: str, lang: str) -> str:
    """Menü öğesinin metni: Türkçe ise _WEB_CONTEXT_MENU_TR'den, değilse
    İngilizce kaynak metinden. İki sözlük karıştırılmaz — İngilizce
    metinler tek yerde (_CTX_EN), çeviriler tek yerde
    (_WEB_CONTEXT_MENU_TR)."""
    en = _CTX_EN.get(key, key)
    if lang == "tr":
        return _WEB_CONTEXT_MENU_TR.get(en.lower(), en)
    return en


# Tıklama noktasının altındaki öğeyi tanır: görsel (img / SVG image),
# görselin/öğenin çevreleyen <a href>, düzenlenebilir alan ve seçili metin.
_CTX_PROBE_JS = """
(() => {
  const x = __X__, y = __Y__;
  let el = null;
  try { el = document.elementFromPoint(x, y); } catch (e) { el = null; }
  const imgOf = (node) => {
    let n = node;
    for (let i = 0; n && n.tagName && i < 6; i++) {
      const t = String(n.tagName).toLowerCase();
      if (t === 'img' || t === 'image') return n;
      n = n.parentNode;
    }
    return null;
  };
  const linkOf = (node) => {
    let n = node;
    for (let i = 0; n && n.tagName && i < 8; i++) {
      if (String(n.tagName).toLowerCase() === 'a' && n.getAttribute('href')) {
        try { return n.href; } catch (e) { return n.getAttribute('href'); }
      }
      n = n.parentNode;
    }
    return '';
  };
  let selected = '';
  try { selected = String(window.getSelection() || ''); } catch (e) {}
  const img = imgOf(el);
  const tag = el && el.tagName ? String(el.tagName).toLowerCase() : '';
  const editable = !!(el && (el.isContentEditable === true ||
      tag === 'input' || tag === 'textarea' || tag === 'select'));
  return JSON.stringify({
    image: img ? String(img.currentSrc || img.src ||
              img.getAttribute('xlink:href') ||
              img.getAttribute('href') || '') : '',
    link: el ? linkOf(el) : '',
    editable: editable,
    loading: document.readyState !== 'complete',
    selected: selected.length > 200000 ? selected.slice(0, 200000) : selected,
    // Sayfa kendi sağ tık menüsünü çiziyorsa (yeni sekme sayfası)
    // QMenu kurulmaz. JS'teki preventDefault() tek başına YETMEZ: Qt
    // olayı event()'de yakalayıp kendi menüsünü koşulsuz kuruyor.
    ownMenu: !!window.__gemOwnContextMenu,
  });
})()
"""

_CTX_SELECT_ALL_JS = """
(() => {
  try {
    const sel = window.getSelection();
    const r = document.createRange();
    r.selectNodeContents(document.body || document.documentElement);
    sel.removeAllRanges(); sel.addRange(r);
  } catch (e) {}
})()
"""

# Aynı sağ tık için iki menü üretilmesini engelleyen kilit parametreleri.
# Çift olay (event() + contextMenuEvent()) AYNI olay döngüsü turunda,
# yani mikrosaniye ölçeğinde arayla gelir; 0.35 sn'lik debounce tek
# başına yeterlidir. Kilit ek olarak menü AÇIK kaldığı sürece yeni isteği
# reddeder; meni̇ kapanınca (aboutToHide) ya da _CTX_MENU_LOCK_MS sonunda
# açılır — böylece kilit hiçbir koşulda takılı kalmaz ve sonraki gerçek
# sağ tıklar etkilenmez.
_CTX_MENU_DEBOUNCE = 0.35
_CTX_MENU_LOCK_MS = 500

# Görsel/bağlantı verisi Python tarafında çekilir ve indirilir: ağdan
# doğrudan okumayı CORS engelliyor (pdf_viewer.fetch_pdf_to_temp ile aynı
# gerekçe) ve bağlam verisi gelmediği için Qt'nin indirme/kopyalama
# yollarının hiçbiri kullanılamıyor. Ortak uygulama indirme katmanında
# (bkz. downloads.fetch_url_bytes / DownloadManager.start_url_download).

# Pano kopyalama için: view'da tutulan thread (aşağıda _CtxFetchThread).


class _CtxFetchThread(QThread):
    """"Görseli kopyala" için baytları arka planda çeker.

    İndirme (kaydetme) yolu QThread'i indirme katmanında yönetiyor
    (DownloadManager.start_url_download); burada yalnızca pano kopyalama
    için gereken saf çekim var. Aynı yardımcıyı kullanır
    (gem_browser.downloads.fetch_url_bytes)."""

    # Sinyal imzaları, bağlandıkları slotlarla BİREBİR eşleşmeli
    # (BrowserTab._ctx_fetch_ok / _ctx_fetch_fail). PyQt6, C++ tarafından
    # çağrılan bir slotta argüman sayısı uyuşmazlığını TypeError olarak
    # yutar ve uygulamayı sessizce düşürür — bu tuzak bir kez yaşandı.
    done_bytes = pyqtSignal(bytes, str, str)   # veri, mime, kaynak url
    done_fail = pyqtSignal(str, str)           # kaynak url, hata metni

    def __init__(self, url, referer="", parent=None):
        super().__init__(parent)
        self._url = url
        self._referer = referer or ""

    def run(self):
        try:
            data, mime = gem_downloads.fetch_url_bytes(self._url, self._referer)
        except Exception as exc:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            self.done_fail.emit(self._url, str(exc) or exc.__class__.__name__)
            return
        self.done_bytes.emit(data, mime, self._url)


# _translate_web_context_menu KALDIRILDI: menü artık Qt'nin hazır
# menüsünden değil, _build_context_menu() ile elle kuruluyor ve metinleri
# _ctx_label() veriyor. İki ayrı çeviri/tercih mekanizmasının birlikte
# yaşaması, ileride birinin güncellenip diğerinin unutulmasına yol açar.
# _WEB_CONTEXT_MENU_TR sözlüğü KORUNDU: _ctx_label() onu kullanıyor.


def _safe_load(view, url):
    """Gecikmeli load: 0ms singleShot penceresinde view silinmiş olabilir.

    url hem QUrl hem str olabilir (pdf_viewer.build_viewer_url() str
    döndürür) — QWebEngineView.load() PyQt6'da yalnızca QUrl kabul
    ettiğinden dönüşüm burada normalleştirilir."""
    try:
        if not isinstance(url, QUrl):
            url = QUrl(url)
        view.load(url)
    except (RuntimeError, TypeError):
        log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        pass


# ---------------------------------------------------------------------------
# HTTPS-Only yardımcıları (gem://settings > "HTTPS önceliği")
# ---------------------------------------------------------------------------

def _to_https(url: QUrl) -> str:
    """http:// adresinin https:// karşılığı (port, yol, sorgu, çapa korunur)."""
    text = url.toString()
    if not text.lower().startswith("http://"):
        return ""
    return "https://" + text[len("http://"):]


def _is_https_upgrade_exempt(url: QUrl) -> bool:
        """Bu adres yerel/özel ağ mı? (bekçi ve HTTPS yükseltmesi için)"""
        return _is_local_or_private_target(url)


def _is_local_or_private_target(url: QUrl) -> bool:
    """Verilen URL'nin sunucusu yerel mi (localhost / özel ağ / boş)?"""
    from gem_browser import router as gem_router
    try:
        host = (url.host() or "").lower()
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return True
    if not host:
        return True
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        candidate = host + (":%d" % url.port() if url.port() > 0 else "")
        if gem_router._is_local_or_private_target(candidate):
            return True
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass
    return False


# ---------------------------------------------------------------------------
# Parola yakalama ("Şifreyi kaydet" teklifi)
#
# Betik, sayfanın JS'inden YALITILMIŞ dünyada (ApplicationWorld) çalışır:
# sayfa betikleri değişkenlerini/nonce'unu göremez. Gönderim yakalanınca
# console.log ile "<nonce><base64(json)>" yazar; CustomWebPage bunu
# javaScriptConsoleMessage içinde (kaynak = userscript:gem_pw_capture ve
# nonce eşleşmesi şartıyla) yakalayıp tüketir. Parola ne sekme başlığına
# ne geçmişe ne de sayfa DOM'una yazılır.
# ---------------------------------------------------------------------------
_PW_SCRIPT_NAME = "gem_pw_capture"
_PW_CAPTURE_JS = r"""
(function() {
  if (window.__gemPwHook) return; window.__gemPwHook = true;
  var NONCE = "__NONCE__";
  var last = '', lastT = 0;
  function isVisible(el) {
    return !!(el && (el.offsetParent !== null || (el.getClientRects && el.getClientRects().length > 0)));
  }
  function findUser(root, pw) {
    var c = root.querySelectorAll('input[type=email], input[type=text], input[type=tel], input:not([type])');
    var user = null, fallback = null;
    for (var i = 0; i < c.length; i++) {
      if (!c[i].value || c[i].type === 'hidden') continue;
      // DOM sırasında şifre alanından ÖNCE gelen son dolu alan
      if (c[i].compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING) {
        fallback = c[i];
        if (isVisible(c[i])) user = c[i];
      }
    }
    return user || fallback;
  }
  function capture(root) {
    try {
      if (!root || !root.querySelectorAll) return;
      var pws = root.querySelectorAll('input[type=password]');
      var pw = null;
      for (var i = 0; i < pws.length; i++) { if (pws[i].value) pw = pws[i]; }
      if (!pw) return;
      var u = findUser(root, pw);
      var json = JSON.stringify({u: u ? u.value : '', p: pw.value});
      var msg = NONCE + btoa(unescape(encodeURIComponent(json)));
      var now = Date.now();
      if (msg === last && now - lastT < 2000) return;
      last = msg; lastT = now;
      console.log(msg);
    } catch (err) {}
  }
  function containerOf(el) {
    var f = el.closest ? el.closest('form') : null;
    if (f) return f;
    var r = el.parentElement;
    for (var d = 0; r && d < 6; d++) {
      if (r.querySelector && r.querySelector('input[type=password]')) return r;
      r = r.parentElement;
    }
    return null;
  }
  document.addEventListener('submit', function(e) { capture(e.target); }, true);
  // Formsuz/SPA girişler: düğme tıklaması ve şifre alanında Enter
  document.addEventListener('click', function(e) {
    var t = e.target && e.target.closest
      ? e.target.closest('button, input[type=submit], input[type=button], [role=button]') : null;
    if (t) capture(containerOf(t));
  }, true);
  document.addEventListener('keydown', function(e) {
    if (e.key === 'Enter' && e.target && e.target.type === 'password') capture(containerOf(e.target));
  }, true);
})();
"""


def _cert_overrides(profile) -> set:
    """Profilde geçersiz sertifikaya rağmen izin verilen "host:port" kümesi.

    Profil bazlıdır çünkü Chromium da kararı profil boyunca hatırlar: aynı
    site başka bir sekmede SORULMADAN açılır ve orada da uyarılmalıdır."""
    hosts = getattr(profile, "_gem_cert_overrides", None)
    if hosts is None:
        hosts = profile._gem_cert_overrides = set()
    return hosts


class CustomWebPage(QWebEnginePage):
    def __init__(self, profile, parent=None, action_callback=None, new_page_callback=None,
                 pdf_open_callback=None, pw_capture_callback=None, lang="tr"):
        super().__init__(profile, parent)
        # Dil, sayfa nesnesine de yazılır: sertifika/harici-protokol onay
        # kartları bu sınıfın İÇİNDE kuruluyor ve self.lang okuyordu.
        # Önceden bu nitelik hiç atanmadığı için her geçersiz sertifikada
        # AttributeError oluşuyordu.
        self.lang = lang or "tr"
        self.pw_capture_callback = pw_capture_callback
        self._pw_nonce = secrets.token_hex(12)
        self._install_pw_capture_script()
        if gem_screen_share.uses_portal():
            self._install_screen_share_script()
        self.action_callback = action_callback
        self.new_page_callback = new_page_callback
        self.pdf_open_callback = pdf_open_callback
        # PyQt6'da QWebEnginePage.view() yok; kurucu parent'ı görünüm olarak
        # saklarız (PDF görüntüleyiciye yönlendirmede kullanılır).
        self._gem_view = parent
        # HTTPS-Only (gem://settings > Gizlilik > "HTTPS önceliği").
        # Adres çubuğundan GELEN http:// adresleri burada https:// ile
        # yeniden yüklenir; bağlantı/başka kaynaklardan gelenler de aynı
        # noktadan geçer, böylece "yalnız adres çubuğu" gibi tutarsız bir
        # davranış oluşmaz.
        self.https_only = False
        # Geri düşüşe (http'ye) izin verilen adresler. Yükseltilmiş bir
        # https isteği başarısız olup kullanıcı http'ye döndüğünde aynı adres
        # YENİDEN yükseltilirse sonsuz döngü olur; bu küme onu keser.
        self._http_fallback_urls = set()
        # https adresi -> yükseltmeden önceki http adresi. Yükseltilen
        # istek BAŞARISIZ olursa BrowserTab bu eşlemeden özgün adresi
        # bulup http'ye geri döner ve kullanıcıya uyarı gösterir.
        self._https_upgrades = {}
        # Yükseltilen adres -> üst katmanın "şu adres https ile açılamadı"
        # uyarısı göstermesi için geri çağrılabilir (window.py).
        self.https_upgrade_failed = None
        # Ağ yokken hızlı hata (beyaz ekran kısaltma). VPN/Tor açıkken
        # ÜST KATMAN kapatır: ad çözümlemesi proxy'de yapılır.
        self.nav_watch_enabled = True
        # Üst katmanın "ana çerçeve gezinmesi başladı" bildirimi
        self.navigation_started_callback = None
        # Geçersiz sertifika: PyQt6'da certificateError bir SİNYALDİR (Qt5'teki
        # gibi ezilebilir sanal metot değil); bağlanmazsa hiç çağrılmaz.
        self._cert_card = None
        # Kart açılınca sekme "ağ yok" bekçisini durdursun diye çağrılır.
        self.certificate_prompt_callback = None
        self.certificateError.connect(self._on_certificate_error)

    def take_https_upgrade(self, failed_url: str) -> str:
        """Başarısız bir https adresi, bir yükseltmenin sonucu mu?

        Öyleyse yükseltmeden önceki http adresini döndürür.

        KAYIT SİLİNMEZ (pop yok): Chromium aynı gezinme için
        loadFinished(False) sinyalini birden fazla kez yayınlayabiliyor. Kayıt ilk
        çağrıda silinseydi ikinci çağrı "bu bizim yükseltmemiz değil"
        sanıp hata sayfasını açardı (kullanıcı geri düşüşten sonra
        hata ekranıyla karşılaşıyordu). Sözlük 64 girdide sınırlıdır.
        """
        try:
            return self._https_upgrades.get(failed_url, "")
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return ""

    def allow_http_for(self, url_str: str) -> None:
        """Bu http adresi bir kez daha yükseltilmesin (geri dönüş için)."""
        self._http_fallback_urls.add(url_str)
        if len(self._http_fallback_urls) > 64:
            self._http_fallback_urls.clear()

    def _from_internal_page(self) -> bool:
        """Bu sayfa, uygulamanın kendi ürettiği geçici bir sayfa mı
        (yeni sekme / PDF.js görüntüleyici)?

        'gemaction://' kanalı yalnızca BU sayfalardan kabul edilmelidir;
        aksi halde herhangi bir web sitesi adres çubuğundan bu şemaya
        gezinerek uygulamanın eylem kanalına erişebilir. window.py'deki
        _is_gem_internal_page ile aynı ölçüt kullanılır."""
        try:
            current = self.url().toString()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return False  # sayfa nesnesi silinmiş
        return _is_trusted_gem_source(current)

    def acceptNavigationRequest(self, url: QUrl, type: QWebEnginePage.NavigationType, isMainFrame: bool) -> bool:
        url_str = url.toString()
        # Kendi ürettiğimiz geçici sayfalar (yeni sekme / PDF görüntüleyici)
        # görsel ve favicon kaynaklarını file:// / https:// olarak çekiyor.
        # Bu izinler profil seviyesinde kapalı olduğu için (aksi halde TÜM
        # web sayfaları kullanıcının dosyalarını okuyabilirdi) sayfa
        # YÜKLENMEDEN ÖNCE, burada verilir. Kullanıcının adres çubuğundan
        # ya da oturum geri yüklemeden gelen gezinmeler de bu yolu kullanır.
        if isMainFrame:
            BrowserTab._apply_internal_page_settings(self, url_str)
            if self._cert_card is not None:
                # Kullanıcı kartı yanıtlamadan başka yere gitti.
                QTimer.singleShot(0, self.dismiss_certificate_card)
        if url.scheme().lower() == 'gemaction':
            # İki koşul birden zorunlu:
            #  * isMainFrame — alt çerçeveler kanalı TETİKLEYEMEZ.
            #    _from_internal_page() üst ÇERÇEVE'nin URL'sine bakar, yani
            #    güvenilen bir sayfanın içine gömülü bir alt çerçeve kendi
            #    gezinmesini gemaction:// yapıp ayrıcalıklı eylem
            #    çalıştırabiliyordu.
            #  * _from_internal_page() — kanal yalnız UYGULAMANIN kendi
            #    ürettiği sayfalardan kabul edilir.
            # Ayrıca kaynak değil, şema HER ZAMAN tüketilir: aksi halde
            # gemaction:// adresine yapılan gezinme kaynağa göre
            # super()'a düşüp Chromium'un "bilinmeyen protokol" hatasını
            # gösteriyordu.
            if isMainFrame and self._from_internal_page():
                if self.action_callback:
                    self.action_callback(url)
            return False
        # PDF'leri sekme içinde PDF.js görüntüleyicide aç (bkz. pdf_viewer.py):
        # bu sistemdeki QtWebEngine paketi yerleşik PDF görüntüleyici
        # kaynakları olmadan derlendiği için Chromium PDF'leri indirmeye
        # çevirir. Karar verilmadan ÖNCE, ana çerçeve .pdf gezinmelerini
        # burada yakalayıp yerel görüntüleyici sayfasına yönlendiriyoruz.
        # (URL interceptor katmanı da denendi; Chromium'un indir-kararı
        # ondan SONRA gelip yönlendirmeyi geçersiz kılıyor — doğrusu bu
        # sayfa düzeyi politika noktası.)
        # Harici protokol (spotify://, mailto:, zoommtg://...): ana çerçeve
        # gezinmesiyse işletim sistemi işleyicisine devret ve tarayıcıda
        # gezinme olarak değerlendirme (False → boş sayfa/stuck olmaz).
        scheme = url.scheme().lower()
        # HTTPS-Only: ana çerçevedeki http:// gezinmesini https:// ile
        # yeniden dene. Chromium'un kendi HTTPS-First modundan farklı olarak
        # bu, KULLANICI ADRESİ GÖRMEDEN yapılır (adres çubuğu https olarak
        # güncellenir) — kullanıcı şifreli olmayan bağlantıya düşmediğinden
        # güvenlik kazanımı korunur.
        if isMainFrame:
            cb = self.navigation_started_callback
            if callable(cb):
                try:
                    cb(url_str)
                except Exception:
                    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                    pass
        if isMainFrame and scheme == "http" and self.https_only \
                and url_str not in self._http_fallback_urls:
            upgraded = _to_https(url)
            if upgraded and not _is_https_upgrade_exempt(url):
                view = self._gem_view
                if view is None:
                    return False
                self.allow_http_for(url_str)
                if len(self._https_upgrades) > 64:
                    self._https_upgrades.clear()
                self._https_upgrades[upgraded] = url_str
                QTimer.singleShot(0, lambda v=view, t=upgraded: _safe_load(v, t))
                return False
        if isMainFrame and scheme and scheme not in _WEB_SCHEMES:
            # Yalnızca kullanıcı eyleminde (tıklama/adres yazma) harici
            # işleyiciye devredilir; sitenin kendiliğinden yönlendirdiği
            # harici şemalar sessizce engellenir. Kullanıcı eyleminde bile
            # Chrome gibi bir onay kartı gösterilir.
            nav_t = type
            user_action = nav_t in (QWebEnginePage.NavigationType.NavigationTypeLinkClicked,
                                    QWebEnginePage.NavigationType.NavigationTypeTyped)
            if not user_action:
                return False
            self._confirm_external_open(url)
            return False
        if isMainFrame and pdf_viewer.should_redirect_to_viewer(url):
            if url.scheme() in ("http", "https"):
                # Uzak PDF: Qt tarafında sessiz indirilip yerel kopyadan
                # açılacak (CORS'a takılmamak için; bkz. pdf_viewer.py).
                # Karar burada verilir, akış MainWindow'da yürütülür.
                if self.pdf_open_callback:
                    self.pdf_open_callback(url)
                return False
            try:
                target = pdf_viewer.build_viewer_url(url_str)
            except pdf_viewer.PdfViewerUnavailable:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                target = ""  # görüntüleyici yok: normal akışa düş
            if target:
                view = self._gem_view
                if view is not None:
                    # build_viewer_url() str döndürüyor; QWebEngineView.load()
                    # PyQt6'da yalnızca QUrl kabul ediyor (str verilirse
                    # TypeError). Dönüşüm burada yapılmalı.
                    QTimer.singleShot(0, lambda v=view, t=target: _safe_load(v, t))
                    return False
        return super().acceptNavigationRequest(url, type, isMainFrame)

    def _host_window(self):
        """Kartların yerleşeceği ana pencere (yoksa None).

        QWebEnginePage'in window() metodu YOKTUR; pencereye görünümün
        sekmesi üzerinden ulaşılır. Doğrudan view.window() yerine sekme
        tercih edilir: video tam ekrandayken view kendi başına üst düzey
        penceredir ve adres çubuğu taşımaz."""
        view = self._gem_view
        if view is None:
            return None
        try:
            tab = getattr(view, "_browser_tab", None)
            win = (tab if tab is not None else view).window()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return None
        return win if hasattr(win, "url_bar") else None

    def _confirm_external_open(self, url: QUrl):
        """Harici şema için Chrome tarzı onay kartı (sol üst, non-bloklayan);
        'Aç' denirse işletim sistemi işleyicisine devredilir."""
        from gem_browser.modern_popup import show_modern_action
        from gem_browser.window import _launch_external
        try:
            win = self._host_window()
            if win is None:
                return
            scheme = url.scheme().lower()
            host = url.host() or url.toString()[:60]
            show_modern_action(
                win,
                'Harici uygulama açılsın mı?' if self.lang == 'tr' else 'Open external app?',
                (f"Bu bağlantı '{scheme}:' uygulamasını açmak istiyor:\n{host}")
                if self.lang == 'tr' else
                (f"This link wants to open the '{scheme}:' handler:\n{host}"),
                [('Vazgeç', 'secondary'), ('Aç', 'primary')],
                icon_glyph='🌐',
                on_role=lambda role, u=QUrl(url): _launch_external(u) if role == 'primary' else None)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _install_pw_capture_script(self):
        script = QWebEngineScript()
        script.setName(_PW_SCRIPT_NAME)
        script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setRunsOnSubFrames(False)
        script.setSourceCode(_PW_CAPTURE_JS.replace("__NONCE__", self._pw_nonce))
        self.scripts().insert(script)

    def _install_screen_share_script(self):
        script = QWebEngineScript()
        script.setName("gem_screen_share")
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setRunsOnSubFrames(True)
        script.setSourceCode(gem_screen_share.PORTAL_JS)
        self.scripts().insert(script)

    def javaScriptPrompt(self, origin, message, default):
        if message != gem_screen_share.PROMPT_PREFIX or not gem_screen_share.uses_portal():
            return super().javaScriptPrompt(origin, message, default)
        view = self._gem_view
        # Arka plandaki sekme kullanıcının önüne soru çıkaramasın.
        if view is None or not view.isVisible():
            return False, ""
        source = gem_screen_share.ask_desktop(self)
        return bool(source), source

    def _handle_pw_message(self, b64: str):
        try:
            data = json.loads(base64.b64decode(b64, validate=True).decode("utf-8"))
            user, pwd = data.get("u", ""), data.get("p", "")
            if not isinstance(user, str) or not isinstance(pwd, str):
                return
            if not pwd or len(pwd) > 1024 or len(user) > 512:
                return
        except (ValueError, TypeError, AttributeError):
            log.debug("AttributeError, TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if self.pw_capture_callback is not None:
            self.pw_capture_callback(self.url().toString(), user, pwd)

    @staticmethod
    def _cert_host_key(url: QUrl) -> str:
        return "%s:%d" % ((url.host() or "").lower(), url.port(443))

    def has_certificate_override(self, url: QUrl) -> bool:
        """Bu adres, geçersiz sertifikasına rağmen mi açıldı?"""
        return (url.scheme().lower() == "https"
                and self._cert_host_key(url) in _cert_overrides(self.profile()))

    def _on_certificate_error(self, error):
        """Geçersiz sertifika: üzerine yazılabilirse KULLANICIYA SORULUR
        (Chrome tarzı uyarı kartı, adres çubuğu altında). Karar verilene
        kadar gezinme defer() ile bekletilir. Yazılamayan sertifikalar ve
        alt kaynaklar (görsel, betik, çerçeve) sorulmadan reddedilir."""
        try:
            # Sinyalle gelen nesne yuva bitince geçersizleşir; karar sonra
            # verileceği için kopyası alınır (iç durumu paylaşır).
            error = QWebEngineCertificateError(error)
            if not error.isOverridable() or not error.isMainFrame():
                error.rejectCertificate()
                return
            # HTTPS önceliğinin yükselttiği adres: kullanıcı zaten http
            # istemişti. Reddedilirse mevcut "http'ye dön ve uyar" akışı çalışır.
            if self.take_https_upgrade(error.url().toString()):
                error.rejectCertificate()
                return
            error.defer()
        except Exception:
            log.exception("sertifika hatası işlenemedi; bağlantı reddediliyor")
            error.rejectCertificate()
            return
        callback = self.certificate_prompt_callback
        if callable(callback):
            callback()
        QTimer.singleShot(0, lambda: self._ask_certificate_override(error))

    def dismiss_certificate_card(self):
        """Bekleyen sertifika kartını reddederek kapatır (sekme kapandı,
        uyutuldu ya da başka bir sayfaya gidildi)."""
        card, self._cert_card = self._cert_card, None
        if card is not None:
            try:
                card.complete("dismissed")
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)

    def _ask_certificate_override(self, error):
        from gem_browser.modern_popup import show_modern_action
        lang = self.lang
        # defer() çağrıldığı için HER yol accept ya da reject ile bitmeli;
        # aksi halde gezinme sonsuza dek askıda kalır.
        try:
            self.dismiss_certificate_card()
            win = self._host_window()
            if win is None:
                error.rejectCertificate()
                return
            url = error.url()
            host = url.host()
            desc = error.description()

            def decide(role):
                self._cert_card = None
                if role == "danger":
                    _cert_overrides(self.profile()).add(self._cert_host_key(url))
                    error.acceptCertificate()
                else:
                    error.rejectCertificate()

            self._cert_card = show_modern_action(
                win,
                'Güvenlik riski: sertifika geçersiz' if lang == 'tr' else 'Security risk: invalid certificate',
                (f"{host} geçersiz bir güvenlik sertifikası kullanıyor:\n{desc}\n\n"
                 "Bağlanırsanız şifreleriniz ve kişisel verileriniz açığa "
                 "çıkabilir. Yine de devam edilsin mi?")
                if lang == 'tr' else
                (f"{host} uses an invalid security certificate:\n{desc}\n\n"
                 "Proceeding may expose your passwords and personal data. "
                 "Continue anyway?"),
                [('Güvenli Kal' if lang == 'tr' else 'Back to safety', 'secondary'),
                 ('Yine de Devam Et' if lang == 'tr' else 'Proceed anyway', 'danger')],
                icon_glyph='⚠️',
                on_role=decide)
        except Exception:
            log.exception("sertifika uyarısı gösterilemedi; bağlantı reddediliyor")
            error.rejectCertificate()

    def javaScriptConsoleMessage(self, level, message, line_number, source_id):
        # Parola yakalama kanalı: yalnızca yalıtılmış-dünya betiğimizden
        # (kaynak userscript:gem_pw_capture) ve doğru nonce ile gelen mesaj.
        if (source_id == "userscript:" + _PW_SCRIPT_NAME
                and message.startswith(self._pw_nonce)):
            self._handle_pw_message(message[len(self._pw_nonce):])
            return None
        # new tab sayfası ile uygulama arasındaki eylem kanalı: sayfa
        # console.log("gemaction:...") ile istek gönderir, burada yakalanıp
        # action_callback'a (gemaction://...) dönüştürülerek iletilir.
        # NEDEN BURASI: Qt 6.11'de bilinmeyen bir şemaya location.href
        # gezinmesi Chromium tarafından sessizce düşürülüyor (hiçbir
        # acceptNavigationRequest üretilmiyor); console kanalı ise sürümden
        # bağımsız ve sekme başına çalışır.
        # GÜVENLİK: yalnızca KENDİ ürettiğimiz geçici dosyalardan gelen mesajlar
        # kabul edilir. Önceki kontrol ("source_id içinde geç_belirteç var mı")
        # YETERSİZDİ: Chromium'da source_id inline betikler için belgenin
        # kendi URL'idir, dolayısıyla https://herhangi.com/?q=gem_browser_new_tab
        # gibi bir adres bu kanala erişip favori diyaloğu spam'leyebilirdi.
        # Artık kaynak SADECE sistem geçici dizinimizdeki kendi dosyamız olabilir.
        # SIRA ÖNEMLİ: message.startswith() bir dizi karşılaştırması (~0.1 µs)
        # iken _is_trusted_gem_source() QUrl kurup yol çözümlemesi yapar.
        # Her konsol mesajı bu satıra geldiği için (sayfa başına yüzlerce
        # mesaj) pahalı kontrolü ÖNCE çalıştırmak boş işti. Güvenlik sonucu
        # DEĞİŞMEZ: her iki koşul da sağlanmadan eylem çalıştırılmaz, sadece
        # hangisinin önce başarısız olduğu değişir.
        if message.startswith("gemaction:") and _is_trusted_gem_source(source_id):
            rest = message[len("gemaction:"):].strip()
            # Biçim: "eylem_adi" ya da "eylem_adi <encodeURIComponent'li veri>".
            # Veri QUrl'e ?url= sorgusu olarak eklenir (boşluk/QUrl geçersizliği
            # olmasın diye ayraç olarak boşluk kullanılsa bile veri URL'in
            # GÖVDESİNE değil SORGUSUNA gider; encodeURIComponent boşlukları
            # zaten %20 yapar).
            action, sep, data = rest.partition(" ")
            # Eylem adı beyaz listede olmalı: aksi halde saldırgan "?url=" gibi
            # karakterlerle QUrl'in host/path kısmını değiştirebilirdi.
            if action not in _GEM_ACTIONS:
                return None
            if sep:
                url = QUrl(f"gemaction://{action}?url={data}")
            else:
                url = QUrl(f"gemaction://{action}")
            if self.action_callback and url.isValid():
                self.action_callback(url)
            return None
        return super().javaScriptConsoleMessage(level, message, line_number, source_id)

    def createWindow(self, window_type: QWebEnginePage.WebWindowType) -> QWebEnginePage:
        if self.new_page_callback:
            page = self.new_page_callback(window_type)
            if page is not None:
                return page
        return super().createWindow(window_type)


class ZoomableWebView(QWebEngineView):
    def __init__(self, parent=None, browser_tab=None):
        super().__init__(parent)
        self._browser_tab = browser_tab
        # Bağlam menüsündeki görsel indirmeleri: çalışan QThread referansı
        # tutulmazsa GC onu yok eder ve iş yarıda kalır.
        self._ctx_threads = []
        # thread -> (veri geldiğinde, hata geldiğinde) geri çağrımları
        self._ctx_pending = {}
        # "Tek sağ tık, tek menü" kilidi (bkz. _handle_context_menu).
        self._ctx_menu_locked = False
        self._ctx_menu_ts = 0.0

    def wheelEvent(self, event):
        if self._browser_tab is not None and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.angleDelta().y() > 0:
                self._browser_tab.zoom_in()
            elif event.angleDelta().y() < 0:
                self._browser_tab.zoom_out()
            event.accept()
            return
        super().wheelEvent(event)

    def event(self, e):
        """Bağlam menüsü olayını BURADA yakalarız, contextMenuEvent()'te
        değil.

        NEDEN: QtWebEngineView, QEvent::ContextMenu'yi kendi event()
        işleyicisinde karşılayıp contextMenuEvent()'e UĞRAMAYABİLİYOR.
        Ölçüldü: gerçek bir QContextMenuEvent gönderildiğinde olay
        "handled" dönmesine rağmen contextMenuEvent() hiç çağrılmıyordu
        (aynı sonuç farklı koşullarda görülüp görülmeyerek değişiyordu —
        yani yönteme güvenmek sürüm/kuruluma bağlı kırılgan bir yol).
        Bu yüzden olayı en üst seviyede yakalayıp kendi menümüzü kuruyor,
        QtWebEngine'in kendi (bu kurulumda boş çıkan) menüsüne hiç
        bırakmıyoruz."""
        if e.type() == QEvent.Type.ContextMenu and self._browser_tab is not None:
            self._handle_context_menu(e)
            return True
        return super().event(e)

    def contextMenuEvent(self, event):
        # Bazı kurulumlarda olay yine de buraya düşebilir; aynı işleyici
        # kullanılır (menü iki kez kurulmaz, _handle idempotenttir).
        if self._browser_tab is not None:
            self._handle_context_menu(event)
            return
        super().contextMenuEvent(event)

    def _handle_context_menu(self, event):
        page = self.page()
        if page is None:
            return

        # TEK SAĞ TIK, TEK MENÜ.
        #
        # QWebEngineView (QAbstractScrollArea) bir sağ tık olayını İKİ yolla
        # daha iletebiliyor: doğrudan view'e event() üzerinden ve viewport
        # üzerinden contextMenuEvent()'e. Her ikisi de aynı sağ tık için
        # tetiklenince iki ayrı menü üretiliyordu (ölçüldü: iki menü üst
        # üste açılıyor, kapanması için iki tık gerekiyordu).
        #
        # Çözüm: iki yol da korunuyor (birinin çalışmadığı durumlar vardı)
        # ama aynı etkileşim için yalnızca BİRİ menü kurabiliyor. Kilit
        # iki koşulla açılır: menü kapanana kadar, ya da kısa bir zaman
        # aşımı geçene kadar (menü hiç açılmazsa kilit takılı kalmasın).
        now = time.monotonic()
        if self._ctx_menu_locked or (now - self._ctx_menu_ts) < _CTX_MENU_DEBOUNCE:
            return
        self._ctx_menu_locked = True
        self._ctx_menu_ts = now
        # Güvenlik ağı kilidi HEMEN başlat. Qt, sayfa yıkılırsa
        # runJavaScript geri çağrısını sessizce düşürüyor ve bu satırdaki
        # except RuntimeError de kilidi açmadan dönüyordu: kilit o an
        # _CTX_MENU_LOCK_MS boyunca True kalıyor, sonraki her sağ tık
        # 757. satırda eleniyordu — yani sekmede sağ tık menüsü kalıcı
        # olarak ölü kalıyordu (menü hiç açılmadan).
        QTimer.singleShot(_CTX_MENU_LOCK_MS, self._ctx_menu_unlock)

        # Tıklama noktasını sayfanın CSS koordinatına çevir. QtWebEngine'de
        # view koordinatı ile sayfa CSS pikseli arasındaki tek ölçek faktörü
        # zoom'dur; sayfa kaydırma zaten viewport'a görelidir.
        pos = event.pos()
        self._ctx_menu_pos = pos
        try:
            zoom = float(self.zoomFactor() or 1.0)
        except (RuntimeError, TypeError, ValueError):
            log.debug("RuntimeError, TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            zoom = 1.0
        if zoom <= 0:
            zoom = 1.0
        js = (_CTX_PROBE_JS
              .replace("__X__", repr(int(round(pos.x() / zoom))))
              .replace("__Y__", repr(int(round(pos.y() / zoom)))))
        global_pos = event.globalPos()

        def done(raw):
            self._popup_context_menu(raw, global_pos)

        try:
            page.runJavaScript(js, done)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            self._ctx_menu_unlock()  # kilit asla takılı kalmasın
            return

    def _popup_context_menu(self, raw, global_pos):
        try:
            info = json.loads(raw) if isinstance(raw, str) and raw else {}
        except (ValueError, TypeError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            info = {}
        if not isinstance(info, dict):
            info = {}
        menu = self._build_context_menu(info)
        if menu is None:
            self._ctx_menu_unlock()
            return
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.aboutToHide.connect(self._ctx_menu_unlock)

        # Menü, sağ tık olayı ÇÖRÜLDÜKTEN SONRA (JS turundan dönüşte)
        # gösteriliyor. Bu arada view'in sağ tuş fare yakalaması hâlâ
        # duruyor; popup() bunun içinde çağrılırsa menü grab alamıyor ve
        # kullanıcı bir öğeye İLK tıkladığında seçim yapılmıyor (menü
        # kapanmıyor), ancak İKİNCİ tıklamada çalışıyordu.
        # Düzeltme: popup'ı bir olay döngüsü turu sonraya bırak — bu
        # sırada sağ tuşun bırakılma olayı işlenmiş ve grab serbest kalmış
        # olur.
        # DİKKAT: burada releaseMouse()/setMouseGrab() ÇAĞRILMAZ; görünmeyen
        # bir fare yakalaması üzerinde çağrıldıklarında Qt hata üretiyor ve
        # süreç düşüyordu (ölçüldü: qFatal, QObject::event içinden).
        def show():
            try:
                menu.popup(global_pos)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                self._ctx_menu_unlock()

        QTimer.singleShot(0, show)
        # Menü hiç açılmazsa (ör. görünmez pencere) kilit takılı kalmasın.
        QTimer.singleShot(_CTX_MENU_LOCK_MS, self._ctx_menu_unlock)

    def _ctx_menu_unlock(self):
        """Bağlam menüsü kilidini açar ve olay damgasını tazeler."""
        self._ctx_menu_locked = False
        self._ctx_menu_ts = time.monotonic()

    # ---- menü eylemlerinin arka plan işleri ----
    def _page_js(self, code):
        try:
            self.page().runJavaScript(code)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _copy_text(self, text):
        if text:
            QGuiApplication.clipboard().setText(text)

    def _open_url_new_tab(self, url):
        q = QUrl(url)
        scheme = (q.scheme() or "").lower()
        if not q.isValid() or scheme not in _WEB_SCHEMES:
            return
        tab = self._browser_tab
        win = tab.window() if tab is not None else None
        if win is not None and hasattr(win, "add_new_tab"):
            win.add_new_tab(q)

    def _start_fetch(self, url, on_bytes, on_fail=None):
        """URL'yi arka planda indirir; view kapanmışsa sessizce çeker.

        ÖNEMLİ: Sinyaller lambda'ya değil, view'ın KENDİ slotlarına
        bağlanır. QThread'den gelen pyqtSignal bir lambda'ya bağlandığında
        PyQt onu iş parçacığında ÇALIŞTIRIR (alıcı QObject değil); pano ve
        sayfa işlemleri GUI thread'inde yapılmalıdır."""
        thread = _CtxFetchThread(url, self.url().toString())
        # Thread'i referanslı tut: GC'ye düşerse iş yarıda kalır.
        self._ctx_threads.append(thread)
        self._ctx_pending[thread] = (on_bytes, on_fail)
        thread.done_bytes.connect(self._ctx_fetch_ok)
        thread.done_fail.connect(self._ctx_fetch_fail)
        thread.finished.connect(self._ctx_fetch_cleanup)
        thread.start()

    def _ctx_fetch_ok(self, data, mime, src):
        entry = self._ctx_pending.get(self.sender())
        if entry and entry[0]:
            try:
                entry[0](data, mime, src)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass  # view/sekme kapanmış

    def _ctx_fetch_fail(self, src, message):
        entry = self._ctx_pending.get(self.sender())
        if entry and entry[1]:
            try:
                entry[1](message)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass

    def _ctx_fetch_cleanup(self):
        thread = self.sender()
        if thread is None:
            return
        self._ctx_pending.pop(thread, None)
        try:
            self._ctx_threads.remove(thread)
        except ValueError:
            log.debug("ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        gem_downloads.safe_delete_thread(thread)

    def _notify_ctx_error(self, message):
        """Bağlam menüsü işlemi başarısız olduğunda kullanıcıya tek satır
        bildirim gösterir (sessizce yutmak yerine)."""
        try:
            from gem_browser.modern_popup import show_modern_info
            lang = getattr(self._browser_tab, "lang", "tr")
            parent = self._browser_tab.window() if self._browser_tab else None
            show_modern_info(
                parent,
                ("Görsel işlemi tamamlanamadı: %s" % message) if lang == "tr"
                else ("Image operation failed: %s" % message),
                title=(_t("browser_tab.image", lang)), lang=lang,
                warning=True)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _copy_image(self, url):
        def ok(data, mime, src):
            img = QImage.fromData(data)
            if img.isNull():
                self._notify_ctx_error("görsel açılamadı")
                return
            QGuiApplication.clipboard().setImage(img)

        self._start_fetch(url, ok, lambda msg: self._notify_ctx_error(msg))

    def _download_url(self, url):
        """Görseli/bağlantıyı indir.

        İndirmeyi projenin KENDİ indirme yöneticisine yönlendirir
        (DownloadManager.start_url_download): kaydetme diyaloğu, indirme
        balonu, geçmiş kaydı ve gem://indirmeler sayfası hep oradan
        gelir. Qt'nin DownloadImageToDisk WebAction'ı bu kurulumda
        çalışmadığı (ölçüldü) ve QWebEngineProfile.download() PyQt'de
        sunulmadığı için indirme Python tarafında yapılır."""
        tab = self._browser_tab
        manager = getattr(tab, "download_manager", None) if tab is not None else None
        if manager is None or not hasattr(manager, "start_url_download"):
            self._notify_ctx_error("indirme yöneticisi bulunamadı")
            return
        manager.start_url_download(url, gem_downloads.suggest_name(url, ""),
                                   self.url().toString())

    def _add_spelling_actions(self, menu, lang):
        """Yazım önerileri + denetimi aç/kapat."""
        win = self._browser_tab.window() if self._browser_tab is not None else None
        if not hasattr(win, "_toggle_spellcheck"):
            return
        if menu.actions():
            menu.addSeparator()
        enabled = win.settings.current["spellcheck_enabled"]
        request = self.lastContextMenuRequest() if enabled else None
        # İstek nesnesi ÖNCEKİ sağ tıktan kalmış olabilir: konum eşleşmeli.
        if request is not None and request.misspelledWord() and (
                request.position() - self._ctx_menu_pos).manhattanLength() <= 4:
            suggestions = request.spellCheckerSuggestions()[:5]
            for word in suggestions:
                action = menu.addAction(word)
                font = action.font()
                font.setBold(True)
                action.setFont(font)
                action.triggered.connect(
                    lambda _=False, w=word: self.page().replaceMisspelledWord(w))
            if not suggestions:
                menu.addAction(_t("spell.no_suggestions", lang)).setEnabled(False)
            menu.addSeparator()
        toggle = menu.addAction(_t("spell.title", lang))
        toggle.setCheckable(True)
        toggle.setChecked(enabled)
        toggle.triggered.connect(lambda _=False: win._toggle_spellcheck())

    def _build_context_menu(self, info):
        tab = self._browser_tab
        page = self.page()
        if page is None:
            return None
        # Sayfa menüyü KENDİ çiziyor (yeni sekme: düzenle/sil). Bu durumda
        # QMenu kurulmaz; aksi halde iki menü üst üste açılıyordu —
        # tarayıcının standart menüsü (bağlantıyı kopyala, geri/ileri,
        # yenile, sayfa kaynağını görüntüle…) bizim menümüzün üstüne
        # biniyordu. `_popup_context_menu` bu None için kilidi açar.
        if bool(info.get("ownMenu")):
            return None
        lang = getattr(tab, "lang", "tr") if tab is not None else "tr"
        menu = QMenu(self)
        img = str(info.get("image") or "").strip()
        link = str(info.get("link") or "").strip()
        editable = bool(info.get("editable"))
        selected = str(info.get("selected") or "")

        def act(key, fn):
            a = menu.addAction(_ctx_label(key, lang))
            a.triggered.connect(lambda _=False: fn())
            return a

        def sep():
            # Süsleyici ayırıcı: yalnızca öncesinde gerçek bir öğe varsa.
            if menu.actions() and not menu.actions()[-1].isSeparator():
                menu.addSeparator()

        if img:
            act("open_image_in_new_tab", lambda: self._open_url_new_tab(img))
            act("save_image_as", lambda: self._download_url(img))
            menu.addSeparator()
            act("copy_image", lambda: self._copy_image(img))
            act("copy_image_address", lambda: self._copy_text(img))

        if link:
            sep()
            act("open_link_in_new_tab", lambda: self._open_url_new_tab(link))
            act("save_link_as", lambda: self._download_url(link))
            menu.addSeparator()
            act("copy_link_address", lambda: self._copy_text(link))

        if editable:
            self._add_spelling_actions(menu, lang)

        if editable or selected:
            sep()
            if editable:
                act("cut", lambda: self._page_js(
                    "document.execCommand('cut');"))
            if selected:
                # Seçili metni doğrudan panoya alıyoruz: standart Copy
                # WebAction'ı bağlam verisi olmadan çalışmıyor (ölçüldü).
                act("copy", lambda: self._copy_text(selected))
            elif editable:
                act("copy", lambda: self._page_js(
                    "document.execCommand('copy');"))
            if editable:
                act("paste", lambda: self._page_js(
                    "document.execCommand('paste');"))
            act("select_all", lambda: self._page_js(_CTX_SELECT_ALL_JS))

        sep()
        act("back", lambda: page.triggerAction(
            QWebEnginePage.WebAction.Back))
        act("forward", lambda: page.triggerAction(
            QWebEnginePage.WebAction.Forward))
        if info.get("loading"):
            act("stop", lambda: page.triggerAction(
                QWebEnginePage.WebAction.Stop))
        else:
            act("reload", lambda: page.triggerAction(
                QWebEnginePage.WebAction.Reload))
        menu.addSeparator()
        # Sayfa düzeyi eylemler Qt'nin kendi WebAction'larıyla: bağlam
        # verisine ihtiyaç duymuyorlar ve projenin gezinme politikasıyla
        # (PDF yönlendirmesi, yeni sekme oluşturma) doğru bütünleşiyorlar.
        act("view_source", lambda: page.triggerAction(
            QWebEnginePage.WebAction.ViewSource))
        act("inspect", lambda: (tab.toggle_devtools() if tab is not None else None))
        return menu



class BrowserTab(QWidget):
    title_changed = pyqtSignal(str)
    url_changed = pyqtSignal(QUrl)
    icon_changed = pyqtSignal(QIcon)
    load_finished = pyqtSignal(bool)
    load_progress = pyqtSignal(int)
    gem_action_triggered = pyqtSignal(QUrl)
    # Login formu gönderimi yakalandı: (sayfa url'i, kullanıcı adı, parola)
    password_submit_captured = pyqtSignal(str, str, str)
    # Sekmenin zoom faktörü değişti (site bazlı kalıcı zoom için)
    zoom_changed = pyqtSignal(float)
    # Uzak PDF açma isteği (MainWindow Qt tarafında indirip görüntüleyiciyi
    # açar; bkz. window._open_pdf_flow)
    pdf_open_requested = pyqtSignal(QUrl)
    # (muted, audible) — sekme ikonunu güncellemek için
    audio_state_changed = pyqtSignal(bool, bool)
    # HTTPS-Only geri dönüşü: kullanıcı http'ye düşürüldü (şifresiz
    # bağlantı). Üst katman uyarı kartı gösterir.
    https_fallback = pyqtSignal(str)
# Arka plan yoklama bitti: (hedef adres, hata kodu, ipucu).
        # SİNYAL KULLANIMI ÖNEMLİ: QTimer.singleShot() bir OLMAYAN olay
        # döngüsü olan iş parçacığında kurulan zamanlayıcıyı GEREKSİNİM
        # sağlamaz (sinyal hiç tetiklenmez). Qt sinyal/yuva bağlantısı ise
        # alıcının iş parçacığına otomatik kuyruklanır.
    _failure_probed = pyqtSignal(str, str, str)
    # Arka plan ad çözümlemesi bitti: (jeton, host, başarılı mı)
    _dns_resolved = pyqtSignal(str, str, bool)

    def __init__(self, profile, initial_url: QUrl, parent=None, download_manager=None, lang="tr", new_page_callback=None):
        super().__init__(parent)
        self.profile = profile
        self.initial_url = initial_url
        self.download_manager = download_manager
        self.lang = lang
        self.new_page_callback = new_page_callback
        self.is_suspended = False
        self._active_permission_popups = []
        # Seçicide onaylanan ekran paylaşımının kaynağı (tek kullanımlık).
        self._approved_share_origin = ""
        self._web_auth_prompt = None
        # QApplication.focusChanged bağlantısının kurulu olup olmadığı:
        # show_find_bar her çağrıldığında yeni bağlantı eklendiği için
        # (PyQt disconnect yalnız tek bağlantıyı söker) sayaç şart.
        self._find_focus_connected = False
        self.zoom_factor = 1.0
        self._thumbnail = None
        self._page_loading = False
        self._muted = False
        self._gem_base_icon = None
        self._devtools_win = None
        self._devtools_page = None
        self._devtools_view = None
        # Hata sayfası için: bekleyen gösterim zamanlayıcısı (tek kez
        # kurulur, her başarısızlıkta yeniden kullanılır) ve kullanıcının
        # "Yeniden Yükle" ile döneceği adres.
        self._error_timer = QTimer(self)
        self._error_timer.setSingleShot(True)
        self._error_timer.setInterval(400)
        self._error_timer.timeout.connect(self._show_pending_error_page)
        self._error_target = ""
        # (url, code, hint) — yoklama sonucu sayfa yüklenmeden gelirse
        # burada bekletilir (bkz. _flush_pending_failure_reason).
        self._pending_error_detail = None
        # Geri düşüşü ZATEN yapılmış https adresleri (tekrarı önler)
        self._https_fallback_done = set()
        # Hata sayfasının betikleri çalıştı mı? (yoklama sonucu ancak o
        # zaman sayfaya yazılabilir)
        self._error_page_ready = False
        # Hangi adres için hata sayfası açıldı (aynı adres için tekrarı önler)
        self._error_page_for = ""
        self._error_page_kind = ""
        # Ağ yokken beyaz ekranı kısaltan bekçi (bkz. _nav_watch_start)
        self._nav_watch_token = ""
        self._nav_watch_timer = QTimer(self)
        self._nav_watch_timer.setSingleShot(True)
        self._nav_watch_timer.timeout.connect(self._on_nav_watch_timeout)
        self._dns_ok_time = {}
        self._dns_resolved.connect(self._on_dns_resolved)
        # host -> son yoklama zamanı (aynı host için tekrarlı DNS sorgusunu önler)
        self._last_probe_host_time = {}
        self._failure_probed.connect(self._apply_failure_reason)
        
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)

        self._build_find_bar()

        self.suspend_widget = None
        # Sayfa -> sekme sinyal bağlantıları. suspend()/cleanup() bunları
        # KESİN koparır (bkz. _disconnect_page).
        self._page_connections = []
        self._create_web_view()

    def _disconnect_page(self):
        """Sayfanın bu sekmeye (dolayısıyla pencereye) yayınladığı TÜM
        bağlantıları kes ve listeyi temizle.

        Neden şart: `deleteLater()` ertelenmiş bir silmedir; sayfa nesnesi
        bir olay döngüsü turunun SONUNA kadar yaşamaya devam eder. O
        turda, `suspend()` çalışmadan ÖNCE yayınlanmış ama kuyrukta
        bekleyen loadStarted / loadProgress / titleChanged sinyalleri
        TESLİM EDİLİR — üstelik `self.view` artık None olduğu için
        bunları işleyen slot'lar AttributeError fırlatır. PyQt6, bir
        slot'un içinde yakalanmamış Python istisnasını gördüğünde
        `qFatal()` çağırır, yani süreç ANINDA çöker (ölçüldü: arka
        plandaki bir sekme gezinme sırasında uyutulunca 6/6 koşu
        SIGABRT ile düştü).

        Koptuktan sonra gecikmeli yayınlanan sinyaller hedefi olmayan
        bağlantılara düşer ve sessizce yok sayılır. Bu, "her slot'a
        `if self.view is None` yaz" yaklaşımından güvenlidir: yeni
        eklenen bir bağlantı korumayı kendiliğinden devralır."""
        if getattr(self, "web_page", None) is not None:
            self.web_page.dismiss_certificate_card()
        for signal, slot in getattr(self, "_page_connections", []) or []:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                # Zaten kopmuş ya da Python tarafındaki referans ölmüş.
                log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        self._page_connections = []

    def _build_find_bar(self):
        # ÖNEMLİ: find_bar bilerek self.layout'a EKLENMİYOR. Layout'a eklenen
        # bir bar sayfa içeriğini aşağı iter (eski davranış). Chrome/Zen
        # tarzı davranış için find_bar, self'in (BrowserTab) doğrudan çocuğu
        # olarak absolute konumlandırılıyor ve web view'in ÜZERİNDE, sağ üst
        # köşede yüzen küçük bir kutu olarak gösteriliyor (bkz.
        # _position_find_bar / resizeEvent).
        self.find_bar = QWidget(self)
        self.find_bar.setObjectName("findBar")
        shadow = QGraphicsDropShadowEffect(self.find_bar)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 110))
        self.find_bar.setGraphicsEffect(shadow)

        find_layout = QHBoxLayout(self.find_bar)
        find_layout.setContentsMargins(10, 6, 6, 6)
        find_layout.setSpacing(2)

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText(_t("browser_tab.find_in_page", self.lang))
        self.find_input.setFixedWidth(170)
        self.find_input.textChanged.connect(self._do_find)
        self.find_input.returnPressed.connect(self._do_find_next)
        self.find_input.installEventFilter(self)

        self.find_count_label = QLabel("")
        self.find_count_label.setObjectName("findCount")
        self.find_count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        find_prev = QPushButton()
        find_prev.setObjectName("findNavBtn")
        find_prev.setFixedSize(24, 24)
        find_prev.setToolTip(_t("browser_tab.previous", self.lang))
        find_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        find_prev.clicked.connect(self._do_find_prev)

        find_next = QPushButton()
        find_next.setObjectName("findNavBtn")
        find_next.setFixedSize(24, 24)
        find_next.setToolTip(_t("browser_tab.next", self.lang))
        find_next.setCursor(Qt.CursorShape.PointingHandCursor)
        find_next.clicked.connect(self._do_find_next)

        find_close = QPushButton()
        find_close.setObjectName("findCloseBtn")
        find_close.setFixedSize(24, 24)
        find_close.setToolTip(_t("browser_tab.close", self.lang))
        find_close.setCursor(Qt.CursorShape.PointingHandCursor)
        find_close.clicked.connect(self.hide_find_bar)

        find_layout.addWidget(self.find_input)
        find_layout.addWidget(self.find_count_label)
        find_layout.addWidget(find_prev)
        find_layout.addWidget(find_next)
        find_layout.addWidget(find_close)

        self._find_buttons = ((find_prev, "up"), (find_next, "down"), (find_close, "close"))
        self._find_bar_pal = None
        self._style_find_bar()
        self.find_bar.adjustSize()
        self.find_bar.hide()

    def _style_find_bar(self):
        """Temaya uyar (eskiden açık temada da koyu görünüyordu)."""
        from gem_browser.styles import palette
        settings = getattr(self.window(), "settings", None)
        pal = palette((getattr(settings, "current", None) or {}).get("ui_theme", "dark"))
        if getattr(self, "_find_bar_pal", None) is pal:
            return
        self._find_bar_pal = pal
        self.find_bar.setStyleSheet(f"""
            QWidget#findBar {{
                background-color: {pal['raised']};
                border: 1px solid {pal['border']};
                border-radius: 10px;
            }}
            QLineEdit {{
                background: transparent; border: none; color: {pal['text_strong']};
                font-size: 13px; padding: 2px; margin: 0px;
            }}
            QLabel#findCount {{
                background: transparent; color: {pal['text_muted']};
                font-size: 12px; padding: 0px 6px; min-width: 34px;
            }}
            QPushButton#findNavBtn, QPushButton#findCloseBtn {{
                background: transparent; border: none; border-radius: 6px; padding: 0px;
            }}
            QPushButton#findNavBtn:hover, QPushButton#findCloseBtn:hover {{
                background-color: {pal['surface_hover']};
            }}
        """)
        for button, name in getattr(self, "_find_buttons", ()):
            button.setIcon(gem_icons.get_icon(name, pal["icon"], pal["icon_disabled"], size=14))

    def _position_find_bar(self):
        # Sağ üst köşeye, kenardan küçük bir boşluk bırakarak yerleştiriyoruz
        # (Chrome/Zen'deki find-in-page konumuna karşılık gelir).
        if not hasattr(self, "find_bar") or self.find_bar is None:
            return
        margin_right = 14
        margin_top = 8
        self.find_bar.adjustSize()
        x = max(0, self.width() - self.find_bar.width() - margin_right)
        self.find_bar.move(x, margin_top)
        self.find_bar.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_find_bar()

    @staticmethod
    def _is_internal_page_url(url_str: str) -> bool:
        """URL, uygulamanın kendi ürettiği geçici bir sayfa mı
        (yeni sekme sayfası / PDF.js görüntüleyici)?"""
        return _is_trusted_temp_file_url(url_str)

    @classmethod
    def _apply_internal_page_settings(cls, page, url: str = ""):
        """KENDİ ürettiğimiz geçici sayfalar için gerekli erişim izinleri.

        ÖNEMLİ: Sekme başlangıçta yeni sekme sayfasıyla açıldığı için bu
        öznitelikler True olarak başlar; sekme başka bir adrese (özellikle
        kullanıcının açtığı yerel bir HTML dosyasına) gezindiğinde mutlaka
        False'a geri çekilmelidir. Aksi halde yeni sekmeden gezinilen her
        sayfa yerel dosya okuma iznini miras alır.
        """
        allow = cls._is_internal_page_url(url) if url else True
        try:
            s = page.settings()
            s.setAttribute(
                QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, allow)
            s.setAttribute(
                QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, allow)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    # Geriye dönük uyum adı (PDF görüntüleyici çağrıları kullanıyor).
    _apply_pdf_viewer_settings = _apply_internal_page_settings

    def _create_web_view(self):
        self.view = ZoomableWebView(self, browser_tab=self)
        self.web_page = CustomWebPage(
            self.profile,
            self.view,
            action_callback=self.gem_action_triggered.emit,
            new_page_callback=self.new_page_callback,
            pdf_open_callback=lambda u: self.pdf_open_requested.emit(u),
            pw_capture_callback=lambda u, user, pwd: self.password_submit_captured.emit(u, user, pwd),
            lang=self.lang,
        )
        # Başlangıç adresi bizim ürettiğimiz bir sayfa ise (yeni sekme),
        # görüntü/gövde erişim izinleri SAYFA YÜKLENMEDEN ÖNCE verilmeli.
        self._apply_internal_page_settings(self.web_page, self.initial_url.toString())
        
        self.view.setPage(self.web_page)
        # Bu bağlantıların TAMAMı _disconnect_page() tarafından koparılabilir
        # olmalı; bu yüzden liste burada tek yerde toplanır.
        self._page_connections = [
            (self.web_page.titleChanged, self.title_changed.emit),
            (self.web_page.urlChanged, self._on_url_changed_for_viewer_ownership),
            (self.web_page.urlChanged, self.url_changed.emit),
            (self.web_page.iconChanged, self.icon_changed.emit),
            (self.web_page.loadFinished, self.load_finished.emit),
            (self.web_page.loadProgress, self.load_progress.emit),
            (self.web_page.featurePermissionRequested, self._handle_permission_request),
            (self.web_page.loadStarted, self._on_load_started),
            (self.web_page.urlChanged, self._dismiss_stale_permission_popups),
            (self.web_page.loadFinished, self._on_load_finished),
            (self.web_page.loadingChanged, self._on_loading_changed),
            (self.web_page.loadProgress, self._on_load_progress),
            # Sekme çökmesi: bağlanmazsa kullanıcı BOŞ BEYAZ sekme görür ve
            # tarayıcının çöktüğünü sanır (Chrome'un "Aw, Snap" sayfası).
            (self.web_page.renderProcessTerminated, self._on_render_process_terminated),
            # HTML5 tam ekran (örn. YouTube'un tam ekran düğmesi): bu sinyal
            # bağlanmazsa sayfanın tam ekran isteği HİÇ işlenmez ve düğme
            # işlevsiz kalır.
            (self.web_page.fullScreenRequested, self._handle_fullscreen_request),
            (self.web_page.audioMutedChanged, self._emit_audio_state),
            (self.web_page.recentlyAudibleChanged, self._emit_audio_state),
        ]
        # Qt 6.7+ (eski dağıtım paketlerinde yok).
        for name, slot in (("desktopMediaRequested", self._on_desktop_media_requested),
                           ("webAuthUxRequested", self._on_web_auth_requested)):
            if hasattr(self.web_page, name):
                self._page_connections.append((getattr(self.web_page, name), slot))
        for _signal, _slot in self._page_connections:
            _signal.connect(_slot)
        # HTTPS-Only geri dönüşü sayfa katmanında olur (adres yükseltmesi
        # orada yapılıyor); uyarı üst katmana bu geri çağrı ile gider.
        self.web_page.https_upgrade_failed = self._on_https_upgrade_failed
        # Ana çerçeve gezinmesi bildirimi (ağ yokken hızlı hata).
        self.web_page.navigation_started_callback = self._nav_watch_start
        # Sertifika kartı kullanıcıyı beklerken "ağ yok" hatası gösterilmesin.
        self.web_page.certificate_prompt_callback = self._nav_watch_stop

        # Video tam ekran durumunda view, layout'tan çıkartılıp bağımsız
        # tam ekran pencere yapıldığından bu bayrak restore/reparent
        # kararlarında kullanılıyor.
        self._is_fullscreen_view = False

        self.view.setUrl(self.initial_url)
        self.view.setZoomFactor(self.zoom_factor)
        self.layout.addWidget(self.view)
        # Suspend/restore sonrası sessize alma durumunu koru.
        if self._muted and self.web_page is not None:
            self.web_page.setAudioMuted(True)

    def _emit_audio_state(self, _changed=False):
        if self.web_page is not None:
            self._muted = self.web_page.isAudioMuted()
            self.audio_state_changed.emit(
                self._muted, self.web_page.recentlyAudible())

    def is_muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool):
        self._muted = bool(muted)
        if self.web_page is not None:
            self.web_page.setAudioMuted(self._muted)

    def toggle_devtools(self) -> bool:
        """F12: sayfanın geliştirici araçlarını ayrı pencerede aç/kapat."""
        if self._devtools_win is not None:
            self.close_devtools()
            return False
        if self.web_page is None or self.view is None:
            return False
        dev_page = QWebEnginePage(self.profile)
        dev_view = QWebEngineView()
        dev_view.setPage(dev_page)
        win = QDialog(self, Qt.WindowType.Window)
        win.setWindowTitle(_t("browser_tab.developer_tools", self.lang))
        lay = QVBoxLayout(win)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(dev_view)
        win.resize(980, 660)
        self.web_page.setDevToolsPage(dev_page)
        self._devtools_win, self._devtools_page, self._devtools_view = win, dev_page, dev_view
        win.show()
        return True

    def close_devtools(self):
        if self._devtools_win is None:
            return
        try:
            if self.web_page is not None:
                self.web_page.setDevToolsPage(None)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        try:
            self._devtools_page.deleteLater()
            self._devtools_view.deleteLater()
            self._devtools_win.deleteLater()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        self._devtools_win = self._devtools_page = self._devtools_view = None

    def _handle_fullscreen_request(self, request):
        request.accept()
        if request.toggleOn():
            self._enter_view_fullscreen()
        else:
            self._exit_view_fullscreen()

    def _enter_view_fullscreen(self):
        """Sayfanın (video) tam ekran isteği: view'i sekme layout'undan
        ayırıp kendi başına tam ekran bir pencere yap."""
        if self._is_fullscreen_view or self.view is None:
            return
        self._is_fullscreen_view = True
        self.layout.removeWidget(self.view)
        self.view.setParent(None)
        self.view.setWindowFlags(Qt.WindowType.Window)
        self.view.showFullScreen()
        self.view.raise_()
        # ESC ile çıkışı kendimiz yönetiyoruz (bkz. eventFilter): bağımsız
        # pencere yapılmış view'de Chromium'un otomatik ESC davranışı
        # güvenilir değil.
        self.view.installEventFilter(self)

    def _exit_view_fullscreen(self):
        if not self._is_fullscreen_view or self.view is None:
            return
        self._is_fullscreen_view = False
        self.view.removeEventFilter(self)
        self.view.showNormal()
        self.view.setWindowFlags(Qt.WindowType.Widget)
        self.layout.addWidget(self.view)  # tekrar sekme içine yerleşir
        self.view.show()

    # Ana çerçeve gezinmesi ağ yokken beyaz ekranı uzatarak mı? İzle.
    # (bkz. CustomWebPage.navigation_started_callback / _nav_watch_start)
    _NAV_WATCH_DEADLINE_MS = 3500
    # Ad çözüldü ama sayfa hâlâ hiç veri almadıysa (Chromium kendi
    # çözümleyicisiyle takılıyor olabilir) daha uzun beklenir.
    _NAV_WATCH_DEADLINE_SLOW_MS = 12000
    # Chromium "sunucu yanıt verdi" eşiği.
    _NAV_WATCH_PROGRESS_OK = 70

    def _on_load_started(self):
        # view yoksa sekme askıya alınmış (ya da kapanmak üzere) demektir.
        # Sinyal kuyruktan gecikmeli geldiği için hâlâ tetiklenebilir;
        # self.view.url() çağrısı AttributeError verir ve PyQt6 bunu
        # qFatal'e çevirip süreci çökertir. (Ana önlem: _disconnect_page.)
        if self.is_suspended or self.view is None:
            return
        self._page_loading = True
        # Yeni gezinme başladı: bekleyen hata sayfası gösterimi geçersiz
        # (kullanıcı hata ekranı gelmeden yeni bir adrese tıklamış olabilir).
        self._cancel_pending_error_page()
        # Hata sayfasının betikleri YENİDEN çalışıyor: teşdiş yazmadan önce
        # sayfanın hazır olduğundan emin olmak gerekir.
        self._error_page_ready = False
        # NOT: Ağ yokluğu bekçisinin jetonu BURADA temizlenmez. loadStarted,
        # acceptNavigationRequest'ten SONRA gelir; temizlik yapılsaydı az
        # önce başlatılan bekçi kendini iptal ederdi. Bekçi yalnız yeni bir
        # gezinme bildirimi (_nav_watch_start) ya da yerleşen yükleme
        # (_on_load_finished) ile durur.
        try:
            if not self.view.url().toString().startswith(
                    "%s://error" % gem_internal_pages.SCHEME):
                self._error_page_for = ""
                self._error_page_kind = ""
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _on_load_finished(self, ok: bool):
        # Askıya alınmış/ kapanmış sekmede gecikmeli loadFinished: view yok.
        # Aşağıdaki self.view.url() ve _handle_load_failure() ikisi de
        # view'a dokunuyor. (Ana önlem: _disconnect_page.)
        if self.is_suspended or self.view is None:
            return
        self._page_loading = False
        self._nav_watch_stop()
        if ok:
            # SPA sitelerin DOM'u tamamen çizmesi için 150ms yerine 800ms bekliyoruz.
            QTimer.singleShot(800, self._capture_thumbnail)
            try:
                self._error_page_ready = self.view.url().toString().startswith(
                    "%s://error" % gem_internal_pages.SCHEME)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                self._error_page_ready = False
            # Hata sayfası hazırsa bekleyen teşhisi (DNS/bağlantı) yaz.
            if self._error_page_ready and self._pending_error_detail:
                QTimer.singleShot(150, self._flush_pending_failure_reason)
            return
        self._handle_load_failure()

    def _on_loading_changed(self, info):
        """Harici uygulama bağlantısı (mailto:, zoommtg:…) bir yükleme
        hatası DEĞİLDİR.

        Chromium böyle bir gezinmeyi iptal edip loadFinished(False) yayınlar;
        hata sayfası gösterilirse kullanıcının açık sayfası kaybolur. Bu
        sinyal loadFinished'ten hemen sonra gelir ve iptal edilen GERÇEK
        adresi taşır; gösterimi bekleyen hata sayfası burada iptal edilir."""
        if (info.status() == QWebEngineLoadingInfo.LoadStatus.LoadStoppedStatus
                and info.url().scheme().lower() not in _WEB_SCHEMES):
            self._cancel_pending_error_page()

    # ---------------- hata sayfası ----------------
    # Yüklenemeyen sayfa / çöken sekme için gem://error gösterilir.
    #
    # NEDEN GECİKTİRİLİYOR: Chromium, kullanıcı sayfa yüklenmeden önce
    # başka bir adrese tıkladığında da loadFinished(False) yayınlar (iptal
    # edilmiş gezinme). Hata sayfası hemen yüklenirse kullanıcının yeni
    # sayfası 300 ms sonra ezilirdi. Bu yüzden gösterim kısa bir tek
    # atımlık zamanlayıcıya bağlanır ve yeni bir yükleme başlayınca
    # iptal edilir.

    def _cancel_pending_error_page(self):
        timer = getattr(self, "_error_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass

    def _defer_load(self, url_str: str):
        """Gecikmeli yükleme — loadFinished/renderProcessTerminated
        İŞLEYİCİSİNİN İÇİNDEN doğrudan setUrl() ÇAĞIRMAK.

        Ölçüldü: setUrl() → acceptNavigationRequest → QWebEnginePagePrivate
        ::navigationRequested yolunda, loadFinished sinyalinin Python
        yuvası içinden yeniden çağrıldığında Qt qFatal ile SÜRECİ
        DÜŞÜRÜYOR ("QObject recursion detected"). Bu yüzden her iki olay
        da daima bir sonraki olay döngüsüne bırakılır.
        """
        if not url_str:
            return
        QTimer.singleShot(0, lambda: self._load_now(url_str))

    def _load_now(self, url_str: str):
        if self.view is None or self.web_page is None:
            return
        try:
            self.view.setUrl(QUrl(url_str))
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    # ---------------- ağ yokken hızlı hata (beyaz ekran kısaltma) --------
    # ÖLÇÜLEN SORUN: internetsiz ortamda (uçak modu, bozuk yönlendirici,
    # portal ağı) Chromium ad çözümlemesi ~10 saniye sonra vazgeçiyor ve
    # kullanıcı O SÜRE boyunca boş beyaz ekrana bakıyor. Hata sayfası ancak
    # bundan sonra geliyordu.
    #
    # ÇÖZÜM: ana çerçeve gezinmesi başlarken ad ARKA PLANDA çözülür; süre
    # dolduğunda hâlâ çözülmemişse hata sayfası hemen gösterilir.
    #
    # GÜVENLİK (yanlış pozitif olmaması için):
    #   * İKİ FARKLI SÜRE vardır ve bu ölçümle belirlendi:
    #       - Ad çözüleMEDİyse 3.5 sn (ağ büyük ihtimalle yok).
    #       - Ad çözüldüyse 12 sn. Çünkü "ad çözüldü" tek başına ağın
    #         çalıştığı anlamına gelmiyor: glibc çözümlemeyi
    #         systemd-resolved'in D-Bus'ı üzerinden yapabilirken Chromium
    #         kendi çözümleyicisiyle (UDP) başarısız olabiliyor. Ölçüldü:
    #         bu durumda Chromium 2 × 10 sn bekleyip ancak sonra hata
    #         veriyordu.
    #   * Chromium'da loadProgress >= 70 "sunucu yanıt verdi, gövde
    #     yükleniyor" demektir (0 = başladı, 70 = commit, 100 = bitti).
    #     O seviyeye gelmek ağın çalıştığının kesin kanıtıdır ve bekçiyi
    #     hemen durdurur — YAVAŞ AMA ÇALIŞAN siteler yanlışlıkla hata
    #     sayfası görmez.
    #   * Sayfa bu sürede BAŞARIYLA yüklenirse zamanlayıcı durdurulur.
    #   * Yerel/özel ağ adresleri, kendi iç sayfalarımız ve hata sayfası
    #     hiç izlenmez.
    #   * VPN/Tor açıkken KAPALI kalır: ad çözümlemesi o zaman proxy'de
    #     yapılır, yerel çözümleme yanlışlıkla "ağ yok" der.
    #   * Geciken iş parçacığı sonucu GECELİR ve atılır (token eşleşmesi).

    def _nav_watch_start(self, url_str: str):
        """Ana çerçeve gezinmesini ağ yokluğuna karşı izlemeye başlat."""
        self._nav_watch_stop()
        page = self.web_page
        if page is None or not getattr(page, "nav_watch_enabled", False):
            return
        # nav_watch_enabled pencere ayarından gelir ve başka pencerede açılan
        # VPN'i bilmez; yerel DNS sorgusu gezilen siteyi sızdırırdı.
        if vpn_proxy_active():
            return
        try:
            url = QUrl(url_str)
            if (url.scheme() or "").lower() not in ("http", "https"):
                return
            if not url.host() or _is_local_or_private_target(url):
                return
            host = url.host().lower()
            port = url.port(443 if url.scheme() == "https" else 80)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return
        # Aynı host için çözümleme KISA SÜRE ÖNCE yapıldıysa tekrar
        # sorgulamaya gerek yok: ağ çalışıyor demektir.
        if time.monotonic() - self._dns_ok_time.get(host, 0.0) < 20.0:
            return
        token = "%s|%s" % (url_str, time.monotonic())
        self._nav_watch_token = token
        self._nav_watch_timer.start(self._NAV_WATCH_DEADLINE_MS)

        def worker():
            import socket
            ok = False
            try:
                socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
                ok = True
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                pass
            try:
                self._dns_resolved.emit(token, host, ok)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass          # sekme kapanmış

        try:
            import threading
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _nav_watch_stop(self):
        token = getattr(self, "_nav_watch_token", "")
        self._nav_watch_token = ""
        if token:
            try:
                self._nav_watch_timer.stop()
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass

    def _on_dns_resolved(self, token: str, host: str, ok: bool):
        """Arka plan ad çözümlemesi bitti."""
        if not ok:
            return
        self._dns_ok_time[host] = time.monotonic()
        if token and token == getattr(self, "_nav_watch_token", ""):
            # Ad çözüldü: kısa süreyi uzat ama Iptal etme. Ağın gerçekten
            # çalıştığının kanıtı sayfanın veri almaya başlamasıdır.
            self._nav_watch_timer.start(self._NAV_WATCH_DEADLINE_SLOW_MS)

    def _on_load_progress(self, value: int):
        """Chromium ilerleme değeri: >=70 sunucu yanıtı demektir."""
        if value >= self._NAV_WATCH_PROGRESS_OK:
            self._nav_watch_stop()

    def _on_nav_watch_timeout(self):
        """Süre doldu, hâlâ çözülmedi: ağ yok → beklemeden hata sayfası."""
        target = self._nav_watch_token.split("|", 1)[0]
        self._nav_watch_token = ""
        if not target:
            return
        if self.view is None or self.web_page is None:
            return
        # Sayfa bu arada BAŞARIYLA yüklendiyse müdahale etme.
        if not self._page_loading:
            return
        self._cancel_pending_error_page()
        self._pending_error_detail = None
        self._error_target = target
        # Kısa bekleme (normal yolun 400 ms'i yerine): gezinme hâlâ
        # yükleniyor, yani iptal edilmiş bir gezinme değil; ama yine de
        # az önce yerleşmiş başarılı bir yüklemeye kısa bir şans tanınır.
        self._error_timer.setInterval(150)
        self._error_timer.start()
        self._probe_failure_reason(target)

    def _show_pending_error_page(self):
        """Zamanlayıcı tetiklendi: biriken hata sayfasını göster."""
        target = self._error_target
        self._error_target = ""
        if target:
            self._show_error_page(target)
            # Kesin hata kodunu (DNS / bağlantı) ARKA PLANDA yokla; hata
            # sayfası bu arada genel metni gösterir, sonuç gelince güncellenir.
            self._probe_failure_reason(target)

    def _show_error_page(self, url_str: str, kind: str = "load",
                         code: str = ""):
        """gem://error sayfasını gösterir (tek giriş noktası)."""
        if self.view is None or self.web_page is None:
            return
        # Aynı adres için ikinci kez hata sayfası açılmaz: kullanıcı zaten
        # orada (araya girip geri dönmek isteyebilir), tekrar açmak geçmişi
        # silerdi.
        try:
            if (self._error_page_for == url_str and self._error_page_kind == kind
                    and self.view.url().toString().startswith(
                        "%s://error" % gem_internal_pages.SCHEME)):
                return
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        self._error_page_for = url_str
        self._error_page_kind = kind
        try:
            target = gem_internal_pages.error_url(url_str, kind, code)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return
        self._defer_load(target.toString())

    def _eligible_for_error_page(self, url_str: str) -> bool:
        """Bu adres için hata sayfası gösterilmeli mi?

    Gösterilmeyenler:
      * kendi iç sayfalarımız (gem://…, about:blank, data:, blob:,
        qrc:, view-source:) — kendi hatalarımızı hata sayfasıyla
        gizlemek, kullanıcıya "tarayıcı bozuldu" izlenimi verir.
      * ürettiğimiz geçici dosyalar (yeni sekme, PDF görüntüleyici).
      * dosya sistemindeki yerel dosyalar: ERR_FILE_NOT_FOUND bir ağ
        hatası değil; kullanıcı dosyayı taşımıştır, hata sayfası yerine
        dosya yolu bilgisi daha doğru olurdu ama mevcut davranışı da
        değiştirmiyoruz.
    """
        if not url_str or self.is_suspended:
            return False
        if _is_trusted_temp_file_url(url_str) or gem_internal_pages.is_internal_url(url_str):
            return False
        try:
            scheme = QUrl(url_str).scheme().lower()
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return False
        return scheme in ("http", "https")

    def _handle_load_failure(self):
        try:
            failed = self.web_page.url().toString()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        # Bu adres bizim yükselttiğimiz bir https adresi mi? Öyleyse
        # kullanıcı http'ye geri dönsün (HTTPS-Only "önce dene, olmazsa
        # uyar" davranışı) ve hata sayfası GÖSTERİLMESİN.
        original = ""
        try:
            original = self.web_page.take_https_upgrade(failed)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            original = ""
        if original:
            # Aynı yükseltme için loadFinished(False) birden fazla kez
            # gelirse geri düşüş YALNIZCA bir kez yapılır: aksi halde kullanıcı
            # aynı uyarı kartını ve aynı yeniden yüklemeyi defalarca görürdü.
            if failed in self._https_fallback_done:
                return
            self._https_fallback_done.add(failed)
            if len(self._https_fallback_done) > 64:
                self._https_fallback_done.clear()
            self.web_page.allow_http_for(original)
            callback = getattr(self.web_page, "https_upgrade_failed", None)
            if callable(callback):
                try:
                    callback(original, failed)
                except Exception:
                    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                    pass
            # Geciktirilerek yüklenir (bkz. _defer_load: loadFinished yuvası
            # içinden setUrl() süreci düşürüyor).
            self._defer_load(original)
            return
        if not self._eligible_for_error_page(failed):
            return
        self._cancel_pending_error_page()
        self._pending_error_detail = None
        self._error_target = failed
        self._error_timer.setInterval(400)      # normal yol: iptal yarışına karşı
        self._error_timer.start()

    # ---------------- hata teşhisi (paket seviyesi) ----------------
    # NEDEN: PyQt6 QWebEnginePage ağ hata KODUNU vermez (loadFinished
    # yalnız True/False). Kullanıcı "ERR_NAME_NOT_RESOLVED" yerine
    # genel bir metin görüyordu. Burada hata anında DNS çözümlemesi ve
    # kısa bir TCP bağlantısı denenir; sonuç hata sayfasına geri gönderilir.
    #
    # GÜVENLİK/DAYANIKLILIK: iş ARKA PLAN iş parçacığında yapılır
    # (getaddrconnect saniyeler sürebilir ve donmuş bir arayüz bırakırdı),
    # iş parçacığı daemon'dur ve sekme kapanırsa sonuç sessizce düşer.

    _PROBE_CONNECT_TIMEOUT = 2.5

    def _probe_failure_reason(self, url_str: str):
        # Yoklama siteye DOĞRUDAN bağlanır; VPN açıkken gerçek IP'yi ve DNS
        # sorgusunu sızdırırdı.
        if vpn_proxy_active():
            return
        try:
            url = QUrl(url_str)
            host = url.host() or ""
            if not host:
                return
            port = url.port(url.scheme() == "https" and 443 or 80)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return
        # Aynı host için kısa süre içinde ikinci yoklama yapılmaz: çevrimdışı
        # kullanıcı birden çok sekme açtığında her hata için DNS sorgusu
        # tekrarlanmasın (ağ yoksa bu sorgular saniyeler sürebilir).
        stamp = time.monotonic()
        if stamp - self._last_probe_host_time.get(host, 0.0) < 15.0:
            return
        self._last_probe_host_time[host] = stamp
        probe_token = url_str

        def worker():
            import socket
            code = hint = ""
            try:
                infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
            except socket.gaierror:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                code, hint = "ERR_NAME_NOT_RESOLVED", "dns"
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                return
            if not code:
                # DNS çözüldü: bağlantı kurulamadı mı, reddedildi mi?
                last = None
                for family, socktype, proto, _canon, addr in (infos or [])[:2]:
                    sock = None
                    try:
                        sock = socket.socket(family, socktype, proto)
                        sock.settimeout(self._PROBE_CONNECT_TIMEOUT)
                        sock.connect(addr)
                        code, hint = "ERR_CONNECTION_FAILED", "conn"
                        break
                    except Exception as exc:      # noqa: BLE001
                        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                        last = exc
                    finally:
                        if sock is not None:
                            try:
                                sock.close()
                            except Exception:
                                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                                pass
                else:
                    err = str(last or "")
                    if "refused" in err.lower():
                        code, hint = "ERR_CONNECTION_REFUSED", "conn"
                    elif "timed out" in err.lower():
                        code, hint = "ERR_CONNECTION_TIMED_OUT", "conn"
            if not code:
                return
            # Arayüz iş parçacığına dönüş: sinyal otomatik kuyruklanır.
            try:
                self._failure_probed.emit(probe_token, code, hint)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass  # sekme kapanmış

        try:
            import threading
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _apply_failure_reason(self, url_str: str, code: str, hint: str):
        """Yoklama sonucunu HESAPLA ve yaz.

        Sonuç önce `_pending_error_detail` olarak saklanır, sonra yazılır:
        yoklama hata sayfası yüklenmeden bitmiş olabilir (yerel hata
        durumunda çok hızlıdır) ve betikler henüz tanımlı değilken
        çağırmak sessizce hiçbir iş yapmıyordu. Yazma denemesi
        `_flush_pending_failure_reason` içinde yapılır.
        """
        if self.view is None or self.web_page is None:
            return
        self._pending_error_detail = (url_str, code, hint)
        self._flush_pending_failure_reason()

    def _flush_pending_failure_reason(self):
        """Bekleyen teşdişi, hata sayfası hazırsa sayfaya yaz.

        Yalnız hâlâ AYNI hata sayfası açıkken yazılır: kullanıcı bu arada
        başka bir adrese geçtiyse sonuç eski sayfaya gider.
        """
        pending = self._pending_error_detail
        if not pending or self.view is None or self.web_page is None:
            return
        if not self._error_page_ready:
            return  # sayfa hâlâ hazır değil; sonraki loadFinished'te denenir
        url_str, code, hint = pending
        try:
            current = self.view.url().toString()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if not current.startswith("%s://error" % gem_internal_pages.SCHEME) \
                or self._error_url_of_page(current) != url_str:
            self._pending_error_detail = None
            return
        self._pending_error_detail = None
        try:
            self.web_page.runJavaScript(
                "window.__gemErrorDetail(%s, %s);"
                % (json.dumps(code), json.dumps(hint)))
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def session_url(self) -> str:
        """Oturuma yazılacak adres.

        Hata sayfasındaki sekme için açılamayan ASIL adres döner: internet
        ya da VPN yokken yapılan kayıt sekmeleri kaybettirmesin."""
        if self.is_suspended:
            url = self.saved_url.toString()
        elif self.view is not None:
            url = self.view.url().toString() or self.initial_url.toString()
        else:
            return ""
        if url.startswith("%s://error" % gem_internal_pages.SCHEME):
            return self._error_url_of_page(url)
        return url

    def retry_failed_load(self) -> None:
        """Sekme bir yükleme hatası sayfasındaysa asıl adresi yeniden dener."""
        if self.view is None:
            return
        if self._error_timer.isActive() and self._error_target:
            # Hata sayfası henüz gösterilmedi (400 ms'lik bekleme).
            self._cancel_pending_error_page()
            self._defer_load(self._error_target)
            return
        if self._error_page_kind != "load":
            return
        current = self.view.url().toString()
        if current.startswith("%s://error" % gem_internal_pages.SCHEME):
            self._defer_load(self._error_url_of_page(current))

    @staticmethod
    def _error_url_of_page(page_url: str) -> str:
        """gem://error adresinden hata sayfasının taşıdığı hedef adres.

        DİKKAT: PyQt6'da QUrlQuery.queryItemValue'in İKİNCİ parametresi
        "varsayılan değer" DEĞİL, biçimlendirme seçeneğidir. Metin olarak
        verilen varsayılan ("") TypeError verir ve yol (bloğu içinde
        yutularak) boş dize dönerdi.
        """
        try:
            from PyQt6.QtCore import QUrlQuery
            return QUrlQuery(QUrl(page_url)).queryItemValue(
                "u", QUrl.ComponentFormattingOption.FullyDecoded)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return ""

    def _on_render_process_terminated(self, domain, code):
        """Sekmenin render süreci çöktü ("Eyvah!" sayfası).

        QtWebEngine bu sinyalde belleği serbest bırakır; aynı sayfayı
        yeniden yüklemek çoğu durumda sekmeyi ayağa kaldırır. Kendi
        iç sayfalarımız çökerse (gem://…, yeni sekme dosyası) hata
        sayfası gösterilmez: kullanıcı zaten içerdiği bir sayfadaydı ve
        sessizce yeniden yüklenmesi daha doğrudur.
        """
        try:
            current = self.view.url().toString() if self.view is not None else ""
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        self._cancel_pending_error_page()
        if not self._eligible_for_error_page(current):
            # Kendi iç sayfamız çöktü: sessizce yeniden yükle (geciktirerek,
            # bkz. _defer_load).
            QTimer.singleShot(0, lambda: self._reload_now())
            return
        self._show_error_page(current, kind="crash",
                              code="RENDERER_CRASHED")

    def _reload_now(self):
        if self.view is None:
            return
        try:
            self.view.reload()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _on_https_upgrade_failed(self, http_url: str, https_url: str):
        """HTTPS-Only geri dönüşü: kullanıcıya şifresiz bağlantı uyarısı."""
        self.https_fallback.emit(http_url)

    @staticmethod
    def _pixmap_has_content(pixmap: QPixmap) -> bool:
        """Grab sonucu gerçek sayfa içeriği mi, yoksa düz tek renk (gri/siyah
        boşluk) mu? Gizlenmekte olan bir QWebEngineView'in grab()'ı bazen
        yalnızca sayfa arka plan rengini üretir; böyle 'boş' görüntülerin
        ÖNCEKİ geçerli küçük resmin üzerine yazılıp hover önizlemesini
        griye bozmasını engellemek için küçültülmüş kopyada renk
        çeşitliliği aranır."""
        if pixmap is None or pixmap.isNull() or pixmap.width() < 2 or pixmap.height() < 2:
            return False
        small = pixmap.scaled(24, 24, Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.FastTransformation)
        image = small.toImage()
        if image.isNull():
            return False
        first = image.pixelColor(0, 0)
        first_rgb = first.rgb() & 0xFFFFFF
        # Alfa < >%95 opak olmayan tek örnek: tamamen şeffaf da "boş" sayılır.
        if first.alpha() < 243:
            return False
        for y in range(image.height()):
            for x in range(image.width()):
                c = image.pixelColor(x, y)
                if (c.rgb() & 0xFFFFFF) != first_rgb:
                    return True
        return False

    def _capture_thumbnail(self, just_hidden: bool = False):
        """Sekmenin ekrandaki son karesini `_thumbnail` olarak sakla.

        `just_hidden=True` yalnız hideEvent'ten gelir: widget az önce
        görünürdü ama Qt, hideEvent'i teslim ederken görünürlüğü HEMEN
        kaldırdığı için `isVisible()` her zaman False döner.

        GÖRÜNÜRLÜK KURALI (önemli): QWebEngineView üzerinde `grab()` YALNIZCA
        widget gerçekten görünürken güvenlidir. Gizli bir web view'a grab()
        yapmak (a) zaten boş/siyah bir görüntü döndürür — aşağıdaki
        `_pixmap_has_content` onu eler — ve (b) Qt tarafında geçici bir
        renderer karesi için ASILI geri çağrı bırakır. Bu asılı çağrı
        uygulama normal çalışırken görünmez; süreç KAPANIRKEN, yorumlayıcı
        yok edilirken kullanıma-göre-dokunma ile segfault verir.

        Ölçüm (offscreen, pencere hiç gösterilmemiş, bir sekme arka planda
        uyutuluyor): görünürlük kontrolü atlanırken 16 koşudan 6-9'u
        çöktü; aşağıdaki kontrol açıkken 0/16.

        Bu yüzden `force` bayrağı kaldırıldı: "zorla" demek, görünmeyen bir
        web view'dan geçersiz kare almaktan ibaretti."""
        if self.is_suspended or self.view is None:
            return

        visible = self.isVisible()
        if not visible and just_hidden:
            # Widget az önce ekrandaydı; üst pencere hâlâ görünür mü?
            win = self.window()
            visible = win is not None and win.isVisible()
        if not visible:
            return

        try:
            pixmap = self.view.grab()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if self._pixmap_has_content(pixmap):
            # İçerik doğrulaması tam boy grab üzerinde yapılır; saklanan
            # kopya önizleme boyutunda (cover-scaled) tutulur — hover
            # popup'ı zaten bunu 220x124'e ölçekleyip kırparak gösteriyor.
            # NOT: sabitler modül düzeyindedir; self. ile erişilemez.
            self._thumbnail = pixmap.scaled(
                _THUMB_STORE_W, _THUMB_STORE_H,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )

# Kullanıcı sekme değiştirdiğinde, sekme arka plana atılmadan hemen ÖNCE son görüntüyü yakala
    def hideEvent(self, event):
        self._capture_thumbnail(just_hidden=True)
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        # Sekme görünür hale geldikten kısa süre sonra (sayfa compositing'i
        # hazır olunca) güncel görüntüyü yakala. hideEvent'teki grab bazen
        # düz renk döndürebildiğinden, görünür durumdayken yapılan bu
        # yakalama önizlemelerin güvenilir kaynağıdır.
        QTimer.singleShot(600, self._capture_thumbnail)

    def get_thumbnail(self) -> QPixmap:
        """Returns the last successfully captured screenshot of this tab's
        page, or None if the tab hasn't finished loading a page yet."""
        return self._thumbnail

    def is_page_loading(self) -> bool:
        return self._page_loading

    def _is_pdf_viewer_page(self) -> bool:
        """Bu sekme dahili PDF görüntüleyici sayfasını mı gösteriyor?"""
        if self.view is None:
            return False
        try:
            return pdf_viewer.is_viewer_url(self.view.url())
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return False  # sekme kapanmış olabilir

    # PDF görüntüleyicinin kendi zoom butonları. Tıklatmak, sayfanın kendi
    # `scale` değişkenini değiştirir: YALNIZCA canvas'lar yeniden ölçeklenir,
    # araç çubuğu (position:fixed) ve sayfa numarası etiketleri olduğu gibi
    # kalır. Gerçek tarayıcılarda PDF görüntüleyicinin araç çubuğu native
    # bir arayüz olduğu için küçülmez; burada aynı görünüm bu yolla elde
    # ediliyor. Ölçülen zoom sınırları (pdf_viewer.py): 0.25 – 4.0.
    # Ctrl+0 için "Sığdır" (fit) butonu tetiklenir: görüntüleyicide 1.0
    # ölçeğinin karşılığı, içeriğin pencere genişliğine sığdırılmasıdır.
    _PDF_VIEWER_ZOOM_JS = {
        "in": "document.getElementById('zoomin')?.click()",
        "out": "document.getElementById('zoomout')?.click()",
        "reset": "document.getElementById('fit')?.click()",
    }

    def _zoom_pdf_viewer(self, which: str) -> bool:
        """PDF görüntüleyici sayfasındaysa zoom'u sayfanın kendi
        mekanizmasına yönlendirir; True dönerse ele alınmıştır.

        setZoomFactor BURAYA ÇAĞRILMAZ: araç çubuğu da aynı sayfanın bir
        <div>'i olduğu için Chromium'un sayfa zoom'u onu da ölçeklerdi."""
        js = self._PDF_VIEWER_ZOOM_JS.get(which)
        if js is None or self.web_page is None:
            return False
        if not self._is_pdf_viewer_page():
            return False
        try:
            self.web_page.runJavaScript(js)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return False
        # Sayfa zoom'u değişmediği için zoom_factor da DEĞİŞMEZ: ne
        # zoom_changed yayınlanır (site bazlı zoom kaydı tetiklenmez — zaten
        # file:// için kayıt yapılmıyor) ne de sekmenin gerçek zoom'u kaybolur.
        return True

    def zoom_in(self):
        if self._zoom_pdf_viewer("in"):
            return
        self._set_zoom(self.zoom_factor + ZOOM_STEP)

    def zoom_out(self):
        if self._zoom_pdf_viewer("out"):
            return
        self._set_zoom(self.zoom_factor - ZOOM_STEP)

    def zoom_reset(self):
        if self._zoom_pdf_viewer("reset"):
            return
        self._set_zoom(1.0)

    def _set_zoom(self, factor: float, notify: bool = True):
        """notify=False: kayıtlı site zoom'u uygulanırken (geri yazma döngüsü
        ve gereksiz disk yazımı olmasın)."""
        factor = max(ZOOM_MIN, min(ZOOM_MAX, round(factor, 2)))
        self.zoom_factor = factor
        if self.view is not None:
            self.view.setZoomFactor(factor)
        if notify:
            self.zoom_changed.emit(factor)

    @staticmethod
    def _origin_str(origin: QUrl) -> str:
        """İzin kartlarında gösterilecek ve karşılaştırılacak origin:
        şema + host + port. host boşsa ham URL'ye düşülür."""
        port = origin.port(-1)
        host = (origin.host() or "").lower()
        if not host:
            return origin.toString()
        return f"{origin.scheme().lower()}://{host}" + (f":{port}" if port != -1 else "")

    @staticmethod
    def _permission_key(origin: QUrl, feature) -> str:
        """Karar anahtarı: şema+host+port ve özellik adı. Şema dahil: http
        kaynağının https kararını devralmaması için."""
        port = origin.port(-1)
        o = f"{origin.scheme().lower()}://{origin.host().lower()}" + (f":{port}" if port != -1 else "")
        return f"{o}|{getattr(feature, 'name', str(feature))}"

    @staticmethod
    def _permission_rememberable(origin: QUrl, feature) -> bool:
        # Ekran paylaşımı her seferinde sorulur (Chrome da hatırlamaz);
        # yalnızca güvenli kaynaklar için karar saklanır.
        if getattr(feature, "name", "") in _NO_REMEMBER_FEATURES:
            return False
        return origin.scheme().lower() == "https" or origin.host().lower() in ("localhost", "127.0.0.1")

    def _handle_permission_request(self, origin: QUrl, feature):
        # Kullanıcıya gösterilen metin VE bayat-kart kontrolü artık
        # yalnız host'a değil TAM ORIGIN'e (şema + host + port) dayanıyor.
        # Aksi halde http://bank.com ya da https://bank.com:8443, gerçek
        # https://bank.com ile AYNI "bank.com" metnini gösterip izni alabiliyor.
        origin_str = self._origin_str(origin)
        if getattr(feature, "name", "") in _NO_REMEMBER_FEATURES:
            approved, self._approved_share_origin = self._approved_share_origin, ""
            if approved == origin_str and self.web_page is not None:
                # Kullanıcı az önce paylaşacağı ekranı seçti; ikinci kez sorma.
                self.web_page.setFeaturePermission(
                    origin, feature, QWebEnginePage.PermissionPolicy.PermissionGrantedByUser)
                return
        main_window = self.window()
        incognito = bool(getattr(main_window, "is_incognito", False))
        rememberable = (not incognito) and self._permission_rememberable(origin, feature)
        # "Bu site için hatırla" ile kaydedilmiş karar varsa sormadan uygula.
        saved_settings = getattr(main_window, "settings", None)
        if rememberable and saved_settings is not None and self.web_page is not None:
            saved = (saved_settings.current.get("origin_permissions") or {}).get(
                self._permission_key(origin, feature))
            if saved in ("granted", "denied"):
                self.web_page.setFeaturePermission(
                    origin, feature,
                    QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
                    if saved == "granted" else
                    QWebEnginePage.PermissionPolicy.PermissionDeniedByUser)
                return
        # Chrome tarzı konum: kart, ana pencere içine yerleşen CHILD
        # OVERLAY olarak adres çubuğunun hemen altında, sol kilit
        # simgesinin hizasında açılır (Wayland dahil konum garantili).
        anchor = getattr(main_window, "url_bar", None)
        main_settings = getattr(main_window, "settings", None)
        accent = gem_theme.get_accent_color(getattr(main_settings, "current", None)) if main_settings else None
        popup = PermissionPopup(origin_str, feature, lang=self.lang, parent=main_window, accent=accent,
                                remember=rememberable)
        # decided → kararı uygula + listeyi güncelle (popup deleteLater
        # edilir; referansı listede kalmışsa silinmiş nesneye erişim çökerdi)
        popup.decided.connect(
            lambda granted, p=popup, o=origin, f=feature:
            self._on_permission_completed(p, o, f, granted))
        self._active_permission_popups.append(popup)
        popup.show_at(anchor)
        # NOT: odak çalmaz — kullanıcı arkadaki sayfada yazmaya/tıklamaya
        # devam edebilir (non-modal child overlay).

    def _on_desktop_media_requested(self, request):
        origin = self._origin_str(self.web_page.url())
        self._approved_share_origin = ""
        apply_choice = gem_screen_share.choose_source(request, self.window(), origin, self.lang)
        if apply_choice is not None:
            self._approved_share_origin = origin
            gem_screen_share.allow_capture(self.web_page)
            apply_choice()

    def _on_web_auth_requested(self, request):
        from gem_browser.passkeys import WebAuthPrompt
        self._cancel_web_auth()
        self._web_auth_prompt = WebAuthPrompt(request, self.window(), self.lang)

    def _cancel_web_auth(self):
        prompt, self._web_auth_prompt = self._web_auth_prompt, None
        if prompt is not None:
            prompt.cancel()

    def _on_permission_completed(self, popup, origin: QUrl, feature, granted: bool):
        if popup in self._active_permission_popups:
            self._active_permission_popups.remove(popup)
        # "Bu site için hatırla": yalnızca kullanıcı Allow/Deny'a BASTIYSA
        # kaydet (gezinti/suspend yüzünden otomatik reddedilen kartlar
        # kalıcı "reddedildi" kararı bırakmasın).
        try:
            chk = getattr(popup, "remember_chk", None)
            main_window = self.window()
            main_settings = getattr(main_window, "settings", None)
            if (chk is not None and chk.isChecked()
                    and getattr(popup, "user_decided", False)
                    and main_settings is not None
                    and not getattr(main_window, "is_incognito", False)):
                perms = main_settings.current.setdefault("origin_permissions", {})
                perms[self._permission_key(origin, feature)] = "granted" if granted else "denied"
                main_settings.save()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        policy = (
            QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
            if granted else
            QWebEnginePage.PermissionPolicy.PermissionDeniedByUser
        )
        if self.web_page is not None:
            self.web_page.setFeaturePermission(origin, feature, policy)

    def _dismiss_stale_permission_popups(self, url: QUrl):
        """Sekme başka bir origin'e gezinirse bekleyen izin kartlarını
        otomatik reddet (Chrome davranışı: gezinme isteği düşer).

        ÖNEMLİ: karşılaştırma TAM ORIGIN üzerinden yapılır (şema+host+port).
        Yalnız host'a bakıldığında https sayfasından http'ye (ya da farklı
        portlu bir adrese) geçişte kart bayat sayılıp kapanmıyor ve kullanıcı
        yanlış kaynağa izin verebiliyordu."""
        target = self._origin_str(url)
        for popup in list(self._active_permission_popups):
            if getattr(popup, "origin_host", "") and popup.origin_host != target:
                popup.reject()

    def _close_all_permission_popups(self):
        self._cancel_web_auth()
        for popup in list(self._active_permission_popups):
            popup.reject()

    def show_find_bar(self):
        self._style_find_bar()
        self._position_find_bar()
        self.find_bar.show()
        self.find_bar.raise_()
        self.find_input.setFocus()
        self.find_input.selectAll()
        # Find bar açıkken, bulunduğu widget hiyerarşisi dışında herhangi bir
        # widget'a odak geçerse (kullanıcı sayfaya veya başka bir yere
        # tıklarsa) bar'ı otomatik kapatmak için uygulama genelindeki odak
        # değişikliklerini dinliyoruz.
        app = QApplication.instance()
        if app is not None and not self._find_focus_connected:
            app.focusChanged.connect(self._on_app_focus_changed)
            self._find_focus_connected = True

    def hide_find_bar(self):
        self.find_bar.hide()
        self.find_count_label.setText("")
        if self.view: self.view.page().findText("")
        app = QApplication.instance()
        if app is not None and self._find_focus_connected:
            # PyQt disconnect yalnızca EŞLEŞEN tek bağlantıyı söker; show_find_bar
            # her seferinde yeni bağlantı eklendiği için sayaç şart.
            try:
                app.focusChanged.disconnect(self._on_app_focus_changed)
            except (TypeError, RuntimeError):
                log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
            self._find_focus_connected = False

    def _disconnect_find_focus(self):
        """Sekme askıya alınırken/ kapanırken/ temizlenirken bağlantıyı
        KESİN kopar. Aksi halde QApplication.focusChanged, silinmiş bir
        BrowserTab'in bound method'unu tutmaya devam eder (sekme hiç GC
        olmaz) ve sonraki odak değişiminde RuntimeError -> qFatal üretir."""
        app = QApplication.instance()
        if app is not None and self._find_focus_connected:
            try:
                app.focusChanged.disconnect(self._on_app_focus_changed)
            except (TypeError, RuntimeError):
                log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
            self._find_focus_connected = False

    def _on_app_focus_changed(self, old, new):
        # Yeni odaklanan widget find_bar'ın kendisi ya da bir çocuğu değilse
        # (örn. web sayfasına, adres çubuğuna vb. tıklandıysa) find_bar'ı kapat.
        if not self.find_bar.isVisible():
            return
        if new is not None and (new is self.find_bar or self.find_bar.isAncestorOf(new)):
            return
        self.hide_find_bar()

    def eventFilter(self, obj, event):
        if obj is self.find_input and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.hide_find_bar()
                return True
        # Video tam ekranındayken ESC (diğer tarayıcılardaki gibi):
        # 1) Sayfanın fullscreen durumu JS exitFullscreen() ile düzgün
        #    sıfırlanır (triggerAction yerine JS tercih edildi: native
        #    aksiyon, sayfa tam ekranda değilken bazı Qt sürümlerinde
        #    kararsız davranıyor).
        # 2) Düzen hemen normale döner (sinyal beklemeden; sayfa çıkışı
        #    fullScreenRequested(toggleOff) sinyali üretirse işleyici
        #    korumalı/no-op olur).
        # ÖNEMLİ: getattr ile eriş — bu filtre _build_find_bar sırasında
        # find_input'a da takılıdır ve o anda self.view HENÜZ yoktur;
        # doğrudan self.view erişimi AttributeError -> PyQt qFatal/abort
        # ile süreci çökertirdi.
        if (obj is getattr(self, "view", None)
                and getattr(self, "_is_fullscreen_view", False)
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            try:
                self.web_page.runJavaScript(
                    "if(document.fullscreenElement){document.exitFullscreen();}")
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
            self._exit_view_fullscreen()
            return True
        return super().eventFilter(obj, event)

    def _do_find(self, text):
        if not self.view:
            return
        if not text:
            self.find_count_label.setText("")
            self.view.page().findText("")
            return
        self.view.page().findText(text, resultCallback=self._on_find_result)

    def _do_find_next(self):
        text = self.find_input.text()
        if self.view and text:
            self.view.page().findText(text, resultCallback=self._on_find_result)

    def _do_find_prev(self):
        text = self.find_input.text()
        if self.view and text:
            self.view.page().findText(
                text, QWebEnginePage.FindFlag.FindBackward, resultCallback=self._on_find_result
            )

    def _on_find_result(self, result):
        # QWebEngineFindTextResult: Qt >= 5.14. Chrome/Zen'deki "3/17" tarzı
        # göstergeyi burada üretiyoruz.
        try:
            total = result.numberOfMatches()
            active = result.activeMatch()
        except AttributeError:
            log.debug("AttributeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if not self.find_input.text():
            self.find_count_label.setText("")
        elif total == 0:
            self.find_count_label.setText("0/0")
        else:
            self.find_count_label.setText(f"{active}/{total}")

    def suspend(self):
        if self.is_suspended or not self.view: return
        # EN ÖNCE sayfa->sekme bağlantılarını kes. deleteLater() ertelenmiş
        # olduğu için sayfa nesnesi bir sonraki olay döngüsü turunun sonuna
        # kadar yaşar; bu turda kuyrukta bekleyen sinyaller (loadStarted,
        # loadProgress, titleChanged…) teslim edilir ve self.view artık
        # None olduğu için slot'lar AttributeError fırlatır. PyQt6 bunu
        # yakalanmamış istisna sayıp qFatal() çağırır → süreç çöker.
        # (bkz. _disconnect_page)
        self._disconnect_page()
        # find bar'ın app-seviyesi odak dinleyicisi askıya alınan sekmeye
        # bağlı kalmasın (cleanup() da yapıyor, ama askıya alma view'i
        # yok etmeden önce burada koparmak daha doğru).
        self._disconnect_find_focus()
        # Video tam ekranındaysa önce normale dön: view bağımsız bir tam
        # ekran pencere iken uyutulursa pencere yüzen boş bir tam ekran
        # olarak kalırdı.
        if getattr(self, "_is_fullscreen_view", False):
            self._exit_view_fullscreen()
        # Geliştirici araçları view'e bağlı; sayfa yok edilmeden kapat.
        self.close_devtools()
        self._close_all_permission_popups()
        # ÖNEMLİ: burada _capture_thumbnail() ÇAĞRILMAZ. suspend() yalnız
        # ARKA PLAN sekmelerine uygulanır (_auto_suspend_tab ve
        # _enforce_max_live_tabs ikisi de current_tab()'ı dışlar), yani
        # view'in widget'ı her zaman gizlidir. Gizli bir QWebEngineView'a
        # grab() yapmak geçersiz bir kare üretir (blok önizlemeyi bozar) ve
        # renderer'da asılı bir geri çağrı bırakıp süreç kapanırken
        # segfault'a yol açar (bkz. _capture_thumbnail'ın görünürlük
        # kuralı). Sekmenin geçerli önizlemesi zaten showEvent/hideEvent
        # tarafından daha önce yakalanmıştır.
        self.saved_url = self.view.url()
        self.layout.removeWidget(self.view)
        # ÖNEMLİ: page'i view'den ÖNCE ayır ve ikisini AYRI ayrı yok et.
        # Bu, sekme KAPANIRKEN kullanılan cleanup() yolunun birebir aynısı
        # (bkz. cleanup(): web_page.deleteLater() + view.setPage(None) +
        # view.deleteLater()).
        #
        # Neden: web_page, QObject hiyerarşisinde view'in ÇOCUĞUDUR. Sadece
        # `view.deleteLater()` çağrılırsa sayfa, view'in yıkıcısı içinde
        # örtük olarak silinir — QWebEngineView'in kendi sayfa işaretçisi
        # ve QtWebEngine'in iç muhasebesi hâlâ o nesneyi gösterirken
        # kullanıma erişiliyor. Sonuç kullanıma-göre-dokunma (use-after-
        # free) ve bunun görüldüğü yer Python çökmüyor: süreç, uygulama
        # normal şekilde çalışırken KAPANIRKEN, yorumlayıcı yok edilirken
        # segfault veriyordu. Ölçüm: yalnızca uyutulan sekme olan koşularda
        # 62 koşudan 8'i çöktü (aynı senaryo uyutma olmadan 0/62).
        #
        # `setPage(None)` çağrısı view'in sayfa işaretçisini düşürür;
        # `deleteLater()` iki nesneyi de olay döngüsünde, artık birbirine
        # referans vermeyen halde yok eder.
        self.view.setPage(None)
        if self.web_page is not None:
            self.web_page.deleteLater()
        self.view.deleteLater()
        self.view = None
        # Python tarafındaki referanslar da düşürülmeli: aksi halde elimizde
        # "zombi" nesne kalır — kodda dolu (not None) görünür ama altındaki
        # C++ nesnesi ölmüştür. Bu, cleanup() içindeki "if self.web_page is
        # not None" kontrolünü yanıltıp uyuyan bir sekme kapatıldığında
        # silinmiş bir nesne üzerinde .setUrl() çağrılmasına yol açıyordu.
        self.web_page = None

        self.suspend_widget = QWidget(self)
        s_layout = QVBoxLayout(self.suspend_widget)
        msg = _t("browser_tab.this_tab_is_sleeping_to_save_ram_click_any", self.lang)
        lbl = QLabel(msg)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #8c8c90; font-size: 14px;")
        s_layout.addWidget(lbl)
        
        self.layout.addWidget(self.suspend_widget)
        self.is_suspended = True

    def restore(self):
        if not self.is_suspended: return
        self.layout.removeWidget(self.suspend_widget)
        self.suspend_widget.deleteLater()
        self.suspend_widget = None
        # _create_web_view() initial_url'i yükler; initial_url'i kayıtlı
        # adrese çevirmeden eski "restore sonrası setUrl" yaklaşımı, önce
        # orijinal yeni-sekme sayfasını sonra hedefi YÜKLEYECEĞİ için uyuyan
        # sekmelerde çifte yükleme/yeni-sekme sayfasının yanıp sönmesine yol
        # açıyordu. Tek yükleme: initial_url'i baştan doğru ver.
        self.initial_url = QUrl(getattr(self, "saved_url", self.initial_url))
        self._create_web_view()
        self.is_suspended = False

    def _on_url_changed_for_viewer_ownership(self, url: QUrl):
        """Bu sekmenin hangi PDF.js görüntüleyici dosyasını GÖSTERDİĞİNİ
        takip eder.

        Neden önemli: pdf_viewer._cleanup_old, "bir sekmede açık olan"
        dosyaları silmez. O liste daha önce build_viewer_url İÇİNDE, yani
        dosya OLUŞTURULURKEN dolduruluyordu; yani "şu an kullanımda"
        anlamına gelmiyor, "bu süreçte üretilmiş son 40 sayfa" anlamına
        geliyordu. 40 x 200 MB = 8 GB'a kadar indirilmiş PDF birikimi
        hiçbir zaman temizlenemiyordu.

        Doğrusu: koruma listesi gerçekten EKRANDA olan dosyaları tutmalı.
        Sekme bir görüntüleyiciye girince korunur, başka yere çıkınca
        veya sekme kapanınca serbest kalır."""
        try:
            url = url if isinstance(url, QUrl) else QUrl(str(url or ""))
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            url = QUrl("")
        owned = getattr(self, "_owned_viewer_file", None)
        if url is not None and pdf_viewer.is_viewer_url(url):
            try:
                path = url.toLocalFile()
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                path = ""
            if path and owned != path:
                if owned:
                    pdf_viewer.unmark_viewer_file(owned)
                pdf_viewer.mark_viewer_file(path)
                self._owned_viewer_file = path
        elif owned:
            pdf_viewer.unmark_viewer_file(owned)
            self._owned_viewer_file = None

    def cleanup(self):
        self._close_all_permission_popups()
        self._disconnect_find_focus()
        # Kapanan sekmenin sayfası da bir olay döngüsü turunun sonuna kadar
        # yaşar; o turda kuyruktaki sinyalleri alan slot'lar artık None'a
        # düşmüş alanlara (self.view) dokunup AttributeError fırlatır ve
        # PyQt6 bunu qFatal ile süreç çökmesine çevirir. Suspend ile aynı
        # önlem (bkz. _disconnect_page).
        self._disconnect_page()
        owned = getattr(self, "_owned_viewer_file", None)
        if owned:
            pdf_viewer.unmark_viewer_file(owned)
            self._owned_viewer_file = None
        self.close_devtools()
        if self.web_page is not None:
            self.web_page.setUrl(QUrl("about:blank")) 
            self.web_page.deleteLater()
            self.web_page = None
        if self.view is not None:
            self.view.setPage(None)
            self.view.deleteLater()
            self.view = None
