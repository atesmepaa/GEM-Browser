"""
Medya yetenekleri ve DRM teşhisi.

DRM oynatmada iki BAĞIMSIZ koşul aynı anda sağlanmalıdır:

  1. `com.widevine.alpha` anahtar sistemine erişim — bu, sistemde
     okunabilir bir `libwidevinecdm.so` bulunmasına ve Chromium'a
     `--widevine-path` ile bildirilmesine bağlıdır
     (bkz. gem_browser/widevine.py).
  2. **H.264 / AAC codec desteği.** DRM yayınları (Netflix, Disney+,
     Amazon, Spotify video) bu proprietary codec'leri kullanır. Qt
     WebEngine'in AÇIK KAYNAK derlemesinde bu decoder'lar YOKTUR ve
     H.264 olmadan şifreli akış ne çözülür ne de oynatılır.

Bu modül ikisini de ölçer ve nedenini açıkça bildirir. Amaç: kullanıcı
"DRM çalışmıyor" yerine "şu eksik" bilgisini görsün.

Ölçüm `about:blank` üzerinde yapılır — canPlayType güvenli bağlam
gerektirmez ve sayfa yüklemesi gerektirmediği için ~ms sürer.
`requestMediaKeySystemAccess` ise güvenli bağlam ister; bu yüzden
EME'nin canlı testi için ayrıca bir https/localhost sayfası gerekir ve
burada YAPILMAZ. CDM'nin varlığı dosya sisteminden kesin bilinir.
"""

import json
import os

from gem_browser.paths import log  # noqa: E402

_CACHED = None

# Chromium'un destekleyebileceği codec iddiaları.
_CODECS = (
    ("h264", 'video/mp4; codecs="avc1.42E01E"', "H.264"),
    ("aac", 'audio/mp4; codecs="mp4a.40.2"', "AAC"),
    ("vp9", 'video/webm; codecs="vp9"', "VP9"),
    ("av1", 'video/mp4; codecs="av01.0.05M.08"', "AV1"),
    ("opus", 'audio/webm; codecs="opus"', "Opus"),
)


def _codec_probe_js():
    cases = [{"name": name, "ct": ct} for name, ct, _label in _CODECS]
    return (
        "(function(){var v=document.createElement('video');"
        "var c=%s;var o={};"
        "for(var i=0;i<c.length;i++){o[c[i].name]=v.canPlayType(c[i].ct);}"
        "o.eme=(typeof navigator.requestMediaKeySystemAccess);"
        "o.secure=window.isSecureContext;"
        "return JSON.stringify(o);})()" % json.dumps(cases)
    )


def probe(force: bool = False, win=None):
    """{codecs, eme, cdm, drm_ready, error} sözlüğü döndürür.

    Codec sorgusu GERÇEK bir sekme üzerinde yapılır: `QWebEnginePage()`
    tek başına oluşturulduğunda sayfa yüklemesi tetiklenmiyor. Uygulamanın
    kendi BrowserTab altyapısı (zaten çalışan yol) kullanılır; sekme
    sorgudan hemen sonra kapatılır.

    Başarısız olursa istisna YUTULMAZ; `error` alanı dolu döner, böylece
    ayarlar sayfası "bilinemedi" diyebilir.
    """
    global _CACHED
    if _CACHED is not None and not force:
        return _CACHED

    from gem_browser import widevine

    cdm = widevine.resolve_cdm()
    result = {
        "codecs": {},
        "eme": None,
        "secure": None,
        "cdm_found": cdm.found,
        "cdm_path": cdm.path or "",
        "cdm_source": cdm.source or "",
        "cdm_rejected": ["%s: %s" % (d, why) for d, why in (cdm.rejected or [])[:4]],
        "error": "",
    }

    try:
        import time

        from PyQt6.QtCore import QCoreApplication, QUrl
        from gem_browser.browser_tab import BrowserTab

        if win is None:
            raise RuntimeError("pencere yok, codec sorgusu yapilamadi")

        tab = win.add_new_tab(QUrl("about:blank"), switch_to=False)
        box = {}

        def _ask():
            tab.web_page.runJavaScript(_codec_probe_js(),
                                      lambda v: box.__setitem__("v", v))

        tab.web_page.loadFinished.connect(lambda ok: _ask())

        t0 = time.time()
        while "v" not in box and time.time() - t0 < 12:
            QCoreApplication.processEvents()
            time.sleep(0.02)

        if "v" in box and isinstance(box["v"], str):
            data = json.loads(box["v"])
            result["codecs"] = {k: data.get(k, "") for k, _c, _l in _CODECS}
            result["eme"] = data.get("eme") == "function"
            result["secure"] = data.get("secure")
        else:
            result["error"] = "codec sorgusu yanit vermedi"

        try:
            idx = win.tab_widget.indexOf(tab)
            if idx != -1:
                win.close_tab(idx)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass
    except Exception as exc:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        result["error"] = str(exc)

    result["h264"] = bool(result["codecs"].get("h264"))
    result["aac"] = bool(result["codecs"].get("aac"))
    # DRM'in çalışması için ikisi de gerekir.
    result["drm_ready"] = bool(result["cdm_found"] and result["h264"] and result["aac"])

    _CACHED = result
    return result


def status_text(info, lang="tr"):
    """Tek satırlık insan-okunur durum."""
    tr = lang == "tr"
    if info.get("error") and not info.get("codecs"):
        return ("DRM durumu bilinemedi: %s" % info["error"]) if tr else \
               ("DRM status unavailable: %s" % info["error"])
    if info.get("drm_ready"):
        return ("DRM hazır — Widevine CDM bulundu ve H.264/AAC destekleniyor."
                if tr else
                "DRM ready - Widevine CDM found and H.264/AAC supported.")
    problems = []
    if not info.get("cdm_found"):
        problems.append("Widevine CDM bulunamadı" if tr else "Widevine CDM not found")
    if not info.get("h264"):
        problems.append("H.264 yok" if tr else "H.264 missing")
    if not info.get("aac"):
        problems.append("AAC yok" if tr else "AAC missing")
    joined = ", ".join(problems)
    if not tr:
        joined = joined.replace("H.264 yok", "H.264 missing").replace("AAC yok", "AAC missing")
    return ("DRM çalışmaz — %s" % joined) if tr else ("DRM unavailable - %s" % joined)


def detail_text(info, lang="tr"):
    """Uzun açıklama: eksik olan şeyin sebebi ne."""
    tr = lang == "tr"
    lines = []
    if info.get("cdm_found"):
        lines.append("CDM: %s" % (info.get("cdm_path") or "?"))
    else:
        lines.append("CDM: bulunamadı")
    for d in info.get("cdm_rejected") or []:
        lines.append("  reddedildi → %s" % d)
    lines.append("H.264: %s | AAC: %s" % ("var" if info.get("h264") else "YOK",
                                          "var" if info.get("aac") else "YOK"))
    if not info.get("h264") or not info.get("aac"):
        lines.append(
            "Bu Qt WebEngine derlemesi proprietary codec içermiyor. DRM "
            "içerik (Netflix/Disney+/Amazon/Spotify) H.264+AAC gerektirdiği "
            "için oynatılamaz; PyPI PyQt6 tekerleği yerine dağıtımın "
            "codec destekli qt6-webengine paketi kullanılmalı."
            if tr else
            "This Qt WebEngine build has no proprietary codecs. DRM content "
            "(Netflix/Disney+/Amazon/Spotify) requires H.264+AAC; use the "
            "distro's codec-enabled qt6-webengine instead of the PyPI "
            "PyQt6 wheel.")
    return "\n".join(lines)