"""
Site izin istekleri (kamera, mikrofon, konum, bildirim...) için Chrome
tarzı kompakt flyout kart.

MİMARİ NOT: Bu kart bir QDialog DEĞİL, ana pencerenin içine yerleşen bir
child overlay widget'tır. Neden: Wayland'da (KDE/GNOME varsayılı) uygulamalar
kendi top-level pencerelerini EKRAN ÜZERİNDE KONUMLANDIRAMAZ — QDialog
yaklaşımı pencere yöneticisi tarafından ortalanıyordu. Child overlay ise
ana pencere koordinatlarında piksel piksel yerleştirilir; X11/Wayland
farkı gözetmez.

Konum: adres çubuğunun hemen altı, sol kilit simgesinin hizası (Chrome
izin baloncuğu gibi). Dikey modda sekme çubuğu gizliyken pencere köşesine
düşer. Birden çok istek modern_popup'taki merkezî yığın tarafından
aşağı doğru sıralanır.

Davranış: NON-MODAL ve bloklamaz — kart yalnızca kendi dikdörtgeni
üzerindeki tıklamaları alır; sayfada gezinme/tıklama/yazma kesilmez.
Sekme başka bir origin'e gezinirse bekleyen kartlar otomatik reddedilir
(bkz. browser_tab._dismiss_stale_permission_popups).
"""

from PyQt6.QtWidgets import QCheckBox
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWebEngineCore import QWebEnginePage

from gem_browser.i18n import t as _t  # noqa: E402
from gem_browser.modern_popup import (
    OverlayPopup, _popup_theme, _popup_accent,
)

_FEATURE_LABELS = {
    QWebEnginePage.Feature.Geolocation: {
        "tr": "konumunuzu kullanmak istiyor",
        "en": "wants to use your location",
    },
    QWebEnginePage.Feature.MediaAudioCapture: {
        "tr": "mikrofonunuzu kullanmak istiyor",
        "en": "wants to use your microphone",
    },
    QWebEnginePage.Feature.MediaVideoCapture: {
        "tr": "kameranızı kullanmak istiyor",
        "en": "wants to use your camera",
    },
    QWebEnginePage.Feature.MediaAudioVideoCapture: {
        "tr": "kamera ve mikrofonunuzu kullanmak istiyor",
        "en": "wants to use your camera and microphone",
    },
    QWebEnginePage.Feature.Notifications: {
        "tr": "bildirim göndermek istiyor",
        "en": "wants to send notifications",
    },
    QWebEnginePage.Feature.MouseLock: {
        "tr": "fare imlecinizi kilitlemek istiyor",
        "en": "wants to lock your mouse cursor",
    },
    QWebEnginePage.Feature.DesktopVideoCapture: {
        "tr": "ekranınızı paylaşmak istiyor",
        "en": "wants to capture your screen",
    },
    QWebEnginePage.Feature.DesktopAudioVideoCapture: {
        "tr": "ekranınızı ve sesinizi paylaşmak istiyor",
        "en": "wants to capture your screen and audio",
    },
}

_FEATURE_ICONS = {
    QWebEnginePage.Feature.Geolocation: "📍",
    QWebEnginePage.Feature.MediaAudioCapture: "🎤",
    QWebEnginePage.Feature.MediaVideoCapture: "🎥",
    QWebEnginePage.Feature.MediaAudioVideoCapture: "🎥",
    QWebEnginePage.Feature.Notifications: "🔔",
    QWebEnginePage.Feature.MouseLock: "🖱️",
    QWebEnginePage.Feature.DesktopVideoCapture: "🖥️",
    QWebEnginePage.Feature.DesktopAudioVideoCapture: "🖥️",
}


def feature_label(feature, lang="tr") -> str:
    entry = _FEATURE_LABELS.get(feature)
    if entry:
        return entry.get(lang, entry["tr"])
    return _t("permissions.is_requesting_a_permission", lang)


def feature_icon(feature) -> str:
    return _FEATURE_ICONS.get(feature, "🔒")


class PermissionPopup(OverlayPopup):
    """Tek bir izin isteğini gösteren, Chrome tarzı kompakt flyout.

    Görsel iskelet, konum, yığın ve animasyon modern_popup.OverlayPopup
    tarafından yönetilir. `decided(bool)` sinyali kullanıcının kararını
    bildirir (True = İzin Ver). dismiss() dışarıdan reddetmek için
    kullanılır (gezinti, suspend, temizlik akışları)."""

    decided = pyqtSignal(bool)

    def __init__(self, origin_host: str, feature, lang: str = "tr", parent=None,
                 accent: str = None, remember: bool = True):
        self.origin_host = origin_host or ""
        self.feature = feature
        self.lang = lang
        self.user_decided = False
        self.remember_chk = None

        extra = None
        if remember:
            chk = QCheckBox(
                _t("permissions.remember_for_this_site", lang))
            chk.setObjectName("popupRemember")
            self.remember_chk = chk
            extra = chk

        host = self.origin_host or (_t("permissions.this_site", lang))
        super().__init__(
            parent,
            host,
            feature_label(feature, lang),
            [(_t("permissions.deny", lang), "secondary"),
             (_t("permissions.allow", lang), "primary")],
            icon_glyph=feature_icon(feature),
            theme=_popup_theme(parent),
            accent=accent or _popup_accent(parent),
            extra_widget=extra,
            focusable=False,
        )
        self.deny_btn = self.card.button_for_role("secondary")
        self.allow_btn = self.card.button_for_role("primary")
        self.completed.connect(self._on_completed)

    def _on_completed(self, role):
        if role == "primary":
            self.user_decided = True
            self.decided.emit(True)
        elif role == "secondary":
            self.user_decided = True
            self.decided.emit(False)
        else:
            self.decided.emit(False)

    def accept(self):
        self.user_decided = True
        self.complete("primary")

    def reject(self):
        self.complete("dismissed")

    def dismiss(self):
        """Dışarıdan reddetme (gezinti, suspend, sekme kapanışı)."""
        self.reject()
