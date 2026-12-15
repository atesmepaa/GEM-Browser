"""İlk açılış kurulumu ve başka tarayıcıdan veri aktarma (MainWindow parçası).

Sayfa yalnız "hangi kaynak, hangi türler" der; dosya yolları sayfaya hiç
gönderilmez ve sayfadan kabul edilmez. Dosyalar arka planda okunur, sonuç
arayüz iş parçacığında yazılır.
"""

from PyQt6.QtCore import QUrl

from gem_browser import bookmarks as gem_bookmarks
from gem_browser import browser_import
from gem_browser import history as gem_history
from gem_browser.background import run_async
from gem_browser.paths import log
from gem_browser.password_manager import PasswordVault

SETUP_URL = "gem://welcome"
IMPORT_URL = "gem://welcome?mode=import"
# Yer imi çubuğunun gevşek öğeleri yeni sekmede kutucuk olur; bundan çoğu
# sayfayı doldurur, o durumda kendi klasörüne konur.
_MAX_TILES = 24


class WindowSetupMixin:
    def _setup_needed(self) -> bool:
        return not self.is_incognito and not self.settings.current.get("setup_done", True)

    def _open_import(self):
        if not (getattr(self, "_setup_job", None) or {}).get("running"):
            self._setup_job = None
            self._setup_sources = None       # o günden beri kurulan olabilir
        return self._find_or_create_internal_tab(IMPORT_URL)

    # -- sahne ------------------------------------------------------------
    def _setup_on_stage(self) -> bool:
        """Kurulum ekranı öndeyken araç çubukları gizlenir."""
        tab = self.current_tab() if hasattr(self, "tab_widget") else None
        try:
            url = tab.view.url()
        except (AttributeError, RuntimeError):
            return False
        return (url.scheme() == "gem" and url.host().lower() == "welcome"
                and "mode=import" not in url.query())

    def _sync_setup_stage(self):
        on_stage = self._setup_on_stage()
        if on_stage != getattr(self, "_setup_stage", False):
            self._setup_stage = on_stage
            self._sync_chrome_visibility()

    # -- sayfa verisi -------------------------------------------------------
    def _setup_payload(self) -> dict:
        if getattr(self, "_setup_sources", None) is None:
            try:
                self._setup_sources = [] if self.is_incognito else browser_import.detect()
            except OSError:
                log.warning("içe aktarma: tarayıcılar aranamadı", exc_info=True)
                self._setup_sources = []
        return {"sources": [{k: s[k] for k in ("id", "name", "profile", "kinds")}
                            for s in self._setup_sources],
                "job": getattr(self, "_setup_job", None)}

    # -- eylemler -----------------------------------------------------------
    def _handle_setup_action(self, tab, action: str, payload: str, data) -> bool:
        data = data if isinstance(data, dict) else {}
        if action == "open_import":
            self._open_import()
        elif action == "setup_language":
            if payload in ("tr", "en"):
                self._action_save_settings(tab, {"language": payload})
                tab.view.reload()
        elif action == "setup_look":
            self._setup_look(tab, data)
        elif action == "setup_import":
            self._setup_import(tab, data)
        elif action == "setup_import_reset":
            if not (getattr(self, "_setup_job", None) or {}).get("running"):
                self._setup_job = None
                self._push_internal_page_data(tab)
        elif action == "setup_close":
            self._close_internal_tab(tab)
        elif action == "setup_finish":
            self.settings.current["setup_done"] = True
            self.settings.save()
            self.add_new_tab()
            self._close_internal_tab(tab)
        else:
            return False
        return True

    def _setup_look(self, tab, data: dict):
        if data.get("theme") in ("dark", "light"):
            self._action_save_settings(tab, {"ui_theme": data["theme"]})
        if isinstance(data.get("accent"), str):
            self._action_set_accent(data["accent"])
        if isinstance(data.get("side"), bool) and data["side"] != self._vertical_mode:
            self._toggle_vertical_tabs()

    # -- aktarma ------------------------------------------------------------
    def _setup_import(self, tab, data: dict):
        if self.is_incognito or (getattr(self, "_setup_job", None) or {}).get("running"):
            return
        source = next((s for s in self._setup_sources or () if s["id"] == data.get("source")), None)
        wanted = data.get("kinds") if isinstance(data.get("kinds"), list) else []
        kinds = [k for k in browser_import.KINDS if source and k in wanted and k in source["kinds"]]
        if not kinds:
            return
        job = {"running": True, "source": source["id"],
               "results": {k: {"state": "wait"} for k in kinds}}
        self._setup_job = job
        self._setup_next(tab, source, job)

    def _setup_next(self, tab, source: dict, job: dict):
        kind = next((k for k, r in job["results"].items() if r["state"] == "wait"), None)
        if kind is None:
            job["running"] = False
            self._push_internal_page_data(tab)
            return
        job["results"][kind] = {"state": "run"}
        self._push_internal_page_data(tab)

        def finish(result: dict):
            job["results"][kind] = result
            self._setup_next(tab, source, job)

        def loaded(value):
            try:
                finish(getattr(self, "_import_" + kind)(value))
            except Exception:                # noqa: BLE001 - ekran takılı kalmasın
                log.exception("içe aktarma: %s yazılamadı", kind)
                finish({"state": "error"})

        def failed(exc):
            note = {browser_import.PrimaryPasswordSet: "primary",
                    browser_import.KeyUnavailable: "keyring"}.get(type(exc), "")
            finish({"state": "error", "note": note})
        read = getattr(browser_import, "read_" + kind)
        run_async(lambda: read(source), loaded, failed)

    def _import_bookmarks(self, items: list) -> dict:
        tr = self.lang == "tr"
        loose = sum(1 for i in items if not i["path"])
        bar = [] if loose <= _MAX_TILES else ["Yer imi çubuğu" if tr else "Bookmarks bar"]
        other = "Diğer favoriler" if tr else "Other bookmarks"
        for item in items:
            path = item["path"]
            item["path"] = ([other] + path[1:] if path and path[0] is None
                            else path if path else bar)
        result = gem_bookmarks.import_items(items)
        self._bookmarks_refresh_ui()
        return {"state": "ok", "count": result["count"], "skipped": result["skipped"]}

    def _import_history(self, entries: list) -> dict:
        from gem_browser.window import _live_windows
        # Bekleyen ziyaretler önce diske: bellekteki liste birazdan değişiyor.
        for window in _live_windows:
            if not window.is_incognito:
                gem_history.save_history(window.persistent_history)
        count, merged = gem_history.import_entries(entries)
        for window in _live_windows:
            if not window.is_incognito:
                window.persistent_history = list(merged)
        return {"state": "ok", "count": count, "skipped": len(entries) - count}

    def _import_passwords(self, value: tuple) -> dict:
        entries, unreadable = value
        if not entries:
            return {"state": "error" if unreadable else "ok", "failed": unreadable,
                    "note": "keyring" if unreadable else ""}
        if not self._ensure_vault_unlocked():
            return {"state": "cancel", "note": "vault"}
        host = PasswordVault._netloc
        known = {(host(e["site"]), e["username"]) for e in self.vault.get_all_entries()}
        fresh = []
        for site, user, password in entries:
            key = (host(site), user)
            if user and password and key not in known:
                known.add(key)
                fresh.append((site, user, password))
        if fresh:
            self.vault.add_entries_bulk(fresh)
        self._reset_vault_lock_timer()
        return {"state": "ok", "count": len(fresh), "skipped": len(entries) - len(fresh),
                "failed": unreadable}
