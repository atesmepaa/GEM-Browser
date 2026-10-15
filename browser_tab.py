import base64
import json
import os
import secrets
import tempfile
import time
from urllib.parse import unquote

from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QHBoxLayout, QPushButton, QLineEdit, QDialog, QGraphicsDropShadowEffect, QApplication, QMenu
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineScript, QWebEngineSettings
from PyQt6.QtCore import QUrl, pyqtSignal, Qt, QTimer, QEvent, QThread
from PyQt6.QtGui import QIcon, QPixmap, QColor, QImage, QGuiApplication

from gem_browser.permissions import PermissionPopup
from gem_browser import theme as gem_theme
from gem_browser import pdf_viewer
from gem_browser import internal_pages as gem_internal_pages
from gem_browser import downloads as gem_downloads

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
    # gem:// iç sayfaları
    "cancel",
    # gem://settings
    "save_settings", "pick_background", "clear_data", "set_default_browser",
    # gem://downloads
    "toggle_download", "cancel_download", "open_path", "show_in_folder",
    "clear_downloads",
    # gem://history
    "open_url", "clear_history",
    # gem://passwords
    "unlock_vault", "add_password", "delete_password", "reveal_password",
    "change_password", "import_passwords_csv", "export_passwords_csv",
})


def _is_trusted_temp_file_url(url_str: str) -> bool:
    """Verilen URL, sistem geçici dizininde (tempfile.gettempdir()) bizim
    ürettiğimiz yeni sekme veya PDF görüntüleyici dosyalarından biri mi?

    DİKKAT: bu dosya adlarına dayalı güven, dosyanın İÇERİĞİNİ doğrulamaz.
    Güvenilir kabul edilen bir dosya, tam gemaction yetkisi kazanır
    (parola kasasını dışa aktarma, tarama verilerini silme...). Bu yüzden
    kabul dizini mümkün olduğunca dar tutulur: tempfile.gettempdir()
    (/tmp, 1777) BİLEREK kabul EDİLMEZ — oraya yazılmış
    "gem_browser_new_tab_evil.html" adlı bir dosya, gem// yönlendirmesi
    olmadan tam yetki kazanırdı. Yalnızca new_tab._temp_dir() ve
    pdf_viewer._temp_dir() gibi 0700'lik özel dizinler tanınır; her iki
    üretici de dosyayı yazmadan ÖNCE bu dizinleri oluşturur."""
    if not url_str:
        return False
    try:
        u = QUrl(url_str)
    except Exception:
        return False
    if u.scheme().lower() != "file":
        return False
    try:
        local_raw = u.toLocalFile() or unquote(u.path())
        path = os.path.realpath(local_raw)
    except Exception:
        return False

    from gem_browser import new_tab as _nt, pdf_viewer as _pv
    allowed_roots = []
    for provider in (_nt, _pv):
        getter = getattr(provider, "_temp_dir", None)
        if callable(getter):
            try:
                allowed_roots.append(os.path.realpath(getter()))
            except Exception:
                pass

    inside = False
    for root in allowed_roots:
        if path == root or path.startswith(root + os.sep):
            inside = True
            break
    if not inside:
        return False
    name = os.path.basename(path)
    return name.startswith("gem_browser_new_tab") or name.startswith("gem_pdf_viewer_")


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
        pass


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
        self.action_callback = action_callback
        self.new_page_callback = new_page_callback
        self.pdf_open_callback = pdf_open_callback
        # PyQt6'da QWebEnginePage.view() yok; kurucu parent'ı görünüm olarak
        # saklarız (PDF görüntüleyiciye yönlendirmede kullanılır).
        self._gem_view = parent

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

    def _confirm_external_open(self, url: QUrl):
        """Harici şema için Chrome tarzı onay kartı (sol üst, non-bloklayan);
        'Aç' denirse işletim sistemi işleyicisine devredilir."""
        from gem_browser.modern_popup import OverlayPopup, _popup_theme, _popup_accent
        from gem_browser.window import _launch_external
        try:
            win = self.window()
            scheme = url.scheme().lower()
            host = url.host() or url.toString()[:60]
            card = OverlayPopup(
                win,
                'Harici uygulama açılsın mı?' if self.lang == 'tr' else 'Open external app?',
                (f"Bu bağlantı '{scheme}://' uygulamasını açmak istiyor:\n{host}")
                if self.lang == 'tr' else
                (f"This link wants to open the '{scheme}://' handler:\n{host}"),
                [('Vazgeç', 'secondary'), ('Aç', 'primary')],
                icon_glyph='🌐', theme=_popup_theme(win), accent=_popup_accent(win))
            card.completed.connect(lambda role, u=QUrl(url): _launch_external(u) if role == 'primary' else None)
            card.show_at(getattr(win, 'url_bar', None))
            card.raise_()
        except Exception:
            pass

    def _install_pw_capture_script(self):
        script = QWebEngineScript()
        script.setName(_PW_SCRIPT_NAME)
        script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setRunsOnSubFrames(False)
        script.setSourceCode(_PW_CAPTURE_JS.replace("__NONCE__", self._pw_nonce))
        self.scripts().insert(script)

    def _handle_pw_message(self, b64: str):
        try:
            data = json.loads(base64.b64decode(b64, validate=True).decode("utf-8"))
            user, pwd = data.get("u", ""), data.get("p", "")
            if not isinstance(user, str) or not isinstance(pwd, str):
                return
            if not pwd or len(pwd) > 1024 or len(user) > 512:
                return
        except (ValueError, TypeError, AttributeError):
            return
        if self.pw_capture_callback is not None:
            self.pw_capture_callback(self.url().toString(), user, pwd)

    def certificateError(self, error):
        """Geçersiz sertifika: üzerine yazılabilirse KULLANICIYA SORULUR
        (Chrome tarzı uyarı overlay'i, adres çubuğu altında). Karar
        verileana kadar gezinme defer() ile bekletilir. Yazılamayan
        sertifikalar Qt varsayılanı gibi reddedilir."""
        try:
            if not error.isOverridable():
                return False
            error.defer()
            QTimer.singleShot(0, lambda: self._ask_certificate_override(error))
            return True
        except Exception:
            return False

    def _ask_certificate_override(self, error):
        from gem_browser.modern_popup import OverlayPopup, _popup_theme, _popup_accent
        lang = getattr(self, "lang", "tr")
        # Bu metot QTimer.singleShot içinden, yani C++ tarafından çağrılan
        # bir bağlamdan geliyor: buradaki beklenmedik bir hata (silinmiş
        # pencere, alınmamış QObject…) gezinmeyi yarıda bırakıp süreci
        # düşürüyordu. defer() zaten çağrıldığı için HATA YOLUNDA DA
        # mutlaka rejectCertificate() ile kapatılmalı.
        try:
            win = self.window()
            if win is None:
                error.rejectCertificate()
                return
            desc = error.errorDescription() or "bilinmeyen hata"
            host = error.url().host() if hasattr(error, 'url') else ''
            card = OverlayPopup(
                win,
                'Güvenlik riski: sertifika geçersiz' if lang == 'tr' else 'Security risk: invalid certificate',
                (f"{host} geçersiz bir güvenlik sertifikası kullanıyor:\n{desc}\n\n"
                 "Bağlanırsanız şifreleriniz ve kişisel verileriniz expose "
                 "edilebilir. Yine de devam edilsin mi?")
                if lang == 'tr' else
                (f"{host} uses an invalid security certificate:\n{desc}\n\n"
                 "Proceeding may expose your passwords and personal data. "
                 "Continue anyway?"),
                [('Güvenli Kal' if lang == 'tr' else 'Back to safety', 'secondary'),
                 ('Yine de Devam Et' if lang == 'tr' else 'Proceed anyway', 'danger')],
                icon_glyph='⚠️', theme=_popup_theme(win), accent=_popup_accent(win))
            card.completed.connect(lambda role: error.acceptCertificate() if role in ('primary', 'danger') else error.rejectCertificate())
            card.show_at(getattr(win, 'url_bar', None))
            card.raise_()
        except Exception:
            try:
                error.rejectCertificate()
            except Exception:
                pass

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
        if _is_trusted_gem_source(source_id) and message.startswith("gemaction:"):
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
        try:
            zoom = float(self.zoomFactor() or 1.0)
        except (RuntimeError, TypeError, ValueError):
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
            self._ctx_menu_unlock()  # kilit asla takılı kalmasın
            return

    def _popup_context_menu(self, raw, global_pos):
        try:
            info = json.loads(raw) if isinstance(raw, str) and raw else {}
        except (ValueError, TypeError):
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
                pass  # view/sekme kapanmış

    def _ctx_fetch_fail(self, src, message):
        entry = self._ctx_pending.get(self.sender())
        if entry and entry[1]:
            try:
                entry[1](message)
            except RuntimeError:
                pass

    def _ctx_fetch_cleanup(self):
        thread = self.sender()
        if thread is None:
            return
        self._ctx_pending.pop(thread, None)
        try:
            self._ctx_threads.remove(thread)
        except ValueError:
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
                title=("Görsel" if lang == "tr" else "Image"), lang=lang,
                warning=True)
        except Exception:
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

    def _build_context_menu(self, info):
        tab = self._browser_tab
        page = self.page()
        if page is None:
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

    def __init__(self, profile, initial_url: QUrl, parent=None, download_manager=None, lang="tr", new_page_callback=None):
        super().__init__(parent)
        self.profile = profile
        self.initial_url = initial_url
        self.download_manager = download_manager
        self.lang = lang
        self.new_page_callback = new_page_callback
        self.is_suspended = False
        self._active_permission_popups = []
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
        
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)

        self._build_find_bar()

        self.suspend_widget = None
        self._create_web_view()

    def _build_find_bar(self):
        # ÖNEMLİ: find_bar bilerek self.layout'a EKLENMİYOR. Layout'a eklenen
        # bir bar sayfa içeriğini aşağı iter (eski davranış). Chrome/Zen
        # tarzı davranış için find_bar, self'in (BrowserTab) doğrudan çocuğu
        # olarak absolute konumlandırılıyor ve web view'in ÜZERİNDE, sağ üst
        # köşede yüzen küçük bir kutu olarak gösteriliyor (bkz.
        # _position_find_bar / resizeEvent).
        self.find_bar = QWidget(self)
        self.find_bar.setObjectName("findBar")
        self.find_bar.setStyleSheet("""
            QWidget#findBar {
                background-color: rgba(30, 30, 30, 235);
                border: 1px solid #3a3a3a;
                border-radius: 10px;
            }
            QLineEdit {
                background-color: transparent;
                border: none;
                color: #f2f2f2;
                font-size: 13px;
                font-family: 'Segoe UI', 'Ubuntu', sans-serif;
                padding: 2px 2px;
                margin: 0px;
            }
            QLabel#findCount {
                color: #8a8a8a;
                font-size: 12px;
                padding: 0px 6px;
                min-width: 34px;
            }
            QPushButton#findNavBtn, QPushButton#findCloseBtn {
                background-color: transparent;
                border: none;
                color: #a8a8a8;
                font-size: 12px;
                border-radius: 6px;
            }
            QPushButton#findNavBtn:hover, QPushButton#findCloseBtn:hover {
                background-color: #3c3c3c;
                color: #ffffff;
            }
            QPushButton#findNavBtn:disabled {
                color: #4a4a4a;
            }
        """)

        shadow = QGraphicsDropShadowEffect(self.find_bar)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 170))
        self.find_bar.setGraphicsEffect(shadow)

        find_layout = QHBoxLayout(self.find_bar)
        find_layout.setContentsMargins(10, 6, 6, 6)
        find_layout.setSpacing(2)

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Sayfada ara..." if self.lang == "tr" else "Find in page...")
        self.find_input.setFixedWidth(170)
        self.find_input.textChanged.connect(self._do_find)
        self.find_input.returnPressed.connect(self._do_find_next)
        self.find_input.installEventFilter(self)

        self.find_count_label = QLabel("")
        self.find_count_label.setObjectName("findCount")
        self.find_count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        find_prev = QPushButton("\u2191")
        find_prev.setObjectName("findNavBtn")
        find_prev.setFixedSize(24, 24)
        find_prev.setToolTip("Önceki" if self.lang == "tr" else "Previous")
        find_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        find_prev.clicked.connect(self._do_find_prev)

        find_next = QPushButton("\u2193")
        find_next.setObjectName("findNavBtn")
        find_next.setFixedSize(24, 24)
        find_next.setToolTip("Sonraki" if self.lang == "tr" else "Next")
        find_next.setCursor(Qt.CursorShape.PointingHandCursor)
        find_next.clicked.connect(self._do_find_next)

        find_close = QPushButton("\u2715")
        find_close.setObjectName("findCloseBtn")
        find_close.setFixedSize(24, 24)
        find_close.setToolTip("Kapat" if self.lang == "tr" else "Close")
        find_close.setCursor(Qt.CursorShape.PointingHandCursor)
        find_close.clicked.connect(self.hide_find_bar)

        find_layout.addWidget(self.find_input)
        find_layout.addWidget(self.find_count_label)
        find_layout.addWidget(find_prev)
        find_layout.addWidget(find_next)
        find_layout.addWidget(find_close)

        self.find_bar.adjustSize()
        self.find_bar.hide()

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
        self.web_page.titleChanged.connect(self.title_changed.emit)
        self.web_page.urlChanged.connect(self._on_url_changed_for_viewer_ownership)
        self.web_page.urlChanged.connect(self.url_changed.emit)
        self.web_page.iconChanged.connect(self.icon_changed.emit)
        self.web_page.loadFinished.connect(self.load_finished.emit)
        self.web_page.loadProgress.connect(self.load_progress.emit)
        self.web_page.featurePermissionRequested.connect(self._handle_permission_request)
        self.web_page.loadStarted.connect(self._on_load_started)
        self.web_page.urlChanged.connect(self._dismiss_stale_permission_popups)
        self.web_page.loadFinished.connect(self._on_load_finished)
        # HTML5 tam ekran (ör. YouTube'un tam ekran düğmesi): bu sinyal
        # bağlanmazsa sayfanın tam ekran isteği HİÇ işlenmez ve düğme
        # işlevsiz kalır.
        self.web_page.fullScreenRequested.connect(self._handle_fullscreen_request)
        # Ses durumu (sekme ikonu + sessize alma göstergesi)
        self.web_page.audioMutedChanged.connect(self._emit_audio_state)
        self.web_page.recentlyAudibleChanged.connect(self._emit_audio_state)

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
        win.setWindowTitle("Geliştirici Araçları" if self.lang == "tr" else "Developer Tools")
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
            pass
        try:
            self._devtools_page.deleteLater()
            self._devtools_view.deleteLater()
            self._devtools_win.deleteLater()
        except RuntimeError:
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

    def _on_load_started(self):
        self._page_loading = True

    def _on_load_finished(self, ok: bool):
        self._page_loading = False
        if ok:
            # SPA sitelerin DOM'u tamamen çizmesi için 150ms yerine 800ms bekliyoruz.
            QTimer.singleShot(800, self._capture_thumbnail)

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

    def _capture_thumbnail(self, force: bool = False):
        if self.is_suspended or self.view is None:
            return

        # ÖNEMLİ: Sekme ekranda görünmüyorsa (arka plandaysa) grab() işlemi
        # yapma — aksi takdirde boş veya siyah ekran kaydeder. TEK istisna
        # force=True: hideEvent/suspend akışında widget TAM O ANA gizlenmektedir
        # ve Qt'da hideEvent içinde isVisible() daima False döner; sekme
        # değişimindeki "son görüntüyü yakala" mantığı bu kontrol yüzünden
        # hiçbir zaman çalışmıyordu. force=True çağrılarında grab
        # denenir; ama düz-renk/boş sonuç _pixmap_has_content ile elenip
        # eski geçerli küçük resim korunur.
        if not force and not self.isVisible():
            return

        try:
            pixmap = self.view.grab()
        except RuntimeError:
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
        self._capture_thumbnail(force=True)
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
        # completed → kararı uygula + listeyi güncelle (popup deleteLater
        # edilir; referansı listede kalmışsa silinmiş nesneye erişim çökerdi)
        popup.completed.connect(
            lambda granted, p=popup, o=origin, f=feature:
            self._on_permission_completed(p, o, f, granted))
        # stack_index: BANA dahil olmayan mevcut kart sayısı — append'ten
        # ÖNCE hesaplanır (aksi halde kart kendi yüksekliği kadar aşağı kayar)
        stack = len(self._active_permission_popups)
        self._active_permission_popups.append(popup)
        popup.show_at(anchor, stack_index=stack)
        popup.raise_()
        # NOT: odak çalmaz — kullanıcı arkadaki sayfada yazmaya/tıklamaya
        # devam edebilir (non-modal child overlay).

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
        for popup in list(self._active_permission_popups):
            popup.reject()

    def show_find_bar(self):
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
            return
        if not self.find_input.text():
            self.find_count_label.setText("")
        elif total == 0:
            self.find_count_label.setText("0/0")
        else:
            self.find_count_label.setText(f"{active}/{total}")

    def suspend(self):
        if self.is_suspended or not self.view: return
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
        # Widget hâlâ görünürken (uyutma işleminin başında) son görüntüyü
        # yakala; view yok edilmeden önce grab edilmesi gerekir.
        self._capture_thumbnail(force=True)
        self.saved_url = self.view.url()
        self.layout.removeWidget(self.view)
        self.view.deleteLater()
        self.view = None
        # ÖNEMLİ: web_page, view'in çocuğu (parent) olduğu için view
        # deleteLater() ile silinince web_page de C++ tarafında yok
        # edilecek. Ama self.web_page referansını None'a çekmezsek elimizde
        # "zombi" bir nesne kalır: Python tarafında hâlâ dolu (not None)
        # görünür ama altındaki C++ nesnesi ölüdür. Bu da örneğin cleanup()
        # içindeki "if self.web_page is not None" kontrolünü yanıltıp
        # uyuyan bir sekme kapatıldığında silinmiş bir nesne üzerinde
        # .setUrl() çağrılmasına (RuntimeError / çökme) ya da belleğin
        # düzgün serbest bırakılmamasına yol açıyordu.
        self.web_page = None

        self.suspend_widget = QWidget(self)
        s_layout = QVBoxLayout(self.suspend_widget)
        msg = "💤 Bu sekme RAM tasarrufu için uyutuldu.\n\nUykudan uyandırmak için sekmenize tıklamanız yeterlidir." if self.lang == "tr" else "💤 This tab is sleeping to save RAM.\n\nClick anywhere to wake it up."
        lbl = QLabel(msg)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #888888; font-size: 14px;")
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
            url = QUrl("")
        owned = getattr(self, "_owned_viewer_file", None)
        if url is not None and pdf_viewer.is_viewer_url(url):
            try:
                path = url.toLocalFile()
            except Exception:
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
