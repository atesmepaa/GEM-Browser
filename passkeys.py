"""Passkey / güvenlik anahtarı (WebAuthn) arayüzü.

QtWebEngine FIDO2 USB anahtarlarıyla konuşur ama PIN sorma, hesap seçme ve
"anahtara dokunun" ekranlarını uygulamaya bırakır; gösterilmezse giriş
sessizce asılı kalır. Telefon (QR) ve parmak izi QtWebEngine'de YOKTUR.
"""

from PyQt6.QtCore import QObject
from PyQt6.QtWebEngineCore import QWebEngineWebAuthUxRequest as _Request
from PyQt6.QtWidgets import QLabel, QLineEdit, QListWidget, QVBoxLayout, QWidget

from gem_browser.i18n import has as _has, t as _t
from gem_browser.modern_popup import OverlayPopup, _popup_accent, _popup_theme
from gem_browser.paths import log

_State = _Request.WebAuthUxState
_Failure = _Request.RequestFailureReason
_PinError = _Request.PinEntryError
_PinReason = _Request.PinEntryReason
_RETRYABLE = (_Failure.Timeout, _Failure.KeyNotRegistered,
              _Failure.AuthenticatorRemovedDuringPinEntry, _Failure.SoftPinBlock)


class WebAuthPrompt(QObject):
    """Tek bir WebAuthn isteğinin kartlarını yönetir."""

    def __init__(self, request, window, lang: str):
        super().__init__(window)
        self._request = request
        self._window = window
        self._lang = lang
        self._card = None
        request.stateChanged.connect(self._show_state)
        request.destroyed.connect(self._finish)
        self._show_state(request.state())

    def _close_card(self) -> None:
        card, self._card = self._card, None
        if card is not None:
            try:
                card.complete("replaced")
            except RuntimeError:
                log.debug("kart zaten silinmiş", exc_info=True)

    def _finish(self, *_args) -> None:
        self._request = None
        self._close_card()
        self.deleteLater()

    def cancel(self) -> None:
        """Sekme kapandı ya da uyutuldu."""
        if self._request is not None:
            self._request.cancel()

    def _show_state(self, state) -> None:
        self._close_card()
        if self._request is None:
            return
        # "Discovery" yalnız yeni Qt sürümlerinde var.
        if state in (_State.FinishTokenCollection, getattr(_State, "Discovery", None)):
            self._open("passkey.touch", [], {})
        elif state == _State.SelectAccount:
            self._select_account()
        elif state == _State.CollectPin:
            self._collect_pin()
        elif state == _State.RequestFailed:
            self._show_failure()
        elif state in (_State.Completed, _State.Cancelled):
            self._finish()

    def _open(self, message_key: str, buttons: list, actions: dict,
              extra=None, cancel_key="tab_widgets.cancel") -> None:
        """actions: rol -> işlev. Diğer her kapanış isteği iptal eder."""
        site = self._request.relyingPartyId()
        card = OverlayPopup(
            self._window, _t("passkey.title", self._lang, site=site),
            _t(message_key, self._lang),
            [(_t(cancel_key, self._lang), "secondary")] + buttons,
            "🔑", _popup_theme(self._window), _popup_accent(self._window),
            extra_widget=extra, focusable=True)

        def done(role):
            if role == "replaced" or self._request is None:
                return
            self._card = None
            actions.get(role, self._request.cancel)()

        card.completed.connect(done)
        self._card = card
        card.show_at(self._window.url_bar)

    def _select_account(self) -> None:
        names = QListWidget()
        names.addItems(self._request.userNames())
        names.setCurrentRow(0)
        names.setMinimumHeight(110)
        self._open(
            "passkey.select_account",
            [(_t("passkey.continue", self._lang), "primary")],
            {"primary": lambda: self._request.setSelectedAccount(
                names.currentItem().text() if names.currentItem() else "")},
            extra=names)
        names.itemDoubleClicked.connect(lambda _i, c=self._card: c.complete("primary"))
        names.setFocus()

    def _collect_pin(self, error: str = "") -> None:
        info = self._request.pinRequest()
        creating = info.reason != _PinReason.Challenge
        form = QWidget()
        form.setObjectName("pinForm")
        form.setStyleSheet("#pinForm { background: transparent; } QLineEdit { margin: 0; }")
        layout = QVBoxLayout(form)
        layout.setContentsMargins(0, 0, 0, 0)
        fields = []
        for key in ("passkey.pin", "passkey.pin_repeat")[:2 if creating else 1]:
            field = QLineEdit()
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setPlaceholderText(_t(key, self._lang))
            layout.addWidget(field)
            fields.append(field)
        if not error and info.error != _PinError.NoError:
            error = _t("passkey.pin_error." + info.error.name, self._lang,
                       n=info.remainingAttempts, min=info.minPinLength)
        if error:
            label = QLabel(error)
            label.setWordWrap(True)
            label.setStyleSheet("color: #e5484d; background: transparent;")
            layout.addWidget(label)

        def submit():
            pin = fields[0].text()
            if len(pin) < info.minPinLength:
                self._collect_pin(_t("passkey.pin_error.TooShort", self._lang,
                                     n=0, min=info.minPinLength))
            elif creating and pin != fields[1].text():
                self._collect_pin(_t("passkey.pin_mismatch", self._lang))
            else:
                self._request.setPin(pin)

        self._open("passkey.pin_create" if creating else "passkey.pin_enter",
                   [(_t("passkey.continue", self._lang), "primary")],
                   {"primary": submit}, extra=form)
        fields[-1].returnPressed.connect(lambda c=self._card: c.complete("primary"))
        fields[0].setFocus()

    def _show_failure(self) -> None:
        reason = self._request.requestFailureReason()
        key = "passkey.failed." + reason.name
        buttons = []
        if reason in _RETRYABLE:
            buttons.append((_t("passkey.retry", self._lang), "primary"))
        self._open(key if _has(key) else "passkey.failed", buttons,
                   {"primary": self._request.retry}, cancel_key="passkey.close")
