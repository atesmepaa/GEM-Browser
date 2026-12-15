import os
import json
import tempfile
import hashlib
import glob
from urllib.parse import urlparse, quote

from gem_browser.paths import atomic_write_text, log
from gem_browser import bookmarks
from gem_browser import theme as gem_theme
from gem_browser import icons as gem_icons
from gem_browser.styles import css_font_family, palette as _palette
from gem_browser.router import build_search_url

# Favori DEPOLAMA burada değil, gem_browser/bookmarks.py'de (klasör ağacı +
# HTML içe aktarma). Bu isim geriye uyum için korunuyor; eski kod ve
# eklentiler BOOKMARKS_FILE yolunu kullanıyor olabilir.
BOOKMARKS_FILE = bookmarks.BOOKMARKS_FILE

_LIVE_NEW_TAB_FILES = set()

# Yeni sekme HTML'i için KULLANIYA ÖZEL geçici dizin (0700).
# Önceden dosyalar doğrudan tempfile.gettempdir() (/tmp, 1777) içine
# yazılıyordu. browser_tab._is_trusted_temp_file_url, /tmp içinde
# "gem_browser_new_tab" önekiyle bulunan HER dosyayı güvenilir kabul edip
# tam gemaction yetkisi veriyordu: parola kasasını dışa aktarma, tarama
# verilerini silme gibi eylemler. Aynı makinedeki başka bir yerel kullanıcı
# tahmin edilebilir adla (/tmp/gem_browser_new_tab_xxx.html) bir dosya
# yazıp console.log("gemaction:export_passwords_csv") gömmesi yeterliydi.
# pdf_viewer.py bu sınıf saldırıya karşı çoktan 0700'lik özel dizine
# geçmişti; yeni sekme dosyası taşınmamıştı.
_TEMP_DIR = None


def _current_user_tag() -> str:
    """Kullanıcıyı tanımlayan, /tmp dosya adlarında güvenle kullanılabilecek
    kısa etiket (UID varsa onun sayısal biçimi, yoksa username)."""
    try:
        return str(os.getuid())
    except AttributeError:
        log.debug("AttributeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        pass
    try:
        import getpass
        tag = "".join(ch for ch in (getpass.getuser() or "") if ch.isalnum())
        return tag[:16]
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return "unknown"


# Özel dizinden düşen eski /tmp dosyalarını YALNIZCA bu kullanıcının
# kendileri olduğu doğrulanabiliyorsa silmek için kullanılan etiket.
_TMPDIR_USER_TAG = _current_user_tag()


def _temp_dir() -> str:
    """Kullanıcıya özel geçici dizin (yoksa 0700 izinle oluşturulur)."""
    global _TEMP_DIR
    if _TEMP_DIR is not None:
        return _TEMP_DIR
    path = tempfile.mkdtemp(prefix="gem_browser_newtab_")
    try:
        os.chmod(path, 0o700)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass
    _TEMP_DIR = path
    return path


def register_new_tab_file(path: str) -> None:
    """Bir sekmede yüklü olan yeni-sekme sayfası dosyasını işaretle."""
    try:
        if path:
            _LIVE_NEW_TAB_FILES.add(os.path.abspath(path))
    except (OSError, TypeError):
        log.exception("OSError, TypeError — beklenmeyen hata (sessizce yutuldu)")
        pass


def unregister_new_tab_file(path: str) -> None:
    try:
        _LIVE_NEW_TAB_FILES.discard(os.path.abspath(path))
    except (OSError, TypeError):
        log.exception("OSError, TypeError — beklenmeyen hata (sessizce yutuldu)")
        pass


def _new_tab_file_in_use(path: str) -> bool:
    try:
        return os.path.abspath(path) in _LIVE_NEW_TAB_FILES
    except (OSError, TypeError):
        log.exception("OSError, TypeError — beklenmeyen hata (sessizce yutuldu)")
        return True


def load_bookmarks():
    """Yeni sekme sayfasının gösterdiği DÜZ favori listesi.

    Favoriler artık klasörlü bir ağaçta tutulur (bkz. bookmarks.py); bu
    sayfa yalnızca KÖK seviyedeki kayıtları kutucuk olarak gösterir.
    İçerik önbelleği bookmarks modülünde tutulur."""
    return bookmarks.root_bookmarks()


def save_bookmarks(items):
    """Eski (düz liste) kaydetme API'si — kök seviyeyi bu listeyle kurar."""
    return bookmarks.set_root_bookmarks(items)


NEW_TAB_HTML = """<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <title>NEW_TAB_TITLE</title>
    <style>
        /* ------------------------------------------------------------------
           VURGU RENGI SISTEMI
           Tek kaynak: --accent. Tum turevler color-mix() ile --accent'ten
           OTOMATIK hesaplanir; sayfada ikinci bir renk sabiti yoktur.
           --accent-hover: metin yonune karistirilir; boylece koyu temada
           rengi acar, acik temada koyulastirir (tema basina ayri deger
           gerekmez).
           ------------------------------------------------------------------ */
        :root {
            --bg: BG_PLACEHOLDER;
            --surface: SURFACE_PLACEHOLDER;
            --surface-hover: SURFACE_HOVER_PLACEHOLDER;
            --raised: RAISED_PLACEHOLDER;
            --border: BORDER_PLACEHOLDER;
            --border-strong: BORDER_STRONG_PLACEHOLDER;
            --text: TEXT_MAIN_PLACEHOLDER;
            --muted: TEXT_MUTED_PLACEHOLDER;
            --danger: DANGER_PLACEHOLDER;

            --accent: ACCENT_PLACEHOLDER;
            --accent-hover: color-mix(in srgb, var(--accent) 85%, var(--text));
            --accent-soft: color-mix(in srgb, var(--accent) 15%, transparent);
            --accent-glow: color-mix(in srgb, var(--accent) 35%, transparent);
            --on-accent: ON_ACCENT_PLACEHOLDER;

            --radius: 8px;
            --dur: 130ms;
        }

        * {
            box-sizing: border-box;
            -webkit-font-smoothing: antialiased;
            -moz-osx-font-smoothing: grayscale;
            /* Onay kutusu / kaydirma cubugu / aralik kaydiricilari tek
               dogrudan --accent'ten beslenir. */
            accent-color: var(--accent);
            scrollbar-width: thin;
            scrollbar-color: var(--border-strong) transparent;
        }

        ::selection { background: var(--accent-glow); color: var(--text); }

        html, body { height: 100%; }

        body {
            margin: 0;
            padding: 15vh 24px 64px;
            background: BODY_BACKGROUND_PLACEHOLDER;
            background-size: cover;
            background-position: center;
            background-repeat: no-repeat;
            color: var(--text);
            font-family: FONT_PLACEHOLDER;
            font-size: 14px;
            overflow: hidden auto;
        }

        /* Kullanıcı görseli: yazılar açık/koyu her görselde okunsun diye
           kendi yarı saydam zemininde durur. */
        body.has-image .bookmark-label { color: #fff; background: rgba(0, 0, 0, .6);
            padding: 1px 7px; border-radius: 4px; }
        body.has-image .clock { color: #fff; background: rgba(0, 0, 0, .6);
            padding: 10px 22px 12px; border-radius: 10px; }
        body.has-image .clock-time, body.has-image .clock-date { color: inherit; }
        body.has-image .bookmark-tile:hover { background: rgba(0, 0, 0, .28); }
        body.has-image .add-tile .bookmark-icon-wrap { background: var(--surface); }
        body.has-image .customize-btn { color: #fff; background: rgba(0, 0, 0, .6); }

        /* Tek ikon seti: 1.5px stroke, currentColor. Vurgu rengi degistiginde
           ikonlar otomatik olarak yeni renge gecer. */
        .icon {
            width: 17px;
            height: 17px;
            flex: 0 0 auto;
            fill: none;
            stroke: currentColor;
            stroke-width: 1.5;
            stroke-linecap: round;
            stroke-linejoin: round;
        }

        .main-stage { width: 100%; max-width: 600px; margin: 0 auto; }

        .masthead {
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 14px;
            margin-bottom: 28px;
            user-select: none;
            -webkit-user-select: none;
        }
        .logo { width: 52px; height: 52px; object-fit: contain; pointer-events: none; }
        .clock { text-align: center; }
        .clock-time {
            font-size: 44px;
            line-height: 1.1;
            color: var(--text);
            font-variant-numeric: tabular-nums;
        }
        .clock-date { margin-top: 4px; font-size: 14px; color: var(--muted); }

        .search-wrap { position: relative; }

        /* Alan sayfa açılır açılmaz odaktadır; odak bu yüzden renkli bir
           halkayla değil, koyulaşan çerçeve ve imleçle gösterilir. */
        .search-wrapper {
            border-radius: var(--radius);
            background: var(--surface);
            border: 1px solid var(--border);
        }
        .search-wrapper:focus-within { border-color: var(--border-strong); }

        .search-inner {
            display: flex;
            align-items: center;
            gap: 11px;
            padding: 0 14px;
        }

        .search-icon { color: var(--muted); }

        input#searchInput {
            flex: 1 1 auto;
            min-width: 0;
            background: transparent;
            color: var(--text);
            border: none;
            outline: none;
            padding: 12px 0;
            font: inherit;
            font-size: 15px;
            caret-color: var(--accent);
        }

        input#searchInput::placeholder { color: var(--muted); opacity: 1; }

        /* ------------------------------------------------------------------
           Oneri listesi — yazarken gecmis ve kisayollardan
           ------------------------------------------------------------------ */
        .suggestions {
            position: absolute;
            left: 0; right: 0; top: calc(100% + 6px);
            z-index: 5;
            padding: 5px;
            background: var(--raised);
            border: 1px solid var(--border);
            border-radius: 10px;
            box-shadow: 0 6px 24px rgba(0, 0, 0, .28);
            overflow: hidden;
            text-align: left;
        }

        .suggestions[hidden] { display: none; }

        .suggest-row {
            display: flex;
            align-items: center;
            gap: 10px;
            padding: 7px 9px;
            border-radius: 6px;
            cursor: pointer;
        }

        .suggest-row:hover,
        .suggest-row.active { background: var(--surface-hover); }

        .suggest-row .icon { width: 15px; height: 15px; color: var(--muted); }

        .suggest-main { flex: 1 1 auto; min-width: 0; display: block; }

        .suggest-title {
            display: block;
            font-size: 0.87rem;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }

        .suggest-url {
            display: block;
            margin-top: 1px;
            font-size: 0.73rem;
            color: var(--muted);
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }

        .suggest-kind { flex: 0 0 auto; font-size: 12px; color: var(--muted); }

        /* ------------------------------------------------------------------
           Kisayollar — duz izgara, favikon ustte, isim altta
           ------------------------------------------------------------------ */
        .bookmarks-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, 96px);
            justify-content: center;
            gap: 4px;
            margin-top: 28px;
        }

        .bookmark-tile {
            position: relative;
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 8px;
            min-width: 0;
            padding: 12px 6px 10px;
            border: none;
            border-radius: var(--radius);
            background: transparent;
            color: var(--text);
            text-decoration: none;
            font: inherit;
            cursor: pointer;
            user-select: none;
            -webkit-user-select: none;
            transition: background-color var(--dur) ease;
        }

        .bookmark-tile:hover { background: var(--surface); }
        .bookmark-tile:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }

        .bookmark-tile.dragging { opacity: 0.35; }

        .bookmark-tile.drop-target::after {
            content: "";
            position: absolute;
            left: -3px;
            top: 10px;
            bottom: 10px;
            width: 2px;
            border-radius: 1px;
            background: var(--accent);
        }

        .bookmark-icon-wrap {
            width: 44px;
            height: 44px;
            border-radius: 10px;
            flex: 0 0 auto;
            overflow: hidden;
            background: var(--surface);
            display: flex;
            align-items: center;
            justify-content: center;
        }
        .bookmark-tile:hover .bookmark-icon-wrap { background: var(--surface-hover); }

        .bookmark-icon { width: 24px; height: 24px; object-fit: contain; filter: ICON_FILTER_PLACEHOLDER; }

        .bookmark-fallback {
            width: 100%;
            height: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 18px;
            font-weight: 500;
            color: #fff;
            user-select: none;
        }

        .bookmark-label {
            max-width: 100%;
            font-size: 12px;
            line-height: 1.3;
            text-align: center;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }

        .add-tile .bookmark-icon-wrap, .add-tile .bookmark-label { color: var(--muted); }
        .add-tile .bookmark-icon-wrap { background: transparent; }

        /* ------------------------------------------------------------------
           Sag tik ile duzenle / sil
           ------------------------------------------------------------------ */
        .ctx-menu {
            position: fixed;
            z-index: 50;
            min-width: 152px;
            padding: 5px;
            background: var(--raised);
            border: 1px solid var(--border);
            border-radius: 10px;
            box-shadow: 0 6px 24px rgba(0, 0, 0, .28);
        }

        .ctx-menu[hidden] { display: none; }

        .ctx-item {
            display: flex;
            align-items: center;
            gap: 9px;
            padding: 7px 10px;
            border-radius: 6px;
            font-size: 13px;
            color: var(--text);
            cursor: pointer;
            user-select: none;
            transition: background-color 120ms ease;
        }

        .ctx-item .icon { width: 14px; height: 14px; color: var(--muted); }
        .ctx-item:hover { background: var(--surface-hover); }
        .ctx-item.danger:hover { color: var(--danger); }
        .ctx-item.danger:hover .icon { color: var(--danger); }

        /* Tema, vurgu rengi ve arka plan ayarlarina goturur. */
        .customize-btn {
            position: fixed;
            right: 14px;
            bottom: 14px;
            width: 34px;
            height: 34px;
            display: grid;
            place-items: center;
            padding: 0;
            color: var(--muted);
            background: transparent;
            border: none;
            border-radius: 6px;
            cursor: pointer;
        }
        .customize-btn:hover { color: var(--text); background: var(--surface); }
        .customize-btn:focus-visible { outline: 2px solid var(--accent); }

        .bookmark-icon { pointer-events: none; }
    </style>
    <script>
        var T = L10N_JSON_PLACEHOLDER;
        var HISTORY = HISTORY_JSON_PLACEHOLDER;
        var SEARCH_PREFIX = SEARCH_URL_PREFIX_PLACEHOLDER;

        /* Bu sayfa kendi sağ tık menüsünü çiziyor. CustomWebPage, JS'in
           `preventDefault()` çağrısına BAKMAZ — Qt tarafındaki QMenu'yu
           koşulsuz kurar (bkz. browser_tab.py:_handle_context_menu, olayı
           `event()`'de yakalayıp `return True` ile kesiyor). Yani yalnız
           `preventDefault` yetmiyordu: tarayıcının "Bağlantıyı yeni
           sekmede aç / Bağlantı adresini kopyala / Geri / İleri / Yenile /
           Sayfa kaynağını görüntüle / İncele" menüsü bizim menümüzün
           ÜSTÜNE açılıyordu.

           Bu bayrak, sayfanın menüyü kendi yönettiğini Python tarafına
           bildirir; QMenu o zaman hiç kurulmaz. */
        window.__gemOwnContextMenu = true;

        /* Düğüm referansları burada ALINAMAZ: bu betik <head> içinde
           çalışır, <body> henüz ayrıştırılmamıştır ve getElementById
           null döner (tüm olay bağları bu yüzden DOMContentLoaded
           içinde kurulur). */
        var input = null;
        var grid = null;
        var list = null;
        var menu = null;

        var rows = [];
        var active = -1;
        var dragSrc = null;
        var menuUrl = '';

        var SVG_OPEN = '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"' +
                       ' stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">';
        var ICON_TIME = '<circle cx="12" cy="12" r="9"></circle><polyline points="12 7 12 12 15 14"></polyline>';
        var ICON_STAR = '<polygon points="12 3.5 14.4 8.6 19.9 9.3 15.9 12.9 16.9 18.3 12 15.4 7.1 18.3 8.1 12.9 4.1 9.3 9.6 8.6"></polygon>';

        /* ---------- saat ----------
           Biçim açıkça "hafta günü, gün ay" olacak şekilde kurulur.
           toLocaleDateString'in parça SIRALAMASI ICU sürümünden ICU
           sürümüne değişebiliyor (bazı derlemeler "16 Ekim Cuma"
           üretiyordu); formatToParts ile türler ayrı ayrı alınıp istenen
           sırayla birleştirilir. */
        function tick() {
            var now = new Date();
            document.getElementById('clockTime').textContent =
                now.toLocaleTimeString(T.locale, { hour: '2-digit', minute: '2-digit' });

            var part = { weekday: '', day: '', month: '' };
            try {
                var items = new Intl.DateTimeFormat(T.locale, {
                    weekday: 'long', day: 'numeric', month: 'long'
                }).formatToParts(now);
                for (var i = 0; i < items.length; i++) {
                    if (part.hasOwnProperty(items[i].type)) { part[items[i].type] = items[i].value; }
                }
            } catch (e) {
                part.day = String(now.getDate());
            }
            // "Perşembe, 15 Ekim" — hafta günü virgülle, gün+ay boşlukla.
            document.getElementById('clockDate').textContent = part.weekday
                ? part.weekday + ', ' + [part.day, part.month].join(' ')
                : [part.day, part.month].join(' ');
        }

        /* ---------- gezinme ---------- */
        function go(url) {
            if (url) { window.location.href = url; }
        }

        function clearTileFocus() {
            if (document.activeElement && document.activeElement !== input) {
                try { document.activeElement.blur(); } catch (e) {}
            }
        }

        function handleSearch(event) {
            event.preventDefault();
            if (active > -1 && rows[active]) { go(rows[active].url); return; }
            var query = (input.value || '').trim();
            if (!query) { return; }
            var lower = query.toLowerCase();
            if (lower.indexOf('javascript:') === 0 || lower.indexOf('data:') === 0 ||
                lower.indexOf('vbscript:') === 0) { return; }
            if (query.indexOf('://') > -1) { go(query); return; }
            if (query.indexOf('.') > -1 && query.indexOf(' ') < 0) { go('https://' + query); return; }
            go(SEARCH_PREFIX + encodeURIComponent(query));
        }

        /* ---------- oneriler ---------- */
        function domainOf(url) {
            try {
                var host = new URL(url).hostname;
                return host.replace(/^www\\./, '');
            } catch (e) { return url || ''; }
        }

        function bookmarkItems() {
            var tiles = grid.querySelectorAll('a.bookmark-tile[data-url]');
            var out = [];
            for (var i = 0; i < tiles.length; i++) {
                out.push({
                    url: tiles[i].getAttribute('data-url'),
                    title: tiles[i].getAttribute('data-name') || ''
                });
            }
            return out;
        }

        function scoreOf(item, q) {
            var title = (item.title || '').toLowerCase();
            var url = (item.url || '').toLowerCase();
            var host = domainOf(item.url).toLowerCase();
            if (title.indexOf(q) === 0) { return 0; }
            if (host.indexOf(q) === 0) { return 1; }
            if (title.indexOf(q) > -1) { return 2; }
            if (url.indexOf(q) > -1) { return 3; }
            if (host.indexOf(q) > -1) { return 4; }
            return -1;
        }

        function collect(query) {
            var q = (query || '').trim().toLowerCase();
            var found = [];
            if (!q) { return found; }

            var pool = bookmarkItems();
            var i, item, rank;
            for (i = 0; i < pool.length; i++) {
                item = pool[i];
                rank = scoreOf(item, q);
                if (rank >= 0) {
                    found.push({ rank: rank, kind: 'bookmark', url: item.url,
                                 title: item.title || domainOf(item.url) });
                }
            }
            for (i = 0; i < HISTORY.length; i++) {
                item = HISTORY[i];
                rank = scoreOf(item, q);
                if (rank >= 0) {
                    found.push({ rank: rank, kind: 'history', url: item.url,
                                 title: item.title || domainOf(item.url) });
                }
            }
            found.sort(function (a, b) { return a.rank - b.rank; });

            var seen = {};
            var out = [];
            for (i = 0; i < found.length && out.length < 7; i++) {
                if (seen[found[i].url]) { continue; }
                seen[found[i].url] = 1;
                found[i].domain = domainOf(found[i].url);
                out.push(found[i]);
            }
            return out;
        }

        function setActive(index) {
            active = index;
            var items = list.querySelectorAll('.suggest-row');
            for (var i = 0; i < items.length; i++) {
                items[i].className = 'suggest-row' + (i === index ? ' active' : '');
            }
        }

        function paintSuggestions() {
            list.innerHTML = '';
            if (!rows.length) {
                list.hidden = true;
                return;
            }
            for (var i = 0; i < rows.length; i++) {
                var row = rows[i];
                var el = document.createElement('div');
                el.className = 'suggest-row';
                el.setAttribute('data-i', String(i));
                el.innerHTML = SVG_OPEN + (row.kind === 'bookmark' ? ICON_STAR : ICON_TIME) + '</svg>' +
                    '<span class="suggest-main">' +
                    '<span class="suggest-title"></span>' +
                    '<span class="suggest-url"></span>' +
                    '</span><span class="suggest-kind"></span>';
                el.querySelector('.suggest-title').textContent = row.title;
                el.querySelector('.suggest-url').textContent = row.domain;
                el.querySelector('.suggest-kind').textContent =
                    row.kind === 'bookmark' ? T.bookmark : T.history;
                list.appendChild(el);
            }
            list.hidden = false;
            setActive(0);
        }

        function refreshSuggestions() {
            rows = collect(input.value);
            paintSuggestions();
        }

        function hideSuggestions() {
            rows = [];
            active = -1;
            list.innerHTML = '';
            list.hidden = true;
        }

        /* ---------- kisayol eylemleri ---------- */
        function addBookmark() {
            clearTileFocus();
            console.log('gemaction:request_add_bookmark');
        }

        function removeBookmark(event, url) {
            if (event) { event.preventDefault(); event.stopPropagation(); }
            clearTileFocus();
            hideMenu();
            console.log('gemaction:request_remove_bookmark ' + encodeURIComponent(url));
        }

        function editBookmark(event, url) {
            if (event) { event.preventDefault(); event.stopPropagation(); }
            clearTileFocus();
            hideMenu();
            console.log('gemaction:request_edit_bookmark ' + encodeURIComponent(url));
        }

        /* ---------- sag tik menusu ---------- */
        function hideMenu() {
            menu.hidden = true;
            menuUrl = '';
        }

        function showMenu(tile, x, y) {
            menuUrl = tile.getAttribute('data-url');
            menu.hidden = false;
            var box = menu.getBoundingClientRect();
            var left = Math.min(x, window.innerWidth - box.width - 10);
            var top = Math.min(y, window.innerHeight - box.height - 10);
            menu.style.left = Math.max(8, left) + 'px';
            menu.style.top = Math.max(8, top) + 'px';
        }

        /* ---------- surukle-birak siralama ---------- */
        function tiles() {
            return grid.querySelectorAll('a.bookmark-tile[data-url]');
        }

        function clearDragMarks() {
            var all = grid.querySelectorAll('.dragging, .drop-target');
            for (var i = 0; i < all.length; i++) {
                all[i].classList.remove('dragging');
                all[i].classList.remove('drop-target');
            }
        }

        function commitOrder() {
            var now = tiles();
            var order = [];
            for (var i = 0; i < now.length; i++) {
                order.push(now[i].getAttribute('data-url'));
            }
            console.log('gemaction:reorder_bookmarks ' + encodeURIComponent(JSON.stringify(order)));
        }

        function tileOf(node) {
            return node && node.closest ? node.closest('a.bookmark-tile[data-url]') : null;
        }

        /* ---------- olay baglari ---------- */
        document.addEventListener('DOMContentLoaded', function () {
            tick();
            setInterval(tick, 15000);
            input = document.getElementById('searchInput');
            grid = document.getElementById('bmGrid');
            list = document.getElementById('suggestList');
            menu = document.getElementById('ctxMenu');


            /* Adres çubuğuna devir (Chrome/Firefox): sayfadaki kutuya yazılan
               ilk karakterle birlikte yazım adres çubuğuna taşınır. Böylece
               iki ayrı arama kutusu (biri sayfada, biri çubukta) aynı anda
               "beni kullan" demez; öneriler ve geçmiş tek yerde, adres
               çubuğunda gösterilir. */
            input.addEventListener('input', function () {
                var v = input.value;
                if (!v) { return; }
                input.value = '';
                hideSuggestions();
                input.blur();
                console.log('gemaction:omnibox_handoff ' + encodeURIComponent(v));
            });
            input.addEventListener('keydown', function (e) {
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    if (!rows.length) { return; }
                    e.preventDefault();
                    var step = e.key === 'ArrowDown' ? 1 : -1;
                    var next = active + step;
                    if (next < 0) { next = rows.length - 1; }
                    if (next >= rows.length) { next = 0; }
                    setActive(next);
                } else if (e.key === 'Escape') {
                    if (!list.hidden) {
                        e.stopPropagation();
                        hideSuggestions();
                    } else {
                        input.blur();
                    }
                }
            });
            input.addEventListener('blur', function () {
                setTimeout(function () {
                    if (document.activeElement !== input) { hideSuggestions(); }
                }, 120);
            });

            list.addEventListener('mousedown', function (e) {
                var row = e.target.closest('.suggest-row');
                if (!row) { return; }
                e.preventDefault();
                var item = rows[parseInt(row.getAttribute('data-i'), 10)];
                if (item) { go(item.url); }
            });

            /* Kutucuğun üzerinde sağ tık: KENDİ menümüz açılır. Yerleşik menünün
               bastırılması aşağıda sayfa genelinde yapılıyor; burada
               yalnızca hedefi bulup menüyü konumlandırıyoruz. */
            grid.addEventListener('contextmenu', function (e) {
                var tile = tileOf(e.target);
                if (!tile) { hideMenu(); return; }
                e.preventDefault();
                showMenu(tile, e.clientX, e.clientY);
            });

            menu.addEventListener('click', function (e) {
                var item = e.target.closest('.ctx-item');
                if (!item || !menuUrl) { return; }
                if (item.getAttribute('data-act') === 'edit') {
                    editBookmark(null, menuUrl);
                } else {
                    removeBookmark(null, menuUrl);
                }
            });

            document.addEventListener('click', function (e) {
                if (!menu.hidden && !e.target.closest('.ctx-menu')) { hideMenu(); }
            });
            window.addEventListener('scroll', hideMenu, true);

            document.getElementById('accentLink').addEventListener('click', function () {
                clearTileFocus();
                console.log('gemaction:open_accent_settings');
            });

            grid.addEventListener('dragstart', function (e) {
                var tile = tileOf(e.target);
                if (!tile) { e.preventDefault(); return; }
                dragSrc = tile;
                tile.classList.add('dragging');
                try {
                    e.dataTransfer.effectAllowed = 'move';
                    e.dataTransfer.setData('text/plain', tile.getAttribute('data-url'));
                } catch (err) { /* eski tarayici */ }
            });

            grid.addEventListener('dragend', function () {
                dragSrc = null;
                clearDragMarks();
            });

            grid.addEventListener('dragover', function (e) {
                var tile = tileOf(e.target);
                if (!tile || tile === dragSrc || !dragSrc) { return; }
                e.preventDefault();
                try { e.dataTransfer.dropEffect = 'move'; } catch (err) {}
                var marked = grid.querySelectorAll('.drop-target');
                for (var i = 0; i < marked.length; i++) {
                    marked[i].classList.remove('drop-target');
                }
                tile.classList.add('drop-target');
            });

            grid.addEventListener('drop', function (e) {
                var tile = tileOf(e.target);
                var src = dragSrc;
                if (!tile || !src || tile === src) { return; }
                e.preventDefault();
                var order = tiles();
                var from = -1;
                var to = -1;
                for (var i = 0; i < order.length; i++) {
                    if (order[i] === src) { from = i; }
                    if (order[i] === tile) { to = i; }
                }
                dragSrc = null;
                clearDragMarks();
                if (from < 0 || to < 0) { return; }
                if (from < to) {
                    tile.parentNode.insertBefore(src, tile.nextSibling);
                } else {
                    tile.parentNode.insertBefore(src, tile);
                }
                commitOrder();
            });

            window.addEventListener('blur', clearTileFocus);
            document.addEventListener('visibilitychange', clearTileFocus);

            /* ----------------------------------------------------------------
               YERLEŞİK (native) BAĞLAM MENÜSÜ
               ----------------------------------------------------------------
               Yalnız kutucuğa özel bir preventDefault yetmiyordu: menü
               listencisi ızgaranın ÜZERİNDEYDİ, dolayısıyla sayfanın
               geri kalanında (öneri satırları, arka plan)
               tarayıcının kendi menüsü çıkıyordu. Favorilerin üzerinde
               ise "Bağlantıyı kopyala / Yeni sekmede aç / Düzenle" gibi
               girdiler görünüyordu — oysa bu bir web sayfası değil, tarayıcının
               KENDİ arayüzü; bu menülerin hiçbiri burada bir işe yaramaz.

               Bu yüzden bastırma sayfa geneline taşındı: arama kutusu
               dışında HER YERDE menü engellenir. Arama kutusu istisna
               tutuldu çünkü yapıştırma (Ctrl+V) yalnızca oradan anlamlı.
               ---------------------------------------------------------------- */
            document.addEventListener('contextmenu', function (e) {
                if (e.target === input || (e.target && e.target.closest &&
                                          e.target.closest('#searchInput'))) {
                    return;
                }
                e.preventDefault();
            });

            document.addEventListener('keydown', function (e) {
                if (e.key === '/' && document.activeElement !== input &&
                    !(document.activeElement &&
                      /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName))) {
                    e.preventDefault();
                    input.focus();
                    input.select();
                }
            });
        });

        function gemFaviconFallback(img) {
            var wrap = img.parentElement;
            var name = wrap.getAttribute('data-name') || '?';
            /* Favicon gelmezse harf karosu: renk, adın özetinden türetilen
               bir TON ile verilir (her site hep aynı renkte görünür). Eski
               gri tonlar karoları birbirinden ayırt edilemez kılıyordu. */
            var hash = 0;
            for (var i = 0; i < name.length; i++) {
                hash = ((hash << 5) - hash + name.charCodeAt(i)) | 0;
            }
            var hue = Math.abs(hash) % 360;
            img.remove();
            var fb = document.createElement('div');
            fb.className = 'bookmark-fallback';
            fb.style.backgroundColor = 'hsl(' + hue + ', 48%, 42%)';
            fb.style.color = '#ffffff';
            fb.textContent = name.charAt(0).toUpperCase();
            wrap.appendChild(fb);
        }
    </script>
</head>
<body class="BODY_CLASS_PLACEHOLDER">
    <main class="main-stage">
        <div class="masthead">
            <img class="logo" src="LOGO_URL_PLACEHOLDER" alt="" style="display: LOGO_DISPLAY_PLACEHOLDER;">
            <div class="clock">
                <div class="clock-time" id="clockTime">--:--</div>
                <div class="clock-date" id="clockDate"></div>
            </div>
        </div>

        <div class="search-wrap">
            <form onsubmit="handleSearch(event)">
                <div class="search-wrapper">
                    <div class="search-inner">
                        <svg class="icon search-icon" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"></circle><line x1="20.5" y1="20.5" x2="16.65" y2="16.65"></line></svg>
                        <input type="text" id="searchInput" placeholder="SEARCH_PLACEHOLDER" autocomplete="off" spellcheck="false" autofocus>
                    </div>
                </div>
            </form>
            <div class="suggestions" id="suggestList" hidden></div>
        </div>

        <div class="bookmarks-grid" id="bmGrid">
            BOOKMARKS_HTML_PLACEHOLDER
            <button type="button" class="bookmark-tile add-tile" onclick="addBookmark()">
                <span class="bookmark-icon-wrap">
                    <svg class="icon" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>
                </span>
                <span class="bookmark-label">ADD_BTN_PLACEHOLDER</span>
            </button>
        </div>
    </main>

    <div class="ctx-menu" id="ctxMenu" hidden>
        <div class="ctx-item" data-act="edit">
            <svg class="icon" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><path d="M12 20h9"></path><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4 16.5-12.5z"></path></svg>
            <span>EDIT_LABEL_PLACEHOLDER</span>
        </div>
        <div class="ctx-item danger" data-act="del">
            <svg class="icon" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path><line x1="10" y1="11" x2="10" y2="17"></line><line x1="14" y1="11" x2="14" y2="17"></line></svg>
            <span>DELETE_LABEL_PLACEHOLDER</span>
        </div>
    </div>

    <button type="button" class="customize-btn" id="accentLink" title="ACCENT_LINK_PLACEHOLDER" aria-label="ACCENT_LINK_PLACEHOLDER">
        <svg class="icon" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24"><path d="M12 2a10 10 0 0 0 0 20c1.1 0 2-.9 2-2 0-.5-.2-1-.6-1.4-.3-.3-.4-.7-.4-1.1 0-.8.7-1.5 1.5-1.5H16a6 6 0 0 0 6-6c0-4.4-4.5-8-10-8z"></path><circle cx="7.5" cy="11.5" r="1"></circle><circle cx="10.5" cy="7.5" r="1"></circle><circle cx="15" cy="8.5" r="1"></circle></svg>
    </button>
</body>
</html>
"""


def _js_literal(value) -> str:
    """JSON dizesini <script> gövdesine güvenle gömer.

    '<' -> \\u003c dönüşümü zorunlu: </script> dizisi bir betiği erken
    kapatır ve sayfadaki JS sessizce ölür."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return raw.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _esc(s):
    return (s or "").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def get_new_tab_url(theme="dark", lang="tr", accent_color=None, background_image=None,
                    search_engine="brave", custom_search_url="", history_entries=None) -> str:
    """Yeni sekme sayfasını üretip file:// URL'sini döndürür."""
    bookmarks = load_bookmarks()
    tr = lang == "tr"

    accent = accent_color if gem_theme.is_valid_hex_color(accent_color or "") \
        else gem_theme.default_accent_for_theme(theme)

    custom = (custom_search_url or "").strip()
    if custom and "{q}" in custom:
        search_prefix = custom.split("{q}", 1)[0]
    else:
        search_prefix = build_search_url("", search_engine, custom)

    bg_url = ""
    if background_image and os.path.exists(background_image):
        bg_path = os.path.abspath(background_image).replace("\\", "/")
        if not bg_path.startswith('/'):
            bg_path = '/' + bg_path
        bg_url = f"file://{quote(bg_path)}"

    recent = []
    seen_urls = set()
    for entry in (history_entries or [])[:200]:
        if isinstance(entry, dict):
            url = str(entry.get("url") or "").strip()
            title = str(entry.get("title") or "").strip()
        else:
            url, title = str(entry or "").strip(), ""
        if not url or url.startswith("gem:") or url in seen_urls:
            continue
        seen_urls.add(url)
        recent.append({"url": url, "title": title or url})

    bg_hash = hashlib.md5(bg_url.encode("utf-8")).hexdigest()[:10]
    engine_part = f"{search_engine}_{hashlib.md5(custom.encode('utf-8')).hexdigest()[:8] if custom else ''}"
    bm_digest = hashlib.md5(
        json.dumps(bookmarks, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:10]
    hist_digest = hashlib.md5(
        json.dumps([r["url"] for r in recent], ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:8]
    cache_key = (f"{theme}_{lang}_{bm_digest}_{accent.lstrip('#')}_{bg_hash}"
                 f"_{engine_part}_{hist_digest}_v11_{hashlib.md5(css_font_family().encode()).hexdigest()[:6]}")

    current_name = f"gem_browser_new_tab_{cache_key}.html"
    try:
        for old_file in glob.glob(os.path.join(_temp_dir(), "gem_browser_new_tab_*.html")):
            if os.path.basename(old_file) == current_name:
                continue
            if _new_tab_file_in_use(old_file):
                continue
            try:
                os.remove(old_file)
            except OSError:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                pass
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass

    # Önceki sürümlerden kalan, artık özel dizinde olmayan /tmp dosyalarını
    # da temizle (upgrade sonrası artık erişilemeyecekler).
    #
    # DİKKAT: bu tarama /tmp'nin KENDİSİNE yapılır ve _new_tab_file_in_use
    # kontrolü YAPILMAZDI. /tmp çok kullanıcılı bir makinede başka bir
    # kullanıcının GEM Browser'ının AÇIK yeni sekme sayfasını silme riski
    # vardı. Artık yalnız kendi özel dizinimizi tarıyoruz; eski /tmp
    # dosyaları kullanıcı adına göre elenerek silinir (aşağıda).
    try:
        system_tmp = os.path.realpath(tempfile.gettempdir())
        own_dir = os.path.realpath(_temp_dir())
        if own_dir != system_tmp:
            marker = "gem_browser_new_tab_%s" % (_TMPDIR_USER_TAG,)
            for old_file in glob.glob(os.path.join(system_tmp, "gem_browser_new_tab_*.html")):
                # Yalnız bu KULLANICIYA ait olduğu bilinebilen dosyalar.
                if os.path.basename(old_file).startswith(marker):
                    try:
                        os.remove(old_file)
                    except OSError:
                        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                        pass
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass

    current_dir = os.path.dirname(os.path.abspath(__file__))

    tinted_path = gem_icons.tinted_logo_file(accent, size=128)
    if tinted_path and os.path.exists(tinted_path):
        logo_path = tinted_path.replace("\\", "/")
    else:
        logo_path = os.path.join(current_dir, "logo.png").replace("\\", "/")

    if os.path.exists(logo_path):
        if not logo_path.startswith('/'):
            logo_path = '/' + logo_path
        logo_url = f"file://{quote(logo_path)}"
    else:
        logo_url = ""

    logo_display = "block" if logo_url else "none"

    file_path = os.path.join(_temp_dir(), current_name)
    pal = _palette(theme)

    html = NEW_TAB_HTML
    # SIRA ÖNEMLİ: `ON_ACCENT_PLACEHOLDER` içinde `ACCENT_PLACEHOLDER`
    # alt dizesi bulunur. Önce o değiştirilmezse "ON_#3daee9" gibi
    # bozuk bir CSS değeri üretilir.
    html = html.replace("ON_ACCENT_PLACEHOLDER", gem_theme.readable_text_color(accent))
    html = html.replace("ACCENT_PLACEHOLDER", accent)

    for token, key in (("BG_PLACEHOLDER", "window_bg"),
                       ("SURFACE_PLACEHOLDER", "surface"),
                       ("SURFACE_HOVER_PLACEHOLDER", "surface_hover"),
                       ("RAISED_PLACEHOLDER", "raised"),
                       ("BORDER_PLACEHOLDER", "border"),
                       ("BORDER_STRONG_PLACEHOLDER", "border_strong"),
                       ("TEXT_MAIN_PLACEHOLDER", "text"),
                       ("TEXT_MUTED_PLACEHOLDER", "text_muted"),
                       ("DANGER_PLACEHOLDER", "danger")):
        html = html.replace(token, pal[key])

    html = html.replace("BODY_BACKGROUND_PLACEHOLDER",
                        f"url('{bg_url}')" if bg_url else pal["window_bg"])
    # Siyah simgeler (GitHub gibi) koyu zeminde kaybolmasın: ince açık kontur.
    html = html.replace("ICON_FILTER_PLACEHOLDER", "none" if theme == "light" else
                        "drop-shadow(0 0 .5px #fff) drop-shadow(0 0 .5px #fff)")
    html = html.replace("LOGO_URL_PLACEHOLDER", logo_url)
    html = html.replace("LOGO_DISPLAY_PLACEHOLDER", logo_display)
    html = html.replace("BODY_CLASS_PLACEHOLDER", "has-image" if bg_url else "")
    html = html.replace("FONT_PLACEHOLDER", css_font_family())

    l10n = {
        "locale": "tr-TR" if tr else "en-GB",
        "bookmark": "Favori" if tr else "Bookmark",
        "history": "Geçmiş" if tr else "History",
    }
    html = html.replace("L10N_JSON_PLACEHOLDER", _js_literal(l10n))
    html = html.replace("HISTORY_JSON_PLACEHOLDER", _js_literal(recent))
    html = html.replace("SEARCH_URL_PREFIX_PLACEHOLDER", json.dumps(search_prefix))

    html = html.replace("SEARCH_PLACEHOLDER",
                        "Web'de arayın veya bir URL girin..." if tr
                        else "Search the web or enter a URL...")
    html = html.replace("NEW_TAB_TITLE", "Yeni Sekme" if tr else "New Tab")
    html = html.replace("ADD_BTN_PLACEHOLDER", "Ekle" if tr else "Add")
    html = html.replace("EDIT_LABEL_PLACEHOLDER", "Düzenle" if tr else "Edit")
    html = html.replace("DELETE_LABEL_PLACEHOLDER", "Sil" if tr else "Delete")
    html = html.replace("ACCENT_LINK_PLACEHOLDER",
                        "Özelleştir" if tr else "Customize")

    bm_html = ""
    for bm in bookmarks:
        parsed_url = urlparse(bm["url"])
        domain = parsed_url.netloc
        if not domain:
            domain = bm["url"].replace('https://', '').replace('http://', '').split('/')[0]

        icon_url = f"https://icons.duckduckgo.com/ip3/{quote(domain, safe='')}.ico"
        safe_name = _esc(bm.get("name") or bm["url"])
        safe_href = _esc(bm["url"])
        safe_attr_url = _esc(bm["url"])

        bm_html += (
            f'<a href="{safe_href}" class="bookmark-tile" draggable="true"'
            f' data-url="{safe_attr_url}" data-name="{safe_name}">'
            f'<span class="bookmark-icon-wrap" data-name="{safe_name}">'
            f'<img src="{icon_url}" class="bookmark-icon" alt="" onerror="gemFaviconFallback(this)">'
            f'</span>'
            f'<span class="bookmark-label">{safe_name}</span>'
            f'</a>'
        )

    html = html.replace("BOOKMARKS_HTML_PLACEHOLDER", bm_html)

    try:
        # Atomik + 0600 + O_EXCL yazım. Düz `open(file_path, "w")`
        # umask'a göre 0644 bırakıyordu; sayfa kullanıcının ziyaret
        # geçmişini (URL + başlık) içeriyor. Ayrıca sembolik bağ
        # saldırısına karşı O_EXCL kullanılıyor.
        atomic_write_text(file_path, html)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return "about:blank"

    return f"file://{quote(file_path.replace(os.sep, '/'))}"