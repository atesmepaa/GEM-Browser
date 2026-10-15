"""
gem:// iç sayfaları — chrome://settings|downloads|history|passwords karşılığı.

NEDEN AYRI BİR MODÜL
---------------------
Bu sayfalar eskiden native QDialog'lardı (settings_dialog.py,
downloads_dialog.py, history_dialog.py, password_manager.py). Chrome'da
olduğu gibi GERÇEK SEKMEDE, adres çubuğunda temiz bir URL ile açılıyorlar.

İÇERİK NEREDEN GELİYOR?
-----------------------
Geçici dosyaya yazıp file:// ile açmak yerine `gem` URL şeması
QWebEngineUrlSchemeHandler ile servis edilir: içerik ANLIK, bellekte
üretilir, DİSKE HİÇBİR ŞEY YAZILMAZ.

Python ↔ JS İLETİŞİMİ
---------------------
Projede zaten var olan desen kullanılır:
  JS → Python : console.log("gemaction:<eylem> <veri>") → CustomWebPage
                .javaScriptConsoleMessage → action_callback →
                MainWindow._handle_internal_page_action
  Python → JS : tab.view.page().runJavaScript("window.__gemApplyData(...)")

GÜVENLİK
--------
* Şema SecureScheme + LocalAccessAllowed olarak kaydedilir; CorsEnabled
  YOK, yani hiçbir dış (http/https) sayfa gem:// kaynaklarına erişemez.
* Sayfaların kendi dosya sistemi erişimi YOK (profile seviyesinde
  LocalContentCanAccessFileUrls kapalı); favicon gibi harici kaynaklar
  kullanılmaz — hepsi inline SVG. Yalnızca <img> değil, CSS dahil hiçbir
  dış kaynak yüklenmez.
* gemaction kanalının kaynak doğrulaması `gem` şeması + beyaz listedeki
  host için YAPILIR (bkz. browser_tab._is_trusted_gem_source).
"""

import os
import time

from PyQt6.QtCore import QBuffer, QUrl
from PyQt6.QtWebEngineCore import (
    QWebEngineUrlRequestJob, QWebEngineUrlScheme, QWebEngineUrlSchemeHandler,
)

from gem_browser import theme as gem_theme

SCHEME = "gem"

# gem:// altındaki geçerli sayfalar — hem handler hem de gemaction kaynak
# doğrulaması bu listeyi kullanır (tek doğruluk kaynağı).
PAGES = ("settings", "downloads", "history", "passwords")


def is_internal_url(url_str: str) -> bool:
    """URL bizim gem:// sayfalarımızdan biri mi? (tam şema+host eşleşmesi)"""
    if not url_str or not url_str.lower().startswith(SCHEME + "://"):
        return False
    return urlparse_host(url_str) in PAGES


def urlparse_host(url_str: str) -> str:
    try:
        return (QUrl(url_str).host() or "").lower()
    except Exception:
        return ""


# Sekme başlığı + simge (chrome:// sekmeleri gibi). Simge adları icons.py
# içindeki mevcut glyph sistemine aittir.
_PAGE_META = {
    "settings": {"icon": "settings", "tr": "Ayarlar", "en": "Settings"},
    "downloads": {"icon": "download", "tr": "İndirmeler", "en": "Downloads"},
    "history": {"icon": "history", "tr": "Geçmiş", "en": "History"},
    "passwords": {"icon": "lock", "tr": "Şifreler", "en": "Passwords"},
}


def page_meta(lang: str) -> dict:
    """{host: {"title":…, "icon":…}} — sekme başlığı/favicon için."""
    key = "tr" if lang == "tr" else "en"
    return {host: {"title": meta[key], "icon": meta["icon"]}
            for host, meta in _PAGE_META.items()}


def register_scheme() -> bool:
    """`gem` şemasını kaydet. QApplication OLUŞTURULMADAN ÖNCE çağrılmalı.

    main.py en başında çağırır. Qt aynı şemayı iki kez kaydetmeye izin
    vermez; bu yüzden ikinci çağrı sessizce geçilir.

    Dönüş değeri: şema kayıtta mı. PyQt6'da registerScheme() void olduğu
    için sonuç QWebEngineUrlScheme.schemeByName ile DOĞRULANIR.
    """
    if SCHEME in _REGISTERED:
        return True
    scheme = QWebEngineUrlScheme(SCHEME.encode("utf-8"))
    # gem://settings → host kısmı "settings" olsun (Syntax.Path değil Host).
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    # setDefaultPort() çağrılmıyor: Qt'nin varsayılanı zaten "port yok"
    # (PortUnspecified), yani gem://settings YALNIZCA bu biçimde geçerli.
    scheme.setFlags(
        QWebEngineUrlScheme.Flag.SecureScheme
        | QWebEngineUrlScheme.Flag.LocalAccessAllowed
    )
    # NOT: CorsEnabled BİLEREK verilmiyor — dış siteler gem:// kaynaklarına
    # erişemez (chrome://settings'in de CORS izni yoktur).
    QWebEngineUrlScheme.registerScheme(scheme)
    try:
        ok = QWebEngineUrlScheme.schemeByName(SCHEME.encode("utf-8")) is not None
    except Exception:
        ok = False
    if ok:
        _REGISTERED.add(SCHEME)
    return ok


_REGISTERED = set()


# ---------------------------------------------------------------------------
# HTML altyapısı
# ---------------------------------------------------------------------------

# new_tab.py ile aynı görsel dil: aynı CSS custom property'leri, aynı font
# ailesi, aynı köşe yarıçapları (window.py QSS'indeki #1a1a1a/#242424 paleti).
_BASE_CSS = """
:root {
  --bg:        __bg__;
  --panel:     __panel__;
  --card:      __card__;
  --card-hover:__card_hover__;
  --border:    __border__;
  --text:      __text__;
  --muted:     __muted__;
  --accent:    __accent__;
  --accent-text: __accent_text__;
  --danger:    #e5534b;
  --radius:    10px;
}
* { box-sizing: border-box; }
/* NOT: `height: 100%` DEĞİL `min-height: 100%`.
   Sabit `height:100%` + `overflow-x:hidden` (overflow-y'ı dolaylı olarak
   'auto' yapar) body'yi KENDİ İÇİNDE kaydırılabilir bir konteynere
   dönüştürüyordu: dış sayfa kaymadığı için en alttaki satırlar alt
   çubuğun (position:fixed) arkasında kalıyordu ve sayfa en alta
   getirildiğinde bile görünmüyordu. */
html, body { min-height: 100%; }
/* Sabit alt çubuk yüksekliği: JS (window.__gemSyncFooter) ölçüp
   --footer-h değişkenine yazar; body'nin alt boşluğu buna göre ayarlanır
   ki en alttaki satır çubuğun arkasında kalmasın. JS çalışmazsa
   başlangıçtaki 84px tahmini devreye girer. */
body {
  margin: 0; padding: 0 0 calc(var(--footer-h, 84px) + 28px) 0;
  font-family: 'Segoe UI', 'Ubuntu', system-ui, -apple-system, sans-serif;
  background: var(--bg); color: var(--text); font-size: 14px;
  -webkit-font-smoothing: antialiased;
  /* Yatay scrollbar normalde ASLA çıkmamalı; yine de son savunma. */
  overflow-x: hidden;
}
.page { max-width: 860px; margin: 0 auto; padding: 28px 24px 0;
  overflow-x: hidden; min-width: 0; }
header.page-head { display:flex; align-items:center; gap:14px; margin-bottom: 22px;
  min-width: 0; flex-wrap: wrap; }
header.page-head h1 { font-size: 1.6rem; font-weight: 600; margin:0; letter-spacing:.2px;
  min-width: 0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
header.page-head .sub { color: var(--muted); font-size: .9rem;
  min-width: 0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
header.page-head .spacer { flex:1 1 0; min-width:0; }
.spacer { flex: 1; }
.section { background: var(--panel); border: 1px solid var(--border);
  border-radius: var(--radius); margin-bottom: 18px; overflow: hidden;
  min-width: 0; }
.section > h2 { font-size: .82rem; font-weight: 600; letter-spacing: .9px;
  text-transform: uppercase; color: var(--muted);
  padding: 14px 18px 0; margin: 0; }
.section .body { padding: 14px 18px 18px; }
.row { display:flex; align-items:center; gap: 14px;
  padding: 11px 0; border-top: 1px solid var(--border); }
.section .body > .row:first-child { border-top: none; }
/* min-width:0 — flex çocukları kendi içerik genişliği kadar büyüyüp
   satırı taşırmasın (aksi halde sağdaki kontrol pencere dışına çıkar) */
.row .grow { flex:1; min-width: 0; }
.row .label { font-size: .93rem; }
.row .desc { color: var(--muted); font-size: .8rem; margin-top: 2px;
  line-height: 1.45; }
.row .ctl { flex: 0 0 auto; display:flex; align-items:center; gap: 8px;
  min-width: 0; flex-wrap: wrap; justify-content: flex-end; }
input[type=text], input[type=password], input[type=number], select {
  background: var(--card); color: var(--text);
  border: 1px solid var(--border); border-radius: 7px;
  padding: 8px 10px; font-family: inherit; font-size: .9rem;
  outline: none; min-width: 0; max-width: 100%; width: 100%; }
input:focus, select:focus { border-color: var(--accent);
  box-shadow: 0 0 0 3px __accent_soft__; }
select { cursor: pointer; }
input[type=color] { width: 44px; height: 34px; padding: 2px; cursor: pointer;
  background: var(--card); border: 1px solid var(--border); border-radius: 7px; }
button { font-family: inherit; font-size: .87rem; font-weight: 500;
  border-radius: 7px; padding: 8px 15px; cursor: pointer;
  border: 1px solid var(--border); background: var(--card); color: var(--text);
  transition: background .15s ease, border-color .15s ease; }
button:hover { background: var(--card-hover); border-color: var(--accent); }
button.primary { background: var(--accent); color: var(--accent-text);
  border-color: var(--accent); }
button.primary:hover { filter: brightness(1.08); }
button.danger { color: var(--danger); border-color: rgba(229,83,75,.45); }
button.danger:hover { background: rgba(229,83,75,.12); border-color: var(--danger); }
/* Devre dışı buton: gem://passwords sayfasında kasa kilitliyken
   "Ekle / CSV içe aktar / CSV dışa aktar" butonları pasifleşir. */
button[disabled], button:disabled { opacity: .38; cursor: default; }
button[disabled]:hover, button:disabled:hover { background: var(--card);
  border-color: var(--border); filter: none; }
.switch { position: relative; width: 42px; height: 24px; flex: 0 0 auto;
  cursor: pointer; }
.switch input { opacity: 0; width: 0; height: 0; }
/* Klavye ile odaklanınca görünmez input'un yerine halka çizilir. */
.switch input:focus-visible ~ .track { box-shadow: 0 0 0 3px __accent_soft__; }
.switch .track { position:absolute; inset:0; background: var(--card-hover);
  border: 1px solid var(--border); border-radius: 12px; transition: .18s; }
.switch .knob { position:absolute; top:4px; left:3px; width:16px; height:16px;
  border-radius:50%; background: var(--muted); transition: .18s; }
.switch input:checked + .track { background: var(--accent); border-color: var(--accent); }
/* NOT: `+` DEĞİL `~` — .knob, input'un ARDINDAN GELEN İKİNCİ kardeş
   (.track birincisi). `input:checked + .knob` bu yüzden HİÇ eşleşmiyordu:
   track vurgu rengine dönüyor ama topuz yerinde kalıyordu, yani anahtar
   "basılı buton" gibi görünüyordu. Genel kardeş seçicisi `~` doğrusu. */
.switch input:checked ~ .knob { transform: translateX(20px); background: var(--accent-text); }
.sticky-actions { position: fixed; left:0; right:0; bottom:0; z-index: 20;
  display:flex; gap: 10px; align-items:center; justify-content:flex-end;
  padding: 14px 24px; background: var(--panel);
  border-top: 1px solid var(--border); }
.sticky-actions .note { margin-right: auto; color: var(--muted); font-size: .82rem; }
.empty { text-align:center; color: var(--muted); padding: 46px 20px; }
.empty .glyph { font-size: 2.1rem; display:block; margin-bottom: 10px; opacity:.65; }
.list-item { display:flex; align-items:center; gap: 12px;
  padding: 12px 0; border-top: 1px solid var(--border); }
.list-item:first-child { border-top: none; }
.list-item .main { flex:1; min-width:0; }
.list-item .acts { display:flex; gap:6px; flex: 0 0 auto; }
/* NOT: .t/.s KAPSANAN SEÇİCİ DEĞİLDİR (`.list-item .t` değil, `.t`).
   Tablo hücreleri de <div class="t">/<div class="s"> kullanıyor ve
   kapsayıcı seçici yalnız liste satırlarına uygulandığı için dosya yolu
   gibi uzun metinler tabloda kırpılmıyor, sütunu viewport dışına itiyordu
   ("BOYUT" başlığı "BO" diye kesiliyordu). */
.t { font-size: .93rem; overflow:hidden; text-overflow:ellipsis;
  white-space: nowrap; }
.s { color: var(--muted); font-size: .8rem; margin-top:3px;
  overflow:hidden; text-overflow:ellipsis; white-space: nowrap; }
.badge { display:inline-block; padding: 2px 8px; border-radius: 999px;
  font-size: .72rem; border: 1px solid var(--border); color: var(--muted); }
.badge.active { color: var(--accent); border-color: var(--accent); }
.badge.ok     { color: #3fb950; border-color: rgba(63,185,80,.5); }
.badge.err    { color: var(--danger); border-color: rgba(229,83,75,.5); }
.bar { height: 4px; border-radius: 3px; background: var(--card-hover);
  overflow:hidden; margin-top: 7px; max-width: 340px; }
.bar > i { display:block; height:100%; background: var(--accent);
  border-radius: 3px; transition: width .25s ease; }
.warnbox { display:none; margin: 0 0 14px; padding: 10px 14px; border-radius: 8px;
  background: rgba(229,83,75,.12); border: 1px solid rgba(229,83,75,.4);
  color: var(--danger); font-size: .86rem; }
.warnbox.show { display:block; }
/* ---------------------------------------------------------------------
   LİSTE SATIRLARI — CSS GRID (taşma düzeltmesi, 2. tur)
   ---------------------------------------------------------------------
   Sorun: `<table class="grid">` + `table-layout: fixed` çözümü işe
   YARAMADI. Sebebi: "İŞLEMLER" hücresine `overflow: visible` verilmişti;
   butonlar hücrenin ayrıldığı %20/%16/%10'luk alanı aşıp tablonun DIŞINA
   taşıyor, `body { overflow-x: hidden }` ise onları sessizce KIRPIYORDU.
   Ne yatay scrollbar çıkıyordu ne de sütun küçülüyordu — buton
   görünmez şekilde kesiliyordu ("Klasörde göster", "Değiştir").

   Çözüm: tablo yerine CSS Grid satırları.
     * Metin sütunları `minmax(0, Nfr)` → içerik ne olursa olsun
       esneyip KÜÇÜLEBİLİR (minmax(0,…) olmadan 1fr, içeriğin
       minimumuna inemez ve taşma yaratır).
     * "İŞLEMLER" sütunu `max-content` + `justify-self: end` → buton
       grubu KENDİ DOĞAL GENİŞLİĞİNİ alır, hiçbir koşulda kesilmez;
       kırpma kazancı metin sütunlarından gelir.
     * Butonlar ikon + `title` (tooltip) → sabit ~34px genişlik.
     * `.scroll-x` konteynerine `overflow-x: auto` → çok dar pencerede
       son savunma: içerik görünmez kesilmez, kullanıcı kaydırabilir.
   --------------------------------------------------------------------- */
.scroll-x { overflow-x: auto; overflow-y: hidden; min-width: 0; }
.gr { display: grid; gap: 0 12px; align-items: center; }
.gr > .c { min-width: 0; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; }
.gr > .c .t { display:block; }
.gr > .c .s { display:block; margin-top:3px; }
.gr > .num { text-align: right; }
.gr > .acts { justify-self: end; white-space: nowrap; overflow: visible;
  display: inline-flex; gap: 6px; }

.gr-head { font-size:.72rem; letter-spacing:.7px; text-transform: uppercase;
  color: var(--muted); font-weight: 600; padding: 8px 0;
  border-bottom: 1px solid var(--border); margin-bottom: 2px; }
.gr-row { padding: 11px 0; border-bottom: 1px solid var(--border); }
.gr-row:last-child { border-bottom: none; }
.gr-row:hover { background: var(--card-hover); }

/* Sütun şablonları — başlık ve satırlar AYNI şablonu kullanır, hizalıdır.
   Son sütun her zaman max-content (butonlar) → asla kesilmez. */
.gr-dl  { grid-template-columns: minmax(0, 2.4fr) minmax(0, 1.1fr) max-content minmax(0, 1fr) max-content; }
.gr-hst { grid-template-columns: minmax(0, 1.3fr) minmax(0, 2.2fr) max-content max-content; }
.gr-pw  { grid-template-columns: minmax(0, 1.6fr) minmax(0, 1.3fr) max-content max-content; }

/* Çok dar pencerede ikincil sütunlar gizlenir; birincil metin + işlemler
   kalır. Tamamen sığmayan en uç durumda .scroll-x kaydırma devreye girer. */
@media (max-width: 620px) {
  .gr-dl  { grid-template-columns: minmax(0, 1fr) max-content max-content; }
  .gr-dl  > .c.hide-xs, .gr-head > .hide-xs { display: none; }
  .gr-hst { grid-template-columns: minmax(0, 1fr) max-content; }
  .gr-hst > .c.hide-xs, .gr-head > .hide-xs { display: none; }
  .gr-pw  { grid-template-columns: minmax(0, 1fr) max-content; }
  .gr-pw  > .c.hide-xs, .gr-head > .hide-xs { display: none; }
}

/* İkon butonu: sabit boyut → "İŞLEMLER" sütunu dar ve sabit kalır */
button.ico { padding: 0; width: 34px; height: 30px; flex: 0 0 auto;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: .95rem; line-height: 1; }
"""

# JS → Python kanalı. Yeni bir mekanizma icat etmek yerine projedeki mevcut
# gemaction deseni kullanılıyor.
_BASE_JS = """
// Python -> JS veri akışı. window.py her güncellemede bunu çağırır.
//
// YARIŞ KOŞULU DÜZELTMESİ: Python, sekme daha yüklenmeden de veri
// gönderebilir (ör. _open_password_manager sekmeyi AÇIP hemen ardından
// veri yolluyor). Bu durumda sayfa betikleri henüz çalışmamış olur ve
// "window.__gemApplyData is not a function" hatası verilirdi. Bu yüzden
// veri önce __gemPending'te BUFFERLANIR; __gemRender tanımlanır tanımlanmaz
// (sayfa betiklerinin sonunda) kalan veri otomatik uygulanır.
window.__gemPending = window.__gemPending || null;

window.__gemApplyData = function (json) {
  window.__gemPending = json;
  if (typeof window.__gemRender !== 'function') { return; }  // sayfa henüz hazır değil
  window.__gemFlush();
};

window.__gemFlush = function () {
  if (window.__gemPending === null || typeof window.__gemRender !== 'function') { return; }
  var json = window.__gemPending;
  window.__gemPending = null;
  var d;
  try { d = JSON.parse(json); } catch (e) { return; }
  try { window.__gemRender(d); } catch (e) { console.error(e); }
};

// JS -> Python kanalı (gemaction://). Python tarafında eylem adı beyaz
// listeye göre filtrelenir ve kaynak sayfa gem:// olarak doğrulanır.
window.gemAction = function (name, payload) {
  var arg = payload === undefined ? '' : ' ' + encodeURIComponent(payload);
  console.log('gemaction:' + name + arg);
};

// Klavye kısayolları
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') window.gemAction('cancel');
});

// Alt sabit çubuk (İptal/Kaydet) yüksekliği ölçümü.
// Çubuk position:fixed olduğu için içeriğin ALTINDA kalır; en alttaki
// satırlar (ör. "Kapanışta otomatik temizle") çubuğun ARKASINDA kalıyordu.
// Gerçek yüksekliği CSS değişkenine yazıp body'ye padding-bottom
// uyguluyoruz; ResizeObserver ile responsive/yazı tipi değişimlerinde de
// güncel kalır (sabit px yerine — çubuk dar pencerede 2 satıra sarabilir).
window.__gemSyncFooter = function () {
  var f = document.querySelector('.sticky-actions');
  var de = document.documentElement;
  if (!f) { de.style.setProperty('--footer-h', '0px'); return; }
  var h = Math.ceil(f.getBoundingClientRect().height);
  de.style.setProperty('--footer-h', h + 'px');
};

function $(id) { return document.getElementById(id); }
function esc(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
function showWarn(msg) {
  var w = $('warnbox');
  if (!w) return;
  if (msg) { w.textContent = msg; w.classList.add('show'); }
  else { w.textContent = ''; w.classList.remove('show'); }
}
function fmtBytes(n) {
  if (!n || n <= 0) return '';
  var mb = n / (1024 * 1024);
  if (mb >= 1) return mb.toFixed(1) + ' MB';
  return (n / 1024).toFixed(0) + ' KB';
}
function fmtTime(epoch) {
  if (!epoch) return '';
  try {
    var d = new Date(epoch * 1000);
    var p = function (x) { return String(x).padStart(2, '0'); };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
           ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  } catch (e) { return ''; }
}
"""


def esc(value) -> str:
    """HTML kaçışı. Yalnızca bizim ürettiğimiz sabit etiketlerle kullanılır
    (başlık/çeviri metinleri), ama yine de savunmacı."""
    return (str(value or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _theme_css(settings: dict) -> str:
    """Aktif temaya göre CSS custom property değerleri (new_tab.py ile aynı palet)."""
    light = (settings.get("ui_theme") or "dark") == "light"
    accent = gem_theme.get_accent_color(settings)
    if light:
        vals = dict(bg="#f2f2f4", panel="#ffffff", card="#f6f6f8",
                    card_hover="#ececf1", border="#dcdce3",
                    text="#1a1a1a", muted="#63636e")
    else:
        vals = dict(bg="#16161a", panel="#1f1f24", card="#26262c",
                    card_hover="#303038", border="#33333d",
                    text="#f2f2f5", muted="#9a9aa8")
    vals["accent"] = accent
    vals["accent_text"] = gem_theme.readable_text_color(accent)
    out = _BASE_CSS
    for key, value in vals.items():
        out = out.replace("__%s__" % key, str(value))
    out = out.replace("__accent_soft__", gem_theme.to_rgba(accent, 0.25))
    return out


def _shell(page_host: str, title: str, lang: str, settings: dict,
           body_html: str, page_js: str) -> str:
    """Tüm gem:// sayfalarının ortak HTML iskeleti."""
    tr = lang == "tr"
    sub = {
        "settings": ("Tarayıcı ayarları" if tr else "Browser settings"),
        "downloads": ("Bu cihazdaki indirmeler" if tr else "Downloads on this device"),
        "history": ("Bu cihazdaki geçmiş" if tr else "History on this device"),
        "passwords": ("Kayıtlı parolalar" if tr else "Saved passwords"),
    }.get(page_host, "")
    return f"""<!DOCTYPE html>
<html lang="{esc(lang)}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<style>{_theme_css(settings)}</style>
</head>
<body data-page="{esc(page_host)}">
<div class="page">
  <header class="page-head">
    <h1>{esc(title)}</h1>
    <div class="sub">{esc(sub)}</div>
  </header>
  {body_html}
</div>
<script>
{_BASE_JS}
</script>
<script>
{page_js}
// Sayfa hazır: Python'dan daha önce gelmiş veri varsa şimdi uygula.
try {{ window.__gemFlush(); }} catch (e) {{ console.error(e); }}
try {{ window.__gemSyncFooter(); }} catch (e) {{ console.error(e); }}
// Alt çubuk yüksekliği değişirse (dar pencerede 2 satıra sarılma, yazı
// tipi/ekran ölçeği) içerik alanının alt boşluğu anında güncellenir.
try {{
  var __f = document.querySelector('.sticky-actions');
  if (__f && window.ResizeObserver) {{
    new ResizeObserver(function () {{ window.__gemSyncFooter(); }}).observe(__f);
  }}
  window.addEventListener('resize', window.__gemSyncFooter);
}} catch (e) {{ console.error(e); }}
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# gem://settings
# ---------------------------------------------------------------------------

_SETTINGS_BODY = """
<div class="warnbox" id="warnbox"></div>

<div class="section">
  <h2>{general}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{lang_lbl}</div>
      <div class="desc">{lang_desc}</div></div>
      <div class="ctl"><select id="language">
        <option value="tr">Türkçe</option><option value="en">English</option>
      </select></div></div>
    <div class="row"><div class="grow"><div class="label">{search_lbl}</div>
      <div class="desc">{search_desc}</div></div>
      <div class="ctl"><select id="search_engine"></select></div></div>
    <div class="row" id="row_custom_engine"><div class="grow">
      <div class="label">{custom_lbl}</div>
      <div class="desc">{custom_desc}</div></div>
      <div class="ctl"><input type="text" id="custom_search_url" size="34"></div></div>
  </div>
</div>

<div class="section">
  <h2>{appearance}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{theme_lbl}</div>
      <div class="desc">{theme_desc}</div></div>
      <div class="ctl"><select id="ui_theme">
        <option value="dark">{dark}</option><option value="light">{light}</option>
      </select></div></div>
    <div class="row"><div class="grow"><div class="label">{accent_lbl}</div>
      <div class="desc">{accent_desc}</div></div>
      <div class="ctl">
        <input type="color" id="accent_color_pick">
        <button id="accent_reset">{reset}</button>
      </div></div>
    <div class="row"><div class="grow"><div class="label">{bg_lbl}</div>
      <div class="desc" id="bg_status">{bg_none}</div></div>
      <div class="ctl">
        <button id="bg_choose">{choose}</button>
        <button id="bg_reset">{reset}</button>
      </div></div>
    <div class="row"><div class="grow"><div class="label">{darkweb_lbl}</div>
      <div class="desc">{darkweb_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="force_dark_web">
        <span class="track"></span><span class="knob"></span></label></div></div>
  </div>
</div>

<div class="section">
  <h2>{privacy}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{adblock_lbl}</div>
      <div class="desc">{adblock_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="adblock_enabled">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{suggest_lbl}</div>
      <div class="desc">{suggest_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="search_suggestions">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{vault_lbl}</div>
      <div class="desc">{vault_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="vault_session_unlock">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{perms_lbl}</div>
      <div class="desc" id="perms_count">{perms_desc}</div></div>
      <div class="ctl"><button class="danger" id="clear_perms">{clear_perms}</button></div></div>
  </div>
</div>

<div class="section">
  <h2>{content}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{js_lbl}</div>
      <div class="desc">{js_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="js_enabled">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{img_lbl}</div>
      <div class="desc">{img_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="load_images">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{auto_lbl}</div>
      <div class="desc">{auto_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="auto_restore_tabs">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{autoplay_lbl}</div>
      <div class="desc">{autoplay_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="media_autoplay">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{suspend_lbl}</div>
      <div class="desc">{suspend_desc}</div></div>
      <div class="ctl"><select id="tab_suspend_minutes"></select></div></div>
    <div class="row"><div class="grow"><div class="label">{maxlive_lbl}</div>
      <div class="desc">{maxlive_desc}</div></div>
      <div class="ctl"><select id="max_live_tabs"></select></div></div>
  </div>
</div>

<div class="section">
  <h2>{system}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{hw_lbl}</div>
      <div class="desc">{hw_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="hardware_acceleration">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{ram_lbl}</div>
      <div class="desc">{ram_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="low_ram_mode">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{default_lbl}</div>
      <div class="desc" id="default_status">{default_desc}</div></div>
      <div class="ctl"><button id="set_default">{set_default}</button></div></div>
  </div>
</div>

<div class="section">
  <h2>{vpn}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{vpn_lbl}</div>
      <div class="desc">{vpn_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="vpn_enabled">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{vpnhost_lbl}</div>
      <div class="desc">{vpnhost_desc}</div></div>
      <div class="ctl"><input type="text" id="vpn_host" size="22"
        placeholder="auto"></div></div>
    <div class="row"><div class="grow"><div class="label">{vpnport_lbl}</div>
      <div class="desc" id="vpn_port_desc">{vpnport_desc}</div></div>
      <div class="ctl"><input type="number" id="vpn_port" min="1" max="65535" step="1"></div></div>
  </div>
</div>

<div class="section">
  <h2>{data}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{cleardata_lbl}</div>
      <div class="desc">{cleardata_desc}</div></div>
      <div class="ctl"><button class="danger" id="clear_data">{cleardata}</button></div></div>
    <div class="row"><div class="grow"><div class="label">{onexit_lbl}</div>
      <div class="desc">{onexit_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="clear_data_on_exit">
        <span class="track"></span><span class="knob"></span></label></div></div>
  </div>
</div>

<div class="sticky-actions">
  <span class="note" id="restart_note"></span>
  <button onclick="window.gemAction('cancel')">{cancel}</button>
  <button class="primary" onclick="doSave()">{save}</button>
</div>
"""

_SETTINGS_L10N = {
    "tr": dict(
        title="Ayarlar", general="Genel", appearance="Görünüm", privacy="Gizlilik",
        content="İçerik", system="Sistem", vpn="VPN / Tor", data="Veriler",
        lang_lbl="Dil", lang_desc="Arayüz dili. Değişiklik hemen uygulanır.",
        search_lbl="Arama motoru", search_desc="Adres çubuğunda arama yaparken kullanılacak motor.",
        custom_lbl="Özel arama URL'si",
        custom_desc="Boş bırakırsanız sistemde kurulu Tor ağı otomatik kullanılır. {q} yer tutucusu desteklenir.",
        theme_lbl="Tema", theme_desc="Arayüzün koyu veya açık görünümü.",
        dark="Koyu", light="Açık",
        accent_lbl="Vurgu rengi", accent_desc="Düğme, simge ve bağlantı renkleri.",
        reset="Sıfırla", choose="Görsel seç",
        bg_lbl="Yeni sekme arkaplanı", bg_none="Varsayılan gradyan kullanılıyor.",
        darkweb_lbl="Koyu temaya zorla", darkweb_desc="Web sayfalarını da koyu temada gösterir.",
        adblock_lbl="Reklam engelleme", adblock_desc="Filtre listelerini kullanarak reklamları ve izleyicileri engelle.",
        suggest_lbl="Arama önerileri", suggest_desc="Adres çubuğunda yazarken öneri göster.",
        vault_lbl="Kasayı oturum boyunca açık tut", vault_desc="Kapalıyken kasa 10 dakika sonra kendiliğinden kilitlenir.",
        perms_lbl="Site izinleri", perms_desc="Kayıtlı izin kararı yok.",
        clear_perms="İzinleri sıfırla",
        js_lbl="JavaScript", js_desc="JavaScript'e izin ver. Kapatmak bazı siteleri bozar.",
        img_lbl="Resimleri yükle", img_desc="Sayfalardaki görselleri indir ve göster.",
        auto_lbl="Sekmeleri otomatik geri yükle", auto_desc="Açılışta önceki sekmeleri sormadan geri getir.",
        autoplay_lbl="Videoları otomatik oynat", autoplay_desc="Tıklama beklemeden başlat (daha fazla veri kullanımı).",
        suspend_lbl="Sekme uyutma süresi", suspend_desc="Arka plandaki sekmeyi bu süre hareketsizlikten sonra uyut.",
        maxlive_lbl="Azami canlı sekme", maxlive_desc="Sınıri aşan en eski arka plan sekmesi uyutulur.",
        hw_lbl="Donanım hızlandırma", hw_desc="GPU hızlandırmayı kapatmak yeniden başlatmayı gerektirir.",
        ram_lbl="Düşük RAM modu", ram_desc="Bellek tasarrufu için tarayıcıyı kısıtlar. Yeniden başlatma gerekir.",
        default_lbl="Varsayılan tarayıcı", default_desc="Sistem varsayılan tarayıcısı olarak ayrılmadı.",
        set_default="Yap",
        vpn_lbl="VPN etkin", vpn_desc="Tor ağı üzerinden trafik. Bağlantı yapılırsa IP adresiniz gizlenir.",
        vpnhost_lbl="Tor / SOCKS5 sunucusu", vpnhost_desc="Boş bırakırsanız otomatik Tor kullanılır.",
        vpnport_lbl="Port", vpnport_desc="1-65535 aralığında olmalı.",
        cleardata_lbl="Tarama verilerini temizle", cleardata_desc="Çerez, önbellek, geçmiş ve indirme listesi.",
        cleardata="Temizle",
        onexit_lbl="Kapanışta otomatik temizle", onexit_desc="Çerez ve önbelleği kapatırken sil.",
        cancel="İptal", save="Kaydet",
    ),
    "en": dict(
        title="Settings", general="General", appearance="Appearance", privacy="Privacy",
        content="Content", system="System", vpn="VPN / Tor", data="Data",
        lang_lbl="Language", lang_desc="Interface language. Applies immediately.",
        search_lbl="Search engine", search_desc="Used when searching from the address bar.",
        custom_lbl="Custom search URL",
        custom_desc="Leave empty to use the system Tor network automatically. Supports a {q} placeholder.",
        theme_lbl="Theme", theme_desc="Dark or light appearance of the interface.",
        dark="Dark", light="Light",
        accent_lbl="Accent color", accent_desc="Button, icon and link colors.",
        reset="Reset", choose="Choose image",
        bg_lbl="New tab background", bg_none="Using the default gradient.",
        darkweb_lbl="Force dark theme", darkweb_desc="Render web pages in dark theme too.",
        adblock_lbl="Ad blocking", adblock_desc="Block ads and trackers using filter lists.",
        suggest_lbl="Search suggestions", suggest_desc="Show suggestions while typing in the address bar.",
        vault_lbl="Keep vault unlocked for the session", vault_desc="When off, the vault locks itself after 10 minutes.",
        perms_lbl="Site permissions", perms_desc="No saved permission decisions.",
        clear_perms="Reset permissions",
        js_lbl="JavaScript", js_desc="Allow JavaScript. Disabling breaks some sites.",
        img_lbl="Load images", img_desc="Download and display images on pages.",
        auto_lbl="Restore tabs automatically", auto_desc="Restore previous tabs on startup without asking.",
        autoplay_lbl="Autoplay videos", autoplay_desc="Start without a click (uses more data).",
        suspend_lbl="Tab suspend delay", suspend_desc="Sleep an inactive background tab after this delay.",
        maxlive_lbl="Maximum live tabs", maxlive_desc="The oldest background tab is suspended when the limit is exceeded.",
        hw_lbl="Hardware acceleration", hw_desc="Turning GPU acceleration off requires a restart.",
        ram_lbl="Low RAM mode", ram_desc="Restricts the browser to save memory. Requires a restart.",
        default_lbl="Default browser", default_desc="Not set as the system default browser.",
        set_default="Set",
        vpn_lbl="VPN enabled", vpn_desc="Traffic goes through the Tor network; your IP address is hidden.",
        vpnhost_lbl="Tor / SOCKS5 host", vpnhost_desc="Leave empty to use Tor automatically.",
        vpnport_lbl="Port", vpnport_desc="Must be between 1 and 65535.",
        cleardata_lbl="Clear browsing data", cleardata_desc="Cookies, cache, history and the download list.",
        cleardata="Clear",
        onexit_lbl="Clear on exit", onexit_desc="Delete cookies and cache when closing.",
        cancel="Cancel", save="Save",
    ),
}

_SETTINGS_JS = """
var S = { baseline: {}, engines: [], suspend: [], maxlive: [],
          accent: '', custom: '', restart: [], msg: {}, t: {}, accentDefault: '#3daee9' };

function fill(sel, list, current) {
  var el = $(sel); el.innerHTML = '';
  list.forEach(function (item) {
    var o = document.createElement('option');
    o.value = item.value; o.textContent = item.label;
    el.appendChild(o);
  });
  el.value = String(current);
}

window.__gemRender = function (d) {
  var s = d.settings || {};
  S.baseline = s;
  S.engines = d.search_engines || [];
  S.suspend = d.suspend_options || [];
  S.maxlive = d.max_live_options || [];
  S.restart = d.restart_keys || [];
  S.msg = d.langMsg || {};
  S.t = d.t || {};
  S.accentDefault = d.accent_default || '#3daee9';
  S.lang = d.lang || 'tr';

  $('language').value = s.language || 'tr';
  fill('search_engine', S.engines, s.search_engine || 'brave');
  $('custom_search_url').value = s.custom_search_url || '';
  $('ui_theme').value = s.ui_theme || 'dark';
  $('accent_color_pick').value = S.accent = (s.accent_color_effective || '#3daee9');
  $('bg_status').textContent = s.new_tab_background_name ||
    (S.lang === 'tr' ? 'Varsayılan gradyan kullanılıyor.'
                      : 'Using the default gradient.');
  S.bgSrc = '';        // seçilip KAYDET'e basılmayı bekleyen kaynak yol
  S.bgCleared = false;

  ['force_dark_web', 'adblock_enabled', 'search_suggestions', 'vault_session_unlock',
   'js_enabled', 'load_images', 'auto_restore_tabs', 'media_autoplay',
   'hardware_acceleration', 'low_ram_mode', 'vpn_enabled', 'clear_data_on_exit'
  ].forEach(function (k) { $(k).checked = !!s[k]; });

  fill('tab_suspend_minutes', S.suspend, s.tab_suspend_minutes);
  fill('max_live_tabs', S.maxlive, s.max_live_tabs);
  $('vpn_host').value = s.vpn_host || '';
  $('vpn_port').value = s.vpn_port || 9050;

  var n = s.origin_permission_count || 0;
  $('perms_count').textContent = S.lang === 'tr'
    ? (n ? (n + ' site için izin kararı kayıtlı.')
          : 'Kayıtlı izin kararı yok.')
    : (n ? (n + ' saved site permission decision(s).')
          : 'No saved permission decisions.');
  $('default_status').textContent = d.is_default_browser
    ? (S.lang === 'tr' ? 'GEM Browser sistem varsayılan tarayıcısı olarak ayarlı.'
                       : 'GEM Browser is the system default browser.')
    : (S.lang === 'tr' ? 'Sistem varsayılan tarayıcısı olarak ayrılmadı.'
                       : 'Not set as the system default browser.');

  S.clearPerms = false;
  showWarn('');
  syncEngineRow();
};

function syncEngineRow() {
  $('row_custom_engine').style.display =
    $('search_engine').value === 'custom' ? '' : 'none';
}

// Onay kutuları için .value DEĞİL .checked okunur: bir checkbox'un value
// özniteliği işaretli/işaretli değil durumundan BAĞIMSIZ olarak hep "on"
// kalır; .value okunduğunda kullanıcının yaptığı değişiklik sessizce yok
// sayılıyordu.
var BOOL_FIELDS = ['force_dark_web', 'adblock_enabled', 'search_suggestions',
  'vault_session_unlock', 'js_enabled', 'load_images', 'auto_restore_tabs',
  'media_autoplay', 'hardware_acceleration', 'low_ram_mode', 'vpn_enabled',
  'clear_data_on_exit'];

function doSave() {
  showWarn('');
  var out = {};

  BOOL_FIELDS.forEach(function (k) { out[k] = !!$(k).checked; });

  ['language', 'ui_theme', 'search_engine', 'custom_search_url', 'vpn_host',
   'tab_suspend_minutes', 'max_live_tabs'
  ].forEach(function (k) { out[k] = $(k).value; });

  // Vurgu rengi yalnızca GERÇEKTEN değiştiyse gönderilir; Python tarafında
  // boş string "varsayılana dön" anlamına gelir.
  if ($('accent_color_pick').value.toLowerCase() !== String(S.accent).toLowerCase()) {
    out.accent_color = $('accent_color_pick').value;
  }
  if (S.bgCleared) out._clear_bg = 1;
  if (S.bgSrc) out.new_tab_background_src = S.bgSrc;

  // Port doğrulaması (1-65535) — eski dialogda bu kontrol YOKTU ve geçersiz
  // port VPN'in sessizce kurulmamasına yol açıyordu.
  var p = parseInt($('vpn_port').value, 10);
  if (isNaN(p) || p < 1 || p > 65535) {
    showWarn(S.msg.invalidPort || 'Invalid port');
    $('vpn_port').value = 9050;
    return;
  }
  out.vpn_port = p;

  if (S.clearPerms) out._clear_permissions = 1;
  window.gemAction('save_settings', JSON.stringify(out));
}

// Python, "Görsel seç" diyaloğundan sonra seçilen YOLU buraya gönderir.
// Dosya HİÇBİR ZAMAN bu anda kopyalanmaz — kopyalama yalnızca "Kaydet"
// eyleminde, Python tarafında yapılır (İptal geri alabildiği için).
window.__gemBackgroundPicked = function (path) {
  S.bgSrc = path;
  S.bgCleared = false;
  var name = String(path).split('/').pop();
  $('bg_status').textContent = name +
    (S.lang === 'tr' ? ' (Kaydet’e uygulanacak)' : ' (will be applied on Save)');
};

// --- olay bağları (sayfa hazır olduğunda bir kez) -----------------------
document.addEventListener('DOMContentLoaded', function () {
  $('search_engine').addEventListener('change', syncEngineRow);
  $('bg_choose').addEventListener('click', function () { window.gemAction('pick_background'); });
  $('bg_reset').addEventListener('click', function () {
    S.bgSrc = ''; S.bgCleared = true;
    $('bg_status').textContent = S.msg.defaultBg || '';
  });
  $('accent_reset').addEventListener('click', function () {
    $('accent_color_pick').value = S.accentDefault;
  });
  $('clear_perms').addEventListener('click', function () { S.clearPerms = true; });
  $('clear_data').addEventListener('click', function () { window.gemAction('clear_data'); });
  $('set_default').addEventListener('click', function () { window.gemAction('set_default_browser'); });
});
"""


def build_settings_html(settings: dict, lang: str, extra: dict) -> str:
    t = _SETTINGS_L10N.get(lang, _SETTINGS_L10N["tr"])
    body = _SETTINGS_BODY.format(**t)
    return _shell("settings", t["title"], lang, settings, body, _SETTINGS_JS)


# ---------------------------------------------------------------------------
# gem://downloads
# ---------------------------------------------------------------------------

_DOWNLOADS_BODY = """
<div class="section">
  <div class="body">
    <div class="scroll-x">
      <div class="gr gr-head gr-dl">
        <div class="c">{name}</div>
        <div class="c hide-xs">{status}</div>
        <div class="c num hide-xs">{size}</div>
        <div class="c hide-xs">{when}</div>
        <div class="acts" style="text-align:right">{actions}</div>
      </div>
      <div id="rows"></div>
    </div>
    <div class="empty" id="empty" style="display:none">
      <span class="glyph">⬇</span><div>{empty_text}</div>
    </div>
  </div>
</div>
<div class="sticky-actions">
  <span class="note">{note}</span>
  <button class="danger" id="clear_all">{clear}</button>
</div>
"""

_DOWNLOADS_L10N = {
    "tr": dict(title="İndirmeler", name="Dosya", status="Durum", size="Boyut",
               when="Zaman", actions="İşlemler", clear="Listeyi temizle",
               empty_text="Henüz indirilen dosya yok.",
               note="İndirmeler bu cihazda kaydedilir.",
               open="Aç", folder="Klasörde göster", pause="Duraklat",
               resume="Devam", cancel="İptal", remove="Listeden çıkar"),
    "en": dict(title="Downloads", name="File", status="Status", size="Size",
               when="When", actions="Actions", clear="Clear list",
               empty_text="No downloads yet.",
               note="Downloads are stored on this device.",
               open="Open", folder="Show in folder", pause="Pause",
               resume="Resume", cancel="Cancel", remove="Remove from list"),
}

_DOWNLOADS_JS = """
// Veri gelene kadar da paint() cagrilabilir: ceviri metinleri (t)
// bos nesne ile baslatilir, yoksa 'empty_text' okunurken hata verir.
var D = { items: [], active: {}, t: {} };
window.__gemRender = function (d) {
  D = d; D.lang = D.lang || 'tr';
  D.rows = d.items || [];
  D.active = d.active || {};
  paint();
};
function paint() {
  var tb = $('rows'); tb.innerHTML = '';
  var act = Object.keys(D.active || {});
  var seen = {};
  act.forEach(function (rid) {
    var a = D.active[rid]; seen[rid] = true;
    tb.appendChild(activeRow(rid, a));
  });
  (D.rows || []).forEach(function (it) {
    if (seen[it.id]) return;           // aktif olanlar zaten üstte
    tb.appendChild(doneRow(it));
  });
  $('empty').style.display = tb.children.length ? 'none' : '';
}
function el(cls, html) {
  var d = document.createElement('div');
  d.className = cls; d.innerHTML = html;
  return d;
}
function activeRow(id, a) {
  var pct = Math.max(0, Math.min(100, Math.round((a.progress || 0) * 100)));
  return el('gr gr-row gr-dl',
    '<div class="c"><span class="t" title="' + esc(a.name) + '">' + esc(a.name) + '</span>' +
      '<span class="bar"><i style="width:' + pct + '%"></i></span></div>' +
    '<div class="c hide-xs"><span class="badge active" title="' + esc(a.progress_text) + '">' +
      esc(a.progress_text) + '</span></div>' +
    '<div class="c num hide-xs" title="' + esc(fmtBytes(a.received)) + '">' +
      esc(fmtBytes(a.received)) + '</div>' +
    '<div class="c hide-xs"><span class="s" style="margin-top:0">' +
      esc(a.speed || '') + '</span></div>' +
    '<span class="acts">' +
      '<button class="ico" data-act="toggle" data-id="' + esc(id) + '" ' +
        'title="' + esc(a.paused ? D.t.resume : D.t.pause) + '" ' +
        'aria-label="' + esc(a.paused ? D.t.resume : D.t.pause) + '">' +
        (a.paused ? '▶' : '⏸') + '</button>' +
      '<button class="ico danger" data-act="cancel" data-id="' + esc(id) + '" ' +
        'title="' + esc(D.t.cancel) + '" aria-label="' + esc(D.t.cancel) + '">✕</button>' +
    '</span>');
}
function doneRow(it) {
  var cls = it.status === 'Tamamlandı' || it.status === 'Completed' ? 'ok'
          : (it.status === 'Başarısız' ? 'err' : '');
  return el('gr gr-row gr-dl',
    '<div class="c"><span class="t" title="' + esc(it.name) + '">' + esc(it.name) + '</span>' +
      '<span class="s" title="' + esc(it.path) + '">' + esc(it.path) + '</span></div>' +
    '<div class="c hide-xs"><span class="badge ' + cls + '" title="' + esc(it.status) + '">' +
      esc(it.status) + '</span></div>' +
    '<div class="c num hide-xs">' + esc(it.size_text) + '</div>' +
    '<div class="c hide-xs"><span class="s" style="margin-top:0">' +
      esc(it.time_text) + '</span></div>' +
    '<span class="acts">' +
      '<button class="ico" data-act="open" data-path="' + esc(it.path) + '" ' +
        'title="' + esc(D.t.open) + '" aria-label="' + esc(D.t.open) + '">⬆</button>' +
      '<button class="ico" data-act="folder" data-path="' + esc(it.path) + '" ' +
        'title="' + esc(D.t.folder) + '" aria-label="' + esc(D.t.folder) + '">📂</button>' +
    '</span>');
}
document.addEventListener('click', function (e) {
  var b = e.target.closest('button[data-act]'); if (!b) return;
  var act = b.getAttribute('data-act');
  if (act === 'toggle') window.gemAction('toggle_download', b.getAttribute('data-id'));
  else if (act === 'cancel') window.gemAction('cancel_download', b.getAttribute('data-id'));
  else if (act === 'open') window.gemAction('open_path', b.getAttribute('data-path'));
  else if (act === 'folder') window.gemAction('show_in_folder', b.getAttribute('data-path'));
});
document.addEventListener('DOMContentLoaded', function () {
  $('clear_all').addEventListener('click', function () { window.gemAction('clear_downloads'); });
  paint();   // Python verisi gelene kadar da dogru bos durum gosterilsin
});
"""


def build_downloads_html(settings: dict, lang: str, extra: dict) -> str:
    t = _DOWNLOADS_L10N.get(lang, _DOWNLOADS_L10N["tr"])
    body = _DOWNLOADS_BODY.format(**t)
    return _shell("downloads", t["title"], lang, settings, body, _DOWNLOADS_JS)


# ---------------------------------------------------------------------------
# gem://history
# ---------------------------------------------------------------------------

_HISTORY_BODY = """
<div class="section">
  <div class="body">
    <div class="gr" style="grid-template-columns: minmax(0,1fr) max-content">
      <div class="c"><input type="text" id="q" placeholder="{ph}"></div>
      <div class="acts"><button class="danger" id="clear_all">{clear}</button></div>
    </div>
    <div class="scroll-x" style="margin-top:10px">
      <div class="gr gr-head gr-hst">
        <div class="c">{title_col}</div>
        <div class="c hide-xs">{url_col}</div>
        <div class="c hide-xs">{when_col}</div>
        <div class="acts" style="text-align:right">{actions}</div>
      </div>
      <div id="rows"></div>
    </div>
    <div class="empty" id="empty" style="display:none">
      <span class="glyph">🕘</span><div id="empty_text">{empty_text}</div>
    </div>
  </div>
</div>
"""

_HISTORY_L10N = {
    "tr": dict(title="Geçmiş", ph="Geçmişte ara…", clear="Tüm geçmişi temizle",
               title_col="Sayfa", url_col="Adres", when_col="Zaman",
               actions="İşlemler", empty_text="Henüz gezinme geçmişi yok.",
               open="Aç", nothing="Eşleşen kayıt yok."),
    "en": dict(title="History", ph="Search history…", clear="Clear all history",
               title_col="Page", url_col="URL", when_col="When",
               actions="Actions", empty_text="No browsing history yet.",
               open="Open", nothing="No matching entries."),
}

_HISTORY_JS = """
var H = { items: [], t: {} };
window.__gemRender = function (d) {
  H = d; H.items = d.items || []; paint();
};
function matches(q) {
  if (!q) return true;
  q = q.toLowerCase();
  return H.items.some(function (it) {
    return (it.title || '').toLowerCase().indexOf(q) >= 0 ||
           (it.url || '').toLowerCase().indexOf(q) >= 0;
  });
}
function paint() {
  var q = ($('q').value || '').trim();
  var tb = $('rows'); tb.innerHTML = '';
  var any = false;
  (H.items || []).forEach(function (it) {
    if (q && (it.title || '').toLowerCase().indexOf(q) < 0 &&
             (it.url || '').toLowerCase().indexOf(q) < 0) return;
    any = true;
    var d = document.createElement('div');
    d.className = 'gr gr-row gr-hst';
    d.innerHTML =
      '<div class="c"><span class="t" title="' + esc(it.title) + '">' + esc(it.title) + '</span></div>' +
      '<div class="c hide-xs"><span class="s" style="margin-top:0" title="' + esc(it.url) + '">' +
        esc(it.url) + '</span></div>' +
      '<div class="c hide-xs"><span class="s" style="margin-top:0">' + esc(it.time_text) + '</span></div>' +
      '<span class="acts">' +
        '<button class="ico" data-act="open" data-url="' + esc(it.url) + '" ' +
        'title="' + esc(H.t.open) + '" aria-label="' + esc(H.t.open) + '">⬆</button></span>';
    tb.appendChild(d);
  });
  $('empty').style.display = any ? 'none' : '';
  // H.t, Python'dan ilk veri GELENE KADAR {}'dur. paint() hem
  // DOMContentLoaded'da hem de her arama tuşunda çağrıldığı için veri
  // gelmeden önce "undefined" METNİ ekrana yazılıyordu (ve sayfadaki
  // statik düzgün metni siliyordu). undefined'a düşme, sabit metne düşsün.
  if (!any) {
    var fallback = H.t.empty_text || (q ? (H.t.nothing || '') : '…');
    $('empty_text').textContent = q ? (H.t.nothing || '') : fallback;
  }
}
document.addEventListener('click', function (e) {
  var b = e.target.closest('button[data-act]');
  if (b && b.getAttribute('data-act') === 'open')
    window.gemAction('open_url', b.getAttribute('data-url'));
});
document.addEventListener('DOMContentLoaded', function () {
  $('q').addEventListener('input', paint);
  $('clear_all').addEventListener('click', function () { window.gemAction('clear_history'); });
  paint();   // ilk yuklemede de bos/gecmis durumu dogru gosterilsin
});
"""


def build_history_html(settings: dict, lang: str, extra: dict) -> str:
    t = _HISTORY_L10N.get(lang, _HISTORY_L10N["tr"])
    body = _HISTORY_BODY.format(**t)
    return _shell("history", t["title"], lang, settings, body, _HISTORY_JS)


# ---------------------------------------------------------------------------
# gem://passwords
# ---------------------------------------------------------------------------

_PASSWORDS_BODY = """
<div class="section">
  <div class="body">
    <div class="scroll-x">
      <div class="gr gr-head gr-pw">
        <div class="c">{site}</div>
        <div class="c hide-xs">{user}</div>
        <div class="c hide-xs">{pwd}</div>
        <div class="acts" style="text-align:right">{actions}</div>
      </div>
      <div id="rows"></div>
    </div>
    <div class="empty" id="empty" style="display:none">
      <span class="glyph">🔑</span><div>{empty_text}</div>
    </div>
  </div>
</div>
<div class="section" id="locked_card" style="display:none">
  <div class="body">
    <div class="row"><div class="grow">
      <div class="label">{locked_title}</div>
      <div class="desc">{locked_desc}</div></div>
      <div class="ctl"><button class="primary" id="unlock">{unlock}</button></div>
    </div>
  </div>
</div>
<div class="sticky-actions">
  <span class="note">{note}</span>
  <button id="import_csv" disabled>{import_csv}</button>
  <button id="export_csv" disabled>{export_csv}</button>
  <button class="primary" id="add" disabled>{add}</button>
</div>
"""

_PASSWORDS_L10N = {
    "tr": dict(title="Şifreler", site="Site", user="Kullanıcı adı", pwd="Şifre",
               actions="İşlemler", add="Yeni ekle", show="Göster", hide="Gizle",
               edit="Değiştir", delete="Sil", empty_text="Kasada kayıtlı şifre yok.",
               locked_title="Kasa kilitli",
               locked_desc="Parolaları görmek için ana parolanızı girin. Giriş ekranı "
                           "güvenlik için uygulama penceresinde açılır.",
               unlock="Kilidi aç",
               note="Parolalar ana parolanızla şifrelenerek saklanır.",
               import_csv="CSV içe aktar", export_csv="CSV dışa aktar"),
    "en": dict(title="Passwords", site="Site", user="Username", pwd="Password",
               actions="Actions", add="Add new", show="Show", hide="Hide",
               edit="Change", delete="Delete", empty_text="No saved passwords.",
               locked_title="Vault is locked",
               locked_desc="Enter your master password to view your passwords. "
                           "The prompt opens in the app window for security.",
               unlock="Unlock",
               note="Passwords are stored encrypted with your master password.",
               import_csv="Import CSV", export_csv="Export CSV"),
}

_PASSWORDS_JS = """
// Varsayılan KİLİTLİ: veri gelene kadar "kilitli" gösterilir (fail-closed).
// Böylece Python verisi geç gelse bile şifre satırları/ekle butonu yanlışlıkla
// açık görünmez.
var P = { items: [], locked: true };
window.__gemRender = function (d) {
  P = d; P.items = d.items || []; P.locked = !!d.locked;
  paint();
};
function paint() {
  var locked = P.locked;
  $('locked_card').style.display = locked ? '' : 'none';
  ['add', 'import_csv', 'export_csv'].forEach(function (id) {
    $(id).disabled = locked;
  });
  if (locked) { $('rows').innerHTML = ''; $('empty').style.display = 'none'; return; }
  var tb = $('rows'); tb.innerHTML = '';
  (P.items || []).forEach(function (it) {
    var d = document.createElement('div');
    d.className = 'gr gr-row gr-pw';
    d.innerHTML =
      '<div class="c"><span class="t" title="' + esc(it.site) + '">' + esc(it.site) + '</span></div>' +
      '<div class="c hide-xs"><span class="t" style="margin-top:0;font-size:.88rem" title="' +
        esc(it.username) + '">' + esc(it.username) + '</span></div>' +
      '<div class="c hide-xs"><span class="s" style="margin-top:0" ' +
        'id="pw-' + esc(it.id) + '">••••••••</span></div>' +
      '<span class="acts">' +
        '<button class="ico" data-act="reveal" data-id="' + esc(it.id) + '" ' +
          'title="' + esc(P.t.show) + '" aria-label="' + esc(P.t.show) + '">👁</button>' +
        '<button class="ico" data-act="change" data-id="' + esc(it.id) + '" ' +
          'title="' + esc(P.t.edit) + '" aria-label="' + esc(P.t.edit) + '">✎</button>' +
        '<button class="ico danger" data-act="delete" data-id="' + esc(it.id) + '" ' +
          'title="' + esc(P.t.delete) + '" aria-label="' + esc(P.t.delete) + '">🗑</button>' +
      '</span>';
    tb.appendChild(d);
  });
  $('empty').style.display = tb.children.length ? 'none' : '';
}
document.addEventListener('click', function (e) {
  var b = e.target.closest('button[data-act]'); if (!b) return;
  var act = b.getAttribute('data-act'), id = b.getAttribute('data-id');
  if (act === 'reveal') window.gemAction('reveal_password', id);
  else if (act === 'change') window.gemAction('change_password', id);
  else if (act === 'delete') window.gemAction('delete_password', id);
});
document.addEventListener('DOMContentLoaded', function () {
  $('unlock').addEventListener('click', function () { window.gemAction('unlock_vault'); });
  $('add').addEventListener('click', function () { window.gemAction('add_password'); });
  $('import_csv').addEventListener('click', function () { window.gemAction('import_passwords_csv'); });
  $('export_csv').addEventListener('click', function () { window.gemAction('export_passwords_csv'); });
  paint();   // kasa kilitliyken "kilitli" karti hemen gorunsun
});
"""


def build_passwords_html(settings: dict, lang: str, extra: dict) -> str:
    t = _PASSWORDS_L10N.get(lang, _PASSWORDS_L10N["tr"])
    body = _PASSWORDS_BODY.format(**t)
    return _shell("passwords", t["title"], lang, settings, body, _PASSWORDS_JS)


# ---------------------------------------------------------------------------
# Şema handler
# ---------------------------------------------------------------------------

_BUILDERS = {
    "settings": build_settings_html,
    "downloads": build_downloads_html,
    "history": build_history_html,
    "passwords": build_passwords_html,
}


class GemUrlSchemeHandler(QWebEngineUrlSchemeHandler):
    """gem:// isteklerini bellekte üretilen HTML ile yanıtlar.

    İçerik ANLIK üretilir; geçici dosyaya yazılmaz. `ctx_getter`, veriyi
    sağlayan callable'dır (MainWindow sınıf seviyesinde bir yardımcıdır) —
    handler'ın kendisi pencere referansı TUTMAZ, aksi halde kapatılan
    pencereler bellekte kalırdı.

    Qt, handler'ı sahiplenmez; bu yüzden profile kurulduktan sonra Python
    referansı `install_handler` içinde tutulur. Aksi halde nesne toplanır,
    profilde BOŞALMIŞ pointer kalır ve istek hiç servis edilmez.

    NOT: Bu sınıf doğrudan QWebEngineUrlSchemeHandler'dan türetilir.
    Önceki denemede mantık sınıfı ayrı, taban sınıf ayrıydı ve bu sınıf
    tabandan TÜRETILMEDIĞI için `_reply` normal attribute lookup'ta
    bulunamıyor, requestStarted sessizce hata verip job.fail() çağırıyordu
    (sayfa bozuk kalıyordu).
    """

    def __init__(self, ctx_getter=None):
        super().__init__(None)
        self._ctx_getter = ctx_getter
        # reply() veriyi ASENKRON okur; QBuffer'lar burada TUTULMALIDIR.
        self._buffers = []

    def _reply(self, job, html: str):
        buf = QBuffer()
        buf.setData(html.encode("utf-8"))
        buf.open(QBuffer.OpenModeFlag.ReadOnly)
        self._buffers.append(buf)
        job.reply(b"text/html; charset=utf-8", buf)
        # Yalnızca son birkaçını tut; eskiler bırakılıp GC'ye gider.
        while len(self._buffers) > 8:
            old = self._buffers.pop(0)
            try:
                old.close()
            except RuntimeError:
                pass

    def requestStarted(self, job):  # noqa: N802 (Qt'nin adı)
        if job is None:
            return
        try:
            host = (job.requestUrl().host() or "").lower()
            builder = _BUILDERS.get(host)
            if builder is None:
                self._reply(job, _not_found_html())
                return
            ctx = (self._ctx_getter() or {}) if self._ctx_getter else {}
            settings = ctx.get("settings") or {}
            lang = ctx.get("lang") or "tr"
            self._reply(job, builder(settings, lang, {}))
        except Exception:
            try:
                job.fail(QWebEngineUrlRequestJob.Error.Failed)
            except Exception:
                pass


def _not_found_html() -> str:
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<style>body{background:#16161a;color:#f2f2f5;font-family:"
            "'Segoe UI',system-ui,sans-serif;display:flex;height:100vh;"
            "margin:0;align-items:center;justify-content:center}</style>"
            "</head><body><div><h2>Sayfa bulunamadı</h2>"
            "<p>gem:// altında böyle bir sayfa yok.</p></div></body></html>")


# Profil başına kurulan handler'lar: profile -> handler
# ANAHTAR OLARAK id(profile) DEĞİL, PROFİLİN KENDİSİ kullanılır. id()
# yalnız Python nesne kimliğidir; profil çöp toplayıcıya verilip aynı id
# yeni bir profile yeniden dağıtılırsa, ikinci profil ESKİ (ölü) profille
# kurulmuş handler'ı "zaten kurulmuş" sanıp geri alıyordu. Güçlü referans
# tutmak aynı zamanda profili canlı tutuyor.
_INSTALLED_HANDLERS = {}


def install_handler(profile, ctx_getter):
    """Profilde `gem` şemasını kur.

    Aynı profil için ikinci kez çağrılırsa mevcut handler döndürülür — Qt,
    aynı şemayı iki kez kurmaya çalışınca uyarı basıp davranışı bozuyor.
    (Paylaşılan normal profil modül düzeyinde bir singleton olduğu için
    ikinci pencere aynı profile handler kurmaya çalışacaktır.)
    """
    if profile is None:
        return None
    existing = _INSTALLED_HANDLERS.get(profile)
    if existing is not None:
        return existing
    handler = GemUrlSchemeHandler(ctx_getter)
    try:
        profile.installUrlSchemeHandler(SCHEME.encode("utf-8"), handler)
    except Exception:
        return None
    _INSTALLED_HANDLERS[profile] = handler
    return handler


# ---------------------------------------------------------------------------
# Python -> JS veri üreticileri
# ---------------------------------------------------------------------------

def settings_payload(win) -> dict:
    """gem://settings sayfasına gönderilecek anlık görüntü."""
    s = win.settings.current
    lang = win.lang
    from gem_browser.router import SEARCH_ENGINES, search_engine_label
    engines = [{"value": k, "label": search_engine_label(k, lang)}
               for k in SEARCH_ENGINES]
    engines.insert(0, {"value": "custom", "label": search_engine_label("custom", lang)})

    bg = s.get("new_tab_background") or ""
    bg_name = os.path.basename(bg) if bg else ""

    perms = s.get("origin_permissions") or {}
    try:
        from gem_browser.default_browser import is_default_browser
        is_def = is_default_browser()
    except Exception:
        is_def = False

    # Yeniden başlatma gerektiren ayarlar
    restart = []
    if not s.get("hardware_acceleration", True) or not s.get("low_ram_mode", False) \
            or s.get("media_autoplay", False):
        restart = ["hardware_acceleration", "low_ram_mode", "media_autoplay"]

    return {
        "settings": {
            "language": s.get("language", "tr"),
            "ui_theme": s.get("ui_theme", "dark"),
            "accent_color": s.get("accent_color", ""),
            "accent_color_effective": gem_theme.get_accent_color(s),
            "search_engine": s.get("search_engine", "brave"),
            "custom_search_url": s.get("custom_search_url", ""),
            "new_tab_background": bg,
            "new_tab_background_name": bg_name,
            "vpn_host": s.get("vpn_host", ""),
            "vpn_port": s.get("vpn_port", 9050),
            "tab_suspend_minutes": s.get("tab_suspend_minutes", 4.0),
            "max_live_tabs": s.get("max_live_tabs", 0),
            "origin_permission_count": len(perms),
            "force_dark_web": bool(s.get("force_dark_web", False)),
            "adblock_enabled": bool(s.get("adblock_enabled", True)),
            "search_suggestions": bool(s.get("search_suggestions", True)),
            "vault_session_unlock": bool(s.get("vault_session_unlock", False)),
            "js_enabled": bool(s.get("js_enabled", True)),
            "load_images": bool(s.get("load_images", True)),
            "auto_restore_tabs": bool(s.get("auto_restore_tabs", False)),
            "media_autoplay": bool(s.get("media_autoplay", False)),
            "hardware_acceleration": bool(s.get("hardware_acceleration", True)),
            "low_ram_mode": bool(s.get("low_ram_mode", False)),
            "vpn_enabled": bool(s.get("vpn_enabled", False)),
            "clear_data_on_exit": bool(s.get("clear_data_on_exit", False)),
        },
        "search_engines": engines,
        "suspend_options": [
            {"value": "0", "label": "Asla" if lang == "tr" else "Never"},
            {"value": "1", "label": "1 dk" if lang == "tr" else "1 min"},
            {"value": "2", "label": "2 dk" if lang == "tr" else "2 min"},
            {"value": "4", "label": "4 dk" if lang == "tr" else "4 min"},
            {"value": "10", "label": "10 dk" if lang == "tr" else "10 min"},
            {"value": "30", "label": "30 dk" if lang == "tr" else "30 min"},
        ],
        "max_live_options": [
            {"value": "0", "label": "Sınırsız" if lang == "tr" else "Unlimited"},
            {"value": "8", "label": "8"},
            {"value": "16", "label": "16"},
            {"value": "24", "label": "24"},
            {"value": "32", "label": "32"},
        ],
        "restart_keys": restart,
        "is_default_browser": is_def,
        "lang": lang,
        "langMsg": {
            "invalidPort": ("Geçersiz port. Port 1-65535 aralığında olmalıdır."
                            if lang == "tr" else
                            "Invalid port. It must be between 1 and 65535."),
            "defaultBg": ("Varsayılan gradyan kullanılıyor."
                          if lang == "tr" else "Using the default gradient."),
        },
        "t": _SETTINGS_L10N.get(lang, _SETTINGS_L10N["tr"]),
        "accent_default": gem_theme.default_accent_for_theme(
            s.get("ui_theme", "dark")),
    }


def downloads_payload(win) -> dict:
    """gem://downloads sayfasına gönderilecek anlık görüntü."""
    lang = win.lang
    t = _DOWNLOADS_L10N.get(lang, _DOWNLOADS_L10N["tr"])
    dm = getattr(win, "download_manager", None)
    items, active = [], {}
    if dm is not None:
        for entry in dm.get_history():
            path = entry.get("path", "")
            size_text = ""
            if path and os.path.exists(path):
                try:
                    size_text = "%.1f MB" % (os.path.getsize(path) / (1024 * 1024))
                except OSError:
                    size_text = ""
            items.append({
                "id": str(entry.get("id")),
                "name": entry.get("name", "?"),
                "path": path,
                "status": entry.get("status", ""),
                "size_text": size_text,
                "time_text": _fmt_ts(entry.get("timestamp")),
            })
        for rid, info in getattr(dm, "active_downloads", {}).items():
            req = info.get("request")
            received = int(info.get("received", 0) or 0)
            total = int(info.get("total", 0) or 0)
            if req is not None:
                try:
                    received = req.receivedBytes()
                    total = req.totalBytes()
                except (RuntimeError, AttributeError):
                    pass
            active[str(rid)] = {
                "name": info.get("name", "?"),
                "paused": bool(info.get("paused")),
                "progress_text": info.get("progress_text", ""),
                "received": received,
                "total": total,
                "speed": "",
                "progress": (received / total) if total else 0,
            }
    return {"items": items, "active": active, "lang": lang, "t": t}


def history_payload(win) -> dict:
    lang = win.lang
    t = _HISTORY_L10N.get(lang, _HISTORY_L10N["tr"])
    items = []
    for e in getattr(win, "persistent_history", []):
        url = e.get("url", "")
        if not url:
            continue
        items.append({"url": url, "title": e.get("title") or url,
                      "time_text": _fmt_ts(e.get("timestamp"))})
    return {"items": items, "lang": lang, "t": t}


def passwords_payload(win) -> dict:
    """Kasaya yalnızca AÇIKKEN veri gider. Kilitliyse boş liste gönderilir —
    web katmanına hiçbir koşulda parola sızmaz."""
    lang = win.lang
    t = _PASSWORDS_L10N.get(lang, _PASSWORDS_L10N["tr"])
    vault = getattr(win, "vault", None)
    locked = vault is None
    items = []
    if not locked:
        try:
            for e in vault.get_all_entries():
                items.append({"id": e.get("id"), "site": e.get("site", ""),
                              "username": e.get("username", "")})
        except Exception:
            items = []
    return {"items": items, "locked": locked, "lang": lang, "t": t}


def _fmt_ts(ts) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        return ""