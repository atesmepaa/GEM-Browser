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

import json
import os
import time

from PyQt6.QtCore import QBuffer, QUrl, QUrlQuery
from PyQt6.QtWebEngineCore import (
    QWebEngineUrlRequestJob, QWebEngineUrlScheme, QWebEngineUrlSchemeHandler,
)

from gem_browser.i18n import t as _t  # noqa: E402
from gem_browser.icons import svg_markup as _svg  # noqa: E402
from gem_browser import theme as gem_theme

from gem_browser.paths import log  # noqa: E402
from gem_browser.styles import css_font_family, palette  # noqa: E402
from gem_browser.version import APP_VERSION  # noqa: E402

SCHEME = "gem"

# gem:// altındaki geçerli sayfalar — hem handler hem de gemaction kaynak
# doğrulaması bu listeyi kullanır (tek doğruluk kaynağı).
PAGES = ("settings", "downloads", "history", "passwords",
         "bookmarks", "shortcuts", "error", "welcome")

LANGS = ("tr", "en")
DEFAULT_LANG = "tr"


def norm_lang(value) -> str:
    """`lang` girdisini HASHLENEBİLİR ve GEÇERLİ bir dile indirger.

    Neden gerekli: `_XXX_L10N.get(lang, …)` ifadeleri `lang`ı sözlük
    anahtarı olarak kullanıyor. `lang`, window.py'de doğrudan
    `settings["language"]` değerinden gelir; bozuk/elle düzenlenmiş bir
    ayar dosyasında bu değer liste ya da sözlükse `.get()` "unhashable type"
    TypeError'ı veriyordu ve o sayfa hiç üretilemiyordu (requestStarted
    bunu yakalayıp isteği düşürüyor, yani kullanıcı boş sayfa yerine
    dönen bir tekerlek görüyordu).

    Aynı sebeple string OLMAYAN her değer de (int, bool, None…) elenir:
    `value == "tr"` gibi karşılaştırmalar int/bool için sessizce yanlış
    sonuç veriyordu. Kural: yalnızca "tr"/"en" kabul edilir, gerisi Türkçe.
    """
    if isinstance(value, str) and value in LANGS:
        return value
    return DEFAULT_LANG


def norm_lang_for(table: dict, value) -> dict:
    """`_XXX_L10N` sözlüğünden `value` diline ait çevirileri döner.

    `value` geçersizse Türkçe çeviriler kullanılır. Tüm sayfa
    üreticilerinin L10N tablosu seçimini TEK bir noktadan yapmasını sağlar;
    böylece "hangi dil geçersiz?" kararı her sayfada ayrı ayrı
    tekrarlanmaz ve hiçbir yerde `unhashable` hatasına açık kalmaz."""
    key = norm_lang(value)
    return table.get(key) or table[DEFAULT_LANG]


def is_internal_url(url_str: str) -> bool:
    """URL bizim gem:// sayfalarımızdan biri mi? (tam şema+host eşleşmesi)"""
    if not url_str or not url_str.lower().startswith(SCHEME + "://"):
        return False
    return urlparse_host(url_str) in PAGES


def urlparse_host(url_str: str) -> str:
    try:
        return (QUrl(url_str).host() or "").lower()
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return ""


# Sekme başlığı + simge (chrome:// sekmeleri gibi). Simge adları icons.py
# içindeki mevcut glyph sistemine aittir.
_PAGE_META = {
    "settings": {"icon": "settings", "tr": "Ayarlar", "en": "Settings"},
    "downloads": {"icon": "download", "tr": "İndirmeler", "en": "Downloads"},
    "history": {"icon": "history", "tr": "Geçmiş", "en": "History"},
    "passwords": {"icon": "lock", "tr": "Şifreler", "en": "Passwords"},
    "bookmarks": {"icon": "folder", "tr": "Favoriler", "en": "Bookmarks"},
    "shortcuts": {"icon": "keyboard", "tr": "Kısayollar", "en": "Shortcuts"},
    "error": {"icon": "warning", "tr": "Sayfa yüklenemedi", "en": "Page not loaded"},
    "welcome": {"icon": "download", "tr": "Verileri aktar", "en": "Import data"},
}


def page_meta(lang: str) -> dict:
    """{host: {"title":…, "icon":…}} — sekme başlığı/favicon için."""
    key = norm_lang(lang)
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
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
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
  --border-strong: __border_strong__;
  --text:      __text__;
  --muted:     __muted__;
  --field:     __field__;
  --strong:    __strong__;
  --ok:        __ok__;
  --danger:    __danger__;

  /* VURGU RENGİ SİSTEMİ ---------------------------------------------------
     Tek kaynak: --accent. Aşağıdaki tüm türevler color-mix() ile
     --accent'ten OTOMATİK hesaplanır; sayfada ikinci bir renk sabiti
     yoktur, kullanıcı rengi değiştirdiğinde hepsi birlikte değişir.

     --accent-hover metin yönüne karıştırılır: koyu temada rengi açar,
     açık temada koyulaştırır (tema başına ayrı değer gerekmez).
     --------------------------------------------------------------------- */
  --accent:        __accent__;
  --accent-hover:  color-mix(in srgb, var(--accent) 85%, var(--text));
  --accent-soft:   color-mix(in srgb, var(--accent) 15%, transparent);
  --accent-glow:   color-mix(in srgb, var(--accent) 35%, transparent);
  --accent-line:   color-mix(in srgb, var(--accent) 70%, transparent);
  --accent-text:   __accent_text__;
  --on-accent:     __accent_text__;
  --radius:    6px;
  --dur: 130ms;
}
* { box-sizing: border-box; }
/* Onay kutusu / kaydırma çubuğu / aralık kaydırıcıları doğrudan --accent'ten
   beslenir; üstlerine ayrı kural yazmaya gerek yok. */
* { accent-color: var(--accent); }
::selection { background: var(--accent-glow); color: var(--text); }
* { scrollbar-width: thin; scrollbar-color: var(--border-strong) transparent; }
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
  margin: 0; padding: 0 0 calc(var(--footer-h, 84px) + 48px) 0;
  font-family: __font__;
  background: var(--bg); color: var(--text); font-size: 14px;
  -webkit-font-smoothing: antialiased;
  /* Yatay scrollbar normalde ASLA çıkmamalı; yine de son savunma. */
  overflow-x: hidden;
}
.page { max-width: 900px; margin: 0 auto; padding: 40px 24px 0;
  overflow-x: clip; min-width: 0; }
header.page-head { margin-bottom: 24px; }
header.page-head h1 { font-size: 1.5rem; font-weight: 600; margin: 0;
  color: var(--strong); text-wrap: balance; }
.spacer { flex: 1; }
/* Bölümler kutu değil: başlık, boşluk ve satır çizgileri yeter. */
.section { margin-bottom: 40px; min-width: 0; }
.section > h2 { font-size: 1.05rem; font-weight: 600; color: var(--strong);
  margin: 0 0 6px; }
.row { display:flex; align-items:center; gap: 24px;
  padding: 13px 0; border-top: 1px solid var(--border); }
.section .body > .row:first-child { border-top: none; }
/* min-width:0 — flex çocukları kendi içerik genişliği kadar büyüyüp
   satırı taşırmasın (aksi halde sağdaki kontrol pencere dışına çıkar) */
.row .grow { flex:1; min-width: 0; }
.row .label { font-size: .93rem; color: var(--text); }
.row .desc, .desc { color: var(--muted); font-size: .82rem; margin-top: 3px;
  line-height: 1.45; max-width: 68ch; }
.row .ctl { flex: 0 0 auto; display:flex; align-items:center; gap: 8px;
  min-width: 0; flex-wrap: wrap; justify-content: flex-end; }
input[type=text], input[type=password], input[type=number], select {
  background: var(--field); color: var(--text);
  border: 1px solid var(--border); border-radius: var(--radius);
  padding: 7px 10px; font-family: inherit; font-size: .9rem;
  outline: none; min-width: 0; max-width: 100%; width: 100%; }
input::placeholder { color: var(--muted); opacity: 1; }
input[type=text]:hover, input[type=number]:hover, select:hover { border-color: var(--border-strong); }
input:focus, select:focus { border-color: var(--accent); }
select { cursor: pointer; appearance: none; padding-right: 30px;
  background-color: var(--card);
  background-image: linear-gradient(45deg, transparent 50%, var(--muted) 50%),
                    linear-gradient(135deg, var(--muted) 50%, transparent 50%);
  background-position: right 15px center, right 11px center;
  background-size: 4px 4px; background-repeat: no-repeat; }
select option { background: var(--panel); color: var(--text); }
button { font-family: inherit; font-size: .87rem;
  border-radius: var(--radius); padding: 7px 14px; cursor: pointer;
  border: 1px solid var(--border); background: var(--card); color: var(--text);
  transition: background-color var(--dur) ease; }
button:hover { background: var(--card-hover); }
button:focus-visible, a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
button.primary { background: var(--accent); color: var(--accent-text);
  border-color: var(--accent); }
button.primary:hover { background: var(--accent-hover); border-color: var(--accent-hover); }
/* Silme/temizleme: durağan hâlde sıradan düğme, yalnız üzerine gelince kırmızı. */
button.danger:hover { color: var(--danger); border-color: var(--danger); }
/* Devre dışı buton: gem://passwords sayfasında kasa kilitliyken
   "Ekle / CSV içe aktar / CSV dışa aktar" butonları pasifleşir. */
button[disabled], button:disabled { opacity: .38; cursor: default; }
button[disabled]:hover, button:disabled:hover { background: var(--card);
  color: var(--text); border-color: var(--border); }
button.primary[disabled]:hover { background: var(--accent); color: var(--accent-text); }
.switch { position: relative; width: 36px; height: 20px; flex: 0 0 auto;
  cursor: pointer; }
.switch input { opacity: 0; width: 0; height: 0; }
/* Klavye ile odaklanınca görünmez input'un yerine halka çizilir. */
.switch input:focus-visible ~ .track { outline: 2px solid var(--accent); outline-offset: 2px; }
.switch .track { position:absolute; inset:0; background: var(--border-strong);
  border-radius: 10px; transition: background-color var(--dur); }
.switch .knob { position:absolute; top:3px; left:3px; width:14px; height:14px;
  border-radius:50%; background: #fff; transition: transform var(--dur); }
.switch input:checked + .track { background: var(--accent); }
/* NOT: `+` DEĞİL `~` — .knob, input'un ARDINDAN GELEN İKİNCİ kardeş
   (.track birincisi). `input:checked + .knob` bu yüzden HİÇ eşleşmiyordu:
   track vurgu rengine dönüyor ama topuz yerinde kalıyordu, yani anahtar
   "basılı buton" gibi görünüyordu. Genel kardeş seçicisi `~` doğrusu. */
.switch input:checked ~ .knob { transform: translateX(16px); background: var(--accent-text); }
.sticky-actions { position: fixed; left:0; right:0; bottom:0; z-index: 20;
  background: var(--bg); border-top: 1px solid var(--border);
  padding: 10px max(24px, calc((100% - 900px) / 2 + 24px));
  display:flex; gap: 8px; align-items:center; justify-content:flex-end; }
.sticky-actions .note { margin-right: auto; color: var(--muted); font-size: .82rem; }
.empty { text-align:center; color: var(--muted); padding: 72px 20px; }
/* Boş durum simgesi: emoji yerine ince çizgili SVG (tarayıcının kendi
   ikon setiyle aynı dil; emoji her sistemde farklı görünüyordu). */
.empty .glyph { display:block; margin: 0 auto 10px; width: 28px; height: 28px; }
.empty .glyph svg { width: 28px; height: 28px; }

body[data-page="bookmarks"] .page { max-width: 1040px; }
/* ---- Ayarlar: sol bölüm menüsü + arama + otomatik kayıt bildirimi ---- */
body[data-page="settings"] .page { max-width: 960px; }
.set-layout { display: grid; grid-template-columns: 190px minmax(0, 1fr);
  gap: 48px; align-items: start; }
.set-nav { position: sticky; top: 24px; display: flex; flex-direction: column;
  gap: 2px; }
.set-search { position: relative; margin-bottom: 10px; }
.set-search input { padding-left: 32px; }
.set-search svg { position: absolute; left: 10px; top: 50%; width: 15px; height: 15px;
  transform: translateY(-50%); color: var(--muted); pointer-events: none; }
.set-nav a { display: block; padding: 7px 10px; border-radius: var(--radius);
  color: var(--muted); text-decoration: none; font-size: .9rem; }
.set-nav a:hover { color: var(--text); }
.set-nav a.active { background: var(--card); color: var(--strong); }
.set-nav a.dim { opacity: .35; }
.set-main { min-width: 0; }
.set-main .section { scroll-margin-top: 24px; }
.set-noresult { display: none; color: var(--muted); padding: 40px 0; text-align: center; }
.set-noresult.show { display: block; }
mark.hit { background: var(--accent-glow); color: inherit; border-radius: 3px; padding: 0 1px; }
@media (max-width: 760px) {
  .set-layout { grid-template-columns: minmax(0, 1fr); }
  .set-nav { position: static; flex-direction: row; flex-wrap: wrap; }
  .set-search { flex: 1 0 100%; }
}
.toast { position: fixed; left: 50%; bottom: 22px; z-index: 40;
  transform: translate(-50%, 12px); opacity: 0; pointer-events: none;
  display: inline-flex; align-items: center; gap: 8px;
  padding: 9px 14px; border-radius: 10px; font-size: .85rem;
  background: var(--panel); color: var(--text); border: 1px solid var(--border);
  box-shadow: 0 6px 24px rgba(0,0,0,.28);
  transition: opacity .18s ease, transform .18s ease; }
.toast.show { opacity: 1; transform: translate(-50%, 0); }
.toast svg { width: 16px; height: 16px; color: var(--accent); }
/* Vurgu rengi: hazır renkler, özel seçici, hex ve önizleme TEK satırda. */
.accent-line { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-top: 12px; }
button.confirming { color: var(--danger); border-color: var(--danger); }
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
.badge { font-size: .82rem; color: var(--muted); }
.badge.active { color: var(--text); }
.badge.ok     { color: var(--ok); }
.badge.err    { color: var(--danger); }
.bar { display: block; height: 4px; border-radius: 3px; background: var(--card-hover);
  overflow:hidden; margin-top: 7px; max-width: 340px; }
.bar > i { display:block; height:100%; background: var(--accent);
  border-radius: 3px; transition: width .25s ease; }
.warnbox { display:none; margin: 0 0 14px; padding: 10px 14px; border-radius: 8px;
  background: color-mix(in srgb, var(--danger) 12%, transparent);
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
  display: inline-flex; gap: 2px; }
.gr > .num { font-variant-numeric: tabular-nums; padding-right: 12px; }
.gr-row > .num { font-size: .82rem; color: var(--muted); }

.gr-head { font-size: .8rem; color: var(--muted); padding: 8px 0;
  border-bottom: 1px solid var(--border); }
.gr-row { padding: 8px 0; border-bottom: 1px solid var(--border); }
.gr-row:last-child { border-bottom: none; }
/* İşlem düğmeleri soluk durur, satıra gelince belirginleşir. */
.gr-row .ico { color: var(--muted); }
.gr-row:hover .ico, .gr-row:focus-within .ico { color: var(--text); }

/* Başlık ve her satır AYRI birer grid'dir: sütunlar ancak son iki sütun da
   SABİT genişlikteyse hizalanır (max-content satırdan satıra değişiyor,
   başlıklar değerlerin üstünden kayıyordu). --acts: düğme sayısına göre. */
.gr-dl  { --acts: 70px;  grid-template-columns: minmax(0, 2.4fr) minmax(0, 1.1fr) 80px 130px var(--acts); }
.gr-hst { --acts: 60px;  grid-template-columns: minmax(0, 1.3fr) minmax(0, 1.8fr) 130px var(--acts); }
.gr-pw  { --acts: 104px; grid-template-columns: minmax(0, 1.6fr) minmax(0, 1.3fr) minmax(0, 1fr) var(--acts); }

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
button.ico { padding: 0; width: 32px; height: 30px; flex: 0 0 auto;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: .95rem; line-height: 1; background: transparent; border-color: transparent; }
button.ico.danger:hover { border-color: transparent; }
.gr-row button.ico.danger:hover { color: var(--danger); }
button.ico svg.i { width: 16px; height: 16px; }
svg.i { width: 15px; height: 15px; vertical-align: -2px; flex: 0 0 auto; }
.err-wrap .err-glyph svg.i { width: 32px; height: 32px; color: var(--muted); }

/* -------------------------------------------------------------------------
   VURGU RENGİ BÖLÜMÜ
   Hazır yuva paleti + özel renk seçici. Seçim anında uygulanır (canlı
   önizleme): sayfa kökündeki --accent değişir, tüm türevler ve tüm
   denetimler (anahtar, düğme, seçim, kaydırma çubuğu) anında güncellenir.
   ---------------------------------------------------------------------- */
#accent_section { scroll-margin-top: 24px; }
#accent_section.flash, .section.flash { animation: gemFlash 600ms ease; }
@keyframes gemFlash { 30% { background: var(--accent-soft); } }
.swatches { display: flex; flex-wrap: wrap; gap: 8px; }
.swatch {
  width: 22px; height: 22px; padding: 0; cursor: pointer;
  border-radius: 50%; border: none; background: var(--sw);
}
.swatch:hover { background: var(--sw); }
.swatch.sel { outline: 2px solid var(--text); outline-offset: 2px; }
.swatch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.custom-swatch { display: flex; align-items: center; gap: 8px; }
.custom-swatch input[type=color] {
  width: 36px; height: 22px; padding: 0; border: none;
  border-radius: 4px; background: transparent; cursor: pointer;
}
.custom-swatch input[type=color]::-webkit-color-swatch-wrapper { padding: 0; }
.custom-swatch input[type=color]::-webkit-color-swatch { border: none; border-radius: 4px; }
.hexcode { font-size: .82rem; text-transform: uppercase; color: var(--muted);
  font-variant-numeric: tabular-nums; }
.accent-note:empty { display: none; }
.accent-note { color: var(--muted); font-size: .82rem; margin-top: 10px; line-height: 1.45; }
/* Kontrast uyarısı: vurgu çok açıksa/koyuya yakınsa metin rengi zaten
   --on-accent'ten gelir; burada yalnızca okunabilirliği doğrularız. */
.accent-note.low { color: var(--danger); }

/* -------------------------------------------------------------------------
   HATA SAYFASI (gem://error)
   Chrome'un "Aw, Snap" / "This site can't be reached" düzeninin basit
   karşılığı: tek sütun, ortalanmış, "Yeniden Yükle" birincil düğme.
   ---------------------------------------------------------------------- */
.err-wrap { max-width: 560px; margin: 12vh auto 0; }
.err-wrap .err-glyph { line-height: 1; margin-bottom: 16px; }
.err-wrap h2 { margin: 0 0 8px; font-size: 1.4rem; font-weight: 600; color: var(--strong);
  text-wrap: balance; }
.err-msg { color: var(--text); font-size: .93rem; line-height: 1.55; margin: 0; }
.err-url, .err-code { color: var(--muted); font-size: .82rem; margin-top: 12px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.err-code { margin-top: 3px; min-height: 1em; }
.err-actions { display: flex; gap: 8px; margin-top: 24px; }
body[data-page="error"] header.page-head { display: none; }

/* -------------------------------------------------------------------------
   FAVORİ YÖNETİCİ (gem://bookmarks) — sol klasör ağacı + sağ kayıt listesi
   ---------------------------------------------------------------------- */
.bm { display: grid; grid-template-columns: 180px minmax(0, 1fr);
  gap: 40px; align-items: start; }
@media (max-width: 720px) { .bm { grid-template-columns: minmax(0, 1fr); } }
.bm-side { max-height: 70vh; overflow: auto; }
.bm-side .t { cursor: pointer; padding: 7px 10px; border-radius: var(--radius);
  font-size: .9rem; color: var(--muted); display: flex; align-items: center; gap: 8px; }
.bm-side .t:hover { color: var(--text); }
.bm-side .t.sel { background: var(--card); color: var(--strong); }
.bm-side .t .cnt { margin-left: auto; color: var(--muted); font-size: .8rem;
  font-variant-numeric: tabular-nums; }
.bm-main { min-width: 0; }
.bm-tools { display: flex; gap: 8px; align-items: center;
  flex-wrap: wrap; margin-bottom: 12px; }
.bm-tools input[type=text] { flex: 1 0 100%; }
.bm-tools select { width: auto; margin-right: auto; }
.bm-crumb { color: var(--muted); font-size: .8rem; margin-bottom: 10px; }
.bm-folder-row .t svg { color: var(--muted); margin-right: 4px; }
.gr-bm { --acts: 138px; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1.3fr) 130px var(--acts); }
@media (max-width: 620px) {
  .gr-bm { grid-template-columns: minmax(0, 1fr) max-content; }
  .gr-bm > .c.hide-xs, .gr-head > .hide-xs { display: none; }
}

/* -------------------------------------------------------------------------
   KISAYOL YARDIMI (gem://shortcuts) — tuş / açıklama listesi
   ---------------------------------------------------------------------- */
.sc-list { display: grid; }
.sc-row { display: flex; align-items: center; gap: 14px;
  padding: 10px 0; border-bottom: 1px solid var(--border); }
.sc-row:last-child { border-bottom: none; }
.sc-row .sc-desc { flex: 1; min-width: 0; font-size: .89rem; }
kbd { font: inherit; font-size: .82rem; color: var(--muted); white-space: nowrap; }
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


def theme_vars(theme: str) -> dict:
    """Temanın CSS değişkenleri (vurgu rengi hariç).

    Değerler styles.palette'ten gelir; pencere ve sayfa aynı tonları kullanır."""
    pal = palette(theme)
    return {"bg": pal["window_bg"], "panel": pal["raised"], "card": pal["surface"],
            "card-hover": pal["surface_hover"], "field": pal["field"],
            "border": pal["border"], "border-strong": pal["border_strong"],
            "text": pal["text"], "strong": pal["text_strong"], "muted": pal["text_muted"],
            "danger": pal["danger"], "ok": "#1f7a3d" if theme == "light" else "#6cc489"}


def _theme_css(settings: dict) -> str:
    accent = gem_theme.get_accent_color(settings)
    vals = dict(theme_vars(settings.get("ui_theme") or "dark"), font=css_font_family(),
                accent=accent, accent_text=gem_theme.readable_text_color(accent))
    out = _BASE_CSS
    for key, value in vals.items():
        out = out.replace("__%s__" % key.replace("-", "_"), str(value))
    return out


_SVG_TOKEN_RE = __import__("re").compile(r"__SVG_([a-z\-_]+)__")


def _inline_icons(html: str) -> str:
    """`__SVG_ad__` yer tutucularını ikon setinden satır içi SVG'ye çevirir.

    İç sayfalarda emoji (🕘 🔑 📂 🗑 👁 …) kullanılıyordu: her sistemde
    farklı çizildiği, renkli olduğu ve vurgu rengine uymadığı için arayüz
    ikonlarıyla tutarsızdı. Artık tarayıcı çubuğundakilerle AYNI SVG'ler
    kullanılır ve rengi CSS'ten (`currentColor`) gelir. JS dizeleri tek
    tırnaklı olduğundan SVG'deki öznitelikler çift tırnaklı kalır."""
    def _sub(m):
        name = m.group(1)
        if name == "star_o":
            # Boş durum için içi boş yıldız
            return ('<svg class="i" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" '
                    'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" '
                    'stroke-linejoin="round"><polygon points="12 2.5 14.9 8.6 21.7 9.4 16.8 14.1 '
                    '18 20.8 12 17.5 6 20.8 7.2 14.1 2.3 9.4 9.1 8.6"/></svg>')
        return _svg(name) or ""
    return _SVG_TOKEN_RE.sub(_sub, html)


def _shell(page_host: str, title: str, lang: str, settings: dict,
           body_html: str, page_js: str) -> str:
    """Tüm gem:// sayfalarının ortak HTML iskeleti."""
    return _inline_icons(_shell_raw(page_host, title, lang, settings, body_html, page_js))


def _shell_raw(page_host: str, title: str, lang: str, settings: dict,
               body_html: str, page_js: str) -> str:
    # lang burada ayrıca normalize edilir: <html lang="…"> niteliği sayfaya
    # gömülüyor (esc() kaçış yapıyor ama TÜR hâlâ HTML'de geçersiz kalıyor).
    lang = norm_lang(lang)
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
<div class="set-layout">
<nav class="set-nav" id="set_nav">
  <div class="set-search">
    <svg fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5"></circle><line x1="20.5" y1="20.5" x2="15.3" y2="15.3"></line></svg>
    <input type="text" id="set_search" placeholder="{search_ph}" autocomplete="off" spellcheck="false" aria-label="{search_ph}">
  </div>
  <a href="#sec-general" data-sec="sec-general">{general}</a>
  <a href="#sec-appearance" data-sec="sec-appearance">{appearance}</a>
  <a href="#sec-privacy" data-sec="sec-privacy">{privacy}</a>
  <a href="#sec-content" data-sec="sec-content">{content}</a>
  <a href="#sec-extensions" data-sec="sec-extensions">{extensions}</a>
  <a href="#sec-system" data-sec="sec-system">{system}</a>
  <a href="#sec-vpn" data-sec="sec-vpn">{vpn}</a>
  <a href="#sec-data" data-sec="sec-data">{data}</a>
</nav>
<div class="set-main">
<div class="warnbox" id="warnbox"></div>
<div class="set-noresult" id="set_noresult">{no_result}</div>

<div class="section" id="sec-general">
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
    <div class="row" id="row_suggest_note"><div class="grow">
      <div class="label">{suggest_note_lbl}</div>
      <div class="desc">{suggest_note_desc}</div></div></div>
  </div>
</div>

<div class="section" id="sec-appearance">
  <h2>{appearance}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{theme_lbl}</div>
      <div class="desc">{theme_desc}</div></div>
      <div class="ctl"><select id="ui_theme">
        <option value="dark">{dark}</option><option value="light">{light}</option>
      </select></div></div>
    <div class="row" id="accent_section"><div class="grow"><div class="label">{accent_lbl}</div>
      <div class="desc">{accent_desc}</div>
      <div class="accent-line">
        <div class="swatches" id="accent_swatches"></div>
        <span class="custom-swatch">
          <input type="color" id="accent_color_pick" title="{accent_custom}" aria-label="{accent_custom}">
          <span class="hexcode" id="accent_hexcode">#000000</span>
        </span>
      </div>
      <div class="accent-note" id="accent_note"></div></div>
      <div class="ctl"><button id="accent_reset">{reset}</button></div></div>
    <div class="row" id="sec-background"><div class="grow"><div class="label">{bg_lbl}</div>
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

<div class="section" id="sec-privacy">
  <h2>{privacy}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{adblock_lbl}</div>
      <div class="desc">{adblock_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="adblock_enabled">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{adex_lbl}</div>
      <div class="desc">{adex_desc}</div>
      <div id="adblock_exceptions"></div></div></div>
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
    <div class="row"><div class="grow"><div class="label">{https_lbl}</div>
      <div class="desc">{https_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="https_only">
        <span class="track"></span><span class="knob"></span></label></div></div>
    <div class="row"><div class="grow"><div class="label">{headers_lbl}</div>
      <div class="desc">{headers_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="privacy_headers">
        <span class="track"></span><span class="knob"></span></label></div></div>
  </div>
</div>

<div class="section" id="sec-content">
  <h2>{content}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{spell_lbl}</div>
      <div class="desc" id="spellcheck_enabled_desc">{spell_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="spellcheck_enabled">
        <span class="track"></span><span class="knob"></span></label></div></div>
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
    <div class="row"><div class="grow"><div class="label">{drm_lbl}</div>
      <div class="desc" id="drm_status">—</div>
      <div class="desc" id="drm_detail" style="white-space:pre-wrap;margin-top:6px"></div>
      </div>
      <div class="ctl"><span class="badge" id="drm_badge">—</span></div></div>
    <div class="row"><div class="grow"><div class="label">{suspend_lbl}</div>
      <div class="desc">{suspend_desc}</div></div>
      <div class="ctl"><select id="tab_suspend_minutes"></select></div></div>
    <div class="row"><div class="grow"><div class="label">{maxlive_lbl}</div>
      <div class="desc">{maxlive_desc}</div></div>
      <div class="ctl"><select id="max_live_tabs"></select></div></div>
  </div>
</div>

<div class="section" id="sec-extensions">
  <h2>{extensions}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{extadd_lbl}</div>
      <div class="desc" id="ext_desc">{extadd_desc}</div></div>
      <div class="ctl" id="ext_buttons"><button id="ext_add_file">{extadd_file}</button>
        <button id="ext_add_folder">{extadd_folder}</button></div></div>
    <div class="row" id="row_ext_list"><div class="grow" id="ext_list"></div></div>
  </div>
</div>

<div class="section" id="sec-system">
  <h2>{system}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{upd_lbl}</div>
      <div class="desc" id="check_updates_desc">{upd_desc}</div></div>
      <div class="ctl"><button id="check_updates_now">{upd_now}</button> <label class="switch"><input type="checkbox" id="check_updates">
        <span class="track"></span><span class="knob"></span></label></div></div>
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

<div class="section" id="sec-vpn">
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

<div class="section" id="sec-data">
  <h2>{data}</h2>
  <div class="body">
    <div class="row"><div class="grow"><div class="label">{import_lbl}</div>
      <div class="desc">{import_desc}</div></div>
      <div class="ctl"><button id="open_import">{import_btn}</button></div></div>
    <div class="row"><div class="grow"><div class="label">{cleardata_lbl}</div>
      <div class="desc">{cleardata_desc}</div></div>
      <div class="ctl"><button class="danger" id="clear_data">{cleardata}</button></div></div>
    <div class="row"><div class="grow"><div class="label">{onexit_lbl}</div>
      <div class="desc">{onexit_desc}</div></div>
      <div class="ctl"><label class="switch"><input type="checkbox" id="clear_data_on_exit">
        <span class="track"></span><span class="knob"></span></label></div></div>
  </div>
</div>

</div>
</div>
<div class="toast" id="toast" role="status" aria-live="polite" data-saved="{saved}" data-confirm="{confirm_again}"><svg fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><polyline points="5 12.5 10 17.5 19 7.5"></polyline></svg><span id="toast_text"></span></div>
"""

_SETTINGS_L10N = {
    "tr": dict(
        title="Ayarlar", general="Genel", appearance="Görünüm", privacy="Gizlilik",
        content="İçerik", system="Sistem", vpn="VPN / Tor", data="Veriler",
        lang_lbl="Dil", lang_desc="Arayüz dili. Değişiklik hemen uygulanır.",
        search_lbl="Arama motoru", search_desc="Adres çubuğunda arama yaparken kullanılacak motor.",
        custom_lbl="Özel arama URL'si",
        custom_desc="Boş bırakırsanız sistemde kurulu Tor ağı otomatik kullanılır. {q} yer tutucusu desteklenir.",
        suggest_note_lbl="Bu motorun önerileri yok",
        suggest_note_desc="Adres çubuğu yalnızca geçmiş ve favorilerden öneri gösterecek. "
                          "Yazarken öneri listesi için Brave Search veya DuckDuckGo seçin.",
        theme_lbl="Tema", theme_desc="Arayüzün koyu veya açık görünümü.",
        dark="Koyu", light="Açık",
        accent_lbl="Vurgu rengi", accent_desc="Ana düğme, anahtar, seçim ve odak rengi.",
        accent_custom="Özel renk",
        accent_note_low="Kontrast düşük (%s:1) — vurgu üzerindeki yazı zor okunuyor.",
        reset="Sıfırla", choose="Görsel seç",
        bg_lbl="Yeni sekme arkaplanı", bg_none="Düz, nötr zemin kullanılıyor.",
        darkweb_lbl="Koyu temaya zorla", darkweb_desc="Web sayfalarını da koyu temada gösterir.",
        adblock_lbl="Reklam engelleme", adblock_desc="Filtre listelerini kullanarak reklamları ve izleyicileri engelle.",
        suggest_lbl="Arama önerileri", suggest_desc="Adres çubuğunda yazarken öneri göster.",
        vault_lbl="Kasayı oturum boyunca açık tut", vault_desc="Kapalıyken kasa 10 dakika sonra kendiliğinden kilitlenir.",
        perms_lbl="Site izinleri", perms_desc="Kayıtlı izin kararı yok.",
        clear_perms="İzinleri sıfırla",
        https_lbl="HTTPS önceliği",
        https_desc="Adres çubuğuna yazılan ve bağlantılardaki http:// "
                   "adreslerini önce https:// ile dener. Kapalıysa "
                   "localhost ve yerel ağ adresleri olduğu gibi açılır.",
        headers_lbl="Gizlilik başlıkları",
        headers_desc="Her istekte Sec-GPC: 1 ve DNT: 1 gönderir; "
                     "reklam engelleme kapalıyken de çalışır.",
        adex_lbl="Reklam engellemenin kapalı olduğu siteler",
        adex_desc="Eklemek için sitedeyken adres çubuğundaki kilit simgesine tıklayın.",
        remove="Kaldır",
        spell_lbl="Yazım denetimi",
        spell_desc="Türkçe ve İngilizce. Sözlükler (yaklaşık 4 MB) ilk açışta Chromium'un deposundan indirilir.",
        extensions="Uzantılar", extadd_lbl="Uzantı ekle",
        extadd_desc="Manifest V3 uzantıları (.crx, .zip ya da klasör). Chrome'a özgü bazı "
                    "özellikler çalışmayabilir; gizli pencerede uzantı çalışmaz.",
        extadd_file="Dosyadan", extadd_folder="Klasörden",
        ext_unsupported="Uzantılar Qt 6.10 veya üstünü gerektirir ve düşük RAM modunda kapalıdır.",
        upd_lbl="Güncelleme bildirimi",
        upd_desc="Günde bir kez GitHub'da yeni sürüm aranır; kurulum yapılmaz.",
        upd_version="Sürümünüz:", upd_now="Şimdi denetle",
        js_lbl="JavaScript", js_desc="JavaScript'e izin ver. Kapatmak bazı siteleri bozar.",
        img_lbl="Resimleri yükle", img_desc="Sayfalardaki görselleri indir ve göster.",
        auto_lbl="Sekmeleri otomatik geri yükle", auto_desc="Açılışta önceki sekmeleri sormadan geri getir.",
        autoplay_lbl="Videoları otomatik oynat", autoplay_desc="Tıklama beklemeden başlat (daha fazla veri kullanımı).",
        drm_lbl="DRM (Netflix, Disney+ vb.)",
        suspend_lbl="Sekme uyutma süresi", suspend_desc="Arka plandaki sekmeyi bu süre hareketsizlikten sonra uyut.",
        maxlive_lbl="Azami canlı sekme", maxlive_desc="Sınıri aşan en eski arka plan sekmesi uyutulur.",
        hw_lbl="Donanım hızlandırma", hw_desc="GPU hızlandırmayı kapatmak yeniden başlatmayı gerektirir.",
        ram_lbl="Düşük RAM modu", ram_desc="Bellek tasarrufu için tarayıcıyı kısıtlar. Yeniden başlatma gerekir.",
        default_lbl="Varsayılan tarayıcı", default_desc="Sistem varsayılan tarayıcısı olarak ayrılmadı.",
        set_default="Yap",
        vpn_lbl="VPN etkin", vpn_desc="Tor ağı üzerinden trafik. Bağlantı yapılırsa IP adresiniz gizlenir.",
        vpnhost_lbl="Tor / SOCKS5 sunucusu", vpnhost_desc="Boş bırakırsanız otomatik Tor kullanılır.",
        vpnport_lbl="Port", vpnport_desc="1-65535 aralığında olmalı.",
        import_lbl="Başka tarayıcıdan aktar", import_desc="Favoriler, geçmiş ve şifreler.",
        import_btn="Aktar", cleardata_lbl="Tarama verilerini temizle", cleardata_desc="Çerez, önbellek, geçmiş ve indirme listesi.",
        cleardata="Temizle",
        onexit_lbl="Kapanışta otomatik temizle", onexit_desc="Çerez ve önbelleği kapatırken sil.",
        cancel="İptal", save="Kaydet",
        search_ph="Ayarlarda ara", no_result="Eşleşen ayar bulunamadı.",
        saved="Değişiklik kaydedildi", confirm_again="Emin misiniz? Onaylamak için tekrar tıklayın",
    ),
    "en": dict(
        title="Settings", general="General", appearance="Appearance", privacy="Privacy",
        content="Content", system="System", vpn="VPN / Tor", data="Data",
        lang_lbl="Language", lang_desc="Interface language. Applies immediately.",
        search_lbl="Search engine", search_desc="Used when searching from the address bar.",
        custom_lbl="Custom search URL",
        custom_desc="Leave empty to use the system Tor network automatically. Supports a {q} placeholder.",
        suggest_note_lbl="No suggestions from this engine",
        suggest_note_desc="The address bar will only suggest from history and bookmarks. "
                          "Pick Brave Search or DuckDuckGo for live suggestions.",
        theme_lbl="Theme", theme_desc="Dark or light appearance of the interface.",
        dark="Dark", light="Light",
        accent_lbl="Accent color", accent_desc="Color of main buttons, switches, selection and focus.",
        accent_custom="Custom color",
        accent_note_low="Low contrast (%s:1) — text on the accent is hard to read.",
        reset="Reset", choose="Choose image",
        bg_lbl="New tab background", bg_none="Using a flat, neutral background.",
        darkweb_lbl="Force dark theme", darkweb_desc="Render web pages in dark theme too.",
        adblock_lbl="Ad blocking", adblock_desc="Block ads and trackers using filter lists.",
        suggest_lbl="Search suggestions", suggest_desc="Show suggestions while typing in the address bar.",
        vault_lbl="Keep vault unlocked for the session", vault_desc="When off, the vault locks itself after 10 minutes.",
        perms_lbl="Site permissions", perms_desc="No saved permission decisions.",
        clear_perms="Reset permissions",
        https_lbl="HTTPS first",
        https_desc="Tries http:// addresses from the address bar and from "
                   "links over https:// first. Localhost and local network "
                   "addresses are left alone.",
        headers_lbl="Privacy headers",
        headers_desc="Sends Sec-GPC: 1 and DNT: 1 with every request; "
                     "works even when ad blocking is off.",
        adex_lbl="Sites with ad blocking off",
        adex_desc="To add one, click the lock icon in the address bar while on the site.",
        remove="Remove",
        spell_lbl="Spell check",
        spell_desc="Turkish and English. Dictionaries (about 4 MB) are downloaded from Chromium's repository the first time.",
        extensions="Extensions", extadd_lbl="Add an extension",
        extadd_desc="Manifest V3 extensions (.crx, .zip or a folder). Some Chrome-only features "
                    "may not work; extensions do not run in incognito windows.",
        extadd_file="From file", extadd_folder="From folder",
        ext_unsupported="Extensions need Qt 6.10 or newer and are off in low RAM mode.",
        upd_lbl="Update notifications",
        upd_desc="Looks for a new version on GitHub once a day; nothing is installed.",
        upd_version="Your version:", upd_now="Check now",
        js_lbl="JavaScript", js_desc="Allow JavaScript. Disabling breaks some sites.",
        img_lbl="Load images", img_desc="Download and display images on pages.",
        auto_lbl="Restore tabs automatically", auto_desc="Restore previous tabs on startup without asking.",
        autoplay_lbl="Autoplay videos", autoplay_desc="Start without a click (uses more data).",
        drm_lbl="DRM (Netflix, Disney+, etc.)",
        suspend_lbl="Tab suspend delay", suspend_desc="Sleep an inactive background tab after this delay.",
        maxlive_lbl="Maximum live tabs", maxlive_desc="The oldest background tab is suspended when the limit is exceeded.",
        hw_lbl="Hardware acceleration", hw_desc="Turning GPU acceleration off requires a restart.",
        ram_lbl="Low RAM mode", ram_desc="Restricts the browser to save memory. Requires a restart.",
        default_lbl="Default browser", default_desc="Not set as the system default browser.",
        set_default="Set",
        vpn_lbl="VPN enabled", vpn_desc="Traffic goes through the Tor network; your IP address is hidden.",
        vpnhost_lbl="Tor / SOCKS5 host", vpnhost_desc="Leave empty to use Tor automatically.",
        vpnport_lbl="Port", vpnport_desc="Must be between 1 and 65535.",
        import_lbl="Import from another browser", import_desc="Bookmarks, history and passwords.",
        import_btn="Import", cleardata_lbl="Clear browsing data", cleardata_desc="Cookies, cache, history and the download list.",
        cleardata="Clear",
        onexit_lbl="Clear on exit", onexit_desc="Delete cookies and cache when closing.",
        cancel="Cancel", save="Save",
        search_ph="Search settings", no_result="No matching settings.",
        saved="Change saved", confirm_again="Are you sure? Click again to confirm",
    ),
}

_SETTINGS_JS = """
var S = { baseline: {}, engines: [], suspend: [], maxlive: [],
          accent: '', custom: '', restart: [], msg: {}, t: {}, accentDefault: '#3daee9',
          presets: [], defaultHex: '#3daee9' };

// localStorage YEDEĞİ. Kalıcı doğruluk kaynağı gem_settings.json'dur
// (Python tarafı); localStorage yalnız sayfa yeniden çizilirken rengi
// HEMEN geri koymak içindir, böylece "Varsayılana dön" gibi bir
// değişiklikten sonra bile eski renk bir kare boyunca geri gelmez.
var LS_ACCENT = 'gem.accent';

function lsRead() {
  try { return window.localStorage.getItem(LS_ACCENT); } catch (e) { return null; }
}
function lsWrite(v) {
  try {
    if (v) { window.localStorage.setItem(LS_ACCENT, v); }
    else { window.localStorage.removeItem(LS_ACCENT); }
  } catch (e) { /* özel mod / kota — sessiz geç */ }
}

/* Kontrast (WCAG göreli parlaklık). Vurgu üzerine konacak metnin rengi
   eşikten değil, doğrudan KONTRAST ORANI karşılaştırmasından seçilir:
   koyu ve açık metinden hangisi daha yüksek oran veriyorsa o kullanılır
   (limon gibi orta tonlarda eşik yanlış tarafı seçiyordu). */
function relLum(hex) {
  var m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!m) { return 0; }
  var n = parseInt(m[1], 16);
  var parts = [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  for (var i = 0; i < 3; i++) {
    var c = parts[i] / 255;
    parts[i] = c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  }
  return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2];
}

function contrastRatio(a, b) {
  var la = relLum(a);
  var lb = relLum(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

function luminanceColor(hex) {
  var dark = '#101012';
  return contrastRatio(hex, dark) >= contrastRatio(hex, '#ffffff') ? dark : '#ffffff';
}

/* Seçimi SAYFAYA anında uygular: --accent değişince tüm türevler
   (soft/glow/hover/line) ve buna bağlı her denetim kendiliğinden
   güncellenir. Python'a gönderim ayrıca yapılır. */
function applyAccent(hex, persist) {
  if (!/^#[0-9a-f]{6}$/i.test(hex || '')) { return; }
  hex = hex.toLowerCase();
  var root = document.documentElement;
  var onAccent = luminanceColor(hex);
  root.style.setProperty('--accent', hex);
  root.style.setProperty('--on-accent', onAccent);
  root.style.setProperty('--accent-text', onAccent);

  var picker = $('accent_color_pick');
  if (picker && picker.value.toLowerCase() !== hex) { picker.value = hex; }
  var code = $('accent_hexcode');
  if (code) { code.textContent = hex; }

  var swatches = document.querySelectorAll('#accent_swatches .swatch');
  for (var i = 0; i < swatches.length; i++) {
    swatches[i].classList.toggle('sel',
      swatches[i].getAttribute('data-hex').toLowerCase() === hex);
  }

  // Kontrast geri bildirimi. Metin rengi zaten otomatik seçildiği için
  // bu yalnızca kullanıcıyı bilgilendirir; seçimi engellemez.
  var note = $('accent_note');
  if (note) {
    var ratio = Math.round(contrastRatio(hex, onAccent) * 10) / 10;
    var low = ratio < 4.5;
    note.textContent = low
      ? (S.t.accent_note_low || '').replace('%s', ratio.toFixed(1))
      : '';
    note.classList.toggle('low', low);
  }

  lsWrite(hex);
  if (persist) { window.gemAction('set_accent', hex); }
}

function buildSwatches() {
  var box = $('accent_swatches');
  if (!box) { return; }
  box.innerHTML = '';
  for (var i = 0; i < S.presets.length; i++) {
    var hex = S.presets[i].hex;
    var b = document.createElement('button');
    b.className = 'swatch';
    b.type = 'button';
    b.setAttribute('data-hex', hex);
    b.style.setProperty('--sw', hex);
    b.title = S.presets[i].label || hex;
    b.setAttribute('aria-label', S.presets[i].label || hex);
    b.addEventListener('click', (function (value) {
      return function () { applyAccent(value, true); };
    })(hex));
    box.appendChild(b);
  }
}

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
  S.presets = d.accent_presets || [];
  S.defaultHex = d.accent_default || '#3daee9';
  S.accentDefault = S.defaultHex;
  S.lang = d.lang || 'tr';
  S.theme = s.ui_theme || 'dark';

  $('language').value = s.language || 'tr';
  fill('search_engine', S.engines, s.search_engine || 'brave');
  $('custom_search_url').value = s.custom_search_url || '';
  $('ui_theme').value = S.theme;
  buildSwatches();
  // Sunucudan gelen GERÇEK değer önceliklidir; localStorage yalnız
  // sunucu daha yanıt vermemişse devreye girer.
  applyAccent(s.accent_color_effective || S.defaultHex, false);
  $('bg_status').textContent = s.new_tab_background_name ||
    (S.lang === 'tr' ? 'Düz, nötr zemin kullanılıyor.'
                      : 'Using a flat, neutral background.');
  S.bgSrc = '';        // seçilip KAYDET'e basılmayı bekleyen kaynak yol
  S.bgCleared = false;

  ['force_dark_web', 'adblock_enabled', 'search_suggestions', 'vault_session_unlock',
   'js_enabled', 'load_images', 'auto_restore_tabs', 'media_autoplay',
   'hardware_acceleration', 'low_ram_mode', 'vpn_enabled', 'clear_data_on_exit',
   'https_only', 'privacy_headers', 'spellcheck_enabled', 'check_updates'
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
  $('check_updates_desc').textContent = S.t.upd_desc + ' ' + S.t.upd_version + ' ' + d.version;
  renderItems('adblock_exceptions', d.adblock_exceptions || [], function (host) {
    return { title: host, remove: function () { window.gemAction('adblock_exception_remove', host); } };
  });
  var ext = d.extensions || { items: [] };
  $('ext_buttons').style.display = ext.supported ? '' : 'none';
  $('ext_desc').textContent = ext.supported ? S.t.extadd_desc : S.t.ext_unsupported;
  $('row_ext_list').style.display = ext.items.length ? '' : 'none';
  renderItems('ext_list', ext.items, function (it) {
    return {
      title: it.name, desc: it.description, checked: it.enabled, confirm: true,
      toggle: function (on) { window.gemAction('ext_toggle', JSON.stringify({ key: it.key, enabled: on })); },
      remove: function () { window.gemAction('ext_remove', it.key); }
    };
  });

  $('default_status').textContent = d.is_default_browser
    ? (S.lang === 'tr' ? 'GEM Browser sistem varsayılan tarayıcısı olarak ayarlı.'
                       : 'GEM Browser is the system default browser.')
    : (S.lang === 'tr' ? 'Sistem varsayılan tarayıcısı olarak ayrılmadı.'
                       : 'Not set as the system default browser.');

  // DRM teşhisi: hazırsa yeşil "ok", değilse kırmızı uyarı rozeti.
  var drm = d.drm || {};
  $('drm_status').textContent = drm.status || '';
  $('drm_detail').textContent = drm.detail || '';
  var badge = $('drm_badge');
  badge.textContent = drm.ready ? (S.lang === 'tr' ? 'Hazır' : 'Ready')
                                : (S.lang === 'tr' ? 'Yok' : 'Unavailable');
  badge.className = 'badge ' + (drm.ready ? 'ok' : 'err');

  S.clearPerms = false;
  showWarn('');
  syncEngineRow();
  if (S.savePending) { S.savePending = false; showToast($('toast').getAttribute('data-saved')); }
  applySearch();
};

// Kaldırılabilir öğe listesi (istisna siteleri, uzantılar). Metinler
// textContent ile yazılır: uzantı adı dışarıdan gelir.
function renderItems(id, items, describe) {
  var box = $(id);
  box.textContent = '';
  items.forEach(function (item) {
    var d = describe(item);
    var row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:12px;padding:8px 0';
    var text = document.createElement('div');
    text.style.cssText = 'flex:1;min-width:0;overflow-wrap:anywhere';
    [['label', d.title], ['desc', d.desc]].forEach(function (p) {
      if (!p[1]) { return; }
      var el = document.createElement('div');
      el.className = p[0]; el.textContent = p[1]; text.appendChild(el);
    });
    row.appendChild(text);
    if (d.toggle) {
      var sw = document.createElement('label');
      sw.className = 'switch';
      sw.innerHTML = '<input type="checkbox"><span class="track"></span><span class="knob"></span>';
      var input = sw.firstChild;
      input.checked = !!d.checked;
      input.setAttribute('aria-label', d.title);
      input.addEventListener('change', function () { d.toggle(input.checked); });
      row.appendChild(sw);
    }
    var btn = document.createElement('button');
    btn.className = 'danger'; btn.textContent = S.t.remove;
    btn.addEventListener('click', function () {
      if (d.confirm) { armConfirm(btn, d.remove); } else { d.remove(); }
    });
    row.appendChild(btn);
    box.appendChild(row);
  });
}

// --- Otomatik kayıt -------------------------------------------------------
// Eskiden değişiklikler alttaki "Kaydet" düğmesine basılana kadar
// uygulanmıyordu; kullanıcı Kaydet'i unutup sekmeyi kapattığında hepsi
// kayboluyordu. Artık her değişiklik (kısa bir gecikmeyle) hemen kaydedilir
// ve altta küçük bir "Değişiklik kaydedildi" bildirimi görünür.
var __saveTimer = null;
function scheduleSave() {
  if (__saveTimer) { clearTimeout(__saveTimer); }
  __saveTimer = setTimeout(function () { __saveTimer = null; doSave(); }, 250);
}

var __toastTimer = null;
function showToast(text) {
  var t = $('toast');
  if (!t) { return; }
  $('toast_text').textContent = text || '';
  t.classList.add('show');
  if (__toastTimer) { clearTimeout(__toastTimer); }
  __toastTimer = setTimeout(function () { t.classList.remove('show'); }, 1800);
}

// Tehlikeli düğmeler (izinleri sıfırla) iki adımlı: ilk tık onay ister.
function armConfirm(btn, onConfirm) {
  if (btn.classList.contains('confirming')) {
    btn.classList.remove('confirming');
    btn.textContent = btn.getAttribute('data-label');
    onConfirm();
    return;
  }
  btn.setAttribute('data-label', btn.textContent);
  btn.classList.add('confirming');
  showToast($('toast').getAttribute('data-confirm'));
  setTimeout(function () {
    if (btn.classList.contains('confirming')) {
      btn.classList.remove('confirming');
      btn.textContent = btn.getAttribute('data-label');
    }
  }, 3500);
}

// --- Ayarlarda arama ----------------------------------------------------
function applySearch() {
  var box = $('set_search');
  if (!box) { return; }
  var q = (box.value || '').trim().toLocaleLowerCase();
  var any = false;
  document.querySelectorAll('.set-main .section').forEach(function (sec) {
    var rows = sec.querySelectorAll('.body > .row');
    var visible = 0, first = true;
    var title = (sec.querySelector('h2') || {}).textContent || '';
    var titleHit = q && title.toLocaleLowerCase().indexOf(q) >= 0;
    rows.forEach(function (row) {
      // Dinamik olarak gizlenen satırlara (ör. özel arama URL'si) dokunma.
      if (row.dataset.searchHidden === undefined && row.style.display === 'none') {
        return;
      }
      var hit = !q || titleHit || row.textContent.toLocaleLowerCase().indexOf(q) >= 0;
      if (q) {
        row.dataset.searchHidden = hit ? '' : '1';
        row.style.display = hit ? '' : 'none';
      } else if (row.dataset.searchHidden !== undefined) {
        delete row.dataset.searchHidden;
        row.style.display = '';
      }
      if (hit) { visible++; }
      // Görünen İLK satırın üst çizgisi olmasın (arama sonrası).
      row.style.borderTop = (q && hit && first) ? 'none' : '';
      if (hit && row.style.display !== 'none') { first = false; }
    });
    var show = !q || visible > 0;
    sec.style.display = show ? '' : 'none';
    var link = document.querySelector('.set-nav a[data-sec="' + sec.id + '"]');
    if (link) { link.classList.toggle('dim', !show); }
    if (show) { any = true; }
  });
  $('set_noresult').classList.toggle('show', !any);
  if (!q) { syncEngineRow(); }
}

// Kaydırırken sol menüde geçerli bölüm vurgulanır.
function syncNav() {
  var secs = Array.prototype.slice.call(document.querySelectorAll('.set-main .section'))
    .filter(function (sec) { return sec.style.display !== 'none'; });
  var current = secs.length ? secs[0].id : '';
  secs.forEach(function (sec) {
    if (sec.getBoundingClientRect().top < 120) { current = sec.id; }
  });
  if ((window.innerHeight + window.scrollY) >= document.body.scrollHeight - 4 && secs.length) {
    current = secs[secs.length - 1].id;
  }
  document.querySelectorAll('.set-nav a').forEach(function (a) {
    a.classList.toggle('active', a.getAttribute('data-sec') === current);
  });
}

function syncEngineRow() {
  $('row_custom_engine').style.display =
    $('search_engine').value === 'custom' ? '' : 'none';
  // Uzak öneri ucu olmayan motorlarda adres çubuğu yalnız geçmiş/favori
  // önerir; bunu motor seçilirken SÖYLEMEK gerekiyor, yoksa kullanıcı
  // "öneri özelliği bozuk" sanıyor (motoru değiştirince düzelir).
  var noSuggest = (S.noSuggestEngines || []).indexOf($('search_engine').value) >= 0;
  $('row_suggest_note').style.display = noSuggest ? '' : 'none';
}

// Onay kutuları için .value DEĞİL .checked okunur: bir checkbox'un value
// özniteliği işaretli/işaretli değil durumundan BAĞIMSIZ olarak hep "on"
// kalır; .value okunduğunda kullanıcının yaptığı değişiklik sessizce yok
// sayılıyordu.
var BOOL_FIELDS = ['force_dark_web', 'adblock_enabled', 'search_suggestions',
  'vault_session_unlock', 'js_enabled', 'load_images', 'auto_restore_tabs',
  'media_autoplay', 'hardware_acceleration', 'low_ram_mode', 'vpn_enabled',
  'clear_data_on_exit', 'https_only', 'privacy_headers', 'spellcheck_enabled',
  'check_updates'];

function doSave() {
  showWarn('');
  var out = {};

  BOOL_FIELDS.forEach(function (k) { out[k] = !!$(k).checked; });

  ['language', 'ui_theme', 'search_engine', 'custom_search_url', 'vpn_host',
   'tab_suspend_minutes', 'max_live_tabs'
  ].forEach(function (k) { out[k] = $(k).value; });

  // Vurgu rengi buraya GÖNDERİLMEZ: seçim anında `set_accent` eylemiyle
  // zaten diske yazıldı (canlı uygulama + kalıcılık tek adımda). Kaydet,
  // yalnız geri kalan alanları toplar.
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
  S.savePending = true;
  window.gemAction('save_settings', JSON.stringify(out));
  // Arka plan seçimi/sıfırlaması tek seferliktir; tekrar gönderilmesin.
  S.bgSrc = ''; S.bgCleared = false; S.clearPerms = false;
}

// Python, "Görsel seç" diyaloğundan sonra seçilen YOLU buraya gönderir.
// Dosya HİÇBİR ZAMAN bu anda kopyalanmaz — kopyalama yalnızca "Kaydet"
// eyleminde, Python tarafında yapılır (İptal geri alabildiği için).
window.__gemBackgroundPicked = function (path) {
  S.bgSrc = path;
  S.bgCleared = false;
  $('bg_status').textContent = String(path).split('/').pop();
  doSave();
};

// --- olay bağları (sayfa hazır olduğunda bir kez) -----------------------
document.addEventListener('DOMContentLoaded', function () {
  $('search_engine').addEventListener('change', syncEngineRow);
  $('bg_choose').addEventListener('click', function () { window.gemAction('pick_background'); });
  $('bg_reset').addEventListener('click', function () {
    S.bgSrc = ''; S.bgCleared = true;
    $('bg_status').textContent = S.msg.defaultBg || '';
    doSave();
  });

  // Otomatik kayıt bağları: seçim/anahtar değişince hemen, metin alanları
  // odaktan çıkınca (change) kaydedilir.
  ['language', 'ui_theme', 'search_engine', 'tab_suspend_minutes', 'max_live_tabs',
   'custom_search_url', 'vpn_host', 'vpn_port'
  ].concat(BOOL_FIELDS).forEach(function (k) {
    var el = $(k);
    if (el) { el.addEventListener('change', scheduleSave); }
  });

  var search = $('set_search');
  search.addEventListener('input', function () { applySearch(); syncNav(); });
  search.addEventListener('keydown', function (e) {
    // Esc: sekmeyi kapatmak yerine (sayfa geneli davranış) aramayı temizle.
    if (e.key === 'Escape' && search.value) {
      e.stopPropagation(); e.preventDefault();
      search.value = ''; applySearch(); syncNav();
    }
  }, true);
  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
      e.preventDefault(); search.focus(); search.select();
    }
  });
  window.addEventListener('scroll', syncNav, { passive: true });
  document.querySelectorAll('.set-nav a').forEach(function (a) {
    a.addEventListener('click', function (e) {
      var sec = $(a.getAttribute('data-sec'));
      if (!sec) { return; }
      e.preventDefault();
      sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
      history.replaceState(null, '', '#' + sec.id);
    });
  });
  syncNav();

  // Vurgu rengi: hem hazır yuva hem özel seçici, ikisi de AYNI anda
  // sayfayı günceller ve Python'a bildirir.
  $('accent_color_pick').addEventListener('input', function () {
    applyAccent(this.value, true);
  });
  $('accent_reset').addEventListener('click', function () {
    applyAccent(S.defaultHex, true);
  });

  // Sayfa henüz veri almadıysa localStorage'daki son rengi hemen
  // göster; Python'ın verisi geldiğinde __gemRender üstüne yazar.
  var cached = lsRead();
  if (cached && /^#[0-9a-f]{6}$/i.test(cached)) { applyAccent(cached, false); }

  $('clear_perms').addEventListener('click', function () {
    var btn = this;
    armConfirm(btn, function () { S.clearPerms = true; doSave(); });
  });
  $('open_import').addEventListener('click', function () { window.gemAction('open_import'); });
  $('clear_data').addEventListener('click', function () { window.gemAction('clear_data'); });
  ['ext_add_file', 'ext_add_folder', 'check_updates_now'].forEach(function (id) {
    $(id).addEventListener('click', function () { window.gemAction(id); });
  });
  $('set_default').addEventListener('click', function () { window.gemAction('set_default_browser'); });

  // Yeni sekmeden ("Özelleştir") ya da menüden gelen bağlantı
  // location.hash ile gelir: ilgili bölüme kaydırılır ve kısa bir vurgu.
  function flashHash() {
    var id = (window.location.hash || '').replace(/^#/, '');
    if (id === 'accent') { id = 'accent_section'; }
    var sec = id && $(id);
    if (!sec) { return; }
    sec.scrollIntoView({ block: 'start' });
    sec.classList.add('flash');
    setTimeout(function () { sec.classList.remove('flash'); }, 600);
    syncNav();
  }
  flashHash();
  window.addEventListener('hashchange', flashHash);
});
"""


def build_settings_html(settings: dict, lang: str, extra: dict) -> str:
    t = norm_lang_for(_SETTINGS_L10N, lang)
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
      <span class="glyph">__SVG_download__</span><div>{empty_text}</div>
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
        (a.paused ? '__SVG_play__' : '__SVG_pause__') + '</button>' +
      '<button class="ico danger" data-act="cancel" data-id="' + esc(id) + '" ' +
        'title="' + esc(D.t.cancel) + '" aria-label="' + esc(D.t.cancel) + '">__SVG_stop__</button>' +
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
        'title="' + esc(D.t.open) + '" aria-label="' + esc(D.t.open) + '">__SVG_external__</button>' +
      '<button class="ico" data-act="folder" data-path="' + esc(it.path) + '" ' +
        'title="' + esc(D.t.folder) + '" aria-label="' + esc(D.t.folder) + '">__SVG_folder-open__</button>' +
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
    t = norm_lang_for(_DOWNLOADS_L10N, lang)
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
      <span class="glyph">__SVG_clock__</span><div id="empty_text">{empty_text}</div>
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
        'title="' + esc(H.t.open) + '" aria-label="' + esc(H.t.open) + '">__SVG_external__</button></span>';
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
    t = norm_lang_for(_HISTORY_L10N, lang)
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
      <span class="glyph">__SVG_key__</span><div>{empty_text}</div>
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
  $('rows').closest('.section').style.display = locked ? 'none' : '';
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
          'title="' + esc(P.t.show) + '" aria-label="' + esc(P.t.show) + '">__SVG_eye__</button>' +
        '<button class="ico" data-act="change" data-id="' + esc(it.id) + '" ' +
          'title="' + esc(P.t.edit) + '" aria-label="' + esc(P.t.edit) + '">__SVG_pencil__</button>' +
        '<button class="ico danger" data-act="delete" data-id="' + esc(it.id) + '" ' +
          'title="' + esc(P.t.delete) + '" aria-label="' + esc(P.t.delete) + '">__SVG_trash__</button>' +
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
    t = norm_lang_for(_PASSWORDS_L10N, lang)
    body = _PASSWORDS_BODY.format(**t)
    return _shell("passwords", t["title"], lang, settings, body, _PASSWORDS_JS)


# ---------------------------------------------------------------------------
# gem://error — yüklenemeyen sayfa / çöken sekme için "hata sayfası"
#
# NEDEN AYRI SAYFA: QtWebEngine yükleme hatasında kullanıcıya BOŞ BEYAZ
# bir sekme gösteriyordu; renderProcessTerminated (sekme çöktü) bağlantısı
# ise hiç kurulmamıştı. Kullanıcı "tarayıcı bozuldu" sanıyordu.
#
# URL: gem://error?u=<başarısız adres>&k=load|crash&c=<hata kodu>
# (bkz. error_url — sorgu dizesi yalnız TEK kaynaktan üretilir, elle
# yazılmaz; adres çubuğunda görünen de budur.)
# ---------------------------------------------------------------------------

_ERROR_BODY = """
<div class="err-wrap">
  <div class="err-glyph">{glyph}</div>
  <h2 id="err_title">{title}</h2>
  <p class="err-msg" id="err_msg"></p>
  <div class="err-url" id="err_url" title=""></div>
  <div class="err-code" id="err_code"></div>
  <div class="err-actions">
    <button class="primary" id="err_retry">{retry}</button>
    <button id="err_newtab">{newtab}</button>
  </div>
</div>
"""

_ERROR_L10N = {
    "tr": dict(glyph_load="__SVG_globe__", glyph_crash="__SVG_crash__", title_load="Siteye ulaşılamıyor",
               title_crash="Bu sayfa çöktü", retry="Yeniden Yükle",
               newtab="Yeni sekme",
               code_dns="ERR_NAME_NOT_RESOLVED", code_conn="ERR_CONNECTION_REFUSED",
               code_generic="ERR_CONNECTION_FAILED",
               msg_dns="Sunucu adı çözümlenemedi. Adresi kontrol edin veya "
                       "internetinizin çalıştığından emin olun.",
               msg_conn="Sunucuya bağlanılamadı. Bağlantı reddedildi ya da "
                        "sunucu yanıt vermiyor.",
               msg_generic="Sayfa yüklenemedi. Ağ bağlantınızı kontrol edin.",
               msg_crash="Sekmenin belleği taştı ya da sayfa beklenmedik şekilde "
                         "sonlandı. Yeniden yüklemek genellikle sorunu çözer."),
    "en": dict(glyph_load="__SVG_globe__", glyph_crash="__SVG_crash__", title_load="This site can't be reached",
               title_crash="This page crashed", retry="Reload",
               newtab="New tab",
               code_dns="ERR_NAME_NOT_RESOLVED", code_conn="ERR_CONNECTION_REFUSED",
               code_generic="ERR_CONNECTION_FAILED",
               msg_dns="The server name could not be resolved. Check the address "
                       "and make sure your internet connection works.",
               msg_conn="Could not connect to the server. The connection was "
                        "refused or the server did not respond.",
               msg_generic="The page could not be loaded. Check your network "
                           "connection.",
               msg_crash="The tab ran out of memory or the page ended "
                         "unexpectedly. Reloading usually fixes it."),
}

# Hata kodları -> kullanıcıya anlatılacak açıklama. Chromium'un kodları
# birebir kullanılır; kullanıcı bunları Google'da arayabilir, biz de anlamını
# Türkçe/İngilizce veririz.
_ERROR_HINTS = {
    "ERR_NAME_NOT_RESOLVED": "dns",
    "ERR_DNS_...": "dns",
    "ERR_CONNECTION_REFUSED": "conn",
    "ERR_CONNECTION_TIMED_OUT": "conn",
    "ERR_CONNECTION_RESET": "conn",
    "ERR_CONNECTION_CLOSED": "conn",
    "ERR_ADDRESS_UNREACHABLE": "conn",
    "ERR_CONNECTION_FAILED": "generic",
    "ERR_EMPTY_RESPONSE": "generic",
    "ERR_SSL_PROTOCOL_ERROR": "generic",
    "ERR_CERT_": "generic",
}


def error_url(url: str, kind: str = "load", code: str = "") -> QUrl:
    """gem://error adresini kurar (tek doğruluk kaynağı).

    `url` QUrl ya da str olabilir. Sorgu öğeleri QUrlQuery ile kodlanır:
    başarısız adres "a&b?c=1" gibi karakterler içeriyorsa elle birleştirilen
    bir dize sessizce bozulur ve kullanıcı yanlış adrese gider.
    """
    from PyQt6.QtCore import QUrlQuery
    query = QUrlQuery()
    query.addQueryItem("u", url.toString() if isinstance(url, QUrl) else str(url or ""))
    query.addQueryItem("k", "crash" if kind == "crash" else "load")
    if code:
        query.addQueryItem("c", str(code)[:64])
    return QUrl("%s://error?%s" % (SCHEME, query.toString()))


def _normalize_error_code(code: str) -> str:
    """Ham koddan ipucu anahtarı türetir ("ERR_DNS_…" gibi kısaltılmış
    kodlar varsayılan ipucuna düşer)."""
    code = (code or "").strip()
    if not code:
        return ""
    if code in _ERROR_HINTS:
        return _ERROR_HINTS[code]
    for prefix, hint in _ERROR_HINTS.items():
        if prefix.endswith("...") and code.startswith(prefix[:-3]):
            return hint
    return "generic"


_ERROR_JS = """
var E = { kind: 'load', url: '', code: '', t: {}, hint: '' };
function paint() {
  var crash = E.kind === 'crash';
  document.querySelector('.err-glyph').innerHTML =
    crash ? E.t.glyph_crash : E.t.glyph_load;
  $('err_title').textContent = crash ? E.t.title_crash : E.t.title_load;
  $('err_code').textContent = E.code || '';
  var msg = crash ? E.t.msg_crash : (E.t['msg_' + (E.hint || 'generic')] ||
                                     E.t.msg_generic);
  $('err_msg').textContent = msg;
  var box = $('err_url');
  box.textContent = E.url || '';
  box.setAttribute('title', E.url || '');
  box.style.display = E.url ? '' : 'none';
  $('err_retry').textContent = E.t.retry;
  $('err_newtab').textContent = E.t.newtab;
}
window.__gemRender = function (d) {
  E = { kind: d.kind || 'load', url: d.url || '', code: d.code || '',
        t: d.t || {}, hint: d.hint || '' };
  paint();
};
// Python, yükleme hatasından SONRA gerçek teşhisi (DNS / bağlantı) yollayabilir:
// QtWebEngine ağ hata KODUNU vermediği için sayfa ilk anda genel metni
// gösterir, bu çağrı ile kesin kod ve açıklamayla güncellenir.
window.__gemErrorDetail = function (code, hint) {
  if (!code) { return; }
  E.code = code;
  E.hint = hint || 'generic';
  paint();
};
document.addEventListener('DOMContentLoaded', function () {
  $('err_retry').addEventListener('click', function () {
    window.gemAction('error_retry', E.url);
  });
  $('err_newtab').addEventListener('click', function () {
    window.gemAction('error_new_tab');
  });
  // Veri sayfanın KENDİ adresinde taşınır (build_error_html): yükleme
  // sırasında Python'dan veri gönderilemez.
  if (window.__ERR_PAYLOAD) { window.__gemRender(window.__ERR_PAYLOAD); }
  else { paint(); }
});
"""


def build_error_html(settings: dict, lang: str, extra: dict) -> str:
    t = norm_lang_for(_ERROR_L10N, lang)
    extra = extra or {}
    kind = "crash" if extra.get("k") == "crash" else "load"
    code = (extra.get("c") or "")[:64]
    payload = {
        "kind": kind, "url": extra.get("u") or "", "code": code,
        "hint": "crash" if kind == "crash" else (_normalize_error_code(code)
                                                 or "generic"),
        "t": t,
    }
    body = _ERROR_BODY.format(glyph=t["glyph_load"], title=t["title_load"],
                              retry=t["retry"], newtab=t["newtab"])
    page_js = ("window.__ERR_PAYLOAD = %s;\n"
               % json.dumps(payload, ensure_ascii=False)) + _ERROR_JS
    return _shell("error", t["title_load"], lang, settings, body, page_js)


# ---------------------------------------------------------------------------
# gem://bookmarks — favoriler yöneticisi
#
# NEDEN: Favoriler yalnızca yeni sekme kutucuklarında ve çubukta duruyordu.
# Başka tarayıcıdan geçiş yapan kullanıcının ilk engeli budur: klasör
# yapısı, arama ve HTML içe aktarma yok.
#
# Veri akışı: Python ağacı (bookmarks modülü) JSON olarak gönderir, JS
# listeler. Düzenleme eylemleri gemaction ile Python'a döner — yeni bir
# kanal icat edilmez (bkz. modül docstring).
# ---------------------------------------------------------------------------

_BOOKMARKS_BODY = """
<div class="bm">
  <aside class="bm-side">
    <div class="t" data-folder="" id="root_row">__SVG_folder-open__ <span>{all_label}</span>
      <span class="cnt" id="root_count"></span></div>
    <div id="folder_list"></div>
  </aside>
  <div class="bm-main">
    <div class="section">
      <div class="body">
        <div class="bm-tools">
          <input type="text" id="q" placeholder="{search_ph}">
          <select id="sort">
            <option value="manual">{sort_manual}</option>
            <option value="name">{sort_name}</option>
            <option value="added">{sort_added}</option>
          </select>
          <button class="primary" id="add_bm">{add_bm}</button>
          <button id="add_folder">{add_folder}</button>
          <button id="import_html">{import_html}</button>
          <button id="export_html">{export_html}</button>
        </div>
        <div class="bm-crumb" id="crumb"></div>
        <div class="scroll-x">
          <div class="gr gr-head gr-bm">
            <div class="c">{name_col}</div>
            <div class="c hide-xs">{url_col}</div>
            <div class="c hide-xs">{date_col}</div>
            <div class="acts" style="text-align:right">{actions}</div>
          </div>
          <div id="rows"></div>
        </div>
        <div class="empty" id="empty" style="display:none">
          <span class="glyph">__SVG_star_o__</span><div id="empty_text">{empty_text}</div>
        </div>
      </div>
    </div>
  </div>
</div>
"""

_BOOKMARKS_L10N = {
    "tr": dict(title="Favoriler", all_label="Tüm favoriler",
               search_ph="Ad veya adreste ara…", sort_manual="Elle sıralama",
               sort_name="Ada göre (A-Z)", sort_added="Eklenme tarihine göre",
               add_bm="Favori ekle", add_folder="Klasör ekle",
               import_html="İçe aktar", export_html="Dışa aktar",
               name_col="Ad", url_col="Adres", date_col="Eklenme",
               actions="İşlemler", empty_text="Bu klasörde henüz favori yok.",
               nothing="Eşleşen favori yok.",
               root="Tüm favoriler",
               open="Yeni sekmede aç", edit="Düzenle", move="Taşı",
               delete="Sil", enter="Klasörü aç",
               tr_count="%d kayıt"),
    "en": dict(title="Bookmarks", all_label="All bookmarks",
               search_ph="Search by name or address…", sort_manual="Manual order",
               sort_name="By name (A-Z)", sort_added="By date added",
               add_bm="Add bookmark", add_folder="New folder",
               import_html="Import", export_html="Export",
               name_col="Name", url_col="Address", date_col="Added",
               actions="Actions", empty_text="This folder has no bookmarks yet.",
               nothing="No matching bookmarks.",
               root="All bookmarks",
               open="Open in new tab", edit="Edit", move="Move",
               delete="Delete", enter="Open folder",
               tr_count="%d items"),
}

_BOOKMARKS_JS = """
var B = { tree: [], folders: [], folder: '', q: '', sort: 'manual', t: {} };
function findNode(id, nodes) {
  for (var i = 0; i < nodes.length; i++) {
    if (nodes[i].id === id) { return nodes[i]; }
    if (nodes[i].folder) {
      var hit = findNode(id, nodes[i].children || []);
      if (hit) { return hit; }
    }
  }
  return null;
}
function childrenOf(folderId) {
  if (!folderId) { return B.tree; }
  var node = findNode(folderId, B.tree);
  return (node && node.children) ? node.children : [];
}
function countAll(nodes) {
  var n = 0;
  for (var i = 0; i < nodes.length; i++) {
    if (nodes[i].folder) { n += countAll(nodes[i].children || []); }
    else if (nodes[i].url) { n++; }
  }
  return n;
}
function flatBookmarks() {
  var out = [];
  (function walk(nodes, path) {
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      if (node.folder) { walk(node.children || [], path.concat([node.name])); }
      else if (node.url) { out.push({ node: node, path: path.join(' / ') }); }
    }
  })(B.tree, []);
  return out;
}
function match(node, pathText) {
  if (!B.q) { return true; }
  var q = B.q.toLowerCase();
  return (node.name || '').toLowerCase().indexOf(q) >= 0 ||
         (node.url || '').toLowerCase().indexOf(q) >= 0 ||
         (pathText || '').toLowerCase().indexOf(q) >= 0;
}
function sortRows(rows) {
  var arr = rows.slice();
  if (B.sort === 'name') {
    arr.sort(function (a, b) {
      return (a.node.name || '').toLowerCase()
        .localeCompare((b.node.name || '').toLowerCase());
    });
  } else if (B.sort === 'added') {
    arr.sort(function (a, b) { return (b.node.added || 0) - (a.node.added || 0); });
  }
  return arr;
}
function paintFolders() {
  var box = $('folder_list'); box.innerHTML = '';
  (B.folders || []).forEach(function (f) {
    var el = document.createElement('div');
    el.className = 't' + (f.id === B.folder ? ' sel' : '');
    el.setAttribute('data-folder', f.id);
    el.style.paddingLeft = (9 + (f.depth || 0) * 12) + 'px';
    el.innerHTML = '__SVG_folder__<span style="overflow:hidden;text-overflow:ellipsis;' +
      'white-space:nowrap">' + esc(f.label) + '</span>';
    box.appendChild(el);
  });
  $('root_count').textContent = countAll(B.tree);
  $('root_row').className = 't' + (B.folder ? '' : ' sel');
}
function rowHtml(node, pathText) {
  var actions = '';
  if (node.folder) {
    actions = '<button class="ico" data-act="enter" data-id="' + esc(node.id) + '" ' +
      'title="' + esc(B.t.enter) + '">__SVG_folder-open__</button>' +
      '<button class="ico" data-act="edit" data-id="' + esc(node.id) + '" ' +
      'title="' + esc(B.t.edit) + '">__SVG_pencil__</button>' +
      '<button class="ico danger" data-act="delete" data-id="' + esc(node.id) + '" ' +
      'title="' + esc(B.t.delete) + '">__SVG_trash__</button>';
  } else {
    actions = '<button class="ico" data-act="open" data-url="' + esc(node.url) + '" ' +
      'title="' + esc(B.t.open) + '">__SVG_external__</button>' +
      '<button class="ico" data-act="edit" data-id="' + esc(node.id) + '" ' +
      'title="' + esc(B.t.edit) + '">__SVG_pencil__</button>' +
      '<button class="ico" data-act="move" data-id="' + esc(node.id) + '" ' +
      'title="' + esc(B.t.move) + '">__SVG_folder__</button>' +
      '<button class="ico danger" data-act="delete" data-id="' + esc(node.id) + '" ' +
      'title="' + esc(B.t.delete) + '">__SVG_trash__</button>';
  }
  return '<div class="gr gr-row gr-bm' + (node.folder ? ' bm-folder-row' : '') + '">' +
    '<div class="c"><span class="t" title="' + esc(node.name) + '">' +
      (node.folder ? '__SVG_folder__ ' : '') + esc(node.name) + '</span>' +
      (pathText ? '<span class="s" title="' + esc(pathText) + '">' + esc(pathText) + '</span>' : '') +
    '</div>' +
    '<div class="c hide-xs"><span class="s" style="margin-top:0" title="' +
      esc(node.url || '') + '">' + esc(node.url || '') + '</span></div>' +
    '<div class="c hide-xs"><span class="s" style="margin-top:0">' +
      esc(fmtTime(node.added)) + '</span></div>' +
    '<span class="acts">' + actions + '</span></div>';
}
function paintRows() {
  var box = $('rows'); box.innerHTML = '';
  var rows = [];
  if (B.q) {
    // Arama TÜM ağacı tarar; eşleşen kaydın klasör yolu gösterilir.
    flatBookmarks().forEach(function (it) {
      if (match(it.node, it.path)) { rows.push(it); }
    });
    $('crumb').textContent = '';
  } else {
    childrenOf(B.folder).forEach(function (n) { rows.push({ node: n, path: '' }); });
    $('crumb').textContent = (B.t.tr_count || '').replace('%d', rows.length);
  }
  rows = sortRows(rows);
  rows.forEach(function (item) {
    var holder = document.createElement('div');
    holder.innerHTML = rowHtml(item.node, item.path);
    box.appendChild(holder.firstChild);
  });
  $('empty').style.display = rows.length ? 'none' : '';
  $('empty_text').textContent = B.q ? (B.t.nothing || '') : (B.t.empty_text || '');
}
window.__gemRender = function (d) {
  B = { tree: (d.tree || []), folders: (d.folders || []), folder: d.folder || '',
        q: d.q || '', sort: d.sort || 'manual', t: d.t || {} };
  $('sort').value = B.sort;
  paintFolders();
  paintRows();
};
document.addEventListener('click', function (e) {
  var side = e.target.closest ? e.target.closest('#folder_list .t, #root_row') : null;
  if (side) {
    B.folder = side.getAttribute('data-folder') || '';
    paintFolders(); paintRows();
    // Seçimi Python'a da bildir: içe aktarma gibi bir işlemden sonra
    // veri yeniden gönderildiğinde sayfa aynı klasörde kalsın.
    window.gemAction('bookmark_select_folder', B.folder);
    return;
  }
  var btn = e.target.closest ? e.target.closest('button[data-act]') : null;
  if (!btn) { return; }
  var act = btn.getAttribute('data-act');
  var id = btn.getAttribute('data-id') || '';
  if (act === 'open') { window.gemAction('open_url', btn.getAttribute('data-url')); }
  else if (act === 'enter') {
    B.folder = id; paintFolders(); paintRows();
    window.gemAction('bookmark_select_folder', id);
  }
  else if (act === 'edit') { window.gemAction('bookmark_edit', id); }
  else if (act === 'move') { window.gemAction('bookmark_move', id); }
  else if (act === 'delete') { window.gemAction('bookmark_delete', id); }
});
document.addEventListener('DOMContentLoaded', function () {
  $('q').addEventListener('input', function () {
    B.q = (this.value || '').trim(); paintRows();
  });
  $('sort').addEventListener('change', function () {
    B.sort = this.value; paintRows();
  });
  $('add_bm').addEventListener('click', function () { window.gemAction('bookmark_add', B.folder); });
  $('add_folder').addEventListener('click', function () { window.gemAction('bookmark_add_folder', B.folder); });
  $('import_html').addEventListener('click', function () { window.gemAction('bookmark_import_html'); });
  $('export_html').addEventListener('click', function () { window.gemAction('bookmark_export_html'); });
  paintFolders();
  paintRows();
});
"""


def build_bookmarks_html(settings: dict, lang: str, extra: dict) -> str:
    t = norm_lang_for(_BOOKMARKS_L10N, lang)
    body = _BOOKMARKS_BODY.format(**t)
    return _shell("bookmarks", t["title"], lang, settings, body, _BOOKMARKS_JS)


# ---------------------------------------------------------------------------
# gem://shortcuts — klavye/fare kısayol listesi
#
# NEDEN: Ctrl+Shift+T, Ctrl+Shift+A, Ctrl+D gibi kısayollar vardı ama
# kullanıcı bilmiyordu; sayfa içi "Bul" çubuğunun kısayolları da hiç
# yazılı değildi. Liste STATİKTİR: window.py'deki QAction tanımlarıyla
# birlikte ilgilenilir (iki taraf birlikte güncellenmeli).
# ---------------------------------------------------------------------------

_SHORTCUTS = (
    # (grup, tuşlar, tr açıklama, en açıklama)
    ("tabs", "Ctrl+T", "Yeni sekme", "New tab"),
    ("tabs", "Ctrl+Shift+T", "Kapatılan sekmeyi yeniden aç", "Reopen closed tab"),
    ("tabs", "Ctrl+W", "Sekmeyi kapat", "Close tab"),
    ("tabs", "Ctrl+Tab / Ctrl+Shift+Tab", "Sonraki / önceki sekme",
     "Next / previous tab"),
    ("tabs", "Ctrl+1 … Ctrl+8", "1.–8. sekmeye git", "Go to tab 1–8"),
    ("tabs", "Ctrl+9", "Son sekmeye git", "Go to last tab"),
    ("tabs", "Ctrl+Shift+A", "Sekmelerde ara", "Search tabs"),
    ("tabs", "Ctrl+Shift+N", "Yeni gizli pencere", "New incognito window"),
    ("nav", "Ctrl+L", "Adres çubuğuna odaklan", "Focus address bar"),
    ("nav", "Alt+← / Alt+→", "Geri / ileri", "Back / forward"),
    ("nav", "F5 / Ctrl+R", "Sayfayı yenile", "Reload page"),
    ("nav", "Ctrl+D", "Favorilere ekle / kaldır", "Add / remove bookmark"),
    ("nav", "Ctrl+Shift+B", "Favoriler çubuğunu göster / gizle",
     "Show / hide bookmarks bar"),
    ("nav", "Ctrl+Shift+O", "Favori yöneticisi (içe/dışa aktarma)",
     "Bookmark manager (import / export)"),
    ("nav", "Ctrl+H", "Geçmiş", "History"),
    ("nav", "Ctrl+J", "İndirmeler", "Downloads"),
    ("nav", "Ctrl+O", "Dosya aç", "Open file"),
    ("nav", "Ctrl+P", "Yazdır", "Print"),
    ("nav", "Ctrl+S", "Sayfayı kaydet", "Save page"),
    ("nav", "Ctrl+U", "Sayfa kaynağını görüntüle", "View page source"),
    ("page", "Ctrl+F", "Sayfa içinde bul", "Find in page"),
    ("page", "Enter", "Bulmada sonraki eşleşme", "Find next match"),
    ("page", "Shift+Enter", "Bulmada önceki eşleşme", "Find previous match"),
    ("page", "Esc", "Bulma çubuğunu kapat", "Close the find bar"),
    ("page", "Ctrl++ / Ctrl+-", "Yakınlaştır / uzaklaştır", "Zoom in / out"),
    ("page", "Ctrl+0", "Yakınlaştırmayı sıfırla", "Reset zoom"),
    ("page", "Ctrl + tekerlek", "Yakınlaştır / uzaklaştır", "Zoom with the wheel"),
    ("page", "F11", "Tam ekran", "Full screen"),
    ("page", "Esc", "Tam ekrandan çık", "Exit full screen"),
    ("win", "Ctrl+N", "Yeni pencere", "New window"),
    ("win", "Ctrl+M", "Sekmeyi sessize al / aç", "Mute / unmute tab"),
    ("win", "F12", "Geliştirici araçları", "Developer tools"),
    ("win", "Ctrl+Shift+Delete", "Tarama verilerini temizle",
     "Clear browsing data"),
    ("help", "Ctrl+/ ", "Bu kısayol listesi", "This shortcut list"),
)

_SHORTCUTS_L10N = {
    "tr": dict(title="Klavye Kısayolları",
               ph="Kısayolda ara…",
               groups={"tabs": "Sekmeler", "nav": "Gezinme ve favoriler",
                       "page": "Sayfa içi", "win": "Pencere ve araçlar",
                       "help": "Yardım"},
               nothing="Eşleşen kısayol yok."),
    "en": dict(title="Keyboard Shortcuts",
               ph="Search shortcuts…",
               groups={"tabs": "Tabs", "nav": "Navigation and bookmarks",
                       "page": "In page", "win": "Window and tools",
                       "help": "Help"},
               nothing="No matching shortcut."),
}

_SHORTCUTS_BODY = """
<div class="section">
  <div class="body">
    <input type="text" id="q" placeholder="{ph}" style="margin-bottom:28px">
    <div id="groups"></div>
    <div class="empty" id="empty" style="display:none">
      <span class="glyph">__SVG_keyboard__</span><div>{nothing}</div>
    </div>
  </div>
</div>
"""

_SHORTCUTS_JS = """
var S = { lang: 'tr', groups: [], items: {}, t: {} };
window.__gemRender = function (d) {
  S = d || S;
  paint();
};
function paint() {
  var q = (($('q') && $('q').value) || '').trim().toLowerCase();
  var box = $('groups'); box.innerHTML = '';
  var any = false;
  (S.groups || []).forEach(function (g) {
    var rows = (S.items[g.id] || []).filter(function (it) {
      if (!q) { return true; }
      return ((it.keys || '') + ' ' + (it.tr || '') + ' ' + (it.en || ''))
        .toLowerCase().indexOf(q) >= 0;
    });
    if (!rows.length) { return; }
    any = true;
    var sec = document.createElement('div');
    sec.className = 'section';
    sec.style.border = 'none';
    sec.style.background = 'none';
    sec.style.padding = '0';
    var h = document.createElement('h2');
    h.textContent = g.label;
    var b = document.createElement('div');
    b.className = 'body';
    var list = document.createElement('div');
    list.className = 'sc-list';
    rows.forEach(function (it) {
      var row = document.createElement('div');
      row.className = 'sc-row';
      row.innerHTML = '<span class="sc-desc">' + esc(S.lang === 'tr' ? it.tr : it.en) +
        '</span><kbd>' + esc(it.keys) + '</kbd>';
      list.appendChild(row);
    });
    b.appendChild(list);
    sec.appendChild(h); sec.appendChild(b);
    box.appendChild(sec);
  });
  $('empty').style.display = any ? 'none' : '';
}
document.addEventListener('DOMContentLoaded', function () {
  // Statik liste sayfanın kendi adresinde taşınır (build_shortcuts_html).
  if (window.__SC_PAYLOAD) { S = window.__SC_PAYLOAD; }
  $('q').addEventListener('input', paint);
  paint();
});
"""


def build_shortcuts_html(settings: dict, lang: str, extra: dict) -> str:
    t = norm_lang_for(_SHORTCUTS_L10N, lang)
    groups, seen = [], set()
    items = {}
    for group, keys, label_tr, label_en in _SHORTCUTS:
        if group not in seen:
            seen.add(group)
            groups.append({"id": group,
                           "label": t["groups"].get(group, group)})
        items.setdefault(group, []).append({
            "keys": keys, "tr": label_tr, "en": label_en})
    body = _SHORTCUTS_BODY.format(ph=t["ph"],
                                  nothing=t["nothing"])
    # Statik liste: sayfa kendi verisini taşır, Python'dan anlık gönderim
    # gerekmez (payload yine de tanımlıdır; ileride dinamik satır eklenirse
    # aynı kanaldan gelir).
    page_js = ("window.__SC_PAYLOAD = %s;\n"
               % json.dumps({"lang": lang, "groups": groups, "items": items,
                             "t": t}, ensure_ascii=False)) + _SHORTCUTS_JS
    return _shell("shortcuts", t["title"], lang, settings, body, page_js)


# ---------------------------------------------------------------------------
# Şema handler
# ---------------------------------------------------------------------------

def _build_welcome_html(settings: dict, lang: str, query: dict) -> str:
    from gem_browser import welcome_page          # bu modülü kullanır: geç yükle
    return welcome_page.build_html(settings, lang, query)


_BUILDERS = {
    "welcome": _build_welcome_html,
    "settings": build_settings_html,
    "downloads": build_downloads_html,
    "history": build_history_html,
    "passwords": build_passwords_html,
    "bookmarks": build_bookmarks_html,
    "shortcuts": build_shortcuts_html,
    "error": build_error_html,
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
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass

    def requestStarted(self, job):  # noqa: N802 (Qt'nin adı)
        if job is None:
            return
        try:
            request_url = job.requestUrl()
            host = (request_url.host() or "").lower()
            builder = _BUILDERS.get(host)
            if builder is None:
                self._reply(job, _not_found_html())
                return
            ctx = (self._ctx_getter() or {}) if self._ctx_getter else {}
            settings = ctx.get("settings") or {}
            # norm_lang: bozuk bir language ayarı (liste/sözlük/sayı) bu
            # satırdan geçerse aşağıdaki L10N seçimi TypeError veriyor ve
            # istEK düşürülüyor — kullanıcı sayfa yerine boş ekran görüyor.
            lang = norm_lang(ctx.get("lang"))
            # Sorgu dizesi yalnız error sayfasında kullanılır (hatalı adres +
            # hata kodu); diğer sayfalar boş sözlük alır (eskiden hep {} idi).
            self._reply(job, builder(settings, lang, _query_items(request_url)))
        except Exception:
            # Üretim hatası: isteği düşürmek zorundayız, yoksa istek
            # sahipsiz kalır ve Chromium sayfayı yüklemeden "takılır" —
            # (kullanıcı boş ekranla ve sonsuza kadar dönen bir tekerlekle
            # kalırdı).
            #
            # DİKKAT: PyQt6'da doğru üye "RequestFailed"dir; "Failed" adı
            # YOKTUR ve kullanılırsa fail() sessizce hiçbir şey yapmaz.
            # Bu yüzden mevcut üyelerden uygun olan seçilir.
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            try:
                job.fail(QWebEngineUrlRequestJob.Error.RequestFailed)
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                pass


def _query_items(url: QUrl) -> dict:
    """gem:// adresindeki sorgu öğelerini sözlük olarak döndürür.

    DEĞERLER TAM ÇÖZÜLÜR. gem://error adresinde başarısız URL
    "https://x/?a=1&b=2" biçiminde gelir; ham `queryItems()` bu değeri
    `https%3A%2F%2Fx.com%2Fa%3Fb=1` olarak verir ve hata sayfasında
    kullanıcı percent-kodlu adresi görürdü.

    PyQt6'da QUrlQuery.queryKeys() YOKTUR (yalnızca queryItems()), üstelik
    6.11'de `ComponentFormattingOption`/`FullyDecoded` sayımı da YOKTUR —
    daha önce burada kullanılan `QUrlQuery.ComponentFormattingOption.
    FullyDecoded` her çağrıda AttributeError veriyor ve kod sessizce ham
    `queryItems()`'e düşüyordu. Bu hata ancak günlük (gem.log) eklendikten
    sonra görünür oldu.

    Doğru yol: `queryItems()` ile ham çiftleri alıp değerleri
    QUrl.fromPercentEncoding() ile çözmek.
    """
    try:
        # PyQt6'da fromPercentEncoding() str değil BYTES bekler; queryItems
        # ise str döndürür, araya UTF-8 kodlama giriyor.
        return {key: QUrl.fromPercentEncoding(value.encode("utf-8"))
                for key, value in QUrlQuery(url).queryItems()}
    except Exception:
        log.exception("gem:// sorgu öğeleri okunamadı: %s", url.toString())
        return {}


def _not_found_html() -> str:
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<style>body{background:#1f1f20;color:#e6e6e7;font-family:"
            "system-ui,sans-serif;display:flex;height:100vh;"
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
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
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
    from gem_browser.url_suggestions import suggest_url_for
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
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        is_def = False

    # Yeniden başlatma gerektiren ayarlar
    restart = []
    if not s.get("hardware_acceleration", True) or not s.get("low_ram_mode", False) \
            or s.get("media_autoplay", False):
        restart = ["hardware_acceleration", "low_ram_mode", "media_autoplay"]

    # DRM / medya yetenegi teşhisi. DRM iki BAĞIMSIZ koşula bağlıdır:
    # sistemdeki Widevine CDM'nin bulunması VE Qt WebEngine'in H.264/AAC
    # desteklemesi. İkisi de sessizce eksik olabiliyor ve kullanıcı
    # "Netflix oynatmıyor" diye kalıp nedenini öğrenemiyordu.
    try:
        from gem_browser import media_probe
        drm = media_probe.probe(win=win)
        drm_status = media_probe.status_text(drm, lang)
        drm_detail = media_probe.detail_text(drm, lang)
    except Exception as exc:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        drm_status = (_t("internal_pages.could_not_determine_drm_status", lang))
        drm_detail = str(exc)

    return {
        "drm": {
            "status": drm_status,
            "detail": drm_detail,
            "ready": bool(drm.get("drm_ready")),
            "cdm_found": bool(drm.get("cdm_found")),
            "h264": bool(drm.get("h264")),
            "aac": bool(drm.get("aac")),
        },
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
            "https_only": bool(s.get("https_only", False)),
            "privacy_headers": bool(s.get("privacy_headers", False)),
            "spellcheck_enabled": bool(s.get("spellcheck_enabled", False)),
            "check_updates": bool(s.get("check_updates", True)),
        },
        "version": APP_VERSION,
        "extensions": win._extensions_payload(),
        "adblock_exceptions": sorted(win._adblock_exceptions()),
        "search_engines": engines,
        # Uzak öneri ucu OLMAYAN motorlar: ayarlar sayfası bunları
        # kullanıcıya gösterir (bkz. row_suggest_note).
        "no_suggest_engines": [k for k in SEARCH_ENGINES
                               if not suggest_url_for(k)] + ["custom"],
        "suspend_options": [
            {"value": "0", "label": _t("internal_pages.never", lang)},
            {"value": "1", "label": _t("internal_pages.1_min", lang)},
            {"value": "2", "label": _t("internal_pages.2_min", lang)},
            {"value": "4", "label": _t("internal_pages.4_min", lang)},
            {"value": "10", "label": _t("internal_pages.10_min", lang)},
            {"value": "30", "label": _t("internal_pages.30_min", lang)},
        ],
        "max_live_options": [
            {"value": "0", "label": _t("internal_pages.unlimited", lang)},
            {"value": "8", "label": "8"},
            {"value": "16", "label": "16"},
            {"value": "24", "label": "24"},
            {"value": "32", "label": "32"},
        ],
        "restart_keys": restart,
        "is_default_browser": is_def,
        "lang": lang,
        "langMsg": {
            "invalidPort": (_t("internal_pages.invalid_port_it_must_be_between_1_and_6553", lang)),
            "defaultBg": (_t("internal_pages.using_a_flat_neutral_background", lang)),
        },
        "t": norm_lang_for(_SETTINGS_L10N, lang),
        "accent_default": gem_theme.default_accent_for_theme(
            s.get("ui_theme", "dark")),
        # Hazır renk yuvaları — etiketleri dil ile birlikte gelir ki
        # yuva adı İngilizce görünmesin.
        "accent_presets": [{"hex": hex, "label": gem_theme.preset_label(hex, lang)}
                           for hex in gem_theme.preset_hexes()],
    }


def downloads_payload(win) -> dict:
    """gem://downloads sayfasına gönderilecek anlık görüntü."""
    lang = win.lang
    t = norm_lang_for(_DOWNLOADS_L10N, lang)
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
                    log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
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
                    log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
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
    t = norm_lang_for(_HISTORY_L10N, lang)
    items = []
    for e in getattr(win, "persistent_history", []):
        url = e.get("url", "")
        if not url:
            continue
        items.append({"url": url, "title": e.get("title") or url,
                      "time_text": _fmt_ts(e.get("timestamp"))})
    return {"items": items, "lang": lang, "t": t}


def bookmarks_payload(win) -> dict:
    """gem://bookmarks sayfasına gönderilecek ağaç anlık görüntüsü."""
    from gem_browser import bookmarks as gem_bookmarks
    lang = getattr(win, "lang", "tr")
    t = norm_lang_for(_BOOKMARKS_L10N, lang)
    tree = gem_bookmarks.load()

    def to_js(nodes):
        out = []
        for node in nodes:
            if gem_bookmarks.is_folder(node):
                out.append({"id": node.get("id"), "name": node.get("name") or "",
                            "folder": True, "added": node.get("added") or 0,
                            "children": to_js(node.get("children") or [])})
            elif node.get("url"):
                out.append({"id": node.get("id"), "name": node.get("name") or "",
                            "url": node.get("url"), "added": node.get("added") or 0})
        return out

    # Klasör listesi "yol" etiketleriyle düz: kenar çubuğu iç içe ağaç
    # kurmadan derinlik bilgisiyle girinti yapıyor.
    folders = [{"id": fid, "label": label, "depth": depth}
               for fid, label, depth in gem_bookmarks.flatten_folders(tree)]
    # Açık klasör seçimi sekmeden seçilir (aynı sayfa ikinci kez açıldığında
    # kullanıcının baktığı yer korunur).
    current = getattr(win, "_bookmarks_page_folder", "")
    if current and not any(f["id"] == current for f in folders):
        current = ""
    return {"tree": to_js(tree), "folders": folders, "folder": current,
            "sort": getattr(win, "_bookmarks_page_sort", "manual"),
            "lang": lang, "t": t}


def passwords_payload(win) -> dict:
    """Kasaya yalnızca AÇIKKEN veri gider. Kilitliyse boş liste gönderilir —
    web katmanına hiçbir koşulda parola sızmaz."""
    lang = win.lang
    t = norm_lang_for(_PASSWORDS_L10N, lang)
    vault = getattr(win, "vault", None)
    locked = vault is None
    items = []
    if not locked:
        try:
            for e in vault.get_all_entries():
                items.append({"id": e.get("id"), "site": e.get("site", ""),
                              "username": e.get("username", "")})
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            items = []
    return {"items": items, "locked": locked, "lang": lang, "t": t}


def _fmt_ts(ts) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return ""