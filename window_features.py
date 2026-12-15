"""MainWindow'un tarayıcı özellikleri: bildirim, yazım denetimi, uzantı,
güncelleme haberi ve site bazlı reklam engelleme istisnası.

window.py'den ayrı durur; MainWindow bu sınıftan türer. Uygulama genelinde TEK
olması gereken nesneler (bildirim merkezi, uzantı servisi) modül
düzeyindedir: pencereye bağlı olsalardı o pencere kapanınca yok olurlardı.
"""

import os

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QDialog, QFileDialog, QVBoxLayout

from gem_browser import extensions as gem_extensions
from gem_browser import icons as gem_icons
from gem_browser import spellcheck, updates
from gem_browser.background import run_async
from gem_browser.i18n import has as _has, t as _t
from gem_browser.modern_popup import show_modern_action, show_modern_confirm, show_modern_info
from gem_browser.paths import log
from gem_browser.version import APP_VERSION

_notification_center = None
_extension_service = None
_dictionary_download = {"running": False, "announce": False}
_update_check = {"running": False, "last": 0.0}

_UPDATE_FIRST_DELAY_MS = 15_000
_UPDATE_TICK_MS = 3600_000


def _windows() -> list:
    from gem_browser import window          # döngüsel import: geç yüklenir
    return list(window._live_windows)


def _front_window():
    wins = _windows()
    return next((w for w in wins if w.isActiveWindow()), wins[-1] if wins else None)


# --- uzantılar (ortak profil) --------------------------------------------

def start_extensions(profile) -> None:
    global _extension_service
    _extension_service = gem_extensions.ExtensionService(profile)
    _extension_service.changed.connect(_on_extensions_changed)
    _extension_service.failed.connect(_on_extension_failed)


def _on_extensions_changed() -> None:
    for win in _windows():
        win._push_internal_page_data(win._find_internal_tab_by_host("settings"))


def _on_extension_failed(message: str) -> None:
    win = _front_window()
    if win is not None:
        text = _t(message, win.lang) if _has(message) else message
        show_modern_info(win, text, title=_t("ext.err_title", win.lang),
                         lang=win.lang, warning=True, non_blocking=True)


# --- bildirimler ----------------------------------------------------------

def _present_notification(notification) -> None:
    global _notification_center
    if _notification_center is None:
        from gem_browser.notifications import NotificationCenter
        _notification_center = NotificationCenter(_show_origin, _notify_in_window)
    _notification_center.present(notification)


def _notify_in_window(title: str, message: str, on_click) -> None:
    win = _front_window()
    if win is not None:
        show_modern_action(
            win, title, message,
            [(_t("notify.close", win.lang), "secondary"), (_t("notify.open", win.lang), "primary")],
            icon_glyph="🔔",
            on_role=lambda role: on_click() if role == "primary" else None)


def _same_origin(a: QUrl, b: QUrl) -> bool:
    return (a.scheme(), a.host(), a.port()) == (b.scheme(), b.host(), b.port())


def _show_origin(origin: QUrl) -> None:
    """Bildirime tıklandı: sitenin sekmesini öne getir, yoksa aç."""
    for win in _windows():
        for i in range(win.tab_widget.count()):
            tab = win.tab_widget.widget(i)
            view = getattr(tab, "view", None)
            url = view.url() if view is not None else getattr(tab, "saved_url", QUrl())
            if _same_origin(url, origin):
                win.tab_widget.setCurrentIndex(i)
                _raise_window(win)
                return
    win = next((w for w in _windows() if not w.is_incognito), None)
    if win is not None:
        win.add_new_tab(origin)
        _raise_window(win)


def _raise_window(win) -> None:
    win.setWindowState(win.windowState() & ~Qt.WindowState.WindowMinimized)
    win.show()
    win.raise_()
    win.activateWindow()


# --- uzantı penceresi -----------------------------------------------------

class _ExtensionPopupPage(QWebEnginePage):
    """Uzantı arayüzündeki bağlantılar ana pencerede sekme olarak açılır."""

    def __init__(self, win, parent):
        super().__init__(win.shared_profile, parent)
        self._win = win

    def createWindow(self, _kind):
        return self._win.add_new_tab(QUrl("about:blank")).web_page


class WindowFeaturesMixin:
    """MainWindow'a katılır; kendi başına kullanılmaz."""

    def _setup_features(self) -> None:
        self._site_info_card = None
        self.shared_profile.setNotificationPresenter(_present_notification)
        if self.is_incognito:
            return
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(_UPDATE_TICK_MS)
        self._update_timer.timeout.connect(self._check_updates_if_due)
        self._update_timer.start()
        QTimer.singleShot(_UPDATE_FIRST_DELAY_MS, self._check_updates_if_due)
        if _extension_service is not None and _extension_service.recovered_from_crash:
            _extension_service.recovered_from_crash = False
            QTimer.singleShot(1500, lambda: show_modern_info(
                self, _t("ext.recovered", self.lang), title=_t("ext.err_title", self.lang),
                lang=self.lang, warning=True, non_blocking=True))

    def _shutdown_features(self) -> None:
        """Son normal pencere kapanıyor: sonraki açılış çökme sanılmasın."""
        others = [w for w in _windows() if w is not self and not w.is_incognito]
        if _extension_service is not None and not self.is_incognito and not others:
            _extension_service.shutdown()

    def _sync_setting(self, *keys) -> None:
        """Her pencerenin kendi ayar kopyası var; ortak profili etkileyen
        ayarları eşitle ki diğer pencere eski değeri geri yazmasın."""
        for win in _windows():
            if win is not self:
                for key in keys:
                    win.settings.current[key] = self.settings.current[key]

    # --- site bazlı reklam engelleme istisnası ---

    @staticmethod
    def _site_key(host: str) -> str:
        host = (host or "").lower()
        return host[4:] if host.startswith("www.") else host

    def _adblock_overrides(self) -> dict:
        """Gizli oturumun diske YAZILMAYAN istisnaları (profille yaşar)."""
        if not hasattr(self.shared_profile, "_gem_adblock_overrides"):
            self.shared_profile._gem_adblock_overrides = {}
        return self.shared_profile._gem_adblock_overrides

    def _adblock_exceptions(self) -> set:
        merged = {**self.settings.current["adblock_exceptions"], **self._adblock_overrides()}
        return {host for host, off in merged.items() if off is True}

    def _apply_adblock_exceptions(self) -> None:
        self.adblock_interceptor.set_exceptions(self._adblock_exceptions())

    def _site_host(self) -> str:
        """Reklam engelleme anahtarının geçerli olduğu site ("" = yok)."""
        url = self._current_page_url()
        return self._site_key(url.host()) if url.scheme() in ("http", "https") else ""

    def _set_site_adblock(self, host: str, blocked: bool) -> None:
        entry = self.adblock_interceptor.exception_for(host)
        if blocked == (entry is None):
            return
        target = self._adblock_overrides() if self.is_incognito \
            else self.settings.current["adblock_exceptions"]
        if not blocked:
            target[host] = True
        elif self.is_incognito:
            target[entry] = False           # kayıtlı istisnayı da örter
        else:
            target.pop(entry, None)
        if not self.is_incognito:
            self._sync_setting("adblock_exceptions")
            self.settings.save()
        for win in _windows():
            win._apply_adblock_exceptions()
        self._push_internal_page_data(self._find_internal_tab_by_host("settings"))

    def _toggle_site_adblock(self) -> None:
        host = self._site_host()
        if host:
            blocked = self.adblock_interceptor.exception_for(host) is None
            self._set_site_adblock(host, not blocked)
            self._reload_page()

    def _show_site_card(self, title: str, message: str, warning: bool) -> bool:
        """Site bilgisi + reklam anahtarı. False: bu sayfada anahtar yok."""
        host = self._site_host()
        if not host or not self.settings.current["adblock_enabled"]:
            return False
        blocked = self.adblock_interceptor.exception_for(host) is None
        if self._site_info_card is not None:
            self._site_info_card.complete("dismissed")

        def on_role(role):
            self._site_info_card = None
            if role == "toggle":
                self._toggle_site_adblock()

        state = _t("adblock.state_on" if blocked else "adblock.state_off", self.lang)
        self._site_info_card = show_modern_action(
            self, title, "%s\n\n%s" % (message, state),
            [(_t("adblock.turn_off" if blocked else "adblock.turn_on", self.lang), "toggle"),
             (_t("modern_popup.ok", self.lang), "primary")],
            icon_glyph="⚠️" if warning else "🔒", on_role=on_role)
        return True

    # --- yazım denetimi ---

    def _apply_spellcheck(self, announce: bool = False) -> None:
        enabled = self.settings.current["spellcheck_enabled"]
        languages = spellcheck.installed_languages() if enabled else []
        if languages:
            self.shared_profile.setSpellCheckLanguages(languages)
        self.shared_profile.setSpellCheckEnabled(bool(languages))
        if not enabled or spellcheck.is_complete():
            return
        _dictionary_download["announce"] |= announce
        if not _dictionary_download["running"]:
            _dictionary_download["running"] = True
            run_async(spellcheck.download_missing, _on_dictionaries_ready,
                      _on_dictionaries_failed)

    def _toggle_spellcheck(self) -> None:
        self.settings.current["spellcheck_enabled"] = \
            not self.settings.current["spellcheck_enabled"]
        self.settings.save()
        self._sync_setting("spellcheck_enabled")
        for win in _windows():
            win._apply_spellcheck(announce=True)
        self._push_internal_page_data(self._find_internal_tab_by_host("settings"))

    # --- güncelleme ---

    def _check_updates_if_due(self) -> None:
        last = max(self.settings.current["last_update_check"], _update_check["last"])
        if self.settings.current["check_updates"] and updates.is_due(last):
            self._check_updates(manual=False)

    def _check_updates(self, manual: bool) -> None:
        if _update_check["running"]:
            return
        _update_check["running"] = True

        def done(latest):
            _update_check["running"] = False
            if self not in _windows():
                return
            if isinstance(latest, Exception):
                if manual:
                    show_modern_info(self, _t("update.failed", self.lang),
                                     title=_t("update.title", self.lang), lang=self.lang,
                                     warning=True, non_blocking=True)
                return
            _update_check["last"] = self.settings.current["last_update_check"] = \
                updates.now()
            self.settings.save()
            if updates.is_newer(latest["version"]):
                self._announce_update(latest)
            elif manual:
                show_modern_info(self, _t("update.current", self.lang, version=APP_VERSION),
                                 title=_t("update.title", self.lang), lang=self.lang,
                                 non_blocking=True)

        run_async(updates.fetch_latest, done, done)

    def _announce_update(self, latest: dict) -> None:
        show_modern_action(
            self, _t("update.title", self.lang),
            _t("update.available", self.lang, version=latest["version"], current=APP_VERSION),
            [(_t("update.later", self.lang), "secondary"), (_t("update.open", self.lang), "primary")],
            icon_glyph="download",
            on_role=lambda role: self.add_new_tab(QUrl(latest["url"]))
            if role == "primary" else None)

    # --- uzantılar ---

    def _extensions_payload(self) -> dict:
        service = _extension_service
        return {"supported": service is not None,
                "items": service.items() if service is not None else []}

    def _sync_feature_menu(self) -> None:
        """Ana menü açılırken siteye/uzantılara bağlı öğeler tazelenir."""
        self._fill_extensions_menu()
        host = self._site_host()
        usable = bool(host) and self.settings.current["adblock_enabled"]
        self.action_site_adblock.setEnabled(usable)
        self.action_site_adblock.setChecked(
            usable and self.adblock_interceptor.exception_for(host) is None)

    def _fill_extensions_menu(self) -> None:
        menu = self.extensions_menu
        menu.clear()
        # Gizli pencerenin profilinde uzantı yoktur.
        if _extension_service is not None and not self.is_incognito:
            for item in _extension_service.items():
                if item["enabled"] and item["has_popup"]:
                    action = menu.addAction(item["name"].replace("&", "&&"))
                    action.triggered.connect(
                        lambda _=False, i=item: self._open_extension_popup(i["key"], i["name"]))
            if not menu.isEmpty():
                menu.addSeparator()
        manage = menu.addAction(_t("ext.manage", self.lang))
        manage.setIcon(gem_icons.get_icon("settings", self._theme_colors()["icon_muted"], size=16))
        manage.triggered.connect(lambda: self._open_settings_at("sec-extensions"))

    def _open_extension_popup(self, key: str, name: str) -> None:
        url = _extension_service.popup_url(key)
        if url.isEmpty():
            return
        dialog = QDialog(self, Qt.WindowType.Window)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(name)
        view = QWebEngineView(dialog)
        page = _ExtensionPopupPage(self, view)
        view.setPage(page)
        page.windowCloseRequested.connect(dialog.close)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)
        dialog.resize(400, 560)
        page.load(url)
        dialog.show()

    def _action_extension_add(self, folder: bool) -> None:
        service = _extension_service
        if service is None:
            return
        title = _t("ext.pick_folder" if folder else "ext.pick_file", self.lang)
        home = os.path.expanduser("~")
        if folder:
            path = QFileDialog.getExistingDirectory(self, title, home)
        else:
            path, _ = QFileDialog.getOpenFileName(
                self, title, home, _t("ext.file_filter", self.lang))
        if path:
            self._install_extension(path)

    def _install_extension(self, path: str) -> None:
        service = _extension_service
        try:
            info = service.inspect(path)
        except gem_extensions.ExtensionError as exc:
            service.discard_temp()
            _on_extension_failed(str(exc))
            return
        permissions = "\n".join("• " + p for p in info["permissions"][:12]) \
            or _t("ext.no_permissions", self.lang)
        if len(info["permissions"]) > 12:
            permissions += "\n…"
        if show_modern_confirm(
                self, _t("ext.confirm", self.lang, permissions=permissions),
                title=_t("ext.confirm_title", self.lang, name=info["name"]), lang=self.lang):
            service.install(info["path"])
        else:
            service.discard_temp()

    def _handle_feature_action(self, action: str, payload: str, data) -> bool:
        """gem://settings eylemleri. True: eylem burada işlendi."""
        if action in ("ext_add_file", "ext_add_folder"):
            self._action_extension_add(folder=action == "ext_add_folder")
        elif action == "ext_toggle":
            if _extension_service is not None and isinstance(data, dict):
                _extension_service.set_enabled(str(data.get("key")), data.get("enabled") is True)
        elif action == "ext_remove":
            if _extension_service is not None:
                _extension_service.remove(payload)
        elif action == "adblock_exception_remove":
            self._set_site_adblock(payload, blocked=True)
        elif action == "check_updates_now":
            self._check_updates(manual=True)
        else:
            return False
        return True


def _on_dictionaries_ready(_result) -> None:
    _dictionary_download.update(running=False, announce=False)
    for win in _windows():
        win._apply_spellcheck()


def _on_dictionaries_failed(_exc) -> None:
    announce = _dictionary_download["announce"]
    _dictionary_download.update(running=False, announce=False)
    win = _front_window()
    if announce and win is not None:
        show_modern_info(win, _t("spell.failed", win.lang), title=_t("spell.title", win.lang),
                         lang=win.lang, warning=True, non_blocking=True)
