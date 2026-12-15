"""Ekran/pencere paylaşımı seçicisi (getDisplayMedia: Meet, Discord, Zoom web).

İKİ YOL VAR. X11'de Qt'nin `desktopMediaRequested` sinyali kullanılır
(choose_source). Wayland'de bu sinyal KULLANILAMAZ: Qt daha sinyali
yayınlamadan ekran ve pencere listesi için masaüstünün seçicisini iki kez,
yakalama başlarken bir kez daha açıyor (ölçüldü: KDE'de üç pencere). Orada
PORTAL_JS getDisplayMedia'nın yerine geçer ve kaynağı kimliğiyle ister;
masaüstü ekranları ve pencereleri tek pencerede, bir kez sorar. Onay o
penceredir, ayrıca kendi kartımız gösterilmez (bkz. portal_capture.py).

GÜVENLİK: ScreenCaptureEnabled açıkken her site aynı kimlikli isteği sormadan
yapabilir. Bu yüzden yalnız onaylanan istek süresince açılır (allow_capture).
"""

import json
import secrets

from PyQt6.QtWidgets import QListWidget, QListWidgetItem
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWebEngineCore import QWebEngineSettings

from gem_browser import portal_capture
from gem_browser.i18n import t as _t
from gem_browser.modern_popup import ModernPopup, _popup_accent, _popup_theme
from gem_browser.paths import log

PROMPT_PREFIX = "gem-screen-share:"
# Wayland'de istek prompt() döndükten SONRA gelir, pay gerekir. Bu sürede gelen
# başka bir isteği de masaüstünün kendi penceresi sorar.
_PORTAL_ALLOW_MS = 1000
_RESULT_EVENT = "gem-screen-share-result"
_portal = None
_CAPTURE = QWebEngineSettings.WebAttribute.ScreenCaptureEnabled

# prompt() eşzamanlıdır ve isteyen kaynağı Python'a Chromium bildirir. Sayfa bu
# kanalı kendisi de çağırabilir; sonuç aynı sorudur, yetki kazandırmaz.
# Başka kaynaklı alt çerçevelerde Chromium prompt()'u engeller; onlarda
# Qt'nin kendi yolu kalır.
PORTAL_JS = r"""
(() => {
  try { void window.top.location.href; } catch (e) { return; }
  const proto = window.MediaDevices && MediaDevices.prototype;
  if (!proto || !proto.getDisplayMedia) { return; }
  const ask = window.prompt.bind(window), getUserMedia = proto.getUserMedia;
  proto.getDisplayMedia = async function getDisplayMedia(options) {
    if (options && options.video === false) { throw new TypeError('video must be requested'); }
    if (!navigator.userActivation.isActive) {
      throw new DOMException('getDisplayMedia() requires a user gesture.', 'InvalidStateError');
    }
    const [id, wait] = ask('__PREFIX__')?.split('|') ?? [];
    if (!id) { throw new DOMException('Permission denied', 'NotAllowedError'); }
    const top = window.top;
    let onResult;
    const result = new Promise(resolve => {
      onResult = e => { if (e.detail?.id === id) { resolve(e.detail.shared); } };
      if (wait) { top.addEventListener('__EVENT__', onResult); } else { resolve(true); }
    });
    try {
      const stream = await getUserMedia.call(this, { video: { mandatory: {
        chromeMediaSource: 'desktop', chromeMediaSourceId: id } } });
      if (await result) { return stream; }
      stream.getTracks().forEach(track => track.stop());
      throw new DOMException('Permission denied', 'NotAllowedError');
    } finally { top.removeEventListener('__EVENT__', onResult); }
  };
})();
""".replace("__PREFIX__", PROMPT_PREFIX).replace("__EVENT__", _RESULT_EVENT)


def uses_portal() -> bool:
    return QGuiApplication.platformName().startswith("wayland")


def allow_capture(page, duration_ms: int = 0) -> None:
    """Onaylanan isteğin denetimden geçmesi için kısa süreliğine aç.

    Qt'nin yolunda denetim seçim çağrısının içinde yapılır, 0 yeter; uzatmak
    siteye seçilmemiş bir ekranı da sormadan alma fırsatı verir (ölçüldü)."""
    page.settings().setAttribute(_CAPTURE, True)

    def revoke():
        try:
            page.settings().resetAttribute(_CAPTURE)
        except RuntimeError:
            log.debug("sayfa paylaşım başlarken kapandı", exc_info=True)
    QTimer.singleShot(duration_ms, revoke)


def ask_desktop(page) -> str:
    """Wayland: masaüstünün seçicisini tek pencerede açtırmaya hazırlanır.

    PORTAL_JS'in beklediği yanıtı döner: "kimlik" ya da, sonucu ayrıca
    bildirilecekse, "kimlik|wait". Boş: paylaşım yapılamaz."""
    global _portal
    types = portal_capture.available_types()
    if not types:
        return ""
    # Sayı her seferinde farklı: aynı kimlik, önceki seçimi sormadan
    # yeniden kullandırabilir.
    source = "screen:%d:0" % (secrets.randbelow(2**30) + 1)

    def report(shared):
        try:
            page.runJavaScript(
                "window.dispatchEvent(new CustomEvent('%s', {detail: %s}))"
                % (_RESULT_EVENT, json.dumps({"id": source, "shared": shared})))
        except RuntimeError:
            log.debug("sayfa seçim sürerken kapandı", exc_info=True)
    if _portal is None:
        _portal = portal_capture.PortalCapture()
    waits = _portal.request(types, report)
    allow_capture(page, _PORTAL_ALLOW_MS)
    return source + ("|wait" if waits else "")


def choose_source(request, window, host: str, lang: str):
    """Kullanıcıya sorar; seçimi siteye ileten işlevi döner (None: iptal).

    Seçim burada UYGULANMAZ: Qt izin sinyalini seçim çağrısının içinden
    yayınlar, çağıran onu karşılamaya önceden hazırlanmalıdır. Senkron
    çalışır; istek nesnesi yalnız sinyal yuvası süresince geçerlidir."""
    portal = uses_portal()                # Qt'nin listesinde yalnız tür vardır
    sources = QListWidget()
    sources.setMinimumHeight(180)
    sources.setStyleSheet("QListWidget { outline: 0; }")
    for model, select, label in (
            (request.screensModel(), request.selectScreen, "share.screen"),
            (request.windowsModel(), request.selectWindow, "share.window")):
        for row in range(model.rowCount()):
            index = model.index(row, 0)
            if select == request.selectScreen:
                # Qt'nin adı İngilizce ("Entire screen"); sıra numarası yeterli.
                text = _t(label, lang) + (" %d" % (row + 1) if model.rowCount() > 1 else "")
            elif portal:
                text = _t(label, lang)
            else:
                text = "%s: %s" % (_t(label, lang), model.data(index) or "—")
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (select, index))
            sources.addItem(item)
    if sources.count() == 0:
        request.cancel()
        return None
    sources.setCurrentRow(0)
    dialog = ModernPopup(
        window, _t("share.title", lang), _t("share.message", lang, host=host),
        [(_t("tab_widgets.cancel", lang), "secondary"), (_t("share.start", lang), "primary")],
        icon_glyph="🖥️", theme=_popup_theme(window), accent=_popup_accent(window),
        extra_widget=sources, width=460)
    sources.itemDoubleClicked.connect(lambda _item: dialog.accept())
    if not dialog.exec() or sources.currentItem() is None:
        request.cancel()
        return None
    select, index = sources.currentItem().data(Qt.ItemDataRole.UserRole)
    return lambda: select(index)
