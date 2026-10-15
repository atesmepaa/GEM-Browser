import os
import json
import tempfile
import hashlib
import glob
from urllib.parse import urlparse, quote

from gem_browser.paths import config_path, secure_chmod
from gem_browser import theme as gem_theme
from gem_browser import icons as gem_icons
from gem_browser.router import build_search_url

BOOKMARKS_FILE = config_path("bookmarks.json")

_BOOKMARK_CACHE = None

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
        pass
    try:
        import getpass
        tag = "".join(ch for ch in (getpass.getuser() or "") if ch.isalnum())
        return tag[:16]
    except Exception:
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
        pass
    _TEMP_DIR = path
    return path


def register_new_tab_file(path: str) -> None:
    """Bir sekmede yüklü olan yeni-sekme sayfası dosyasını işaretle."""
    try:
        if path:
            _LIVE_NEW_TAB_FILES.add(os.path.abspath(path))
    except (OSError, TypeError):
        pass


def unregister_new_tab_file(path: str) -> None:
    try:
        _LIVE_NEW_TAB_FILES.discard(os.path.abspath(path))
    except (OSError, TypeError):
        pass


def _new_tab_file_in_use(path: str) -> bool:
    try:
        return os.path.abspath(path) in _LIVE_NEW_TAB_FILES
    except (OSError, TypeError):
        return True


def load_bookmarks():
    global _BOOKMARK_CACHE
    if _BOOKMARK_CACHE is not None:
        return list(_BOOKMARK_CACHE)
    loaded = None
    if os.path.exists(BOOKMARKS_FILE):
        try:
            with open(BOOKMARKS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                loaded = [{"name": (b.get("name") if isinstance(b.get("name"), str) else ""),
                           "url": b["url"].strip()}
                          for b in data
                          if isinstance(b, dict)
                          and isinstance(b.get("url"), str) and b["url"].strip()]
        except Exception:
            loaded = None
    if loaded is None:
        loaded = [
            {"name": "GitHub", "url": "https://github.com"},
            {"name": "DuckDuckGo", "url": "https://duckduckgo.com"},
            {"name": "YouTube", "url": "https://youtube.com"}
        ]
    _BOOKMARK_CACHE = loaded
    return list(loaded)


def save_bookmarks(bookmarks):
    global _BOOKMARK_CACHE
    try:
        from gem_browser.paths import atomic_write_text
        atomic_write_text(BOOKMARKS_FILE, json.dumps(bookmarks, indent=4, ensure_ascii=False))
        secure_chmod(BOOKMARKS_FILE)
    except OSError:
        return False
    _BOOKMARK_CACHE = [dict(b) for b in bookmarks]
    return True


NEW_TAB_HTML = """<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <title>NEW_TAB_TITLE</title>
    <style>
        :root {
            --bg-base: BG_BASE_PLACEHOLDER;
            --bg-deep: BG_DEEP_PLACEHOLDER;
            --text-main: TEXT_MAIN_PLACEHOLDER;
            --text-muted: TEXT_MUTED_PLACEHOLDER;
            --accent-color: ACCENT_COLOR_PLACEHOLDER;
            --accent-glow: ACCENT_GLOW_PLACEHOLDER;
            --accent-soft: ACCENT_SOFT_PLACEHOLDER;
            --accent-whisper: ACCENT_WHISPER_PLACEHOLDER;
            --glass-surface: GLASS_SURFACE_PLACEHOLDER;
            --glass-surface-hover: GLASS_SURFACE_HOVER_PLACEHOLDER;
            --surface-fill: SURFACE_FILL_PLACEHOLDER;
            --glass-border: GLASS_BORDER_PLACEHOLDER;
            --glass-specular: GLASS_SPECULAR_PLACEHOLDER;
            --glass-inner-shadow: GLASS_INNER_SHADOW_PLACEHOLDER;
            --grid-color: GRID_COLOR_PLACEHOLDER;
            --orb-secondary: ORB_SECONDARY_PLACEHOLDER;
            --shadow-ambient: SHADOW_AMBIENT_PLACEHOLDER;
        }

        * {
            box-sizing: border-box;
            -webkit-font-smoothing: antialiased;
            -moz-osx-font-smoothing: grayscale;
        }

        body {
            position: relative;
            font-family: 'Inter', 'Segoe UI', 'Ubuntu', system-ui, -apple-system, sans-serif;
            background: BODY_BACKGROUND_PLACEHOLDER;
            background-size: cover;
            background-position: center;
            background-repeat: no-repeat;
            color: var(--text-main);
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            height: 100vh;
            margin: 0;
            padding-bottom: 7vh;
            overflow: hidden;
        }

        /* Yumuşak ve düşük yoğunluklu ortam ışığı */
        .ambient-stage {
            position: fixed;
            inset: 0;
            pointer-events: none;
            z-index: 0;
            display: STAGE_DISPLAY_PLACEHOLDER;
            overflow: hidden;
            background:
                radial-gradient(680px 440px at calc(50% - 120px) calc(46% - 15px), var(--accent-glow) 0%, var(--accent-whisper) 45%, transparent 82%),
                radial-gradient(640px 420px at calc(50% + 130px) calc(50% + 25px), var(--orb-secondary) 0%, transparent 80%);
        }

        .ambient-grid {
            position: absolute;
            inset: 0;
            background-image:
                linear-gradient(to right, var(--grid-color) 1px, transparent 1px),
                linear-gradient(to bottom, var(--grid-color) 1px, transparent 1px);
            background-size: 44px 44px;
            mask-image: radial-gradient(ellipse 52% 46% at 50% 46%, #000 10%, transparent 75%);
            -webkit-mask-image: radial-gradient(ellipse 52% 46% at 50% 46%, #000 10%, transparent 75%);
            opacity: 0.55;
        }

        /* Yarı yarıya küçültülmüş (360px) fare halesi */
        .orb-cursor {
            position: absolute;
            width: 360px;
            height: 360px;
            top: -180px;
            left: -180px;
            background: radial-gradient(
                circle,
                var(--accent-soft) 0%,
                var(--accent-whisper) 38%,
                transparent 72%
            );
            transform: translate3d(50vw, 50vh, 0);
            will-change: transform;
            pointer-events: none;
        }

        @keyframes gemReveal {
            from { opacity: 0; transform: translate3d(0, 14px, 0); }
            to   { opacity: 1; transform: translate3d(0, 0, 0); }
        }

        .main-stage {
            position: relative;
            z-index: 2;
            width: 100%;
            max-width: 660px;
            padding: 0 24px;
            display: flex;
            flex-direction: column;
            align-items: center;
        }

        .logo-container, .search-container, .bookmarks-grid {
            animation: gemReveal 0.45s cubic-bezier(0.16, 1, 0.3, 1) both;
        }
        .logo-container { animation-delay: 0s; }
        .search-container { animation-delay: 0.06s; width: 100%; }
        .bookmarks-grid { animation-delay: 0.12s; }

        @media (prefers-reduced-motion: reduce) {
            .logo-container, .search-container, .bookmarks-grid {
                animation: none !important;
            }
            .orb-cursor { display: none; }
        }

        /* Logo ve Tipografik Kimlik */
        .logo-container {
            margin-bottom: 32px;
            text-align: center;
            display: flex;
            flex-direction: column;
            align-items: center;
            position: relative;
        }

        .logo-pedestal {
            position: relative;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 14px;
        }

        .logo-pedestal::before {
            content: "";
            position: absolute;
            width: 160px;
            height: 160px;
            border-radius: 50%;
            background: radial-gradient(circle, var(--accent-glow) 0%, var(--accent-whisper) 45%, transparent 74%);
            opacity: 0.55;
            z-index: -1;
            transition: transform 0.4s ease, opacity 0.4s ease;
        }

        .logo-container:hover .logo-pedestal::before {
            transform: scale(1.1);
            opacity: 0.75;
        }

        .logo-container img {
            width: 88px;
            height: auto;
            filter: drop-shadow(0 6px 16px rgba(0, 0, 0, 0.35));
            transition: transform 0.35s cubic-bezier(0.16, 1, 0.3, 1);
        }

        .logo-container:hover img {
            transform: translateY(-2px) scale(1.02);
        }

        .brand-title {
            font-size: 1.22rem;
            font-weight: 500;
            letter-spacing: 0.42em;
            padding-left: 0.42em;
            margin: 0;
            background: linear-gradient(180deg, var(--text-main) 0%, var(--text-muted) 140%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            opacity: 0.9;
        }

        /* Spatial Glass Arama Çubuğu */
        .search-wrapper {
            position: relative;
            width: 100%;
            border-radius: 999px;
            padding: 1px;
            background: var(--glass-border);
            box-shadow: var(--shadow-ambient);
            transition: transform 0.25s cubic-bezier(0.16, 1, 0.3, 1), box-shadow 0.25s ease;
        }

        .search-wrapper::before {
            content: "";
            position: absolute;
            inset: 0;
            border-radius: 999px;
            padding: 1px;
            background: radial-gradient(
                180px circle at var(--el-mx, 50%) var(--el-my, 0%),
                var(--accent-glow),
                rgba(255, 255, 255, 0.18) 40%,
                transparent 78%
            );
            -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
            -webkit-mask-composite: xor;
            mask-composite: exclude;
            pointer-events: none;
            opacity: 0.5;
            transition: opacity 0.3s ease;
        }

        .search-wrapper:hover::before,
        .search-wrapper:focus-within::before {
            opacity: 0.85;
        }

        .search-wrapper:focus-within {
            transform: translateY(-1.5px);
            box-shadow:
                0 18px 38px -8px rgba(0, 0, 0, 0.5),
                0 0 22px -6px var(--accent-glow);
        }

        .search-inner {
            position: relative;
            width: 100%;
            border-radius: 999px;
            /* İki katman: üstte --glass-surface (cam highlight), altında
               --surface-fill. Arama kutusu ve favori kapsülleri sayfanın
               en okunması gereken yerleri; arkasındaki bulut/gradyan
               üstüne denk gelince yazı (ve seçim vurgusu) bulanıklaşıyordu.
               Alt dolgu + güçlü blur bunu okunur hale getirir. */
            background: var(--glass-surface), var(--surface-fill);
            backdrop-filter: blur(26px) saturate(165%);
            -webkit-backdrop-filter: blur(26px) saturate(165%);
            box-shadow:
                inset 0 1px 1px 0 var(--glass-specular),
                inset 0 -1px 1px 0 var(--glass-inner-shadow);
            display: flex;
            align-items: center;
            overflow: hidden;
        }

        .search-inner::after {
            content: "";
            position: absolute;
            inset: 0;
            background: radial-gradient(
                190px circle at var(--el-mx, 50%) var(--el-my, 50%),
                rgba(255, 255, 255, 0.032),
                transparent 75%
            );
            pointer-events: none;
        }

        .search-icon {
            position: absolute;
            left: 22px;
            width: 19px;
            height: 19px;
            fill: var(--text-muted);
            pointer-events: none;
            z-index: 2;
            transition: fill 0.2s ease, transform 0.2s ease;
        }

        .search-wrapper:focus-within .search-icon {
            fill: var(--accent-color);
            transform: scale(1.04);
        }

        input[type="text"] {
            width: 100%;
            background: transparent;
            color: var(--text-main);
            border: none;
            border-radius: 999px;
            padding: 17px 56px 17px 54px;
            font-family: inherit;
            font-size: 1.02rem;
            font-weight: 400;
            letter-spacing: 0.01em;
            outline: none;
            z-index: 2;
        }

        input[type="text"]::placeholder {
            color: var(--text-muted);
            opacity: 0.78;
        }

        .kbd-badge {
            position: absolute;
            right: 18px;
            z-index: 2;
            font-size: 0.74rem;
            font-weight: 600;
            color: var(--text-muted);
            background: rgba(128, 128, 128, 0.1);
            border: 1px solid var(--glass-border);
            box-shadow: inset 0 1px 0 var(--glass-specular);
            border-radius: 8px;
            padding: 3px 8px;
            pointer-events: none;
            transition: opacity 0.2s ease, transform 0.2s ease;
        }

        .search-wrapper:focus-within .kbd-badge {
            opacity: 0;
            transform: scale(0.85);
        }

        /* Kısayol Kapsülleri */
        .bookmarks-grid {
            display: flex;
            flex-wrap: wrap;
            gap: 12px;
            justify-content: center;
            max-width: 660px;
            margin-top: 28px;
        }

        .bookmark-tile {
            position: relative;
            /* Arama kutusuyla aynı okunabilirlik düzeltmesi: cam
               highlight'in altına opak dolgu + güçlü blur. */
            background: var(--glass-surface), var(--surface-fill);
            border: 1px solid var(--glass-border);
            padding: 8px 16px 8px 9px;
            border-radius: 999px;
            color: var(--text-main);
            text-decoration: none;
            font-size: 0.88rem;
            font-weight: 500;
            letter-spacing: 0.01em;
            display: flex;
            align-items: center;
            gap: 10px;
            outline: none;
            backdrop-filter: blur(24px) saturate(165%);
            -webkit-backdrop-filter: blur(24px) saturate(165%);
            box-shadow:
                inset 0 1px 1px 0 var(--glass-specular),
                inset 0 -1px 1px 0 var(--glass-inner-shadow),
                0 8px 20px -6px rgba(0, 0, 0, 0.38);
            transition:
                transform 0.22s cubic-bezier(0.16, 1, 0.3, 1),
                background 0.2s ease,
                border-color 0.2s ease,
                box-shadow 0.22s ease;
            overflow: hidden;
        }

        .bookmark-tile::before {
            content: "";
            position: absolute;
            inset: 0;
            background: radial-gradient(
                75px circle at var(--el-mx, 50%) var(--el-my, 50%),
                rgba(255, 255, 255, 0.075),
                transparent 75%
            );
            opacity: 0;
            transition: opacity 0.25s ease;
            pointer-events: none;
        }

        .bookmark-tile:hover {
            background: var(--glass-surface-hover), var(--surface-fill);
            border-color: rgba(255, 255, 255, 0.24);
            transform: translateY(-2.5px);
            box-shadow:
                inset 0 1px 1px 0 var(--glass-specular),
                inset 0 -1px 1px 0 var(--glass-inner-shadow),
                0 12px 24px -6px rgba(0, 0, 0, 0.48),
                0 0 14px -4px var(--accent-glow);
        }

        .bookmark-tile:hover::before {
            opacity: 1;
        }

        .bookmark-tile:active {
            transform: translateY(-1px) scale(0.99);
        }

        .bookmark-icon-wrap {
            width: 28px;
            height: 28px;
            border-radius: 50%;
            flex-shrink: 0;
            overflow: hidden;
            background: rgba(255, 255, 255, 0.07);
            border: 1px solid rgba(255, 255, 255, 0.12);
            box-shadow: inset 0 1px 1px rgba(255, 255, 255, 0.16);
            display: flex;
            align-items: center;
            justify-content: center;
            position: relative;
            z-index: 1;
        }

        .bookmark-icon {
            width: 16px;
            height: 16px;
            object-fit: contain;
        }

        .bookmark-label {
            position: relative;
            z-index: 1;
        }

        .bookmark-fallback {
            width: 100%;
            height: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 12px;
            font-weight: 700;
            color: #ffffff;
            user-select: none;
        }

        .add-tile {
            /* Arka plan .bookmark-tile'dan miras kalır (HTML:
               class="bookmark-tile add-tile") — ayrıca background
               tanımlamak opak dolguyu düşürüyordu. */
            border: 1px dashed var(--glass-border);
            color: var(--text-muted);
            cursor: pointer;
            font-weight: 600;
            padding: 9px 20px;
        }

        .add-tile:hover {
            color: var(--text-main);
            border-style: solid;
            border-color: rgba(255, 255, 255, 0.24);
        }

        /* Aksiyon İkonları (Pop-up bug'ını önlemek için :focus-within kaldırıldı, SVG ikonlar eklendi) */
        .tile-actions {
            display: none;
            align-items: center;
            gap: 2px;
            margin-left: 2px;
            position: relative;
            z-index: 2;
        }

        .bookmark-tile:hover .tile-actions,
        .bookmark-tile:focus-visible .tile-actions {
            display: inline-flex;
        }

        .del-btn, .edit-btn {
            background: transparent;
            border: none;
            color: var(--text-muted);
            cursor: pointer;
            padding: 0;
            width: 22px;
            height: 22px;
            border-radius: 50%;
            flex-shrink: 0;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            outline: none;
            transition: color 0.15s ease, background-color 0.15s ease, transform 0.15s ease;
        }

        .del-btn svg, .edit-btn svg {
            width: 13px;
            height: 13px;
            fill: none;
            stroke: currentColor;
            stroke-width: 2;
            stroke-linecap: round;
            stroke-linejoin: round;
            pointer-events: none;
        }

        .del-btn:hover {
            color: #ff5555;
            background: rgba(255, 85, 85, 0.18);
            transform: scale(1.08);
        }

        .edit-btn:hover {
            color: var(--accent-color);
            background: rgba(255, 255, 255, 0.14);
            transform: scale(1.08);
        }

        body, .logo-container, .brand-title, .bookmark-tile, .bookmark-tile * {
            -webkit-user-select: none;
            user-select: none;
        }
        input[type="text"] { -webkit-user-select: text; user-select: text; }
        img, a, .del-btn, .edit-btn, .brand-title, .bookmark-icon-wrap, .bookmark-fallback {
            -webkit-user-drag: none;
        }
        .logo-container img, .bookmark-icon { pointer-events: none; }
    </style>
    <script>
        function clearTileFocus() {
            if (document.activeElement && document.activeElement !== document.getElementById('searchInput')) {
                try { document.activeElement.blur(); } catch (e) {}
            }
        }

        function handleSearch(event) {
            event.preventDefault();
            var query = document.getElementById('searchInput').value.trim();
            if (!query) return;
            var lower = query.toLowerCase();
            if (lower.indexOf('javascript:') === 0 || lower.indexOf('data:') === 0 || lower.indexOf('vbscript:') === 0) return;
            if (query.includes('://')) window.location.href = query;
            else if (query.includes('.') && !query.includes(' ')) window.location.href = 'https://' + query;
            else window.location.href = 'SEARCH_URL_PREFIX_PLACEHOLDER' + encodeURIComponent(query);
        }

        function addBookmark() {
            clearTileFocus();
            console.log("gemaction:request_add_bookmark");
        }

        function removeBookmark(e, url) {
            if (e) {
                e.preventDefault();
                e.stopPropagation();
            }
            clearTileFocus();
            console.log("gemaction:request_remove_bookmark " + encodeURIComponent(url));
        }

        function editBookmark(e, url) {
            if (e) {
                e.preventDefault();
                e.stopPropagation();
            }
            clearTileFocus();
            console.log("gemaction:request_edit_bookmark " + encodeURIComponent(url));
        }

        /* Pop-up açılıp kapandığında odak takılmasını sıfırla */
        window.addEventListener('blur', clearTileFocus);
        document.addEventListener('visibilitychange', clearTileFocus);

        document.addEventListener('dragstart', function (e) {
            if (!e.target || e.target.tagName !== 'INPUT') e.preventDefault();
        });

        /* Sıfır-Reflow & rAF Kilitli Ultra Hafif Fare Takip Sistemi */
        (function () {
            var cachedItems = [];
            var cursorOrb = null;
            var rafPending = false;
            var mouseX = 0;
            var mouseY = 0;

            function cacheGeometry() {
                cursorOrb = document.querySelector('.orb-cursor');
                var nodes = document.querySelectorAll('.search-wrapper, .bookmark-tile');
                cachedItems = [];
                for (var i = 0; i < nodes.length; i++) {
                    var r = nodes[i].getBoundingClientRect();
                    cachedItems.push({
                        el: nodes[i],
                        left: r.left,
                        top: r.top
                    });
                }
            }

            function updateSpotlight() {
                rafPending = false;
                if (document.hidden) return;

                if (cursorOrb) {
                    cursorOrb.style.transform = 'translate3d(' + mouseX + 'px, ' + mouseY + 'px, 0)';
                }

                for (var i = 0; i < cachedItems.length; i++) {
                    var item = cachedItems[i];
                    item.el.style.setProperty('--el-mx', (mouseX - item.left) + 'px');
                    item.el.style.setProperty('--el-my', (mouseY - item.top) + 'px');
                }
            }

            window.addEventListener('DOMContentLoaded', function () {
                setTimeout(cacheGeometry, 500);
                cacheGeometry();
            });

            window.addEventListener('resize', cacheGeometry, { passive: true });

            document.addEventListener('mouseover', function (e) {
                if (e.target && e.target.closest && e.target.closest('.bookmark-tile')) {
                    cacheGeometry();
                }
            }, { passive: true });

            document.addEventListener('mousemove', function (e) {
                if (document.hidden) return;
                mouseX = e.clientX;
                mouseY = e.clientY;
                if (!rafPending) {
                    rafPending = true;
                    requestAnimationFrame(updateSpotlight);
                }
            }, { passive: true });
        })();

        /* '/' Tuşu ile Hızlı Arama Odaklama */
        document.addEventListener('keydown', function (e) {
            var input = document.getElementById('searchInput');
            if (!input) return;
            if (e.key === '/' && document.activeElement !== input) {
                e.preventDefault();
                input.focus();
                input.select();
            } else if (e.key === 'Escape' && document.activeElement === input) {
                input.blur();
            }
        });

        function gemFaviconFallback(img) {
            var wrap = img.parentElement;
            var name = wrap.getAttribute('data-name') || '?';
            var colors = ['#3daee9', '#6366f1', '#1f6fa5', '#0ea5e9', '#3b82f6', '#8b5cf6'];
            var sum = 0;
            for (var i = 0; i < name.length; i++) sum += name.charCodeAt(i);
            var color = colors[sum % colors.length];
            img.remove();
            var fb = document.createElement('div');
            fb.className = 'bookmark-fallback';
            fb.style.backgroundColor = color;
            fb.textContent = name.charAt(0).toUpperCase();
            wrap.appendChild(fb);
        }
    </script>
</head>
<body>
    <div class="ambient-stage">
        <div class="ambient-grid"></div>
        <div class="orb-cursor"></div>
    </div>

    <main class="main-stage">
        <div class="logo-container">
            <div class="logo-pedestal">
                <img src="LOGO_URL_PLACEHOLDER" alt="GEM Logo" style="display: LOGO_DISPLAY_PLACEHOLDER;">
            </div>
            <div class="brand-title">GEM BROWSER</div>
        </div>

        <div class="search-container">
            <form onsubmit="handleSearch(event)">
                <div class="search-wrapper">
                    <div class="search-inner">
                        <svg class="search-icon" viewBox="0 0 24 24"><path d="M15.5 14h-.79l-.28-.27C15.41 12.59 16 11.11 16 9.5 16 5.91 13.09 3 9.5 3S3 5.91 3 9.5 5.91 16 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z"/></svg>
                        <input type="text" id="searchInput" placeholder="SEARCH_PLACEHOLDER" autofocus autocomplete="off">
                        <span class="kbd-badge">/</span>
                    </div>
                </div>
            </form>

            <div class="bookmarks-grid">
                BOOKMARKS_HTML_PLACEHOLDER
                <button class="bookmark-tile add-tile" onclick="addBookmark()">
                    <span class="bookmark-label">ADD_BTN_PLACEHOLDER</span>
                </button>
            </div>
        </div>
    </main>
</body>
</html>
"""


def get_new_tab_url(theme="dark", lang="tr", accent_color=None, background_image=None,
                    search_engine="brave", custom_search_url="") -> str:
    """Yeni sekme sayfasını üretip file:// URL'sini döndürür."""
    bookmarks = load_bookmarks()

    accent = accent_color if gem_theme._is_valid_hex_color(accent_color or "") else gem_theme.default_accent_for_theme(theme)

    custom = (custom_search_url or "").strip()
    if custom and "{q}" in custom:
        search_prefix = custom.split("{q}", 1)[0]
    else:
        search_prefix = build_search_url("", search_engine, custom)
    search_prefix_js = (search_prefix.replace("\\", "\\\\")
                                    .replace("'", "\\'")
                                    .replace("\r", "")
                                    .replace("\n", "\\n")
                                    .replace("</", "<\\/"))

    bg_url = ""
    if background_image and os.path.exists(background_image):
        bg_path = os.path.abspath(background_image).replace("\\", "/")
        if not bg_path.startswith('/'):
            bg_path = '/' + bg_path
        bg_url = f"file://{quote(bg_path)}"

    bg_hash = hashlib.md5(bg_url.encode("utf-8")).hexdigest()[:10]
    engine_part = f"{search_engine}_{hashlib.md5(custom.encode('utf-8')).hexdigest()[:8] if custom else ''}"
    bm_digest = hashlib.md5(
        json.dumps(bookmarks, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:10]
    cache_key = f"{theme}_{lang}_{bm_digest}_{accent.lstrip('#')}_{bg_hash}_{engine_part}_v7_fix_edit"

    try:
        current_name = f"gem_browser_new_tab_{cache_key}.html"
        for old_file in glob.glob(os.path.join(_temp_dir(), "gem_browser_new_tab_*.html")):
            if os.path.basename(old_file) == current_name:
                continue
            if _new_tab_file_in_use(old_file):
                continue
            try:
                os.remove(old_file)
            except OSError:
                pass
    except OSError:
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
                        pass
    except OSError:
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

    file_path = os.path.join(_temp_dir(), f"gem_browser_new_tab_{cache_key}.html")

    final_html = NEW_TAB_HTML.replace("LOGO_URL_PLACEHOLDER", logo_url)
    final_html = final_html.replace("LOGO_DISPLAY_PLACEHOLDER", logo_display)

    final_html = final_html.replace("ACCENT_COLOR_PLACEHOLDER", accent)
    final_html = final_html.replace("ACCENT_GLOW_PLACEHOLDER", gem_theme.to_rgba(accent, 0.11))
    final_html = final_html.replace("ACCENT_SOFT_PLACEHOLDER", gem_theme.to_rgba(accent, 0.055))
    final_html = final_html.replace("ACCENT_WHISPER_PLACEHOLDER", gem_theme.to_rgba(accent, 0.02))

    if bg_url:
        body_background = (
            f"radial-gradient(circle at center, rgba(0, 0, 0, 0.25) 0%, rgba(0, 0, 0, 0.65) 100%), "
            f"url('{bg_url}')"
        )
        stage_display = "none"
    else:
        body_background = "radial-gradient(ellipse 95% 80% at 50% 38%, var(--bg-base) 0%, var(--bg-deep) 100%)"
        stage_display = "block"

    final_html = final_html.replace("BODY_BACKGROUND_PLACEHOLDER", body_background)
    final_html = final_html.replace("STAGE_DISPLAY_PLACEHOLDER", stage_display)

    placeholder = "Web'de arayın veya bir URL girin..." if lang == "tr" else "Search the web or enter a URL..."
    title = "Yeni Sekme" if lang == "tr" else "New Tab"
    add_btn_text = "+ Ekle" if lang == "tr" else "+ Add"

    final_html = final_html.replace("SEARCH_PLACEHOLDER", placeholder)
    final_html = final_html.replace("SEARCH_URL_PREFIX_PLACEHOLDER", search_prefix_js)
    final_html = final_html.replace("NEW_TAB_TITLE", title)
    final_html = final_html.replace("ADD_BTN_PLACEHOLDER", add_btn_text)

    def _esc(s):
        return (s or "").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")

    def _js_str(s):
        return (s or "").replace("\\", "\\\\").replace("'", "\\'").replace("\r", "").replace("\n", "\\n")

    bm_html = ""
    edit_hint = "Favoriyi düzenle" if lang == "tr" else "Edit bookmark"
    delete_hint = "Favoriyi sil" if lang == "tr" else "Delete bookmark"

    edit_svg = (
        '<svg viewBox="0 0 24 24">'
        '<path d="M12 20h9"/>'
        '<path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/>'
        '</svg>'
    )
    del_svg = (
        '<svg viewBox="0 0 24 24">'
        '<line x1="18" y1="6" x2="6" y2="18"/>'
        '<line x1="6" y1="6" x2="18" y2="18"/>'
        '</svg>'
    )

    for bm in bookmarks:
        parsed_url = urlparse(bm["url"])
        domain = parsed_url.netloc
        if not domain:
            domain = bm["url"].replace('https://', '').replace('http://', '').split('/')[0]

        icon_url = f"https://icons.duckduckgo.com/ip3/{quote(domain, safe='')}.ico"
        safe_name = _esc(bm.get("name") or bm["url"])
        safe_href = _esc(bm["url"])
        safe_js_url = _esc(_js_str(bm["url"]))

        bm_html += (
            f'<a href="{safe_href}" class="bookmark-tile" onmouseleave="this.blur()">'
            f'<span class="bookmark-icon-wrap" data-name="{safe_name}">'
            f'<img src="{icon_url}" class="bookmark-icon" alt="" onerror="gemFaviconFallback(this)">'
            f'</span>'
            f'<span class="bookmark-label">{safe_name}</span>'
            f'<span class="tile-actions">'
            f'<span class="edit-btn" role="button" tabindex="-1" title="{_esc(edit_hint)}" '
            f'onmousedown="event.preventDefault()" '
            f'onclick="editBookmark(event, \'{safe_js_url}\')">{edit_svg}</span>'
            f'<span class="del-btn" role="button" tabindex="-1" title="{_esc(delete_hint)}" '
            f'onmousedown="event.preventDefault()" '
            f'onclick="removeBookmark(event, \'{safe_js_url}\')">{del_svg}</span>'
            f'</span>'
            f'</a>'
        )

    final_html = final_html.replace("BOOKMARKS_HTML_PLACEHOLDER", bm_html)

    if theme == "light":
        final_html = final_html.replace("BG_BASE_PLACEHOLDER", "#f8fafc").replace("BG_DEEP_PLACEHOLDER", "#e2e8f0")
        final_html = final_html.replace("TEXT_MAIN_PLACEHOLDER", "#0f172a").replace("TEXT_MUTED_PLACEHOLDER", "#64748b")
        final_html = final_html.replace(
            "GLASS_SURFACE_PLACEHOLDER",
            "linear-gradient(135deg, rgba(255, 255, 255, 0.72) 0%, rgba(255, 255, 255, 0.44) 50%, rgba(255, 255, 255, 0.58) 100%)"
        )
        final_html = final_html.replace(
            "GLASS_SURFACE_HOVER_PLACEHOLDER",
            "linear-gradient(135deg, rgba(255, 255, 255, 0.85) 0%, rgba(255, 255, 255, 0.6) 100%)"
        )
        final_html = final_html.replace("GLASS_BORDER_PLACEHOLDER", "rgba(15, 23, 42, 0.09)")
        final_html = final_html.replace("SURFACE_FILL_PLACEHOLDER", "rgba(255, 255, 255, 0.62)")
        final_html = final_html.replace("GLASS_SPECULAR_PLACEHOLDER", "rgba(255, 255, 255, 0.85)")
        final_html = final_html.replace("GLASS_INNER_SHADOW_PLACEHOLDER", "rgba(15, 23, 42, 0.04)")
        final_html = final_html.replace("GRID_COLOR_PLACEHOLDER", "rgba(15, 23, 42, 0.035)")
        final_html = final_html.replace("ORB_SECONDARY_PLACEHOLDER", "rgba(56, 189, 248, 0.08)")
        final_html = final_html.replace("SHADOW_AMBIENT_PLACEHOLDER", "0 14px 32px -10px rgba(15, 23, 42, 0.1)")
    else:
        final_html = final_html.replace("BG_BASE_PLACEHOLDER", "#15161e").replace("BG_DEEP_PLACEHOLDER", "#090a0e")
        final_html = final_html.replace("TEXT_MAIN_PLACEHOLDER", "#f8fafc").replace("TEXT_MUTED_PLACEHOLDER", "#8b92a2")
        final_html = final_html.replace(
            "GLASS_SURFACE_PLACEHOLDER",
            "linear-gradient(135deg, rgba(255, 255, 255, 0.085) 0%, rgba(255, 255, 255, 0.025) 48%, rgba(255, 255, 255, 0.055) 100%)"
        )
        final_html = final_html.replace(
            "GLASS_SURFACE_HOVER_PLACEHOLDER",
            "linear-gradient(135deg, rgba(255, 255, 255, 0.13) 0%, rgba(255, 255, 255, 0.045) 50%, rgba(255, 255, 255, 0.085) 100%)"
        )
        final_html = final_html.replace("GLASS_BORDER_PLACEHOLDER", "rgba(255, 255, 255, 0.11)")
        final_html = final_html.replace("SURFACE_FILL_PLACEHOLDER", "rgba(9, 10, 14, 0.55)")
        final_html = final_html.replace("GLASS_SPECULAR_PLACEHOLDER", "rgba(255, 255, 255, 0.28)")
        final_html = final_html.replace("GLASS_INNER_SHADOW_PLACEHOLDER", "rgba(255, 255, 255, 0.04)")
        final_html = final_html.replace("GRID_COLOR_PLACEHOLDER", "rgba(255, 255, 255, 0.024)")
        final_html = final_html.replace("ORB_SECONDARY_PLACEHOLDER", "rgba(99, 102, 241, 0.07)")
        final_html = final_html.replace("SHADOW_AMBIENT_PLACEHOLDER", "0 16px 34px -8px rgba(0, 0, 0, 0.55)")

    try:
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(final_html)
    except OSError:
        return "about:blank"

    return f"file://{quote(file_path.replace(os.sep, '/'))}"
