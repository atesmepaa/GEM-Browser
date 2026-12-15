"""
Sekme içinde PDF görüntüleme (Mozilla PDF.js tabanlı).

NEDEN GEREKLİ: Bu sistemdeki qt6-webengine paketi, Chromium'un yerleşik PDF
görüntüleyicisinin kaynakları ÇIKARTILMIŞ halde dağıtılıyor (resources.pak
içinde PDF uzantısı yok) — PdfViewerEnabled ayarı bu yüzden etkisiz ve
PDF'ler indirmeye düşüyor. Çözüm: Mozilla'nın PDF.js'i (Apache-2.0) pakete
vendor edip KENDİ görüntüleyici sayfamızı üretmek.

AKIŞ:
- AdblockInterceptor (profil genelinde URL interceptor), ana/alt çerçeve
  .pdf gezinmelerini build_viewer_url()'in ürettiği yerel görüntüleyici
  sayfasına YÖNLENDİRİR (bkz. adblock.py).
- Görüntüleyici sayfası (file://) PDF'i fetch ile çeker: yerel sayfaların
  uzak/yerel kaynaklara erişimi window.py'deki LocalContentCanAccessRemoteUrls
  ve LocalContentCanAccessFileUrls ayarlarıyla serbesttir.
- fetch/indirme bağlantıları '_gemview=1' işaret parametresi taşır;
  interceptor bu parametreyi görürse YÖNLENDİRMEZ (sonsuz döngüyü engeller).

Dosyalar anahtar (PDF URL'inin md5'i) başına temp dizininde önbelleklenir;
en eski _KEEP_FILES dosya dışı temizlenir. interceptRequest IO thread'inden
çağrılabileceği için buradaki işlemler saf dosya IO'sudur (Qt nesnesine
dokunulmaz) ve _LOCK ile korunur.
"""

import atexit
import glob
import hashlib
import json
import os
import ssl
import tempfile
import threading
import time
import urllib.request
from urllib.parse import quote, unquote, urlparse

import certifi

from gem_browser.styles import css_font_family  # noqa: E402
from gem_browser.paths import atomic_write_text, secure_open, log

from PyQt6.QtCore import QUrl
from gem_browser.tor_vpn import urlopen_with_proxy

# Vendor edilmiş PDF.js (bkz. gem_browser/pdfjs/LICENSE — Apache-2.0)
_PDFJS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdfjs")
_PDF_MJS = os.path.join(_PDFJS_DIR, "pdf.min.mjs")
_WORKER_MJS = os.path.join(_PDFJS_DIR, "pdf.worker.min.mjs")

_MARKER = "_gemview=1"
_KEEP_FILES = 12

# Görüntüleyici sayfasının geçici dosya adı ön eki. main.py'nin tek-örnek
# yönlendirmesi ve browser_tab.py'nin zoom davranışı bu sayfaları TANIMAK
# için bu ön eke bakar; isim burada tek yerde tanımlanır (bkz. is_viewer_url).
VIEWER_FILE_PREFIX = "gem_pdf_viewer_"

_LOCK = threading.Lock()

# İndirilmiş kaynak PDF öneki. fetch_pdf_to_temp ve build_viewer_url
# AYNI anahtarı türetir (md5(kaynak URL)[:12]), yani
#   gem_pdf_src_<key>.pdf   <->   gem_pdf_viewer_<key>.html
# eşleşmesi kesindir; temizlik bu eşleşmeyi kullanır.
SRC_FILE_PREFIX = "gem_pdf_src_"

# İndirilen kaynak PDF'ler (dosya başına 200 MB'a kadar) SAYISIZ büyüyemez.
# Kaç tanesi tutulacağı: görüntüleyici HTML'leri ile aynı bütçe kullanılır.
_KEEP_SRC_FILES = _KEEP_FILES
# Kaynak PDF önbelleğinin SABİT ÜST BOYUTU. Anahtar bazlı budama tek
# başına yeterli değil: _mark_active her build_viewer_url çağrısında
# çalışıp _ACTIVE_FILES'i 40'a kadar doldurduğu için (koruma listesi pratikte
# "son 40 sayfa" demek) 40 x 200 MB = 8 GB'a kadar birikim mümkündü.
# Boyut tavanı, açık sekmelerin dokunulmaz olduğu koruma listesine saygı
# gösterirken diski HER KOŞULDA sınırlar. Değerler saf önbellektir; silinen
# PDF kullanıcı sekmeyi yeniden açtığında yeniden indirilir.
_MAX_SRC_CACHE_BYTES = 512 * 1024 * 1024  # 512 MiB
# Yarım kalmış indirme (.part) dosyaları ne kadar eskiyse "ölü" sayılır.
# Çok KISA eşik seçilmez: _cleanup_old, bir indirme sürerken çağrılabilir
# ve .part dosyasını silmek o indirmeyi bozuyor.
_ORPHAN_PART_MAX_AGE = 900  # 15 dakika

# Uygulamanın PDF verisi için ÖZEL, yalnızca bu kullanıcıya okunabilen bir
# geçici dizin (0700). Önceden dosyalar doğrudan /tmp'ye yazılıyordu:
#   * open(path, "wb") sembolik bağı takip ederdi → aynı makinedeki başka
#     bir kullanıcı, adı tahmin edilebilir (md5(url)[:12]) bir dosyaya sembolik
#     bağ koyup dosyayı ezebilirdi,
#   * dosyalar 0644 (dünya-okunur) kalıyordu → kullanıcının baktığı tüm
#     PDF'ler (banka ekstresi, fatura) diğer yerel kullanıcılarca okunabilirdi.
_TEMP_DIR = None
# Hâlâ açık sekmelerde yüklü olan görüntüleyici/indirme dosyaları. Temizlik
# bunları SİLMEZ; aksi halde açık bir sekmede F5/geri-ileri ERR_FILE_NOT_FOUND
# veriyordu (dosya "en eski" olduğu için tam o anda siliniyordu).
_ACTIVE_FILES = []
_ACTIVE_FILES_MAX = 40


def _key_of(path: str) -> str:
    """gem_pdf_viewer_<key>.html / gem_pdf_src_<key>.pdf adından <key> çıkarır.

    Görüntüleyici HTML'i ile indirilen kaynak PDF'i aynı URL'den türediği
    için ANAHTARLARI EŞİTTİR; "hangi kaynak hangi görüntüleyiciye ait?"
    sorusu dosya adına bakarak cevaplanır."""
    name = os.path.basename(path or "")
    for prefix in (VIEWER_FILE_PREFIX, SRC_FILE_PREFIX):
        if name.startswith(prefix):
            rest = name[len(prefix):]
            # ".pdf.part" gibi BİRDEN FAZLA ek kuyruğu soy (yalnız tek
            # kez soyulursa "abc123.pdf.part" -> "abc123.pdf" kalıyordu).
            while True:
                for suffix in (".html", ".pdf", ".part"):
                    if rest.endswith(suffix):
                        rest = rest[:-len(suffix)]
                        break
                else:
                    return rest
    return ""


class PdfViewerUnavailable(Exception):
    """Görüntüleyici sayfası üretilemedi (PDF.js vendor edilmemiş, geçici
    dizin yazılamıyor...). Çağıran taraf bunu sessizce geçmek yerine
    kullanıcıya göstermeli."""
    pass


def _purge_temp_dir() -> None:
    """Çıkışta geçici PDF dizinini tamamen sil.

    Dizin her süreçte mkdtemp ile YENİDEN oluşturulur ve normalde hiç
    silinmezdi: her açılış/kapama turunu /tmp altında yeni bir dizin
    bırakıyordu. Bunlar saf önbellektir (oturumlar arası taşınacak bir
    veri değil) ve _KEEP_FILES sınırı yalnız SÜREÇ İÇİ tutarlılık
    sağlıyor — süreçler arası birikimi engellemezdi.

    Yarım kalmış bir indirme (.part) burada da temizlenir; kullanıcı
    zaten hiçbir yerde uyarılmıyordu."""
    path = _TEMP_DIR
    if not path:
        return
    try:
        for name in os.listdir(path):
            try:
                os.remove(os.path.join(path, name))
            except OSError:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                pass
        os.rmdir(path)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass


def _temp_dir() -> str:
    """Kullanıcıya özel geçici dizin (yoksa 0700 izinle oluşturulur)."""
    global _TEMP_DIR
    if _TEMP_DIR is not None:
        return _TEMP_DIR
    path = tempfile.mkdtemp(prefix="gem_browser_pdf_")
    try:
        os.chmod(path, 0o700)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass
    _TEMP_DIR = path
    atexit.register(_purge_temp_dir)
    return path


def _mark_active(path: str) -> None:
    if path in _ACTIVE_FILES:
        _ACTIVE_FILES.remove(path)
    _ACTIVE_FILES.append(path)
    while len(_ACTIVE_FILES) > _ACTIVE_FILES_MAX:
        _ACTIVE_FILES.pop(0)


def mark_viewer_file(path: str) -> None:
    """Bir görüntüleyici dosyası bir sekmede EKRANDA: koru."""
    if path:
        _mark_active(os.path.abspath(path))


def unmark_viewer_file(path: str) -> None:
    """Sekme bu görüntüleyiciden ayrıldı ya da kapandı: korumayı bırak."""
    if not path:
        return
    try:
        _ACTIVE_FILES.remove(os.path.abspath(path))
    except ValueError:
        log.debug("ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
        pass


def is_viewer_file_active(path: str) -> bool:
    try:
        return os.path.abspath(path) in _ACTIVE_FILES
    except (TypeError, ValueError):
        log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
        return False


class PdfFetchInterrupted(Exception):
    """İndirme, çağıranın iptal talebiyle (Pencere kapanması) yarıda
    bırakıldı. Bir hata değil, beklenen bir sonuçtur; çağıran taraf
    kullanıcıya hata göstermemelidir."""
    pass


def _file_url(path: str) -> str:
    p = os.path.abspath(path).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return f"file://{quote(p)}"


def is_viewer_url(url: QUrl) -> bool:
    """Verilen URL, bu modülün ÜRETTİĞİ yerel PDF görüntüleyici sayfası mı?

    Görüntüleyici sayfası normal bir web sayfası DEĞİLDİR: kendi zoom
    mekanizması (canvas'ları yeniden ölçekleyen `scale`) ve kendi araç
    çubuğu vardır. Sayfa geneli zoom (setZoomFactor) ona uygulanırsa araç
    çubuğu da büyüyüp küçülür — gerçek tarayıcılardaki gibi olması için
    zoom bu sayfalarda sayfanın kendi mekanizmasına yönlendirilir
    (bkz. BrowserTab.zoom_in/out/reset)."""
    if url is None or url.scheme() != "file":
        return False
    path = url.toLocalFile()
    if not path:
        return False
    return os.path.basename(path).startswith(VIEWER_FILE_PREFIX)


def _source_filename(source: str) -> str:
    try:
        if "://" in source:
            name = os.path.basename(unquote(urlparse(source).path))
        else:
            name = os.path.basename(source)
        return name or "belge.pdf"
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return "belge.pdf"


def _marker_url(source: str) -> str:
    """Kaynak URL'e _gemview=1 ekler (interceptor bu işaretli isteklere
    dokunmaz). file:// URL'lerde parametre anlamsızdır ama zarar da
    vermez; yine de yalnızca http(s) için ekleyelim."""
    if source.startswith("file://"):
        return source
    return source + ("&" if "?" in source else "?") + _MARKER


_HTML_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  :root { color-scheme: dark; }
  html, body { margin: 0; padding: 0; height: 100%; background: #1f1f20; }

  /* --- Sayfa numarası etiketinin yerleşimi -----------------------------
     ÖLÇÜLEN GERÇEK DEĞERLER (Qt WebEngine / Chromium):
       * .pageNumTag yüksekliği          = 15px  (font-size 11px)
       * etiketin sayfa üstünden yüksekliği (top) = 22px
       * ardışık iki .pageWrap arasındaki BOŞLUK = max(mb, mt)
     Sonuncusu kritik: dikey kardeş marjları CSS'te BİRLEŞİR (margin
     collapsing), yani iki sayfa arasındaki boşluk 10 + 10 = 20px DEĞİL,
     10px'tir. Eski kodda (margin:10px + top:-22px) etiket, 15px yüksekliğinin
     12px'siyle bir önceki sayfanın beyaz alanının İÇİNDE kalıyordu.

     Kural: --page-gap  >=  --tag-rise'in mutlak değeri + --tag-clear
     (22 + 8 = 30px). --page-gap'ı düşürürken etiketi de gözden geçir. */
  :root {
    --tag-rise: -22px;   /* etiket, kendi sayfasının üst kenarından ne kadar yukarıda */
    --tag-clear: 8px;    /* etiketin altı ile sayfa üst kenarı arasında kalan boşluk */
    --page-gap: 30px;    /* = 22 + 8; iki sayfa arasındaki net boşluk (marjlar birleşir) */
    --scroll-pad: 70px;  /* sabit araç çubuğunun (43px) + etiketin altında kalması için */
  }
  #toolbar {
    position: fixed; top: 0; left: 0; right: 0; height: 42px; z-index: 10;
    display: flex; align-items: center; gap: 6px; padding: 0 12px;
    background: #2a2a2b; color: #e6e6e7; 
    font-family: __FONT__; font-size: 13px;
    user-select: none;
  }
  #toolbar button {
    background: transparent; color: #e6e6e7; border: none; font-family: inherit;
    border-radius: 6px; min-width: 30px; height: 28px; cursor: pointer;
    font-size: 14px; line-height: 1; padding: 0 8px;
  }
  #toolbar button:hover { background: #434345; }
  #toolbar .sep { width: 1px; height: 18px; background: #434345; margin: 0 4px; }
  #toolbar a#dl {
    background: transparent; color: #e6e6e7; border: none;
    border-radius: 6px; height: 28px; display: inline-flex; align-items: center;
    padding: 0 10px; cursor: pointer; text-decoration: none;
  }
  #toolbar a#dl:hover { background: #434345; }
  #pnum { min-width: 70px; text-align: center; }
  #status { margin-left: auto; color: #a8a8ab; font-size: 12px; }
  /* padding-top = --scroll-pad - --page-gap: ilk sayfanın üstü, etiketi de
     araç çubuğunun altında bırakacak şekilde konumlanır. */
  #pages { padding: 40px 0 30px; }
  .pageWrap { position: relative; margin: var(--page-gap) auto; width: fit-content;
              scroll-margin-top: var(--scroll-pad);
              box-shadow: 0 1px 6px rgba(0,0,0,.4); background: #4c4c4e; }
  .pageWrap canvas { display: block; }
  /* --- Metin katmanı -----------------------------------------------------
     PDF sayfaları <canvas> olarak çizilir; canvas yalnızca pikseldir,
     içindeki metin SEÇİLEMEZ/KOPYALANAMAZ. Bu yüzden canvas'ın üstüne
     gerçek metin konumlandıran şeffaf bir katman yerleştiriyoruz
     (PDF.js'in textLayer yaklaşımı). Metin `color: transparent` ile
     görünmez ama seçilebilir; seçim vurgusu ::selection ile görünür.
     Olmadan PDF içinden hiçbir metin kopyalanamıyordu. */
  .textLayer {
    position: absolute; inset: 0; z-index: 2;
    line-height: 1; text-align: initial; text-size-adjust: none;
    transform-origin: 0 0; caret-color: CanvasText; overflow: clip;
    -webkit-user-select: text; user-select: text;
  }
  .textLayer span, .textLayer br {
    position: absolute; white-space: pre; cursor: text;
    color: transparent; transform-origin: 0% 0%;
    -webkit-user-select: text; user-select: text;
  }
  .textLayer ::selection { background: rgba(77,124,255,.35); color: transparent; }
  .textLayer ::-moz-selection { background: rgba(77,124,255,.35); color: transparent; }
  /* Araç çubuğu zaten user-select:none; sayfa metni seçilebilir kalmalı. */
  .pageWrap { -webkit-user-select: text; user-select: text; }
  .pageNumTag {
    position: absolute; top: var(--tag-rise); left: 0; color: #a8a8ab; font-size: 11px;
    font-family: __FONT__;
  }
  #err {
    margin: 80px auto; max-width: 480px; color: #e6e6e7; text-align: center;
    font-family: __FONT__; font-size: 14px; white-space: pre-line;
  }
</style>
</head>
<body>
<div id="toolbar">
  <button id="prev" title="Önceki sayfa">‹</button>
  <span id="pnum">– / –</span>
  <button id="next" title="Sonraki sayfa">›</button>
  <span class="sep"></span>
  <button id="zoomout" title="Uzaklaştır">−</button>
  <button id="zoomin" title="Yakınlaştır">+</button>
  <button id="fit" title="Genişliğe sığdır">Sığdır</button>
  <span class="sep"></span>
  <a id="dl" style="__DL_HIDE__" title="İndir" href="__DL_HREF__">İndir</a>
  <span id="status"></span>
</div>
<div id="pages"></div>
<script type="module">
import * as pdfjsLib from '__PDF_MJS__';
pdfjsLib.GlobalWorkerOptions.workerSrc = '__WORKER_MJS__';

const SRC = __SRC_JSON__;
const pagesEl = document.getElementById('pages');
const pnumEl = document.getElementById('pnum');
const statusEl = document.getElementById('status');

let pdfDoc = null;
let scale = 0;            // 0 => ilk ölçümde genişliğe sığdır
let placeholders = [];
let pending = new Set();

function fmtErr(e) {
  const s = String(e && (e.message || e));
  if (s.toLowerCase().includes('password')) {
    return 'Bu PDF parola korumalı.\\nŞifreli belgeler bu görüntüleyicide açılamıyor.';
  }
  return 'PDF yüklenemedi:\\n' + s;
}

async function init() {
  try {
    pdfDoc = await pdfjsLib.getDocument({
      url: SRC,
      disableRange: true,   // file:// ve bazı sunucularda range sorunlarını önle
      disableStream: true,
      isEvalSupported: false,
    }).promise;
  } catch (e) {
    const err = document.createElement('div');
    err.id = 'err'; err.textContent = fmtErr(e);
    pagesEl.replaceWith(err);
    statusEl.textContent = '';
    return;
  }
  window.PDF_VIEWER_READY = true;
  window.NUM_PAGES = pdfDoc.numPages;
  await buildPages();
}

async function buildPages() {
  pagesEl.innerHTML = '';
  placeholders = [];
  // İlk sayfayı ölç ve başlangıç ölçeğini (genişliğe sığdır) hesapla
  const p1 = await pdfDoc.getPage(1);
  const vp1 = p1.getViewport({ scale: 1 });
  const avail = Math.max(240, window.innerWidth - 36);
  if (!scale || scale <= 0) scale = avail / vp1.width;
  scale = Math.min(4, Math.max(0.25, scale));

  for (let i = 1; i <= pdfDoc.numPages; i++) {
    const wrap = document.createElement('div');
    wrap.className = 'pageWrap';
    wrap.dataset.page = String(i);
    const tag = document.createElement('div');
    tag.className = 'pageNumTag';
    tag.textContent = String(i) + ' / ' + pdfDoc.numPages;
    const canvas = document.createElement('canvas');
    canvas.style.display = 'none';
    wrap.appendChild(tag);
    wrap.appendChild(canvas);
    pagesEl.appendChild(wrap);
    placeholders.push({
      i, wrap, canvas,
      baseW: Math.floor(vp1.width), baseH: Math.floor(vp1.height),
      w: Math.floor(vp1.width * scale), h: Math.floor(vp1.height * scale),
      renderedAtScale: 0,
    });
  }
  for (const ph of placeholders) {
    ph.wrap.style.width = ph.w + 'px';
    ph.wrap.style.height = ph.h + 'px';
  }
  renderVisible();
}

async function renderPage(ph) {
  if (pending.has(ph.i)) return;
  if (ph.canvas.width > 0 && ph.renderedAtScale === scale) return;
  pending.add(ph.i);
  // Bu render için HEDEF ölçek. Render sırasında zoom değişebilir (ör. Ctrl++
  // art arda basılır ya da araç çubuğuna tıklanır): `pending` koruması aynı
  // sayfa için ikinci bir render başlatmayı reddettiği için o zoom eski
  // ölçekte kalıyor ve canvas yanlış boyutta donuyordu (ölçüldü: 3 hızlı
  // zoom'dan yalnızca 2'si uygulanıyordu). Bu yüzden ölçek render BİTİNCE
  // tekrar karşılaştırılır; değişmişse kare güncel ölçekle yeniden çizilir.
  const want = scale;
  try {
    const page = await pdfDoc.getPage(ph.i);
    const vpUnit = page.getViewport({ scale: 1 });
    // Sayfa boyutları değişken olabilir: gerçek orana göre yer tutucuyu düzelt
    ph.baseW = Math.floor(vpUnit.width);
    ph.baseH = Math.floor(vpUnit.height);
    ph.w = Math.floor(vpUnit.width * want);
    ph.h = Math.floor(vpUnit.height * want);
    ph.wrap.style.width = ph.w + 'px';
    ph.wrap.style.height = ph.h + 'px';

    const dpr = window.devicePixelRatio || 1;
    const vp = page.getViewport({ scale: want * dpr });
    ph.canvas.width = Math.floor(vp.width);
    ph.canvas.height = Math.floor(vp.height);
    await page.render({ canvasContext: ph.canvas.getContext('2d'), viewport: vp }).promise;
    if (scale !== want) return;   // ölçek değişti → aşağıdaki finally yeniden çizer
    ph.canvas.style.width = ph.w + 'px';
    ph.canvas.style.height = ph.h + 'px';
    ph.canvas.style.display = 'block';
    ph.renderedAtScale = want;
    // Metin katmanı da aynı ölçekte yeniden kurulur; aksi halde eski
    // ölçekteki metin, yeni canvas'ın üstünde yanlış yerde kalırdı.
    try {
      await renderTextLayer(ph, page);
    } catch (e) {
      /* metin katmanı kurulamazsa görüntüleme devam eder */
    }
  } catch (e) {
    statusEl.textContent = 'Sayfa ' + ph.i + ' çizilemedi';
  } finally {
    pending.delete(ph.i);
    if (scale !== want) renderVisible();   // kaçırılan zoom'u telafi et
  }
}

function pdfTransform(m1, m2) {
  return [
    m1[0] * m2[0] + m1[2] * m2[1],
    m1[1] * m2[0] + m1[3] * m2[1],
    m1[0] * m2[2] + m1[2] * m2[3],
    m1[1] * m2[2] + m1[3] * m2[3],
    m1[0] * m2[4] + m1[2] * m2[5] + m1[4],
    m1[1] * m2[4] + m1[3] * m2[5] + m1[5],
  ];
}

function ensureTextLayer(ph) {
  if (!ph.textLayer) {
    const layer = document.createElement('div');
    layer.className = 'textLayer';
    ph.wrap.appendChild(layer);
    ph.textLayer = layer;
  }
  return ph.textLayer;
}

// Sayfanın GERÇEK metnini canvas'ın üstüne yerleştirir. PDF.js v4'te
// Util.transform kaldırıldığı için dönüşüm matris çarpımı elle yapılır.
async function renderTextLayer(ph, page) {
  const vp = page.getViewport({ scale: scale });
  const content = await page.getTextContent();
  const layer = ensureTextLayer(ph);
  layer.textContent = '';
  layer.style.width = ph.w + 'px';
  layer.style.height = ph.h + 'px';
  const frag = document.createDocumentFragment();
  let lineStarted = false;
  for (const item of content.items) {
    if (item.str) {
      const tx = pdfTransform(vp.transform, item.transform);
      const angle = Math.atan2(tx[1], tx[0]);
      const fontHeight = Math.hypot(tx[2], tx[3]);
      const span = document.createElement('span');
      span.textContent = item.str;
      span.style.left = tx[4] + 'px';
      span.style.top = (tx[5] - fontHeight) + 'px';
      span.style.fontSize = fontHeight + 'px';
      if (angle) span.style.transform = 'rotate(' + angle + 'rad)';
      frag.appendChild(span);
      lineStarted = true;
    } else if (!lineStarted && !item.hasEOL) {
      continue;   // boş öğe, satır sonu değilse yok say
    }
    if (item.hasEOL) {
      frag.appendChild(document.createElement('br'));
      lineStarted = false;
    }
  }
  layer.appendChild(frag);
}

function renderVisible() {
  if (!pdfDoc) return;
  const pad = 700;  // ileri-geri kaydırınca boşluk görünmesin diye önden çiz
  const top = window.scrollY - pad;
  const bottom = window.scrollY + window.innerHeight + pad;
  for (const ph of placeholders) {
    const t = ph.wrap.offsetTop;
    const b = t + ph.wrap.offsetHeight;
    if (b >= top && t <= bottom) renderPage(ph);
  }
}

function updateVisible() {
  const mid = window.scrollY + window.innerHeight / 2;
  let cur = 1;
  for (const ph of placeholders) {
    const t = ph.wrap.offsetTop;
    const b = t + ph.wrap.offsetHeight;
    if (mid >= t && mid < b) { cur = ph.i; break; }
    if (t > mid) { cur = Math.max(1, ph.i - 1); break; }
  }
  pnumEl.textContent = cur + ' / ' + pdfDoc.numPages;
  pnumEl.dataset.cur = String(cur);
}

window.addEventListener('scroll', () => { updateVisible(); renderVisible(); });
window.addEventListener('resize', () => { updateVisible(); renderVisible(); });

document.getElementById('prev').onclick = () => gotoPage(Number(pnumEl.dataset.cur || 1) - 1);
document.getElementById('next').onclick = () => gotoPage(Number(pnumEl.dataset.cur || 1) + 1);
function gotoPage(n) {
  if (!pdfDoc) return;
  n = Math.min(pdfDoc.numPages, Math.max(1, n));
  const ph = placeholders[n - 1];
  if (ph) ph.wrap.scrollIntoView({ block: 'start' });
}
document.getElementById('zoomin').onclick = () => { if (pdfDoc) { scale = Math.min(4, scale * 1.2); rescale(); } };
document.getElementById('zoomout').onclick = () => { if (pdfDoc) { scale = Math.max(0.25, scale / 1.2); rescale(); } };
document.getElementById('fit').onclick = () => { if (pdfDoc) { scale = 0; rescale(); } };

async function rescale() {
  if (!pdfDoc) return;
  if (!scale || scale <= 0) {
    const p1 = await pdfDoc.getPage(1);
    const vp1 = p1.getViewport({ scale: 1 });
    scale = Math.max(0.25, Math.min(4, (window.innerWidth - 36) / vp1.width));
  }
  for (const ph of placeholders) {
    ph.w = Math.floor(ph.baseW * scale);
    ph.h = Math.floor(ph.baseH * scale);
    ph.wrap.style.width = ph.w + 'px';
    ph.wrap.style.height = ph.h + 'px';
    ph.canvas.style.display = 'none';
    ph.canvas.width = 0; ph.canvas.height = 0;
    if (ph.textLayer) ph.textLayer.textContent = '';
    ph.renderedAtScale = 0;
  }
  updateVisible();
  renderVisible();
}

init();
</script>
</body>
</html>
"""


def fetch_pdf_to_temp(url: str, max_bytes: int = 200 * 1024 * 1024, timeout: int = 30,
                     cancel_check=None) -> str:
    """
    Uzak PDF'i Python tarafinda (urllib + certifi CA paketi) sessizce
    indirip temp dizinindeki yerel kopyanin yolunu dondurur.

    Neden Chromium'a indirtmiyoruz: file:// goruntuleyici sayfasindan uzak
    PDF'i fetch/XHR ile cekmek Qt 6.11'de CORS'a takiliyor
    (LocalContentCanAccessRemoteUrls artik bypass saglamiyor). Qt tarafi
    indirmede CORS kavrami yoktur; goruntuleyici yerel kopyayi file://'ten
    okur (bu erisim LocalContentCanAccessFileUrls ile serbesttir).

    cancel_check: istege bagli, parametresiz, truthy donduren bir cagri.
    Her 1 MB'lik parca okunduktan sonra cagrilir; True donerse indirme
    birakilir ve PdfFetchInterrupted firlatilir. Boylece pencere kapanirken
    QThread'i zorla oldurmeden (terminate) iptal edebiliyoruz.

    BLOKLAYICI: QThread icinde calistirilmali (bkz. window.PdfFetchThread).
    """
    key = hashlib.md5(url.encode("utf-8")).hexdigest()[:12]
    dest = os.path.join(_temp_dir(), f"gem_pdf_src_{key}.pdf")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) GEM-Browser/1.0"},
    )
    ctx = ssl.create_default_context(cafile=certifi.where())
    tmp = dest + ".part"
    # Tamamini RAM'e yuklemek yerine diske parca parca akit (buyuk PDF'lerde
    # 200 MB'lik RAM sicramasini onler).
    try:
        # .part dosyasi parca parca AKITILIR; bu yuzden atomic_write_text
        # kullanilamaz (her turda tum dosyayi yeniden yazmak 200 MB'lik
        # PDF'lerde is parcaklamasi olurdu). secure_open ayni korumayi
        # (0600 izin, O_EXCL, O_NOFOLLOW) akis halinde saglar.
        with urlopen_with_proxy(req, timeout=timeout, context=ctx) as resp, \
                secure_open(tmp, "wb") as f:
            total = 0
            first = True
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                if first:
                    # Icerik dogrulamasi: gercekten PDF mi?
                    if not chunk.lstrip()[:4] == b"%PDF":
                        raise ValueError("Icerik bir PDF degil (sunucu HTML/hata dondurdu olabilir)")
                    first = False
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"PDF sinirin cok buyuk (> {max_bytes // (1024 * 1024)} MB)")
                f.write(chunk)
                if cancel_check is not None and cancel_check():
                    raise PdfFetchInterrupted("PDF indirmesi iptal edildi")
        if first:
            raise ValueError("Bos yanit")
        os.replace(tmp, dest)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            pass
        raise
    return dest


def _json_for_script(value: str) -> str:
    """Bir değeri <script> gövdesine güvenle gömer.

    json.dumps kaçış karakterlerini ve tırnakları doğru kodlar ama '<' ve
    '>' KODLAMAZ. Kaynak URL saldırgan kontrolünde olduğundan
    "...?q=</script><img src=x onerror=...>" bu yolla script'i kapatıp
    keyfi JS enjekte edebiliyordu; sayfa file:// origin'inde ve
    LocalContentCanAccessFileUrls açık çalışıyor. Unicode kaçışları
    (\\u003c) aynı JS değerini üretir ama HTML ayrıştırıcısını göremez."""
    return (json.dumps(value)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026"))


def build_viewer_url(source: str, display_name: str = None, download_url: str = None) -> str:
    """PDF kaynağı için görüntüleyici sayfasının file:// URL'ini döndürür.
    Aynı kaynak için dosya önbelleklenir; en eski _KEEP_FILES dosya dışı
    temizlenir. interceptRequest IO thread'inden çağırabilir (saf IO)."""
    with _LOCK:
        key = hashlib.md5(source.encode("utf-8")).hexdigest()[:12]
        file_path = os.path.join(_temp_dir(), f"gem_pdf_viewer_{key}.html")
        needs_write = True
        if os.path.exists(file_path):
            try:
                needs_write = os.path.getsize(file_path) == 0
            except OSError:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                needs_write = True

        if needs_write:
            if not (os.path.exists(_PDF_MJS) and os.path.exists(_WORKER_MJS)):
                raise PdfViewerUnavailable("PDF.js vendor edilmemiş")
            title = display_name or _source_filename(source)
            safe_title = (title.replace("&", "&amp;").replace('"', "&quot;")
                          .replace("<", "&lt;").replace(">", "&gt;"))
            # İndir hedefi: uzak kopyadan açılan PDF'lerde ORİJİNAL URL
            # (kullanıcı dosyayı gerçek kaynağından indirebilsin); gerçekten
            # yerel dosyalarda İndir anlamsızdır (ve görüntüleyiciye dönen
            # bir döngü yaratır) → düğme gizlenir.
            if download_url:
                dl_href = _marker_url(download_url)
                dl_hide = ""
            else:
                dl_href = "#"
                dl_hide = "display:none"
            html = (_HTML_TEMPLATE
                    .replace("__FONT__", css_font_family())
                    .replace("__TITLE__", safe_title)
                    .replace("__SRC_JSON__", _json_for_script(_marker_url(source)))
                    .replace("__DL_HREF__", dl_href.replace('"', "&quot;"))
                    .replace("__DL_HIDE__", dl_hide)
                    .replace("__PDF_MJS__", _file_url(_PDF_MJS))
                    .replace("__WORKER_MJS__", _file_url(_WORKER_MJS)))
            try:
                # ATOMİK YAZIM: doğrudan hedef dosyaya yazılırsa süreç
                # ortada ölür/disk dolar ve BOŞ OLMAYAN parçalı bir HTML
                # kalır; önbellek "boyut != 0" diye onu geçerli sayıp
                # bir daha üretmiyor, sonraki her açılış kırık sayfa
                # gösteriyordu.
                # Düz `open(part, "w")` ayrıca 0644 bırakıyordu (umask'a
                # göre) ve O_EXCL olmadığı için sembolik bağ saldırısına
                # açıktı. atomic_write_text geçici dosyayı 0600 + O_EXCL
                # ile açıp os.replace ile atomik olarak taşıyor.
                atomic_write_text(file_path, html)
            except OSError as exc:
                raise PdfViewerUnavailable(str(exc)) from exc

        # _mark_active BURAYA ÇAĞRILMAZ: burada dosya henüz EKRANDA DEĞİL, sadece
        # üretiliyor. Koruma listesi "bir sekmede açık olan" dosyaları
        # tutmalı; bunu BrowserTab._on_url_changed_for_viewer_ownership
        # yapıyor (sayfa gerçekten yüklendiğinde işaretler, ayrılınca
        # kaldırır). Burada yalnız üretilen dosyayı temizlikten muaf tut.
        _cleanup_old(file_path)
        return _file_url(file_path)


def _cleanup_old(current: str):
    """Geçici PDF varlıklarını SINIRLA.

    İki tür dosya vardır ve ikisi de diski sınırsız büyütebilirdi:

      gem_pdf_viewer_<key>.html   görüntüleyici sayfası (küçük)
      gem_pdf_src_<key>.pdf       indirilmiş kaynak PDF (200 MB'a kadar!)

    ALGORİTMA
      1. Görüntüleyici HTML'lerinden en yeni _KEEP_FILES tanesi kalır;
         açık sekmelerde yüklü olanlar (_ACTIVE_FILES) ve `current`
         HER ZAMAN korunur. (Açık bir sekmenin HTML'i silinirse F5/geri-ileri
         ERR_FILE_NOT_FOUND veriyordu.)
      2. Korunan görüntüleyicilerin ANAHTARLARI hesaplanır. `protected`
         HTML yolları içerir, kaynak PDF yollarını değil; eşleştirme anahtar
         üzerinden yapılır (fetch_pdf_to_temp ve build_viewer_url aynı
         md5(kaynak)[:12] anahtarını türetir).
      3. Kaynak PDF'ler iki sınırla budanır:
           a) SAYI: en yeni _KEEP_SRC_FILES dışında kalanlar,
           b) BOYUT: korunanlar hariç toplam _MAX_SRC_CACHE_BYTES'ı aşarsa
              en eskiden başlanarak.
         Korunan hiçbir dosya silinmez.
      4. Ölü .part dosyaları (yarım kalmış/iptal edilmiş indirmeler) silinir.
         YENİ olanlar atlanır: _cleanup_old, bir indirme sürerken çağrılabilir.

    ÖNCEKİ HALİ: kaynak PDF'ler hiç temizlenmiyordu (sınırsız büyüme),
    önceki turdaki ilk düzeltmede de "kendi sayaçları var" yorumu yazılıp
    gerçekte öyle bir sayaç olmadığı için ortak listeden çıkarılmışlardı.
    Yalnız SAYI sınırı da yetmiyordu: _mark_active her build_viewer_url
    çağrısında çalıştığı için koruma listesi 40 dosyaya kadar şişiyor
    (40 x 200 MB). Bu yüzden BOYUT tavanı da var.
    """
    try:
        protected = set(_ACTIVE_FILES)
        try:
            protected.add(os.path.abspath(current))
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass
        tdir = _temp_dir()

        # --- 1) görüntüleyici HTML'leri ---
        htmls = sorted(glob.glob(os.path.join(tdir, VIEWER_FILE_PREFIX + "*.html")),
                       key=os.path.getmtime, reverse=True)
        for old in htmls[_KEEP_FILES:]:
            if os.path.abspath(old) in protected:
                continue
            try:
                os.remove(old)
            except OSError:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                pass

        # --- 2) korunan anahtarlar ---
        # `protected` GÖRÜNTÜLEYİCİ HTML yollarını içerir, kaynak PDF
        # yollarını değil. Bu yüzden korumayı ANAHTAR üzerinden eşlemek
        # gerekir: açık bir sekmenin görüntüleyicisi korunuyorsa, ona
        # karşılık gelen indirilmiş kaynak PDF'i de korunur (yoksa o
        # sekme ERR_FILE_NOT_FOUND verirdi).
        protected_keys = set()
        for path in protected:
            key = _key_of(path)
            if key:
                protected_keys.add(key)
        # "YÜKLENMEKTE OLAN" dosyalar: sayfa üretildi, sekmeye atandı ama
        # henüz EKRANDA değil. Sekme görüntüleyiciye girince koruma
        # listesine girer. Arada 13+ PDF açılırsa yeni sekmenin dosyası
        # yüklenmeden silinebilirdi.
        recent_keys = set()
        for path in htmls[:_KEEP_FILES]:
            key = _key_of(path)
            if key:
                recent_keys.add(key)

        # --- 3) kaynak PDF'ler ---
        srcs = sorted(glob.glob(os.path.join(tdir, SRC_FILE_PREFIX + "*.pdf")),
                      key=os.path.getmtime, reverse=True)
        protected_srcs = {os.path.abspath(s) for s in srcs
                          if _key_of(s) in protected_keys}
        # Yüklenmekte olanlar: sayı sınırında korunur, boyut sınırında HAYIR.
        recent_srcs = {os.path.abspath(s) for s in srcs
                       if _key_of(s) in recent_keys}
        kept_srcs = set()
        for src in srcs[:_KEEP_SRC_FILES]:
            if os.path.abspath(src) in protected_srcs or os.path.abspath(src) in recent_srcs:
                kept_srcs.add(os.path.abspath(src))

        def _drop(path):
            try:
                os.remove(path)
            except OSError:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                pass

        # 3a) sayı sınırı: en yeni _KEEP_SRC_FILES dışında kalanlar.
        #     Korunan (açık sekmede gösterilen) bir dosya ASLA düşmez.
        for src in srcs[_KEEP_SRC_FILES:]:
            if os.path.abspath(src) in protected_srcs:
                continue
            if os.path.abspath(src) in kept_srcs:
                continue
            _drop(src)

        # --- 3b) BOYUT tavanı ---
        # Bütçeye TÜM kaynaklar dahil edilir; dokunulmaz olan yalnız
        # GERÇEKTEN ekranda olanlardır (protected_srcs). Yüklenmekte olan
        # dosyalar (recent_srcs) gerekirse feda edilir: 512 MiB'lik tavan
        # diskte bırakmaktansa, henüz yüklenmemiş bir sayfanın dosyasını
        # düşürmek yeğdir. Kullanıcı sekmeyi açtığında PDF yeniden indirilir.
        def _cache_bytes():
            total = 0
            for src in glob.glob(os.path.join(tdir, SRC_FILE_PREFIX + "*.pdf")):
                try:
                    total += os.path.getsize(src)
                except OSError:
                    log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                    pass
            return total

        for src in sorted(glob.glob(os.path.join(tdir, SRC_FILE_PREFIX + "*.pdf")),
                          key=os.path.getmtime):
            if _cache_bytes() <= _MAX_SRC_CACHE_BYTES:
                break
            abs_src = os.path.abspath(src)
            if abs_src in protected_srcs:
                continue
            _drop(src)

        # --- 4) ölü .part dosyaları ---
        now = time.time()
        for part in glob.glob(os.path.join(tdir, SRC_FILE_PREFIX + "*.pdf.part")):
            try:
                if now - os.path.getmtime(part) < _ORPHAN_PART_MAX_AGE:
                    continue  # hâlâ süren bir indirme olabilir
                os.remove(part)
            except OSError:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                pass
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass


def should_redirect_to_viewer(url: QUrl) -> bool:
    """Verilen URL ana/alt çerçeve PDF gezinmesi mi (görüntüleyiciye
    yönlendirilmeli mi)? Marker'lı istekler asla yönlendirilmez.

    Yalnızca yol uzantısına bakmak yetmezdi: /download?file=rapor gibi
    Content-Type: application/pdf döndüren uzantısız uç noktalar
    yakalanmıyordu. Bu yüzden (a) tipik uzantısız PDF yolları ve (b) sorgu
    dizesinde .pdf taşıyan parametreler de eşleştirilir.

    Bu KATİ BİR TESPİT DEĞİLDİR, sezgisel bir ön filtredir: kesin doğrulama
    indirme katmanında yapılır (ilk parça b"%PDF" ile karşılaştırılır), yanlış
    eşleşmede kullanıcı yalnızca normal indirme akışına düşer."""
    s = url.toString()
    if _MARKER in s:
        return False
    scheme = url.scheme().lower()
    if scheme not in ("http", "https", "file"):
        return False
    query = url.query() or ""
    # YOL KOMPONENTİ: ham "url.toString()" üzerinde bölmek şema ve host'u
    # da segment sanardı ("https://site.com/pdf" -> ['https:', 'site.com',
    # 'pdf']). url.path() yalnız yolu verir.
    lowered = (url.path() or "").lower()
    if lowered.endswith(".pdf"):
        return True
    # YALNIZCA YOL SEGMENTLERİ üzerinde eşleştir. Önceden ham alt-dize
    # ("/pdf" in url.toString()) aranıyordu; bu, şu adresleri de ele
    # geçiriyordu:
    #   https://en.wikipedia.org/wiki/PDF      (yol: /wiki/PDF)
    #   https://site.com/pdf-guide             (yol: /pdf-guide)
    #   https://pdf.example.com/               (host: pdf.example.com)
    # Kullanıcı makaleyi okumak yerine dosya indiriyordu.
    #
    # Kalan tek belirsizlik: yolun SON segmenti tam olarak "pdf" olan
    # adresler (/api/pdf, /docs/pdf) gerçek PDF uç noktalarıyla
    # "PDF" başlıklı wiki makaleleri (/wiki/PDF) ayırt edilemiyor. Bunlar
    # uç nokta sayılıp eşleştirilir — modülün kendi notuna göre yanlış
    # eşleşme normal indirme akışına düşer, kayıp yoktur.
    segments = [seg for seg in lowered.split("/") if seg]
    if any(seg in ("pdf", "_pdf") for seg in segments):
        return True
    if any(seg in ("rawpdf", "renderpdf") for seg in segments):
        return True
    if any(lowered.endswith("/" + marker) for marker in ("download/pdf",)):
        return True
    # /download?file=rapor.pdf, /view?url=...pdf gibi durumlar
    q = query.lower()
    return any(f"{key}=.pdf" in q or f"{key}=" in q and ".pdf" in q.split(key + "=", 1)[1][:200]
               for key in ("file", "url", "path", "src", "download", "doc"))
