"""gem://welcome — ilk açılış kurulumu ve "başka tarayıcıdan aktar" ekranı.

Sahnede tek bir nesne vardır: logonun sekiz yüzeye ayrılmış hâli. Açılışta
parçalardan kurulur, adımlar arasında yer değiştirir, aktarma sürerken yüzey
yüzey dolar ve bitişte büyüyüp yeni sekme sayfasına dönüşür.

Adresler: gem://welcome (tam kurulum), gem://welcome?mode=import (yalnız aktarma).
Canlı veri window_setup.py'den __gemApplyData ile gelir.
"""

import json

from gem_browser import theme as gem_theme

_L10N = {
    "tr": dict(
        title="Hoş geldin", skip="Kurulumu atla",
        hello_h="GEM Browser'a hoş geldin",
        hello_p="Verilerini getir, görünümünü seç, gezinmeye başla.",
        start="Başlayalım",
        import_h="Verilerini getir",
        import_p="Başka bir tarayıcıdan aktar. Her şey bu bilgisayarda kalır, "
                 "eski tarayıcında hiçbir şey değişmez.",
        none_h="Aktarılacak tarayıcı bulunamadı",
        none_p="Daha sonra favorileri HTML, şifreleri CSV dosyasından aktarabilirsin.",
        bookmarks="Favoriler", history="Geçmiş", passwords="Şifreler",
        do_import="Aktar", importing="Aktarılıyor…", later="Şimdilik geç", next="Devam",
        another="Başka tarayıcıdan da aktar", back="Geri", close="Kapat",
        waiting="Sırada", reading="Okunuyor",
        already="%s zaten vardı", unreadable="%s tanesi çözülemedi",
        cancelled="Aktarılmadı", nothing="Yeni kayıt yok", failed="Okunamadı",
        note_primary="Şifreler o tarayıcıda ana parolayla korunuyor. Onları oradan CSV olarak "
                     "dışa aktarıp Şifreler sayfasından alabilirsin.",
        note_keyring="Şifrelerin anahtarına ulaşılamadı. Onları o tarayıcıdan CSV olarak "
                     "dışa aktarıp Şifreler sayfasından alabilirsin.",
        note_vault="Şifreler kasa açılmadığı için aktarılmadı.",
        look_h="Görünümünü seç", look_p="Sonradan Ayarlar'dan değiştirebilirsin.",
        theme="Tema", dark="Koyu", light="Açık", accent="Vurgu rengi",
        tabs="Sekmeler", tabs_top="Üstte", tabs_side="Yanda",
        done_h="Hazırsın", done_p="Geri kalan her şey Ayarlar'da.",
        done_data="Verilerin yerinde. Geri kalan her şey Ayarlar'da.",
        make_default="Varsayılan tarayıcım yap", go="Gezinmeye başla", language="Dil"),
    "en": dict(
        title="Welcome", skip="Skip setup",
        hello_h="Welcome to GEM Browser",
        hello_p="Bring your data, pick a look, start browsing.",
        start="Get started",
        import_h="Bring your data",
        import_p="Import from another browser. Everything stays on this computer and "
                 "nothing changes in your old browser.",
        none_h="No other browser found",
        none_p="You can import bookmarks from HTML and passwords from CSV later.",
        bookmarks="Bookmarks", history="History", passwords="Passwords",
        do_import="Import", importing="Importing…", later="Not now", next="Continue",
        another="Import from another browser", back="Back", close="Close",
        waiting="Waiting", reading="Reading",
        already="%s already here", unreadable="%s could not be decrypted",
        cancelled="Not imported", nothing="Nothing new", failed="Could not be read",
        note_primary="That browser protects its passwords with a primary password. Export them "
                     "there as CSV, then import the file on the Passwords page.",
        note_keyring="The key for those passwords is not available. Export them from that browser "
                     "as CSV, then import the file on the Passwords page.",
        note_vault="Passwords were not imported because the vault was not opened.",
        look_h="Pick a look", look_p="You can change this later in Settings.",
        theme="Theme", dark="Dark", light="Light", accent="Accent color",
        tabs="Tabs", tabs_top="On top", tabs_side="On the side",
        done_h="You're all set", done_p="Everything else is in Settings.",
        done_data="Your data is here. Everything else is in Settings.",
        make_default="Make it my default browser", go="Start browsing", language="Language"),
}

# Yüzeyler: noktalar (logo.png'nin dış hattıyla aynı), ışık yönü (nx, ny) ve
# temel ton. Aktarma sırasında bu sırayla dolarlar (aşağıdan yukarı).
_FACETS = (
    ("33,25 69,25 51,76", 0.0, 0.7, 0.00),
    ("0,25 33,25 51,76", -0.8, 0.5, 0.14),
    ("69,25 102,25 51,76", 0.8, 0.5, -0.20),
    ("21,0 0,25 33,25", -0.9, -0.3, 0.26),
    ("81,0 102,25 69,25", 0.9, -0.3, -0.12),
    ("21,0 51,0 33,25", -0.4, -0.7, 0.12),
    ("51,0 81,0 69,25", 0.4, -0.7, -0.04),
    ("51,0 33,25 69,25", 0.0, -0.9, 0.34),
)

_CSS = """
@property --lit { syntax: '<number>'; inherits: false; initial-value: 1; }
html, body { height: 100%; }
body { padding: 0; overflow: hidden; background: var(--bg);
  transition: background-color .5s ease, color .5s ease; }
.page { max-width: none; padding: 0; margin: 0; height: 100%; }
header.page-head { display: none; }

/* ---- sahne ---- */
.gem { position: fixed; left: 0; top: 0; width: 760px; height: 566px;
  margin: -283px 0 0 -380px; overflow: visible; pointer-events: none;
  transform: translate(var(--gx, 50vw), var(--gy, 33vh)) scale(var(--gs, .25)) rotate(var(--gr, 0deg));
  transition: transform 1.1s cubic-bezier(.22, 1, .36, 1), opacity .6s ease; }
.gem polygon { --lit: 1; stroke-width: .25; stroke-linejoin: round;
  --tone: color-mix(in oklab, color-mix(in oklab, var(--accent), #fff var(--hi, 0%)), #000 var(--lo, 0%));
  --c: color-mix(in oklab, var(--tone) calc(var(--lit) * 100%), var(--unlit));
  fill: var(--c); stroke: color-mix(in oklab, var(--tone) calc(var(--lit) * 100%), var(--edge));
  transition: --lit .7s ease; transform-box: fill-box; transform-origin: center; }
/* --clear: mücevherin, metin sütununa değmeyen en soldaki merkezi. */
body { --side: clamp(28px, 9vw, 150px); --clear: calc(var(--side) + 890px);
  --unlit: color-mix(in oklab, var(--accent) 6%, var(--bg)); --edge: color-mix(in oklab, var(--accent) 34%, var(--bg)); }
body[data-step="hello"], body[data-step="done"] { --gx: 50vw; --gy: 31vh; --gs: .24; }
body[data-step="import"] { --gx: max(83vw, var(--clear)); --gy: 52vh; --gs: 1; --gr: -7deg; }
body[data-step="look"]   { --gx: max(86vw, var(--clear)); --gy: 57vh; --gs: 1.02; --gr: 9deg; }
body.leaving { --gx: 50vw; --gy: 50vh; --gs: 9; --gr: 0deg; --unlit: var(--bg); --edge: var(--bg); }
body.leaving .gem { transition: transform .95s cubic-bezier(.7, 0, .3, 1); }
body.leaving .gem polygon { transition: --lit .6s ease .3s; }
body.leaving .step, body.leaving .corner { opacity: 0; transition: opacity .2s ease; }

/* ---- adımlar ---- */
.step { position: fixed; inset: 0; display: none; overflow: auto; }
.step.on { display: flex; }
.col { margin: auto auto auto var(--side); width: min(440px, calc(100vw - 56px));
  padding: 64px 0; }
.step.mid .col { margin: auto; text-align: center; width: min(560px, calc(100vw - 48px));
  padding-top: calc(31vh + 96px); margin-top: 0; padding-bottom: 72px; }
.step h1 { font-size: clamp(1.7rem, 1.2rem + 1.6vw, 2.5rem); font-weight: 600; line-height: 1.15;
  letter-spacing: -.015em; color: var(--strong); margin: 0 0 12px; text-wrap: balance; outline: none; }
.step p.lead { margin: 0; color: var(--muted); font-size: 1rem; line-height: 1.5; text-wrap: pretty; }
.acts-row { display: flex; gap: 10px; margin-top: 32px; align-items: center; flex-wrap: wrap; }
.mid .acts-row { justify-content: center; }
.step button.primary, .step button.plain { font-size: .95rem; padding: 10px 20px; }
button.plain { background: transparent; border-color: transparent; color: var(--muted); }
button.plain:hover { background: var(--card); color: var(--text); }
.corner { position: fixed; z-index: 2; }
.corner.tr { top: 18px; right: 20px; }
.corner.bl { bottom: 18px; left: 20px; display: flex; }
.corner button[aria-pressed="true"] { color: var(--strong); background: var(--card); }

/* ---- aktarma ---- */
.srcs { margin-top: 26px; display: grid; gap: 6px; max-height: 40vh; overflow: auto; padding: 2px; }
.src { display: flex; align-items: center; gap: 12px; padding: 11px 14px; border-radius: 8px;
  background: var(--card); cursor: pointer; border: 1px solid transparent; }
.src:hover { background: var(--card-hover); }
.src input, .kinds input { width: 16px; height: 16px; margin: 0; flex: 0 0 auto; }
.src:has(input:checked) { border-color: var(--accent); }
.src:has(input:focus-visible), .opt:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
.src b { font-weight: 500; color: var(--strong); }
.src span { margin-left: auto; color: var(--muted); font-size: .85rem; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.kinds { display: flex; gap: 22px; margin: 18px 2px 0; flex-wrap: wrap; }
.kinds label { display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: .93rem; }
.kinds label.off { opacity: .45; cursor: default; }
.prog { margin-top: 26px; }
.prog .ln { display: flex; align-items: baseline; gap: 12px; padding: 15px 0;
  border-top: 1px solid var(--border); }
.prog .ln:first-child { border-top: none; }
.prog .ln .n { margin-left: auto; font-size: 1.35rem; font-weight: 600; color: var(--strong);
  font-variant-numeric: tabular-nums; }
.prog .ln .n.txt { font-size: .9rem; font-weight: 400; color: var(--muted); }
.prog .ln small { color: var(--muted); font-size: .82rem; }
.prog .ln.run .n { animation: breathe 1.1s ease-in-out infinite alternate; }
.notes { color: var(--muted); font-size: .86rem; line-height: 1.5; margin-top: 8px; }
[hidden] { display: none !important; }
@keyframes breathe { to { opacity: .4; } }

/* ---- görünüm ---- */
.grp { margin-top: 26px; }
.grp > div:first-child { font-size: .9rem; color: var(--muted); margin-bottom: 10px; }
.opts { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.opt { cursor: pointer; font-size: .9rem; border-radius: 8px; }
.opt input { position: absolute; opacity: 0; }
.opt .pic { display: block; height: 84px; border-radius: 8px; overflow: hidden; margin-bottom: 7px;
  border: 1px solid var(--border-strong); background: var(--pb); position: relative; }
.opt:has(input:checked) .pic { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
.pic i { position: absolute; background: var(--pc); }
.pic i.bar { left: 0; right: 0; top: 0; height: 15px; background: var(--ps); }
.pic i.tab { left: 8px; top: 4px; width: 36px; height: 11px; border-radius: 3px 3px 0 0; }
.pic i.tool { left: 0; right: 0; top: 15px; height: 13px; }
.pic i.url { left: 26px; right: 26px; top: 18px; height: 7px; border-radius: 3px; background: var(--ps); }
.pic.side i.tool { top: 0; } .pic.side i.url { top: 3px; }
.pic.side i.rail { left: 0; top: 13px; bottom: 0; width: 44px; background: var(--ps); }
.pic.side i.r1, .pic.side i.r2, .pic.side i.r3 { left: 6px; width: 32px; height: 7px; border-radius: 2px; top: 20px; }
.pic.side i.r2 { top: 32px; opacity: .5; } .pic.side i.r3 { top: 44px; opacity: .5; }
.sw { display: flex; gap: 11px; flex-wrap: wrap; padding: 3px; }

/* ---- giriş hareketleri ---- */
.step.on .in { animation: rise .7s cubic-bezier(.22, 1, .36, 1) backwards;
  animation-delay: calc(var(--i, 0) * 70ms + var(--wait, 120ms)); }
.step.out { display: flex; animation: away .2s ease forwards; pointer-events: none; }
body.boot .step .in { --wait: 900ms; }
body.boot .corner { animation: fade .6s ease 1.5s backwards; }
@keyframes rise { from { opacity: 0; transform: translateY(18px); } }
@keyframes away { to { opacity: 0; transform: translateX(-28px); } }
@keyframes fade { from { opacity: 0; } }

@media (max-width: 900px) {
  body[data-step="import"] .gem, body[data-step="look"] .gem { opacity: .12; }
}
@media (max-height: 560px) {
  body[data-step="hello"], body[data-step="done"] { --gy: 22vh; --gs: .17; }
  .step.mid .col { padding-top: calc(22vh + 68px); }
}
@media (prefers-reduced-motion: reduce) {
  .gem, .gem polygon, .step .in, .step.out, .corner, .prog .n { animation: none !important; transition: none !important; }
}
"""

_BODY = """
<svg class="gem" id="gem" viewBox="0 0 102 76" aria-hidden="true">{facets}</svg>
<button class="plain corner tr" id="skip">{skip}</button>
<div class="corner bl" id="langs" role="group" aria-label="{language}">
  <button class="plain" data-lang="tr">Türkçe</button><button class="plain" data-lang="en">English</button>
</div>

<section class="step mid" id="s-hello"><div class="col">
  <h1 class="in" tabindex="-1">{hello_h}</h1>
  <p class="lead in" style="--i:1">{hello_p}</p>
  <div class="acts-row in" style="--i:2"><button class="primary" data-go="import">{start}</button></div>
</div></section>

<section class="step" id="s-import"><div class="col">
  <h1 class="in" tabindex="-1" id="imp_h">{import_h}</h1>
  <p class="lead in" style="--i:1" id="imp_p">{import_p}</p>
  <div id="pick" class="in" style="--i:2">
    <div class="srcs" id="srcs" role="radiogroup" aria-labelledby="imp_h"></div>
    <div class="kinds" id="kinds">
      <label><input type="checkbox" value="bookmarks" checked>{bookmarks}</label>
      <label><input type="checkbox" value="history" checked>{history}</label>
      <label><input type="checkbox" value="passwords" checked>{passwords}</label>
    </div>
  </div>
  <div id="prog" class="prog" role="status" aria-live="polite" hidden></div>
  <div id="notes" class="notes"></div>
  <div class="acts-row in" style="--i:3">
    <button class="primary" id="imp_go">{do_import}</button>
    <button class="plain" id="imp_alt">{later}</button>
  </div>
</div></section>

<section class="step" id="s-look"><div class="col">
  <h1 class="in" tabindex="-1">{look_h}</h1>
  <p class="lead in" style="--i:1">{look_p}</p>
  <div class="grp in" style="--i:2"><div>{theme}</div><div class="opts" role="radiogroup" aria-label="{theme}">
    <label class="opt"><input type="radio" name="theme" value="dark"><span class="pic" style="{pic_dark}"><i class="bar"></i><i class="tab"></i><i class="tool"></i><i class="url"></i></span>{dark}</label>
    <label class="opt"><input type="radio" name="theme" value="light"><span class="pic" style="{pic_light}"><i class="bar"></i><i class="tab"></i><i class="tool"></i><i class="url"></i></span>{light}</label>
  </div></div>
  <div class="grp in" style="--i:3"><div>{accent}</div><div class="sw" id="sw"></div></div>
  <div class="grp in" style="--i:4"><div>{tabs}</div><div class="opts" role="radiogroup" aria-label="{tabs}">
    <label class="opt"><input type="radio" name="tabs" value="top"><span class="pic live"><i class="bar"></i><i class="tab"></i><i class="tool"></i><i class="url"></i></span>{tabs_top}</label>
    <label class="opt"><input type="radio" name="tabs" value="side"><span class="pic live side"><i class="tool"></i><i class="url"></i><i class="rail"></i><i class="r1"></i><i class="r2"></i><i class="r3"></i></span>{tabs_side}</label>
  </div></div>
  <div class="acts-row in" style="--i:5"><button class="primary" data-go="done">{next}</button>
    <button class="plain" data-go="import">{back}</button></div>
</div></section>

<section class="step mid" id="s-done"><div class="col">
  <h1 class="in" tabindex="-1">{done_h}</h1>
  <p class="lead in" style="--i:1" id="done_p">{done_p}</p>
  <div class="acts-row in" style="--i:2"><button class="primary" id="finish">{go}</button>
    <button class="plain" id="mkdef">{make_default}</button></div>
</div></section>
"""

_JS = r"""
var B = __BOOT__, T = B.t, D = null;
var calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
var gem = $('gem'), faces = [].slice.call(gem.children);
var step = '', source = null, lastImport = '', imported = false, left = false;
var root = document.documentElement.style;

/* ---- mücevher: ışık imleci izler, imleç yokken yavaşça gezinir ---- */
var light = { x: -.5, y: -.6 }, aim = { x: -.5, y: -.6 }, moved = 0;
function shade() {
  faces.forEach(function (f) {
    var k = parseFloat(f.dataset.b) + .3 * (f.dataset.x * light.x + f.dataset.y * light.y);
    f.style.setProperty('--hi', Math.max(0, Math.min(70, k * 100)).toFixed(1) + '%');
    f.style.setProperty('--lo', Math.max(0, Math.min(55, -k * 100)).toFixed(1) + '%');
  });
}
function drift(now) {
  if (now - moved > 2500) { aim.x = Math.cos(now / 2600); aim.y = Math.sin(now / 3700) * .8 - .2; }
  light.x += (aim.x - light.x) * .06; light.y += (aim.y - light.y) * .06;
  shade();
  if (!left) { requestAnimationFrame(drift); }
}
shade();
if (!calm) {
  requestAnimationFrame(drift);
  addEventListener('pointermove', function (e) {
    moved = performance.now();
    aim.x = e.clientX / innerWidth * 2 - 1; aim.y = e.clientY / innerHeight * 2 - 1;
  });
}
function assemble() {
  if (calm) { return; }
  faces.forEach(function (f, i) {
    var b = f.getBBox(), dx = b.x + b.width / 2 - 51, dy = b.y + b.height / 2 - 34;
    var far = 5 + i % 3, turn = (i % 2 ? -1 : 1) * (70 + i * 14);
    f.animate([
      { transform: 'translate(' + dx * far + 'px,' + dy * far + 'px) rotate(' + turn + 'deg) scale(.35)', opacity: 0 },
      { opacity: 1, offset: .35 },
      { transform: 'none', opacity: 1 }
    ], { duration: 1150, delay: 60 + i * 55, easing: 'cubic-bezier(.16, 1, .3, 1)', fill: 'backwards' });
  });
}
function lit(count) { faces.forEach(function (f, i) { f.style.setProperty('--lit', i < count ? 1 : 0); }); }

/* ---- adımlar ---- */
function go(name) {
  if (step === name || left) { return; }
  var old = step && $('s-' + step), next = $('s-' + name);
  if (old) {
    document.body.classList.remove('boot');
    old.classList.remove('on');
    if (!calm) { old.classList.add('out'); setTimeout(function () { old.classList.remove('out'); }, 200); }
  }
  step = name;
  document.body.dataset.step = name;
  next.classList.add('on');
  next.scrollTop = 0;
  $('langs').hidden = name !== 'hello';
  $('skip').hidden = B.importOnly || name === 'done';
  if (name === 'import') { paintImport(); } else { lit(8); }
  if (name === 'done') { $('done_p').textContent = imported ? T.done_data : T.done_p; }
  if (old) { next.querySelector('h1').focus({ preventScroll: true }); }
}
function leave(action) {
  if (left) { return; }
  if (calm || B.importOnly) { left = true; window.gemAction(action); return; }
  document.body.classList.remove('boot');
  lit(8);
  gem.style.opacity = 1;
  document.body.classList.add('leaving');
  setTimeout(function () { lit(0); }, 30);
  setTimeout(function () { left = true; window.gemAction(action); }, 980);
}
[].forEach.call(document.querySelectorAll('[data-go]'), function (b) {
  b.onclick = function () { go(b.dataset.go); };
});
$('skip').onclick = function () { leave('setup_finish'); };
$('finish').onclick = function () { leave('setup_finish'); };
$('mkdef').onclick = function () { window.gemAction('set_default_browser'); };
[].forEach.call($('langs').children, function (b) {
  b.setAttribute('aria-pressed', b.dataset.lang === B.lang);
  b.onclick = function () { if (b.dataset.lang !== B.lang) { window.gemAction('setup_language', b.dataset.lang); } };
});
addEventListener('keydown', function (e) {
  if (e.key === 'Escape' && B.importOnly) { leave('setup_close'); return; }
  if (e.key !== 'Enter' || /^(BUTTON|A)$/.test(document.activeElement.tagName)) { return; }
  var b = document.querySelector('.step.on button.primary');
  if (b && !b.disabled) { b.click(); }
});

/* ---- aktarma ---- */
var KINDS = ['bookmarks', 'history', 'passwords'], shown = {};
function fmt(n) { return Number(n).toLocaleString(B.lang === 'tr' ? 'tr-TR' : 'en-US'); }
function countUp(el, key, to) {
  var from = shown[key] || 0;
  if (from === to) { el.textContent = fmt(to); return; }
  shown[key] = to;
  if (calm) { el.textContent = fmt(to); return; }
  var t0 = performance.now(), ms = 900;
  (function tick(now) {
    var p = Math.min(1, Math.max(0, (now - t0) / ms)), e = 1 - Math.pow(1 - p, 3);
    el.textContent = fmt(Math.round(from + (to - from) * e));
    if (p < 1) { requestAnimationFrame(tick); }
  })(t0);
}
function current() { return D && D.sources.filter(function (s) { return s.id === source; })[0]; }
function syncKinds() {
  var s = current();
  [].forEach.call($('kinds').querySelectorAll('input'), function (i) {
    var ok = !!s && s.kinds.indexOf(i.value) !== -1;
    i.disabled = !ok; i.parentNode.classList.toggle('off', !ok);
  });
  syncGo();
}
function chosen() {
  return [].filter.call($('kinds').querySelectorAll('input'), function (i) { return i.checked && !i.disabled; })
    .map(function (i) { return i.value; });
}
function syncGo() { if (!D.job) { $('imp_go').disabled = !!D.sources.length && !chosen().length; } }
function line(kind, r) {
  var row = $('ln-' + kind);
  if (!row) {
    row = document.createElement('div'); row.id = 'ln-' + kind;
    row.innerHTML = '<span></span><small></small><span class="n"></span>';
    row.children[0].textContent = T[kind];
    $('prog').appendChild(row);
  }
  row.className = 'ln' + (r.state === 'run' ? ' run' : '');
  var n = row.children[2], small = [];
  n.classList.toggle('txt', r.state !== 'ok' || !r.count);
  if (r.state === 'ok' && r.count) { countUp(n, kind, r.count); }
  else { n.textContent = { wait: T.waiting, run: T.reading, ok: T.nothing, cancel: T.cancelled }[r.state] || T.failed; }
  if (r.skipped) { small.push(T.already.replace('%s', fmt(r.skipped))); }
  if (r.failed) { small.push(T.unreadable.replace('%s', fmt(r.failed))); }
  row.children[1].textContent = small.join(' · ');
}
function paintImport() {
  if (!D) { return; }
  var job = D.job, go_ = $('imp_go'), alt = $('imp_alt');
  var none = !D.sources.length;
  $('pick').hidden = !!job || none;
  $('prog').hidden = !job;
  $('imp_h').textContent = none ? T.none_h : T.import_h;
  $('imp_p').textContent = none ? T.none_p : T.import_p;
  if (!job) {
    if (!source && !none) { source = D.sources[0].id; }
    $('prog').innerHTML = ''; $('notes').textContent = ''; shown = {};
    if (!$('srcs').children.length) {
      D.sources.forEach(function (s) {
        var l = document.createElement('label'); l.className = 'src';
        l.innerHTML = '<input type="radio" name="src"><b></b><span></span>';
        l.children[0].value = s.id; l.children[0].checked = s.id === source;
        l.children[1].textContent = s.name; l.children[2].textContent = s.profile;
        l.children[0].onchange = function () { source = s.id; syncKinds(); };
        $('srcs').appendChild(l);
      });
    }
    syncKinds();
    go_.textContent = none ? (B.importOnly ? T.close : T.next) : T.do_import;
    go_.disabled = false; syncGo();
    alt.textContent = B.importOnly ? T.close : T.later; alt.hidden = none;
    if (step === 'import') { lit(0); }
    return;
  }
  var kinds = KINDS.filter(function (k) { return job.results[k]; });
  kinds.forEach(function (k) { line(k, job.results[k]); });
  var ended = kinds.filter(function (k) { return ['wait', 'run'].indexOf(job.results[k].state) === -1; }).length;
  if (step === 'import') { lit(job.running ? Math.round(ended / kinds.length * 7) + 1 : 8); }
  $('notes').textContent = kinds.map(function (k) { return T['note_' + job.results[k].note] || ''; })
    .filter(Boolean).join(' ');
  if (kinds.some(function (k) { return job.results[k].count; })) { imported = true; }
  go_.disabled = job.running;
  go_.textContent = job.running ? T.importing : (B.importOnly ? T.close : T.next);
  alt.hidden = job.running || D.sources.length < 2; alt.textContent = T.another;
  if (!job.running && lastImport !== job.source) { lastImport = job.source; go_.focus({ preventScroll: true }); }
}
$('kinds').onchange = syncGo;
$('imp_go').onclick = function () {
  if (!D) { return; }
  if (D.job || !D.sources.length) { B.importOnly ? leave('setup_close') : go('look'); return; }
  window.gemAction('setup_import', JSON.stringify({ source: source, kinds: chosen() }));
};
$('imp_alt').onclick = function () {
  if (D && D.job) { lastImport = ''; window.gemAction('setup_import_reset'); return; }
  B.importOnly ? leave('setup_close') : go('look');
};

/* ---- görünüm ---- */
var theme = B.theme, accent = B.accent;
function paintLook() {
  var vars = B.themes[theme], a = accent || B.defaults[theme];
  Object.keys(vars).forEach(function (k) { root.setProperty('--' + k, vars[k]); });
  root.setProperty('--accent', a);
  root.setProperty('--accent-text', B.ink[a] || '#fff');
  root.setProperty('--on-accent', B.ink[a] || '#fff');
  [].forEach.call(document.querySelectorAll('.pic.live'), function (p) { p.style.cssText = B.pics[theme]; });
  [].forEach.call($('sw').children, function (s) {
    var on = s.dataset.hex === a; s.classList.toggle('sel', on); s.setAttribute('aria-pressed', on);
  });
}
B.presets.forEach(function (p) {
  var s = document.createElement('button');
  s.className = 'swatch'; s.dataset.hex = p.hex; s.title = p.label; s.setAttribute('aria-label', p.label);
  s.style.setProperty('--sw', p.hex);
  s.onclick = function () { accent = p.hex; paintLook(); window.gemAction('setup_look', JSON.stringify({ accent: p.hex })); };
  $('sw').appendChild(s);
});
[].forEach.call(document.querySelectorAll('input[name=theme]'), function (i) {
  i.checked = i.value === theme;
  i.onchange = function () { theme = i.value; paintLook(); window.gemAction('setup_look', JSON.stringify({ theme: theme })); };
});
[].forEach.call(document.querySelectorAll('input[name=tabs]'), function (i) {
  i.checked = (i.value === 'side') === B.side;
  i.onchange = function () { window.gemAction('setup_look', JSON.stringify({ side: i.value === 'side' })); };
});
paintLook();

window.__gemRender = function (d) { D = d; if (step === 'import') { paintImport(); } };
document.body.classList.add('boot');
go(B.importOnly ? 'import' : 'hello');
assemble();
"""


def build_html(settings: dict, lang: str, query: dict) -> str:
    from gem_browser import internal_pages as pages
    from gem_browser.styles import palette

    t = _L10N[lang]
    presets = [{"hex": h, "label": gem_theme.preset_label(h, lang)} for h in gem_theme.preset_hexes()]
    defaults = {name: gem_theme.default_accent_for_theme(name) for name in ("dark", "light")}
    accent = settings.get("accent_color") or ""
    accent = accent.lower() if gem_theme.is_valid_hex_color(accent) else ""
    inks = {h: gem_theme.readable_text_color(h)
            for h in [p["hex"] for p in presets] + list(defaults.values()) + [accent] if h}
    pics = {}
    for name in ("dark", "light"):
        pal = palette(name)
        pics[name] = "--pb:%s;--ps:%s;--pc:%s" % (pal["window_bg"], pal["chrome_bg"], pal["toolbar"])
    boot = {
        "t": t, "lang": lang, "importOnly": query.get("mode") == "import",
        "theme": "light" if settings.get("ui_theme") == "light" else "dark",
        "accent": accent, "side": bool(settings.get("vertical_tabs")),
        "themes": {name: pages.theme_vars(name) for name in ("dark", "light")},
        "defaults": defaults, "presets": presets, "ink": inks, "pics": pics,
    }
    facets = "".join('<polygon points="%s" data-x="%s" data-y="%s" data-b="%s"/>' % f for f in _FACETS)
    body = "<style>%s</style>%s" % (_CSS, _BODY.format(
        facets=facets, pic_dark=pics["dark"], pic_light=pics["light"],
        **{k: pages.esc(v) for k, v in t.items()}))
    script = _JS.replace("__BOOT__", json.dumps(boot, ensure_ascii=False).replace("<", "\\u003c"))
    return pages._shell("welcome", t["title"], lang, settings, body, script)
