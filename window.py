import os
import json
import time
import shutil
import secrets
import subprocess
from PyQt6.QtWidgets import (
    QMainWindow, QTabWidget, QTabBar, QVBoxLayout, QHBoxLayout, QWidget,
    QLabel, QLineEdit, QToolBar, QToolButton, QMenu, QDialog, QApplication,
    QFileDialog, QInputDialog, QScrollArea, QFrame, QSizePolicy, QWidgetAction
)
from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript, QWebEngineSettings, QWebEnginePage
from PyQt6.QtCore import QUrl, Qt, QTimer, QSize, QEvent
from PyQt6.QtGui import QAction, QIcon, QKeySequence, QColor, QPixmap
try:
    from PyQt6.QtPrintSupport import QPrinter, QPrintDialog
except ImportError:
    log.exception("ImportError — beklenmeyen hata (sessizce yutuldu)")
    QPrinter = QPrintDialog = None  # çok nadir: QtPrintSupport paketi yok

# Görünüm verileri (QSS + uygulama simgesi) ayrı dosyada.
from gem_browser.styles import (   # noqa: E402,F401
    _ICON_SIZES,
    _load_app_icon,
)
from gem_browser.styles import build_style as gem_build_style   # noqa: E402
from gem_browser.styles import palette as gem_styles_palette   # noqa: E402
from gem_browser.i18n import t as _t   # noqa: E402
from gem_browser.window_chrome import AddressBar, MenuZoomRow   # noqa: E402


# Eylem beyaz listeleri ayrı dosyada.
from gem_browser.internal_actions import (   # noqa: E402,F401
    _BOOKMARK_ACTIONS,
    _INTERNAL_PAGE_ACTIONS,
    _INTERNAL_PAGE_ACTION_MAP,
    _internal_action_allowed,
)

from gem_browser import icons as gem_icons
from gem_browser.proxy_guard import guard as proxy_guard, vpn_proxy_active
from gem_browser.tor_vpn import shared_vpn_manager
from gem_browser.url_suggestions import gather_local_suggestions, RemoteSuggester, SuggestionPopup
from gem_browser.browser_tab import BrowserTab, _is_trusted_temp_file_url
from gem_browser.router import resolve_url, build_search_url, search_engine_label
from gem_browser.new_tab import get_new_tab_url
from gem_browser import new_tab as gem_new_tab
# Favorilerin klasörlü deposu (bookmarks.py); new_tab.load_bookmarks yalnız
# KÖK seviyedeki düz listeyi döndürür (yeni sekme sayfası için).
from gem_browser import bookmarks as gem_bookmarks
from gem_browser.adblock import AdblockInterceptor
from gem_browser import filter_lists
from gem_browser.password_manager import (
    PasswordVault, MasterPasswordDialog,
    WrongMasterPassword, CorruptVault, vault_exists, vault_needs_meta_restore,
    verify_master_password, import_csv_entries, export_csv_entries
)
from gem_browser.settings import BrowserSettings
from gem_browser.downloads import DownloadManager
from gem_browser import paths as gem_paths
from gem_browser import pdf_viewer
from gem_browser.modern_popup import (
    show_modern_action, show_modern_info, show_modern_confirm, show_modern_choice
)
from gem_browser import history as gem_history
from gem_browser import default_browser as gem_default_browser
from gem_browser import theme as gem_theme
from gem_browser import session as gem_session
from gem_browser.tab_widgets import (
    _LeftAlignedTabStyle, _PlusToolButton, _TabPreviewPopup, ProgressTabBar,
    _CollapsibleSidebar, _SidebarTabRow, BookmarkDialog, TabSearchDialog,
    TabStack,
)
from gem_browser import internal_pages as gem_internal_pages
from gem_browser import extensions as gem_extensions
from gem_browser.window_features import WindowFeaturesMixin, start_extensions
from gem_browser.window_setup import SETUP_URL, WindowSetupMixin

from gem_browser.paths import log  # noqa: E402

_active_windows = []


# ---------------------------------------------------------------------------
# Pencere yerleşimi (Chrome düzeni)
# ---------------------------------------------------------------------------
# Üstten aşağı:  [ ÜST BOŞLUK (16px, sürüklenebilir) ]
#                 [ SEKME ÇUBUĞU (boş alandan sürüklenebilir) ]
#                 [ ARAÇ ÇUBUĞU: geri/ileri/yenile + URL + kenar/menü ]
#                 [ FAVORİLER ÇUBUĞU (varsayılan gizli) ]
#                 [ içerik ]
#
# Pencere YERLEŞİK DEKORASYONLU: başlık çubuğu, küçült/büyüt/kapat
# düğmeleri ve kenar boyutlandırma işletim sisteminin pencere yöneticisine
# aittir. Uygulama yalnız içerik satırlarını ve sekme şubunu kendi yönetir;
# sekme şeridinin boş alanı ile üst boşluk da `startSystemMove()` ile WM'ye
# devredilir (Chrome/Firefox davranışı). Başlık metni setWindowTitle ile
# verilir — görev çubuğu ve pencere listesi bunu kullanır.


# Yerleşim yardımcıları (çerçeve sınıfları) ayrı dosyada.
# Dışarıdan yine buradan erişilebilmesi için yeniden dışa aktarılır.
from gem_browser.window_chrome import (   # noqa: E402,F401
    _DragStrip,
    _LayoutRow,
    _TitleDragFilter,
    _TitleRow,
    _ToolbarShim,
)


# gemaction eylem adları — beyaz listeler. Kanal internet'e açık değil
# ama yine de "bilinmeyen eylem = sessizce yok sayılır" kuralı korunur:
# bir sayfa ya da eklenti istediği ismi çalıştıramaz.
# downloadRequested sinyalinin bağlandığı profiller: aynı paylaşılan profile
# N pencere de bağlanırsa tek indirme isteği N kez işlenir ve N ayrı "Dosyayı
# Kaydet" diyaloğu açılır. Her profile yalnızca İLK pencere bağlanır; o
# pencere kapanırsa (bkz. closeEvent) bağlantı aynı profili kullanan başka
# bir pencereye devredilir.
_download_connected_profiles = []
# id(profile) -> o profildeki urlRequestInterceptor'ın sahibi olan pencere.
# QWebEngineProfile interceptor'ı SAHİPLENMEZ (ham pointer saklar) ve
# PyQt6'da okuyucu getter'ı da yoktur; bu yüzden kimin taktığını biz
# takip ediyoruz. Not: _active_windows yalnız AÇILAN ek pencereleri tutar
# (ana pencere oraya eklenmez), bu yüzden sahiplik burada, pencere listesinden
# değil profilden türetilir.
_interceptor_owner = {}
# Yaşayan TÜM pencereler (ana pencere dahil). _active_windows yalnızca
# "Yeni Pencere" ile açılan ek pencereleri tutar; kaynak devri (interceptor
# sahipliği gibi) ana pencereyi de görmek zorunda.
_live_windows = []
_startup_session_checked = False
# Diske en son yazılan sekme listesi (değişmediyse yeniden yazılmaz).
_last_saved_session = None
_normal_profile = None


def _site_compatible_user_agent(default_ua: str) -> str:
    """QtWebEngine UA'sindan 'QtWebEngine/x' tokenini temizler.

    Neden: WhatsApp gibi siteler UA icinde QtWebEngine tokenini gordugunde
    tarayiciyi 'Google Chrome 100+' kontrolunden gecirmez ve 'update
    Chrome' uyarisi gosterir. Token temizlenince UA, Chromium cekirdek
    surumunu iceren standart bir Chrome UA'si kalir ve siteler normal
    kabul eder. (Chrome/' surum numarasi UA'da zaten mevcut.)"""
    import re
    return re.sub(r"\s*QtWebEngine/[\d.]+", "", default_ua or "").strip()


def _launch_external(url: QUrl):
    """Harici şemayı işletim sistemi işleyicisine devret."""
    from PyQt6.QtGui import QDesktopServices
    QDesktopServices.openUrl(url)


def _is_gem_internal_page(url_str: str) -> bool:
    """Uygulamanın kendi ürettiği geçici sayfalar (yeni sekme sayfası,
    PDF.js görüntüleyici). Bunlar oturuma/geçmişe yazılmaz, adres
    çubuğunda gösterilmez, favorilenemez."""
    return _is_trusted_temp_file_url(url_str)


def _is_new_tab_page_url(url_str: str) -> bool:
    """Yeni sekme sayfası mı? _is_gem_internal_page PDF görüntüleyiciyi de
    kapsar; ikisini ayırmak için üretilen dosya adına bakılır."""
    return _is_gem_internal_page(url_str) and "gem_browser_new_tab" in url_str


def _cleanup_storage_if_requested():
    """'Kapanışta temizle' bayrağı varsa localStorage/IndexedDB/Session
    Storage dizinlerini siler — profil YARATILMADAN önce çağrılmalı
    (Chromium başlatıldıktan sonra silinen depolar hasarlı açılabilir)."""
    import shutil
    flag = gem_paths.config_path("clear_storage_on_next_start")
    if not os.path.exists(flag):
        return
    try:
        os.remove(flag)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass
    storage = gem_paths.config_path("webprofile")
    for sub in ("Local Storage", "Session Storage", "IndexedDB"):
        shutil.rmtree(os.path.join(storage, sub), ignore_errors=True)


def _get_shared_normal_profile() -> QWebEngineProfile:
    global _normal_profile
    if _normal_profile is None:
        _cleanup_storage_if_requested()
        storage_dir = gem_paths.config_path("webprofile")
        cache_dir = gem_paths.config_path("webcache")
        os.makedirs(storage_dir, exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)
        profile, extensions_supported = gem_extensions.create_profile(storage_dir)
        profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        profile.setCachePath(cache_dir)
        profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        profile.setHttpCacheMaximumSize(100 * 1024 * 1024)
        # gem:// iç sayfaları (Ayarlar/İndirmeler/Geçmiş/Şifreler) bu profil
        # üzerinden servis edilir. Handler pencerelerden BAĞIMSIZ bir
        # sınıf-seviyesi bağlama ile beslenir, bu yüzden profil singleton
        # olduğu halde ikinci pencere çakışma yaratmaz.
        gem_internal_pages.install_handler(profile, _internal_page_context)
        _normal_profile = profile
        if extensions_supported:
            start_extensions(profile)
    return _normal_profile


def _internal_page_context() -> dict:
    """gem:// handler'ının ihtiyaç duyduğu bağlam (ayarlar + dil).

    Sınıf seviyesinde tanımlıdır: handler pencere referansı TUTMAMALI —
    aksi halde kapatılan pencereler bellekte kalırdı. Canlı pencere yoksa
    modül varsayılanlarıyla devam edilir.
    """
    try:
        win = _active_windows[-1] if _active_windows else None
        if win is None:
            return {}
        return {"settings": win.settings.current, "lang": win.lang}
    except (RuntimeError, AttributeError):
        log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        return {}


# Arka plan iş parçacıkları ayrı dosyada; dışarıdan erişim yine buradan.
from gem_browser.window_threads import (   # noqa: E402,F401
    BlocklistUpdateThread,
    PdfFetchThread,
)


def _transparent_icon(w: int, h: int) -> QIcon:
    """Şeffaf simge (dönen yükleniyor halkasına yer tutar)."""
    pm = QPixmap(w, h)
    pm.fill(Qt.GlobalColor.transparent)
    icon = QIcon()
    icon.addPixmap(pm)
    return icon


class MainWindow(WindowFeaturesMixin, WindowSetupMixin, QMainWindow):
    def __init__(self, profile=None, initial_url: QUrl = None):
        super().__init__()
        self.settings = BrowserSettings()
        self.lang = self.settings.current["language"]
        self._preview_popup = None
        # Açılıştaki masaüstü ikonu yazımı ertelenir (bkz.
        # _update_desktop_icon); ilk _refresh_toolbar_icons senkron
        # PNG yazımı + gtk-update-icon-cache subprocess'i yapmasın.
        self._last_desktop_icon_accent = gem_theme.get_accent_color(self.settings.current)
        self._desktop_icon_written = False
        # "_create_page_for_new_window" ile açılan pencereler kurucudan
        # about:blank sekmesiyle çıkar; aksi halde kurucunun otomatik
        # "Yeni Sekme"si + hedef sayfa sekmesi olmak üzere iki sekme birikirdi.
        self._startup_initial_url = initial_url

        if profile is None:
            self.shared_profile = _get_shared_normal_profile()
            self.is_incognito = False
            self._base_title = "GEM Browser"
        else:
            self.shared_profile = profile
            self.is_incognito = True
            self._base_title = _t("window.gem_browser_incognito", self.lang)
            # Gizli profil normal profille PAYLAŞILMAZ, dolayısıyla
            # _get_shared_normal_profile'deki gem:// handler'ını da almaz.
            # Handler kurulmazsa Ayarlar/İndirmeler/Geçmiş menüleri
            # gizli pencerede Chromium'un "bilinmeyen protokol" hata
            # sayfasını açıyordu. install_handler profil başına bir kez
            # kurar, bu yüzden güvenli.
            gem_internal_pages.install_handler(self.shared_profile,
                                               _internal_page_context)
        # ÖNEMLİ: setWindowTitle burada SABİT bir kere değil, aktif sekme
        # değiştikçe / sayfa başlığı değiştikçe _update_window_title() ile
        # tekrar tekrar çağrılır. Bu sayede Alt+Tab / görev çubuğu
        # önizlemesinde "python3" ya da düz "GEM Browser" değil, diğer
        # tarayıcılarda olduğu gibi "Sayfa Başlığı - GEM Browser" görünür.
        self.setWindowTitle(self._base_title)

        # Pencere durumunu geri yükle: kullanıcı en son nasıl bıraktıysa
        # (boyut/konum/maksimize) aynı şekilde başlar. Kayıt yoksa veya
        # geçersizse varsayılan 1024x768 normal pencere (tam ekran DEĞİL).
        s = self.settings.current
        try:
            w = int(s.get("win_w", 1024)); h = int(s.get("win_h", 768))
            if w >= 400 and h >= 300:
                self.resize(w, h)
            x = int(s.get("win_x", -1)); y = int(s.get("win_y", -1))
            if x != -1 and y != -1:
                self.move(x, y)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        self.setWindowIcon(self._app_icon())

        self.vault = None
        self.vault_lock_timer = QTimer(self)
        self.vault_lock_timer.setInterval(10 * 60 * 1000)
        self.vault_lock_timer.setSingleShot(True)
        self.vault_lock_timer.timeout.connect(self._lock_vault)

        self.download_manager = DownloadManager(self, is_incognito=self.is_incognito)
        if not any(p is self.shared_profile for p in _download_connected_profiles):
            _download_connected_profiles.append(self.shared_profile)
            self._owns_download_signal = True
            self.shared_profile.downloadRequested.connect(self.download_manager.handle_download)

        self.persistent_history = [] if self.is_incognito else gem_history.load_history()
        self.session_history = [entry.get("url", "") for entry in self.persistent_history]
        self.closed_tabs_stack = []
        self.tab_timers = {}
        # Dikey sidebar satırları (tab -> _SidebarTabRow): yükleme çizgisi ve
        # ses ikonunu yeniden kurmadan güncellemek için.
        self._sidebar_rows = {}
        # Site bazlı kalıcı zoom (host -> faktör): tek kaynak settings.current
        # ["site_zoom"]; değişiklikler kısa bir gecikmeyle diske yazılır
        # (Ctrl+tekerlek her adımda yazmasın), kapanışta da kaydedilir.
        self._site_zoom_save_timer = QTimer(self)
        self._site_zoom_save_timer.setSingleShot(True)
        self._site_zoom_save_timer.setInterval(800)
        self._site_zoom_save_timer.timeout.connect(self.settings.save)

        self.adblock_interceptor = AdblockInterceptor(self)
        # Bu pencere profildeki interceptor'ı takılı... (bkz. _apply_settings_to_browser)
        self._owns_interceptor = False
        # gem:// indirmeler sayfasının canlı güncellenmesi
        self._gem_live_wired = False
        self._wire_internal_page_live_updates()
        # VPN açıksa trafik, herhangi bir istek (engelleme listesi dahil)
        # başlamadan engellenir; asıl bağlantıyı _apply_vpn kurar.
        if self.settings.current.get("vpn_enabled", False) and not vpn_proxy_active():
            proxy_guard.block(self._open_profiles())
        self._blocklist_thread = None
        self._load_and_maybe_update_blocklist()
        self._inject_cookie_banner_hider()

        # Yerleşik VPN (Tor tabanlı) — bkz. gem_browser/tor_vpn.py için
        # neden "ücretsiz public proxy" yerine Tor kullanıldığının detaylı
        # açıklaması.
        self.tor_vpn = shared_vpn_manager()
        self.tor_vpn.status_changed.connect(self._on_vpn_status_changed)
        self.tor_vpn.error.connect(self._on_vpn_error)
        proxy_guard.settled.connect(self._on_proxy_settled)
        self._vpn_card = None
        self._setup_features()

        self.central_widget = QWidget(self)
        self.setCentralWidget(self.central_widget)
        # Sürükle-bırak: PDF/dosya/url'yı pencereye bırakıp açma
        self.setAcceptDrops(True)
        self.main_layout = QVBoxLayout(self.central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        # Aralık STİLE GÖRE 6px'e düşebiliyordu (PM_LayoutVerticalSpacing);
        # üst üste binen çubuklar arasında istenmeyen boşluk bırakıyordu.
        self.main_layout.setSpacing(0)

        self._setup_toolbar()
        self._setup_tabs()
        # Uygulama genelinde tuş filtresi (bkz. eventFilter): QtWebEngine
        # F5/Ctrl+R/ESC gibi tarayıcı rezerve tuşlarını ShortcutOverride ile
        # kendine aldığı için QAction kısayolları bu tuşlarda tetiklenmiyor.
        # QApplication seviyesindeki filtre, tuş teslimatının en erken
        # noktasında bunları yakalar.
        _app = QApplication.instance()
        if _app is not None:
            _app.installEventFilter(self)
        self._apply_settings_to_browser()
        self._session_save_timer = QTimer(self)
        self._session_save_timer.setSingleShot(True)
        self._session_save_timer.setInterval(1000)
        self._session_save_timer.timeout.connect(self._save_open_session)
        self._restore_session_or_new_tab()
        if self not in _live_windows:
            _live_windows.append(self)
        if self not in _active_windows:
            _active_windows.append(self)
        self.tab_widget.tabBar().tabMoved.connect(
            lambda *_: self._schedule_session_save())
        self._schedule_session_save()

    def show_hover_preview(self, tab, title, pos, is_sidebar=False):
        if self._preview_popup is None:
            self._preview_popup = _TabPreviewPopup()
        self._preview_popup.apply_palette(gem_styles_palette(self.settings.current["ui_theme"]))
        self._preview_popup.show_for(tab, title, pos, is_sidebar=is_sidebar)

    def hide_hover_preview(self):
        """Sekme önizleme kartını kapatır ve bekleyen zamanlayıcıyı iptal eder.

        Zamanlayıcının da durdurulması şart: kart yalnızca 450 ms'lik
        hover gecikmesinden sonra açıldığı için, kart kapatıldıktan sonra
        zamanlayıcı hâlâ beklemedeyse aynı önizleme kendiliğinden yeniden
        açılıyordu."""
        bar = getattr(getattr(self, "tab_widget", None), "tabBar", None)
        if bar is not None:
            timer = getattr(bar, "_hover_timer", None)
            if timer is not None:
                timer.stop()
            if hasattr(bar, "_hover_index"):
                bar._hover_index = -1
        if self._preview_popup is not None:
            self._preview_popup.hide()

    def _apply_vpn(self):
        """
        Yerleşik VPN — çalışma anında uygulanır, yeniden başlatma GEREKMEZ.

        QtWebEngine, Qt'nin uygulama geneli proxy'sini (QNetworkProxy::
        setApplicationProxy) sayfa trafiğine yansıtır; VPN açılıp kapandıkça
        proxy burada, proxy_guard üzerinden güncellenir (doğrudan çağırmak
        ilk isteği eski bağlantıyla kaçırır).

        İki mod:
          1) Kullanıcı Ayarlar'da kendi SOCKS5 proxy'sinin host/port'unu
             girdiyse doğrudan onu kullanırız.
          2) Host boşsa resmi Tor ağına bağlanırız (tor_vpn.py); bootstrap
             tamamlanınca (`connected` sinyali) yerel SOCKS5 portu proxy
             olarak ayarlanır.
        """
        if not self.settings.current.get("vpn_enabled", False):
            if self.tor_vpn.is_active:
                self.tor_vpn.disconnect()
            proxy_guard.use_direct(self._open_profiles())
            return

        host = (self.settings.current.get("vpn_host") or "").strip()
        port = self.settings.current.get("vpn_port", 9050)
        try:
            port = int(port)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            port = 9050

        if host:
            # 1) Manuel/gelişmiş mod: kullanıcının kendi SOCKS5 adresi.
            if self.tor_vpn.is_active:
                self.tor_vpn.disconnect()
            proxy_guard.use_socks5(host, port, self._open_profiles())
        elif self.tor_vpn.is_connected:
            # 2) Otomatik mod, Tor zaten hazır (başka pencere bağlamış olabilir).
            self._use_tor_proxy()
        else:
            # 3) Tor hazır olana dek trafik ENGELLENİR: proxy'siz bırakmak,
            # kullanıcı VPN'i açık sanırken gerçek IP'sini sızdırırdı.
            proxy_guard.block(self._open_profiles())
            self.tor_vpn.connect()

    def _use_tor_proxy(self):
        proxy_guard.use_socks5("127.0.0.1", self.tor_vpn.socks_port, self._open_profiles())

    def _open_profiles(self) -> list:
        """Proxy değişikliğinin uygulanacağı tüm profiller (gizliler dahil)."""
        return [self.shared_profile] + [w.shared_profile for w in _live_windows]

    def _on_proxy_settled(self):
        if not proxy_guard.is_blocking:
            self._retry_failed_tabs()

    def _on_vpn_status_changed(self, status: str, pct: int):
        # Sinyal ortak yöneticiden TÜM pencerelere gelir.
        if status == "connected" and self.tor_vpn.socks_port:
            self._use_tor_proxy()
            if self._vpn_card is not None:
                self._vpn_card.complete("dismissed")
            # Tor beklenirken engellenen liste güncellemesini sürdür.
            if _live_windows and _live_windows[0] is self:
                self._load_and_maybe_update_blocklist()
        elif status == "error":
            # Bağlantı kurulamadı ya da koptu: doğrudan bağlantıya DÜŞME.
            proxy_guard.block(self._open_profiles())
        # "disconnected": proxy'ye burada dokunulmaz; kararı bağlantıyı
        # bilerek kesen taraf (_apply_vpn / closeEvent) verir.

    def _retry_failed_tabs(self):
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if isinstance(tab, BrowserTab):
                tab.retry_failed_load()

    def _on_vpn_error(self, message: str):
        # Hata tüm pencerelere yayınlanır; soruyu yalnız biri sorar.
        if _live_windows and _live_windows[-1] is not self:
            return
        # Kurucu içinden de gelebilir: kart, pencere hazır olunca açılsın.
        QTimer.singleShot(0, lambda: self._ask_vpn_failure(message))

    def _ask_vpn_failure(self, message: str):
        """VPN kurulamadı: trafik engelli kalır, ne yapılacağı sorulur.

        VPN'i kendiliğinden kapatmak, kullanıcının haberi olmadan gerçek
        IP'siyle gezinmesi demekti."""
        if self not in _live_windows or self._vpn_card is not None:
            return
        tr = self.lang == "tr"

        def decide(role):
            self._vpn_card = None
            if role == "primary":
                self._apply_vpn()
            elif role == "secondary":
                self.settings.current["vpn_enabled"] = False
                self.settings.save()
                self._apply_settings_to_browser(reload_tabs=False)
            # Kart kapatıldıysa trafik engelli kalır.

        self._vpn_card = show_modern_action(
            self,
            "VPN bağlantısı kurulamadı" if tr else "VPN connection failed",
            message + ("\n\nGerçek IP adresiniz açığa çıkmasın diye internet "
                       "trafiği durduruldu. VPN'i daha sonra Ayarlar'dan da "
                       "kapatabilirsiniz." if tr else
                       "\n\nInternet traffic is stopped so your real IP address "
                       "is not exposed. You can also turn the VPN off later in "
                       "Settings."),
            [("VPN'i kapat" if tr else "Turn VPN off", "secondary"),
             ("Tekrar dene" if tr else "Try again", "primary")],
            icon_glyph="⚠️", on_role=decide)

    def _collect_session_tab_urls(self) -> list:
        urls = []
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if not isinstance(tab, BrowserTab): continue
            url_str = tab.session_url()
            if url_str and url_str != "about:blank" and not url_str.startswith(SETUP_URL) and not _is_gem_internal_page(url_str):
                urls.append(url_str)
        return urls

    def _schedule_session_save(self):
        """Açık sekmeleri kısa bir gecikmeyle diske yazar.

        Oturum yalnız normal kapanışta yazılıyordu; çökme, elektrik
        kesintisi ya da oturum kapatmada tüm sekmeler kayboluyordu."""
        # Pencere henüz listede değilse kurucu çalışıyor (geri yükleme sorusu
        # açık olabilir): eski oturumun üstüne YAZMA.
        if self.is_incognito or self not in _live_windows:
            return
        if not self._session_save_timer.isActive():
            self._session_save_timer.start()

    def _save_open_session(self):
        """Tüm normal pencerelerin sekmelerini kaydeder."""
        global _last_saved_session
        if self not in _live_windows:
            return
        urls = [url for win in _live_windows if not win.is_incognito
                for url in win._collect_session_tab_urls()]
        if urls == _last_saved_session:
            return
        _last_saved_session = urls
        gem_session.save_session(urls) if urls else gem_session.clear_session()

    def _restore_session_or_new_tab(self):
        global _startup_session_checked
        initial = getattr(self, "_startup_initial_url", None)
        if self.is_incognito or _startup_session_checked:
            self.add_new_tab(initial) if initial is not None else self.add_new_tab()
            return

        _startup_session_checked = True
        # Dosya burada SİLİNMEZ: soru açıkken ya da sekmeler yüklenirken
        # çökülürse oturum yine kurtarılabilsin.
        tab_urls = gem_session.load_session()

        if not tab_urls and initial is None and self._setup_needed():
            self.add_new_tab(QUrl(SETUP_URL))
            return

        if not tab_urls:
            self.add_new_tab(initial) if initial is not None else self.add_new_tab()
            return

        # "auto_restore_tabs" açıksa, kullanıcıya hiç sormadan sekmeleri
        # doğrudan geri yükle. Kapalıysa (varsayılan) eski davranış gibi
        # önce onay iste.
        if self.settings.current.get("auto_restore_tabs", False):
            should_restore = True
        else:
            msg = (f"Önceki oturumdan kalan {len(tab_urls)} açık sekme bulundu. Geri yüklensin mi?" if self.lang == "tr"
                   else f"Found {len(tab_urls)} tabs left open from your previous session. Restore them?")
            should_restore = show_modern_confirm(self, msg, title=_t("window.restore_tabs", self.lang), lang=self.lang)

        if should_restore:
            for index, url_str in enumerate(tab_urls):
                self.add_new_tab(QUrl(url_str), switch_to=(index == 0 and initial is None))
            if initial is not None:
                self.add_new_tab(initial)
        else:
            gem_session.clear_session()
            self.add_new_tab(initial) if initial is not None else self.add_new_tab()

    def _new_tab_history_entries(self) -> list:
        """Yeni sekme sayfasının yazarken öneri göstermesi için geçmiş.

        Yalnızca URL + başlık gönderilir; sayfa filtrelemeyi kendi yapar.
        Gizli modda kalıcı geçmiş zaten boş olduğundan liste de boş gelir."""
        entries = []
        for entry in list(self.persistent_history)[:200]:
            url = str(entry.get("url") or "").strip()
            if not url or url.startswith("gem:"):
                continue
            entries.append({"url": url, "title": str(entry.get("title") or "").strip()})
        return entries

    def _new_tab_url(self) -> str:
        url = get_new_tab_url(
            self.settings.current["ui_theme"], self.lang,
            accent_color=gem_theme.get_accent_color(self.settings.current),
            background_image=self.settings.current.get("new_tab_background") or None,
            search_engine=self.settings.current.get("search_engine", "brave"),
            custom_search_url=self.settings.current.get("custom_search_url", ""),
            history_entries=self._new_tab_history_entries(),
        )
        # Dosyayı "kullanımda" olarak işaretle: new_tab.py'nin eski dosya
        # temizliği, başka pencerelerde AÇIK sekmelerin sayfasını silmemeli.
        if url:
            gem_new_tab.register_new_tab_file(QUrl(url).toLocalFile())
        return url

    def _refresh_new_tab_page(self, tab: BrowserTab) -> None:
        if tab.view is not None:
            new_url = self._new_tab_url()
            if new_url and tab.view.url().toString() != new_url:
                # Yeni sekme sayfası kendi arkaplan/logo/favicon
                # kaynaklarını file:// ve https:// olarak çekiyor; bu
                # izinler SAYFA YÜKLENMEDEN önce verilmeli.
                BrowserTab._apply_internal_page_settings(tab.web_page, new_url)
                tab.view.page().runJavaScript(
                    f"window.location.replace({json.dumps(new_url)});")

    def _update_desktop_icon(self, accent_color: str, refresh_cache: bool = True):
        user_icon_dir = os.path.expanduser("~/.local/share/icons/hicolor/256x256/apps")
        os.makedirs(user_icon_dir, exist_ok=True)
        target_path = os.path.join(user_icon_dir, "gem-browser.png")
        pixmap = gem_icons.tinted_logo_pixmap(accent_color, 256)
        if not pixmap.isNull():
            pixmap.save(target_path, "PNG")
            if refresh_cache:
                # gtk-update-icon-cache Pahalıdır ve ağda/ev dizininde
                # SANIYELERCE (senkronizasyonlu sistemlerde dakikalarca)
                # sürebilir; GUI thread'inde subprocess.run ile çağrılırsa
                # arayüz o süre boyunca donuk kalıyordu. Timeout eklendi ve
                # süreç kesildiğinde yutulmadan çıkılıyor.
                try:
                    subprocess.run(
                        ["gtk-update-icon-cache", "-f",
                         os.path.expanduser("~/.local/share/icons/hicolor")],
                        stderr=subprocess.DEVNULL, timeout=10, check=False)
                except subprocess.TimeoutExpired:
                    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                    pass
                except Exception:
                    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                    pass

    def _apply_settings_to_browser(self, reload_tabs: bool = True):
        self.lang = self.settings.current["language"]
        accent = gem_theme.get_accent_color(self.settings.current)
        self.setStyleSheet(gem_build_style(self.settings.current["ui_theme"], accent))

        # Interceptor HER ZAMAN takılı: PDF → görüntüleyici yönlendirmesi
        # buradan geçer; reklam engelleme kapalıysa interceptor kendi
        # içindeki enabled bayrağıyla yalnızca engellemeyi kapatır.
        #
        # ÖNEMLİ (sahiplik): QWebEngineProfile interceptor'ı SAHİPLENMEZ, sadece
        # ham bir pointer tutar; normal pencereler aynı kalıcı profili
        # paylaştığı için son takan pencere "sahip" olur. O pencere kapanınca
        # (ve AdblockInterceptor pencerenin child'ı olduğu için C++ nesnesi
        # yok olurken) profilde BOŞALMIŞ bir pointer kalır ve bir sonraki ağ
        # isteğinde süreç çöker. Bu yüzden kapanışta sahiplik devrediliyor
        # (bkz. closeEvent) — indirme sinyali için zaten yapılan desenin
        # aynısı.
        self.shared_profile.setUrlRequestInterceptor(self.adblock_interceptor)
        # Profildeki interceptor'ın sahibi TEKİLDİR; önceki sahibin bayrağı
        # düşülür (aksi halde iki pencere de kendini sahip sayar ve kapanışta
        # yanlış devir yapılır).
        _profile_key = id(self.shared_profile)
        _previous_owner = _interceptor_owner.get(_profile_key)
        if _previous_owner is not None and _previous_owner is not self:
            _previous_owner._owns_interceptor = False
        _interceptor_owner[_profile_key] = self
        self._owns_interceptor = True
        self.adblock_interceptor.set_enabled(self.settings.current["adblock_enabled"])
        # Gizlilik başlıkları (Sec-GPC / DNT) reklam engellemeden BAĞIMSIZ
        # bir bayraktır: ikisi aynı interceptor'da ama ayrı ayarlanır.
        self.adblock_interceptor.set_privacy_headers(
            bool(self.settings.current.get("privacy_headers", False)))
        self._apply_adblock_exceptions()
        self._apply_spellcheck()
        # HTTPS-Only her sekmenin sayfa katmanına yazılır. Mevcut sayfalar
        # ETKİLENMEZ (yeniden yüklenmez); ayar yalnız bundan sonraki
        # gezinmeleri etkiler — kullanıcının form verisini kaybetmesin.
        https_only = bool(self.settings.current.get("https_only", False))
        nav_watch = self._nav_watch_enabled()
        for _i in range(self.tab_widget.count()):
            _tab = self.tab_widget.widget(_i)
            if isinstance(_tab, BrowserTab) and getattr(_tab, "web_page", None) is not None:
                _tab.web_page.https_only = https_only
                _tab.web_page.nav_watch_enabled = nav_watch
        # Site uyumlu User-Agent: QtWebEngine tokenini temizle (WhatsApp
        # 'Google Chrome 100+' uyarısının çözümü).
        try:
            self.shared_profile.setHttpUserAgent(
                _site_compatible_user_agent(self.shared_profile.httpUserAgent()))
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

        web_settings = self.shared_profile.settings()
        # bool() sarmalayıcıları savunma amaçlı: setAttribute ikinci
        # argümanı Python bool'u değilse TypeError veriyor ve PyQt6 bunu
        # qFatal'e çevirip SÜRECİ çökertiyor. Ayarlar normalde
        # BrowserSettings.load() içindeki _sanitize tarafından bool'a
        # zorlanıyor, ama burada yalnız bool() ile güvenceye almak daha
        # açık ve yerel (aynı fonksiyondaki vpn_on da böyle yazılmış).
        web_settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled,
                                  bool(self.settings.current["js_enabled"]))
        web_settings.setAttribute(QWebEngineSettings.WebAttribute.AutoLoadImages,
                                  bool(self.settings.current["load_images"]))
        # GÜVENLİK: LocalContentCanAccessFileUrls/RemoteUrls BİR PROFIL
        # AYARI OLARAK BURADA AÇILMAZ.
        #
        # Bu bayraklar profil seviyesinde açıkken TÜM sayfalar (tüm web
        # siteleri dahil) miras alıyor: Chrome'daki
        # --allow-file-access-from-files davranışı. Açılan HER yerel HTML
        # dosyasının JS'i fetch('file:///…') ile kullanıcının diskteki TÜM
        # dosyalarını okuyabilir ve yeni Image().src ile dışarı sızdırabilir
        # (CORS gerekmez). Saldırı yüzeyi: Ctrl+O ile açılan HTML, adres
        # çubuğundan yazılan yerel yol (router.py), sürükle-bırak, file://
        # linkler.
        #
        # PDF.js görüntüleyicinin bu erişime ihtiyacı var, ama O BİR SAYFA.
        # Bu yüzden izin sayfa seviyesinde, yalnızca görüntüleyiciye
        # yüklenirken verilir (bkz. BrowserTab._apply_pdf_viewer_settings).
        web_settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        web_settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        # HTML5 tam ekran (YouTube vb.) QtWebEngine'de VARSAYILAN OLARAK
        # KAPALI gelir; bu öznitelik açık olmadan sayfaların
        # requestFullscreen() çağrısı "Fullscreen is not supported" ile
        # reddedilir ve fullScreenRequested sinyali hiç üretilmez.
        # (browser_tab.py'deki _handle_fullscreen_request işleyicisi bu
        # sinyali alıp view'i tam ekran yapar.)
        web_settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        # GÜVENLİK: ekran yakalama profilde KAPALI kalmalı. Açıkken her site,
        # getUserMedia'ya kaynak kimliği vererek HİÇBİR SORU ÇIKMADAN ekran
        # akışı alabiliyor (ölçüldü). Yalnız kullanıcının onayladığı istek
        # süresince, o sayfada açılır (bkz. BrowserTab, screen_share.py).
        web_settings.setAttribute(QWebEngineSettings.WebAttribute.ScreenCaptureEnabled, False)
        # VPN/Tor açıkken WebRTC sızıntısına karşı çalışma anı anahtarı:
        # WebRTC yalnızca genel arayüzlerle sınırlanır (yerel IP adayları
        # engellenir). Tam koruma (--force-webrtc-ip-handling-policy=
        # disable_non_proxied_udp, proxy üzerinden zorlama) için yeniden
        # başlatma gerekir — bkz. main.py.
        vpn_on = bool(self.settings.current.get("vpn_enabled", False))
        try:
            web_settings.setAttribute(
                QWebEngineSettings.WebAttribute.WebRTCPublicInterfacesOnly, vpn_on)
        except AttributeError:
            log.debug("AttributeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass  # eski Qt: öznitelik yok
        # PDF'ler indirme olarak değil, Chrome'daki gibi SEKME İÇİNDE
        # Qt'nin yerleşik görüntüleyicisiyle açılsın.
        try:
            web_settings.setAttribute(QWebEngineSettings.WebAttribute.PdfViewerEnabled, True)
        except AttributeError:
            log.debug("AttributeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass  # eski Qt sürümü (6.4 öncesi): öznitelik yok

        scripts = self.shared_profile.scripts()
        for s in scripts.toList():
            if s.name() == "ForceDarkMode": scripts.remove(s)

        if self.settings.current["force_dark_web"]:
            dark_script = QWebEngineScript()
            dark_script.setSourceCode("(function() { if(window.location.protocol === 'gem:' || window.location.href.indexOf('gem_browser_new_tab') !== -1 || window.location.href.indexOf('gem_pdf_viewer_') !== -1) return; var css = 'html {-webkit-filter: invert(100%) hue-rotate(180deg) !important; filter: invert(100%) hue-rotate(180deg) !important; background: black;} img, video, iframe, canvas {-webkit-filter: invert(100%) hue-rotate(180deg) !important; filter: invert(100%) hue-rotate(180deg) !important;}'; var style = document.createElement('style'); style.type = 'text/css'; style.appendChild(document.createTextNode(css)); document.head.appendChild(style); })();")
            dark_script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            dark_script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
            dark_script.setName("ForceDarkMode")
            scripts.insert(dark_script)

        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if not isinstance(tab, BrowserTab) or tab.is_suspended:
                continue
            if getattr(tab, "view", None) is None:
                continue
            url_str = tab.view.url().toString()
            if _is_new_tab_page_url(url_str):
                self._refresh_new_tab_page(tab)
            elif reload_tabs and not url_str.startswith("gem://"):
                # Yalnız gerçekten sayfa davranışını değiştiren ayarlar
                # için: TÜM sekmeleri her seferinde reload() etmek,
                # kullanıcının başka bir sekmede yazmaya başladığı metni
                # (issue yorumu, form alanı) sessizce yok ediyordu.
                # Ayar değişmediyse hiçbir web sekmesi yenilenmez.
                tab.view.reload()
            elif url_str.startswith("gem://"):
                # gem:// sayfaları veriyi Python'dan alır; reload yerine
                # veri tazelenir (kaydırma konumu ve form durumu korunur).
                self._push_internal_page_data(tab)

        self._refresh_close_buttons()
        self._refresh_toolbar_icons()
        self._rebuild_vertical_sidebar()
        # Askıya alma süresi/canlı sekme sınırı ayarları anında uygulansın.
        self._update_suspend_timers()
        self._enforce_max_live_tabs()

        self._retranslate_chrome()
        # Arama motoru değişmiş olabilir: öneri uç noktasını güncelle.
        self._remote_suggester.set_engine(self.settings.current.get("search_engine", "brave"))
        self._update_url_extras()
        if self.settings.current.get("vault_session_unlock", False):
            self.vault_lock_timer.stop()
        self._apply_vpn()

    def _retranslate_chrome(self):
        """Pencere çerçevesindeki tüm metinler tek sözlükten (i18n.py)."""
        L = self.lang
        self.url_bar.setPlaceholderText(_t("url.placeholder", L))
        for action, key in (
            (self.action_new_tab, "menu.new_tab"), (self.action_reopen_tab, "menu.reopen_tab"),
            (self.action_new_win, "menu.new_window"), (self.action_incognito, "menu.incognito"),
            (self.action_downloads, "menu.downloads"), (self.action_history, "menu.history"),
            (self.action_pwd, "menu.passwords"), (self.action_update_blocklist, "menu.update_blocklist"),
            (self.action_zoom_in, "menu.zoom_in"), (self.action_zoom_out, "menu.zoom_out"),
            (self.action_zoom_reset, "menu.zoom_reset"), (self.action_set_default_browser, "menu.default_browser"),
            (self.action_settings, "menu.settings"), (self.action_find, "menu.find"),
            (self.action_open_file, "menu.open_file"), (self.action_fullscreen, "menu.fullscreen"),
            (self.action_bookmarks_bar, "menu.bookmarks_bar"), (self.action_bookmarks, "menu.bookmark_manager"),
            (self.action_shortcuts, "menu.shortcuts"), (self.action_clear_data, "menu.clear_data"),
            (self.action_print, "menu.print"), (self.action_save_pdf, "menu.save_pdf"),
            (self.action_save_page, "menu.save_page"), (self.action_view_source, "menu.view_source"),
            (self.action_devtools, "menu.devtools"), (self.action_dup_tab, "menu.dup_tab"),
            (self.action_mute_tab, "menu.mute_tab"), (self.action_tab_search, "menu.tab_search"),
            (self.action_compact, "menu.compact"), (self.action_site_adblock, "menu.site_adblock"),
        ):
            action.setText(_t(key, L))
        self.bookmarks_menu.setTitle(_t("menu.bookmarks", L))
        self.more_tools_menu.setTitle(_t("menu.more_tools", L))
        self.extensions_menu.setTitle(_t("menu.extensions", L))
        self._zoom_row.label.setText(_t("menu.zoom", L))
        self._zoom_row.out_btn.setToolTip(_t("menu.zoom_out", L) + "  (Ctrl+-)")
        self._zoom_row.in_btn.setToolTip(_t("menu.zoom_in", L) + "  (Ctrl++)")
        self._zoom_row.pct_btn.setToolTip(_t("menu.zoom_reset", L) + "  (Ctrl+0)")
        self._zoom_row.fs_btn.setToolTip(_t("menu.fullscreen", L) + "  (F11)")

        # Araç çubuğu düğmeleri: ipucu + ekran okuyucu adı.
        for btn, key, shortcut in (
            (self.back_btn, "nav.back", "Alt+←"),
            (self.forward_btn, "nav.forward", "Alt+→"),
            (self.menu_btn, "nav.menu", ""),
            (self.vertical_tabs_btn, "nav.vertical_tabs", ""),
            (self.new_tab_btn, "nav.new_tab", ""),
        ):
            text = _t(key, L)
            btn.setToolTip(f"{text}  ({shortcut})" if shortcut else text)
            btn.setAccessibleName(text)
        self._update_reload_button()
        self.url_bar.setAccessibleName(_t("url.placeholder", L))

    def _current_tab_loading(self) -> bool:
        if not hasattr(self, "tab_widget"):
            return False
        tab = self.current_tab()
        return bool(isinstance(tab, BrowserTab) and not tab.is_suspended
                    and getattr(tab, "_gem_loading", False))

    def _update_reload_button(self):
        """Yüklenirken ↻ yerine ✕ (Durdur) gösterilir — tüm tarayıcılardaki
        standart davranış. Önceden yavaş/asılı bir sayfayı araç çubuğundan
        durdurmanın bir yolu yoktu."""
        if not hasattr(self, "reload_btn"):
            return
        loading = self._current_tab_loading()
        colors = self._theme_colors()
        if loading:
            self.reload_btn.setIcon(gem_icons.get_icon("stop", colors["icon"], colors["disabled"], size=17))
            text, shortcut = _t("nav.stop", self.lang), ""
        else:
            self.reload_btn.setIcon(gem_icons.get_icon("reload", colors["icon"], colors["disabled"], size=17))
            text, shortcut = _t("nav.reload", self.lang), "F5"
        self.reload_btn.setToolTip(f"{text}  ({shortcut})" if shortcut else text)
        self.reload_btn.setAccessibleName(text)

    def _reload_or_stop(self):
        tab = self.current_tab()
        if self._current_tab_loading() and tab.view is not None:
            tab.view.stop()
            tab._gem_loading = False
            self._update_reload_button()
        else:
            self._reload_page()

    def _sync_zoom_row(self):
        tab = self.current_tab()
        pct = 100
        if isinstance(tab, BrowserTab) and not tab.is_suspended and tab.view is not None:
            try:
                pct = tab.view.zoomFactor() * 100
            except RuntimeError:
                pct = 100
        self._zoom_row.set_percent(pct)

    def _toggle_compact_mode(self, checked: bool = None):
        if checked is None:
            checked = not bool(self.settings.current.get("compact_mode", False))
        self.settings.current["compact_mode"] = bool(checked)
        try:
            self.settings.save()
        except Exception:                    # noqa: BLE001
            log.debug("compact_mode kaydedilemedi", exc_info=True)
        self._apply_compact_mode()

    def _reload_gem_pages(self):
        """Açık gem:// sayfaları (ayarlar dâhil) yeni temayla yeniden çizilir;
        renkler sayfanın CSS'ine gömülü olduğu için yenilemeden değişmez."""
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if (isinstance(tab, BrowserTab) and not tab.is_suspended and tab.view is not None
                    and tab.view.url().scheme() == "gem"
                    # Kurulum kendini boyar; yenilense ilk adıma dönerdi.
                    and tab.view.url().host() != "welcome"):
                tab.view.reload()

    def _apply_compact_mode(self):
        """Kompakt görünüm: üst boşluk 6→2px, sekme satırı 34→30px,
        gezinme satırı dolgusu küçülür."""
        compact = bool(self.settings.current.get("compact_mode", False))
        if hasattr(self, "top_drag_strip"):
            self.top_drag_strip.setFixedHeight(2 if compact else 6)
        if hasattr(self, "title_row"):
            self.tab_bar_row.tab_height = 30 if compact else 34
            self.title_row.setFixedHeight(self.tab_bar_row.tab_height)
            self.tab_bar_row._relayout()
        if hasattr(self, "nav_layout"):
            self.nav_layout.setContentsMargins(6, 2 if compact else 5, 6, 2 if compact else 5)
        if getattr(self, "action_compact", None) is not None and self.action_compact.isChecked() != compact:
            self.action_compact.blockSignals(True)
            self.action_compact.setChecked(compact)
            self.action_compact.blockSignals(False)

    def _nav_watch_enabled(self) -> bool:
        """Ağ yokken hızlı hata (beyaz ekran kısaltma) açık mı?

        VPN/Tor açıkken KAPALI: o durumda ad çözümlemesi proxy üzerinden
        yapılır; yerel çözümleme başarısız olsa bile sayfa açılabilir ve
        kullanıcı yanlış bir "ağ yok" sayfası görürdü."""
        if self.is_incognito:
            return False
        return not bool(self.settings.current.get("vpn_enabled", False))

    def _load_and_maybe_update_blocklist(self):
        cached = filter_lists.load_cached_domains()
        if cached: self.adblock_interceptor.set_domains(cached)
        if cached is None or filter_lists.needs_update(): self._start_blocklist_update(silent=True)

    def _start_blocklist_update(self, silent: bool = True):
        if self._blocklist_thread is not None and self._blocklist_thread.isRunning():
            if not silent: show_modern_info(self, _t("window.update_already_in_progress", self.lang), lang=self.lang)
            return
        self._blocklist_thread = BlocklistUpdateThread(self)
        self._blocklist_thread.finished_ok.connect(lambda n: self._on_blocklist_updated(n, silent))
        self._blocklist_thread.finished_err.connect(lambda err: self._on_blocklist_update_failed(err, silent))
        self._blocklist_thread.start()

    def _on_blocklist_updated(self, count: int, silent: bool):
        domains = filter_lists.load_cached_domains()
        if domains:
            self.adblock_interceptor.set_domains(domains)
            for win in _active_windows:
                if win is not self and hasattr(win, "adblock_interceptor"): win.adblock_interceptor.set_domains(domains)
        if not silent: show_modern_info(self, f"Engelleme listesi güncellendi: {count} domain." if self.lang == "tr" else f"Block list updated: {count} domains.", lang=self.lang)

    def _on_blocklist_update_failed(self, err: str, silent: bool):
        if err == "__IN_PROGRESS__":
            if not silent: show_modern_info(self, _t("window.the_list_is_already_being_updated_in_anoth", self.lang), lang=self.lang)
            return
        if not silent: show_modern_info(self, (_t("window.update_failed", self.lang)) + err, lang=self.lang, warning=True)

    def _inject_cookie_banner_hider(self):
        # Bu metod her MainWindow kuruluşunda çağrılır; paylaşılan profile
        # aynı isimli script defalarca eklenip her sayfada N kez
        # enjekte edilmesin diye isim kontrolü yapıyoruz.
        scripts = self.shared_profile.scripts()
        if any(s.name() == "CookieBannerHider" for s in scripts.toList()):
            return
        script = QWebEngineScript()
        script.setSourceCode("(function() { var style = document.createElement('style'); style.textContent = '#cookie-notice, .cc-window, .cookie-banner, #onetrust-consent-sdk, #cmpbox, .CybotCookiebotDialog, #ez-cookie-dialog, .qc-cmp2-container { display: none !important; }'; document.head.appendChild(style); })();")
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
        script.setName("CookieBannerHider")
        self.shared_profile.scripts().insert(script)

    def _setup_toolbar(self):
        # Eski QToolBar kaldırıldı: QMainWindow'un dock alanı yerine
        # merkezi düzende ikinci satır olarak kuruluyor, böylece sıra
        # kesin olarak [başlık/sekme] → [gezinme] → [favoriler] →
        # [içerik] olabiliyor. `self.toolbar` artık bir adaptör (bkz.
        # _ToolbarShim); aşağıdaki addWidget çağrıları aynen çalışır.
        self.nav_row = _LayoutRow("navRow", self.central_widget)
        self.nav_layout = self.nav_row.hbox
        self.toolbar = _ToolbarShim(self.nav_layout)
        self.nav_layout.setContentsMargins(6, 5, 6, 5)
        self.nav_layout.setSpacing(2)
        # Satırı DİZİYE ekle: eskiden QMainWindow.addToolBar() bunu kendi
        # dock alanına koyuyordu, artık merkezi düzen yönetiyor.
        self.main_layout.addWidget(self.nav_row)

        self.back_btn = QToolButton(self)
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.setIconSize(QSize(18, 18))
        self.back_btn.clicked.connect(self._navigate_back)

        self.forward_btn = QToolButton(self)
        self.forward_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.forward_btn.setIconSize(QSize(18, 18))
        self.forward_btn.clicked.connect(self._navigate_forward)

        self.reload_btn = QToolButton(self)
        self.reload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reload_btn.setIconSize(QSize(17, 17))
        self.reload_btn.clicked.connect(self._reload_or_stop)

        self.nav_group = QWidget(self)
        self.nav_group.setObjectName("navGroup")
        nav_layout = QHBoxLayout(self.nav_group)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(2)
        for btn in (self.back_btn, self.forward_btn, self.reload_btn):
            btn.setAutoRaise(True)
            nav_layout.addWidget(btn)
        self.toolbar.addWidget(self.nav_group)

        self.url_bar = AddressBar(self)
        self.url_bar.setObjectName("addressBar")
        # Kalan TÜM genişliği kaplasın: iki uçtaki düğmeler (kenar çubuğu,
        # üç nokta) sağa itilsin.
        self.url_bar.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.url_bar.returnPressed.connect(self._load_url_from_bar)

        # Solda tek simge (kilit / uyarı / dosya / arama), sağda favori
        # yıldızı. QLineEdit GİZLİ aksiyona da yer ayırdığı için sol uçta
        # bilerek tek aksiyon var; kenar boşluğunu AddressBar verir.
        self.security_action = QAction(self)
        self.security_action.setVisible(False)
        self.security_action.triggered.connect(self._on_address_icon)
        self.url_bar.addAction(self.security_action, QLineEdit.ActionPosition.LeadingPosition)

        self.star_action = QAction(self)
        self.star_action.setVisible(False)
        self.star_action.triggered.connect(self._toggle_bookmark)
        self.url_bar.addAction(self.star_action, QLineEdit.ActionPosition.TrailingPosition)

        self._suggestion_popup = None
        self._suggestion_popup_theme = None
        self._current_url_text = ""
        self._current_local_entries = []
        self._remote_suggester = RemoteSuggester(self, engine=self.settings.current.get("search_engine", "brave"))
        self._remote_suggester.suggestions_ready.connect(self._on_remote_suggestions)
        self.url_bar.textEdited.connect(self._on_url_text_edited)
        self.url_bar.installEventFilter(self)
        self.toolbar.addWidget(self.url_bar)

        # QLabel yerine QToolButton: metnin yanında ay İKONU gösterilebilsin
        # (eskiden "🌙 2/5" emojisiyle yazılıyordu). Tıklanınca sekme arama
        # açılır; uyuyan sekmeler orada işaretli görünür.
        self.sleep_status_label = QToolButton(self)
        self.sleep_status_label.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.sleep_status_label.setAutoRaise(True)
        self.sleep_status_label.setIconSize(QSize(14, 14))
        self.sleep_status_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sleep_status_label.clicked.connect(self._tab_search)
        self.sleep_status_label.hide()
        self.toolbar.addWidget(self.sleep_status_label)

        self.vertical_tabs_btn = QToolButton(self)
        self.vertical_tabs_btn.setIconSize(QSize(18, 18))
        self.vertical_tabs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vertical_tabs_btn.setAutoRaise(True)
        self.vertical_tabs_btn.clicked.connect(self._toggle_vertical_tabs)
        self.toolbar.addWidget(self.vertical_tabs_btn)

        self.menu_btn = QToolButton(self)
        self.menu_btn.setIconSize(QSize(18, 18))

        self.main_menu = QMenu(self)
        self.action_new_tab = QAction("", self)
        self.action_new_tab.setShortcut("Ctrl+T")
        self.action_new_tab.triggered.connect(lambda: self.add_new_tab())

        self.action_reopen_tab = QAction("", self)
        self.action_reopen_tab.setShortcut("Ctrl+Shift+T")
        self.action_reopen_tab.triggered.connect(self._reopen_closed_tab)

        self.action_new_win = QAction("", self)
        self.action_new_win.setShortcut("Ctrl+N")
        self.action_new_win.triggered.connect(self._open_new_window)

        self.action_incognito = QAction("", self)
        self.action_incognito.setShortcut("Ctrl+Shift+N")
        self.action_incognito.triggered.connect(self._open_incognito_window)

        self.action_downloads = QAction("", self)
        self.action_downloads.setShortcut("Ctrl+J")
        self.action_downloads.triggered.connect(self._open_downloads_dialog)

        self.action_history = QAction("", self)
        self.action_history.setShortcut("Ctrl+H")
        self.action_history.triggered.connect(self._open_history)

        self.action_pwd = QAction("", self)
        self.action_pwd.triggered.connect(self._open_password_manager)

        self.action_update_blocklist = QAction("", self)
        self.action_update_blocklist.triggered.connect(lambda: self._start_blocklist_update(silent=False))

        self.action_zoom_in = QAction("", self)
        self.action_zoom_in.setShortcuts([QKeySequence("Ctrl++"), QKeySequence("Ctrl+=")])
        self.action_zoom_in.triggered.connect(self._zoom_in)

        self.action_zoom_out = QAction("", self)
        self.action_zoom_out.setShortcut(QKeySequence("Ctrl+-"))
        self.action_zoom_out.triggered.connect(self._zoom_out)

        self.action_zoom_reset = QAction("", self)
        self.action_zoom_reset.setShortcut(QKeySequence("Ctrl+0"))
        self.action_zoom_reset.triggered.connect(self._zoom_reset)

        self.action_set_default_browser = QAction("", self)
        self.action_set_default_browser.triggered.connect(self._set_as_default_browser)

        self.action_settings = QAction("", self)
        self.action_settings.triggered.connect(self._open_settings)

        # Ctrl+F (sayfada ara) ve F5/Ctrl+R (yenile) QAction kısayolu olarak
        # tanımlanır: keyPressEvent'e koyulan kısayollar, odak web
        # görünümündeyken Chromium tarafından tüketildiği için HİÇ
        # tetiklenmezdi; QAction shortcut'ları Qt'nin ShortcutOverride
        # mekanizmasıyla bu durumda da çalışır.
        self.action_find = QAction("", self)
        self.action_find.setShortcut(QKeySequence.StandardKey.Find)
        self.action_find.triggered.connect(self._find_in_page)

        self.action_full_reload = QAction(self)
        # StandardKey.Refresh platforma/masaüstüne göre farklı tanımlanabilir;
        # F5'in HER ORTAMDA çalışması için kısayolları açıkça listeliyoruz.
        self.action_full_reload.setShortcuts([QKeySequence("F5"), QKeySequence("Ctrl+R")])
        self.action_full_reload.triggered.connect(self._reload_page)

        # F11: pencere genelinde tam ekran. Eskiden hiçbir kısayol/aksiyon
        # tanımlı olmadığı için F11 hiçbir şey yapmıyordu.
        self.action_fullscreen = QAction("", self)
        self.action_fullscreen.setShortcut(QKeySequence("F11"))
        self.action_fullscreen.triggered.connect(self._toggle_window_fullscreen)
        # Pencereye de eklenir: yalnızca menüde bulunan bir eylemin
        # kısayolu QAction::WindowShortcut bağlamında güvenilir çalışmıyor
        # (bkz. eventFilter içindeki F11 notu).
        self.addAction(self.action_fullscreen)

# Ctrl+Shift+B: favoriler cubugunu ac/kapat (Chrome standardi).
        # OnAYLI (checkable) cunku cubugun gorunur olup olmadigi bir
        # durumdur; tercih gem_settings.json'a yazilir.
        self.action_bookmarks_bar = QAction("", self)
        self.action_bookmarks_bar.setCheckable(True)
        self.action_bookmarks_bar.setShortcut(QKeySequence("Ctrl+Shift+B"))
        self.action_bookmarks_bar.triggered.connect(self._toggle_bookmarks_bar)

        # Ctrl+Shift+O: favoriler yöneticisi (Chrome/Firefox standardı).
        self.action_bookmarks = QAction("", self)
        self.action_bookmarks.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.action_bookmarks.triggered.connect(self._open_bookmarks_manager)

        # Ctrl+/ : klavye kısayolları yardımı. Kısayollar var ama kullanıcı
        # bilmiyordu; liste sayfası bu bilgiyi tek yerde toplar.
        self.action_shortcuts = QAction("", self)
        self.action_shortcuts.setShortcuts([QKeySequence("Ctrl+/"),
                                            QKeySequence("F1")])
        self.action_shortcuts.triggered.connect(self._open_shortcuts)

        # --- Klavye kısayol paketi (Chrome/Firefox standartları) ---
        # NOT: Bu tuşlardan Chromium'un ShortcutOverride ile rezerve
        # ettikleri (Ctrl+W, Ctrl+Tab, Ctrl+1..9, Alt+Yön) QAction üzerinden
        # tetiklenmeyebilir; hepsinin karşılığı app-level eventFilter'da da
        # vardır (bkz. eventFilter) — ikisi birbirini tamamlar, çifte
        # tetiklenme olmaz (kısayol tüketilirse KeyPress teslim edilmez).
        self.action_focus_url = QAction(self)
        self.action_focus_url.setShortcut(QKeySequence("Ctrl+L"))
        self.action_focus_url.triggered.connect(self._focus_url_bar)

        self.action_open_file = QAction("", self)
        self.action_open_file.setShortcut(QKeySequence("Ctrl+O"))
        self.action_open_file.triggered.connect(self._open_file_dialog)

        # --- Sayfa ve sekme eylemleri ---
        self.action_print = QAction("", self)
        self.action_print.setShortcut(QKeySequence("Ctrl+P"))
        self.action_print.triggered.connect(self._print_page)

        self.action_save_pdf = QAction("", self)
        self.action_save_pdf.triggered.connect(self._save_page_as_pdf)

        self.action_save_page = QAction("", self)
        self.action_save_page.setShortcut(QKeySequence("Ctrl+S"))
        self.action_save_page.triggered.connect(self._save_page)

        self.action_view_source = QAction("", self)
        self.action_view_source.setShortcut(QKeySequence("Ctrl+U"))
        self.action_view_source.triggered.connect(self._view_source)

        self.action_devtools = QAction("", self)
        self.action_devtools.setShortcut(QKeySequence("F12"))
        self.action_devtools.triggered.connect(self._toggle_devtools)

        self.action_dup_tab = QAction("", self)
        self.action_dup_tab.triggered.connect(lambda: self._duplicate_tab())

        self.action_mute_tab = QAction("", self)
        self.action_mute_tab.setShortcut(QKeySequence("Ctrl+M"))
        self.action_mute_tab.triggered.connect(lambda: self._toggle_tab_mute())

        self.action_tab_search = QAction("", self)
        self.action_tab_search.setShortcut(QKeySequence("Ctrl+Shift+A"))
        self.action_tab_search.triggered.connect(self._tab_search)

        self.action_clear_data = QAction("", self)
        self.action_clear_data.setShortcut(QKeySequence("Ctrl+Shift+Delete"))
        self.action_clear_data.triggered.connect(self._open_clear_data)

        self.action_close_tab_ks = QAction(self)
        self.action_close_tab_ks.setShortcut(QKeySequence("Ctrl+W"))
        self.action_close_tab_ks.triggered.connect(
            lambda: self.close_tab(self.tab_widget.currentIndex()))

        self.action_next_tab = QAction(self)
        self.action_next_tab.setShortcut(QKeySequence("Ctrl+Tab"))
        self.action_next_tab.triggered.connect(lambda: self._cycle_tab(1))

        self.action_prev_tab = QAction(self)
        self.action_prev_tab.setShortcut(QKeySequence("Ctrl+Shift+Tab"))
        self.action_prev_tab.triggered.connect(lambda: self._cycle_tab(-1))

        self.action_alt_back = QAction(self)
        self.action_alt_back.setShortcut(QKeySequence("Alt+Left"))
        self.action_alt_back.triggered.connect(self._navigate_back)

        self.action_alt_forward = QAction(self)
        self.action_alt_forward.setShortcut(QKeySequence("Alt+Right"))
        self.action_alt_forward.triggered.connect(self._navigate_forward)

        # Kompakt görünüm: başlık üstü boşluk, satır yükseklikleri ve
        # adres çubuğu dolgusu küçülür; içerik alanına yer kazandırır.
        self.action_compact = QAction("", self)
        self.action_compact.setCheckable(True)
        self.action_compact.setChecked(bool(self.settings.current.get("compact_mode", False)))
        self.action_compact.triggered.connect(self._toggle_compact_mode)

        self.action_site_adblock = QAction("", self)
        self.action_site_adblock.setCheckable(True)
        self.action_site_adblock.triggered.connect(lambda: self._toggle_site_adblock())

        self._tab_number_actions = []
        for n in range(1, 10):
            act = QAction(self)
            act.setShortcut(QKeySequence(f"Ctrl+{n}"))
            act.triggered.connect(lambda checked=False, num=n: self._goto_tab_number(num))
            self._tab_number_actions.append(act)

        # Her eylemin KENDİ ikonu var (eskiden "window" 4, "download" 3,
        # "shield"/"star" 2'şer eylemde tekrar ediyordu).
        self._menu_action_icons = {
            self.action_new_tab: "plus", self.action_reopen_tab: "undo", self.action_new_win: "new-window",
            self.action_incognito: "incognito", self.action_downloads: "download", self.action_history: "history",
            self.action_pwd: "lock", self.action_update_blocklist: "shield",
            self.action_set_default_browser: "check-circle",
            self.action_settings: "settings", self.action_zoom_in: "zoom-in", self.action_zoom_out: "zoom-out",
            self.action_zoom_reset: "zoom-reset", self.action_fullscreen: "fullscreen",
            self.action_clear_data: "eraser", self.action_print: "printer",
            self.action_save_pdf: "pdf", self.action_save_page: "save",
            self.action_view_source: "code", self.action_devtools: "terminal",
            self.action_dup_tab: "copy", self.action_mute_tab: "volume-off",
            self.action_tab_search: "tabs", self.action_bookmarks_bar: "bookmark-bar",
            self.action_bookmarks: "folder", self.action_shortcuts: "keyboard",
            self.action_find: "find", self.action_compact: "sidebar",
            self.action_site_adblock: "eye",
        }

        # Menüden çıkan (zoom satırına taşınan) eylemlerin kısayolları
        # pencereye bağlı kalsın.
        for act in (self.action_zoom_in, self.action_zoom_out, self.action_zoom_reset):
            self.addAction(act)

        # --- Ana menü: 30 düz satır yerine gruplanmış ~16 satır ---------
        # Düşük ekranlarda (≈768px) QMenu iki sütuna bölünüyordu.
        self.main_menu.addActions([self.action_new_tab, self.action_reopen_tab,
                                   self.action_new_win, self.action_incognito])
        self.main_menu.addSeparator()

        # Yakınlaştırma: tek satır  −  100%  +  │ ⛶
        self._zoom_row = MenuZoomRow(
            on_out=lambda: (self._zoom_out(), self._sync_zoom_row()),
            on_in=lambda: (self._zoom_in(), self._sync_zoom_row()),
            on_reset=lambda: (self._zoom_reset(), self._sync_zoom_row()),
            on_fullscreen=lambda: (self.main_menu.close(), self._toggle_window_fullscreen()),
            parent=self.main_menu)
        self._zoom_row_action = QWidgetAction(self.main_menu)
        self._zoom_row_action.setDefaultWidget(self._zoom_row)
        self.main_menu.addAction(self._zoom_row_action)
        self.main_menu.aboutToShow.connect(self._sync_zoom_row)
        self.main_menu.addSeparator()

        self.main_menu.addActions([self.action_downloads, self.action_history])
        self.bookmarks_menu = QMenu(self.main_menu)
        self.bookmarks_menu.addActions([self.action_bookmarks, self.action_bookmarks_bar])
        self.main_menu.addMenu(self.bookmarks_menu)
        self.main_menu.addAction(self.action_pwd)
        self.extensions_menu = QMenu(self.main_menu)
        self.main_menu.addMenu(self.extensions_menu)
        self.main_menu.aboutToShow.connect(self._sync_feature_menu)
        self.main_menu.addSeparator()

        self.main_menu.addActions([self.action_find, self.action_print])
        self.more_tools_menu = QMenu(self.main_menu)
        self.more_tools_menu.addActions([self.action_save_page, self.action_save_pdf])
        self.more_tools_menu.addSeparator()
        self.more_tools_menu.addActions([self.action_tab_search, self.action_dup_tab, self.action_mute_tab])
        self.more_tools_menu.addSeparator()
        self.more_tools_menu.addActions([self.action_clear_data, self.action_site_adblock,
                                         self.action_update_blocklist])
        self.more_tools_menu.addSeparator()
        self.more_tools_menu.addActions([self.action_view_source, self.action_devtools])
        self.main_menu.addMenu(self.more_tools_menu)
        self.main_menu.addSeparator()

        self.main_menu.addActions([self.action_settings, self.action_shortcuts])
        self.main_menu.addSeparator()
        self.main_menu.addActions([self.action_compact, self.action_set_default_browser])

        self.menu_btn.setMenu(self.main_menu)
        self.menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.toolbar.addWidget(self.menu_btn)
        self._refresh_toolbar_icons()

    def _app_icon(self) -> QIcon:
        return _load_app_icon(gem_theme.get_accent_color(self.settings.current))

    def _theme_colors(self) -> dict:
        accent = gem_theme.get_accent_color(self.settings.current)
        pal = gem_styles_palette(self.settings.current["ui_theme"])
        return {"accent": accent, "icon": pal["icon"], "icon_muted": pal["icon_muted"],
                "disabled": pal["icon_disabled"]}

    def _refresh_toolbar_icons(self):
        colors = self._theme_colors()
        accent, disabled = colors["accent"], colors["disabled"]
        # _update_desktop_icon diske PNG yazar + gtk-update-icon-cache
        # çalıştırır; her tazelemede (ve her yeni sekmede) tekrarlanmasın
        # diye yalnızca vurgu rengi gerçekten değiştiğinde çağrılıyor.
        # AÇILIŞTA: yazım ertelenir (pencere gösterildikten ~2 sn sonra,
        # arka planda) — gtk-update-icon-cache açılışı geciktirmesin.
        if accent != getattr(self, "_last_desktop_icon_accent", None):
            self._last_desktop_icon_accent = accent
            # ASENKRON: _update_desktop_icon diske PNG yazıp
            # gtk-update-icon-cache çalıştırıyor (timeout=10); kendi
            # yorumuna göre bu saniyeler sürebiliyor. Yalnız AÇILIŞ
            # yolu ertelenmişti; vurgu rengi DEĞİŞTİĞİNDE (Ayarlar'da
            # "Kaydet") aynı çağrı GUI thread'inde senkron çalışıyor ve
            # tema değişiminde arayüzü donduruyordu.
            self._desktop_icon_written = True
            QTimer.singleShot(0, lambda a=accent: self._update_desktop_icon(a, refresh_cache=True))
        elif not getattr(self, "_desktop_icon_written", False):
            self._desktop_icon_written = True
            QTimer.singleShot(2000, lambda: self._update_desktop_icon(accent, refresh_cache=False))
        # Araç çubuğu ve menü ikonları NÖTR: vurgu rengi yalnız durum anlatır
        # (odak, seçim, favori), süs olarak kullanılmaz.
        pal = gem_styles_palette(self.settings.current["ui_theme"])
        icon, muted = pal["icon"], pal["icon_muted"]
        self.back_btn.setIcon(gem_icons.get_icon("back", icon, disabled, size=18))
        self.forward_btn.setIcon(gem_icons.get_icon("forward", icon, disabled, size=18))
        self._update_reload_button()
        self.menu_btn.setIcon(gem_icons.get_icon("dots", icon, size=18))
        if hasattr(self, "vertical_tabs_btn"):
            self.vertical_tabs_btn.setIcon(gem_icons.get_icon("sidebar", icon, size=18))

        for action, icon_name in self._menu_action_icons.items():
            action.setIcon(gem_icons.get_icon(icon_name, muted, size=16))
        self.bookmarks_menu.setIcon(gem_icons.get_icon("star-outline", muted, size=16))
        self.extensions_menu.setIcon(gem_icons.get_icon("puzzle", muted, size=16))
        self.more_tools_menu.setIcon(gem_icons.get_icon("more-tools", muted, size=16))
        self._zoom_row.apply_style(pal, accent)
        self._zoom_row.out_btn.setIcon(gem_icons.get_icon("minus", icon, size=16))
        self._zoom_row.in_btn.setIcon(gem_icons.get_icon("plus", icon, size=16))
        self._zoom_row.fs_btn.setIcon(gem_icons.get_icon("fullscreen", icon, size=16))

        for name in ("new_tab_btn", "_sidebar_new_tab_btn"):
            if hasattr(self, name):
                getattr(self, name).setPlusColor(icon)
        if hasattr(self, "sidebar_pin_btn"):
            self._update_sidebar_pin_button()
            self.sidebar_dl_btn.setIcon(gem_icons.get_icon("download", muted, size=16))
            self.sidebar_hist_btn.setIcon(gem_icons.get_icon("history", muted, size=16))
            self.sidebar_set_btn.setIcon(gem_icons.get_icon("settings", muted, size=16))

        tab_bar = self.tab_widget.tabBar() if hasattr(self, "tab_widget") else None
        if tab_bar is not None and hasattr(tab_bar, "set_accent_color"):
            tab_bar.set_accent_color(accent)

        # Pencere düğmeleri artık yerleşik (WM'ye ait) ve vurgu rengi
        # boyanamaz; o yüzden burada yalnız sekme çubuğu güncellenir.

        # Favoriler çubuğu açıksa menüdeki onay kutusu ayarlı olmalı.
        if getattr(self, "action_bookmarks_bar", None) is not None:
            wanted = bool(self.settings.current.get("bookmarks_bar"))
            if self.action_bookmarks_bar.isChecked() != wanted:
                self.action_bookmarks_bar.blockSignals(True)
                self.action_bookmarks_bar.setChecked(wanted)
                self.action_bookmarks_bar.blockSignals(False)

        app_icon = self._app_icon()
        self.setWindowIcon(app_icon)
        if hasattr(self, "tab_widget"):
            for i in range(self.tab_widget.count()):
                tab = self.tab_widget.widget(i)
                if isinstance(tab, BrowserTab):
                    url_str = tab.saved_url.toString() if tab.is_suspended else (tab.view.url().toString() if tab.view is not None else "")
                    if _is_gem_internal_page(url_str):
                        self.tab_widget.setTabIcon(i, app_icon)
                    elif url_str.startswith("gem://"):
                        self._apply_internal_page_chrome(tab)

        # Koyu zeminde siyah simgeler beyazlatılıyor; tema değişince yenile.
        theme = self.settings.current["ui_theme"]
        if getattr(self, "_bookmarks_bar_theme", theme) != theme:
            self._refresh_bookmarks_bar()
        self._bookmarks_bar_theme = theme

        self._update_nav_buttons()
        self._style_vertical_sidebar()

    def _suggestable_bookmarks(self) -> list:
        """Adres çubuğu önerileri için TÜM favoriler (klasörler dâhil).

        Yalnız kök seviye listelenirse, klasöre taşınmış bir favori adres
        çubuğunda hiç aranamaz — kullanıcı onu "favorilerimde yok" sanar.
        """
        return [{"name": b.get("name") or b.get("url"), "url": b.get("url") or ""}
                for b in gem_bookmarks.all_bookmarks()]

    def _update_nav_buttons(self):
        tab_widget = getattr(self, "tab_widget", None)
        if tab_widget is None: return
        tab = self.current_tab()
        if tab is None or tab.is_suspended or tab.view is None:
            self.back_btn.setEnabled(False)
            self.forward_btn.setEnabled(False)
            return
        history = tab.view.history()
        self.back_btn.setEnabled(history.canGoBack())
        self.forward_btn.setEnabled(history.canGoForward())

    def _on_url_text_edited(self, text: str):
        text = text.strip()
        self._current_url_text = text
        if not text:
            self._hide_suggestions()
            self._remote_suggester.cancel()
            return
        local = gather_local_suggestions(text, self._suggestable_bookmarks(),
                                         self.session_history)
        self._current_local_entries = [{"kind": e["kind"], "title": e["title"], "subtitle": e["subtitle"], "value": e["url"]} for e in local]
        self._render_suggestions(text, remote_items=[])
        if self.settings.current.get("search_suggestions", True): self._remote_suggester.request(text)
        else: self._remote_suggester.cancel()

    def _on_remote_suggestions(self, query: str, items: list):
        if query == self._current_url_text:
            self._render_suggestions(query, items)

    def _render_suggestions(self, text: str, remote_items: list):
        entries = []
        seen_values = set()
        engine = self.settings.current.get("search_engine", "brave")
        engine_label = search_engine_label(engine, self.lang)
        entries.append({"kind": "search", "title": f'“{text}” için ara' if self.lang == "tr" else f'Search for “{text}”', "subtitle": engine_label, "value": text, "primary": True})
        seen_values.add(text.lower())
        for e in self._current_local_entries:
            if e["value"].lower() not in seen_values:
                entries.append(e)
                seen_values.add(e["value"].lower())
        for s in remote_items:
            if s.lower() not in seen_values:
                entries.append({"kind": "search", "value": s, "title": s, "subtitle": _t("window.search_suggestion", self.lang)})
                seen_values.add(s.lower())
        self._show_suggestions(entries, query=text)

    def _show_suggestions(self, entries: list, query: str = ""):
        theme = "light" if self.settings.current["ui_theme"] == "light" else "dark"
        accent = gem_theme.get_accent_color(self.settings.current)
        popup_key = (theme, accent)
        # Tema VEYA vurgu rengi değiştiyse popup'ı yeniden kur — satır
        # vurguları vurgu renginden türetildiği için sadece tema takibi
        # yetmezdi (renk değişince eski renkli popup ekranda kalırdı).
        if self._suggestion_popup is None or getattr(self, "_suggestion_popup_key", None) != popup_key:
            if self._suggestion_popup is not None:
                self._suggestion_popup.hide()
                self._suggestion_popup.deleteLater()
            self._suggestion_popup = SuggestionPopup(self, theme=theme, accent=accent)
            self._suggestion_popup.item_chosen.connect(self._on_suggestion_chosen)
            self._suggestion_popup_key = popup_key

        # Genişlik ÖNCE: metinler ona göre kısaltılıyor.
        self._suggestion_popup.setFixedWidth(self.url_bar.width())
        self._suggestion_popup.set_entries(entries, query=query)
        self._suggestion_popup.position_below(self.url_bar)
        self._suggestion_popup.show()

    def _hide_suggestions(self):
        if self._suggestion_popup is not None: self._suggestion_popup.hide()

    def _on_suggestion_chosen(self, kind: str, value: str):
        self._hide_suggestions()
        self._remote_suggester.cancel()
        tab = self.current_tab()
        if not tab: return
        if tab.is_suspended: tab.restore()
        self._enforce_max_live_tabs()

        if kind in ("bookmark", "history"):
            self._set_url_bar_text(value)
            tab.view.setUrl(QUrl(value))
        else:
            self._set_url_bar_text(value)
            tab.view.setUrl(QUrl(build_search_url(
                value,
                self.settings.current.get("search_engine", "brave"),
                self.settings.current.get("custom_search_url", ""),
            )))
        self.url_bar.clearFocus()

    def _fullscreen_view_tab(self):
        """Video tam ekranında olan (view'i bağımsız pencere yapılmış) sekmeyi
        döndürür; yoksa None."""
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if isinstance(tab, BrowserTab) and getattr(tab, "_is_fullscreen_view", False):
                return tab
        return None

    def eventFilter(self, obj, event):
        if obj is self.url_bar and self._suggestion_popup is not None and self._suggestion_popup.isVisible():
            if event.type() == event.Type.KeyPress:
                key = event.key()
                if key == Qt.Key.Key_Down:
                    self._suggestion_popup.move_selection(1)
                    return True
                if key == Qt.Key.Key_Up:
                    self._suggestion_popup.move_selection(-1)
                    return True
                if key == Qt.Key.Key_Escape:
                    self._hide_suggestions()
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    entry = self._suggestion_popup.current_entry()
                    if entry is not None:
                        self._on_suggestion_chosen(entry[0], entry[1])
                        return True
            elif event.type() == event.Type.FocusOut:
                QTimer.singleShot(150, self._hide_suggestions)

        # --- Uygulama genelinde tuş yakalama (bkz. __init__ notu) ---
        # QAction kısayolları, Chromium'un ShortcutOverride ile rezerve
        # ettiği tuşlarda (F5/Ctrl+R/ESC) çalışmaz; bu tuşlar burada,
        # teslimatın en erken noktasında yakalanır. F5 QAction'ı bilerek
        # duruyor: odak web görünümünde DEĞİLken (ör. araç çubuğu) yine
        # QAction üzerinden çalışır; ikisi asla çifte tetiklenmez (kısayol
        # tüketilirse KeyPress teslim edilmez; teslim edilirse QAction
        # zaten ateşlenmemiştir).
        #
        # Çoklu pencere notu: her MainWindow bu filtreyi kurar; yalnızca
        # OLAYIN ait olduğu pencere işlemeli. F5/Ctrl+F için "aktif pencere
        # benim"; ESC için ek olarak "aktif pencere, benim sekmemin
        # bağımsız tam ekran görüntüleyicisi" durumu da geçerlidir (video
        # tam ekranındayken aktif pencere MainWindow değil, view'in
        # kendisidir).
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            tab_fs = self._fullscreen_view_tab()
            fs_window_active = (
                tab_fs is not None
                and QApplication.activeWindow() is tab_fs.view
            )
            window_active = self.isActiveWindow()

            if key == Qt.Key.Key_F5 or (ctrl and key == Qt.Key.Key_R):
                if window_active or fs_window_active:
                    self._reload_page()
                    return True
            elif key == Qt.Key.Key_Escape:
                if tab_fs is not None and (window_active or fs_window_active):
                    # Sayfa tarafının fullscreen durumunu da düzgün kapat.
                    if tab_fs.web_page is not None:
                        try:
                            tab_fs.web_page.runJavaScript(
                                "if(document.fullscreenElement){document.exitFullscreen();}")
                        except RuntimeError:
                            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                            pass
                    tab_fs._exit_view_fullscreen()
                    return True
            elif ctrl and key == Qt.Key.Key_F:
                if window_active or fs_window_active:
                    self._find_in_page()
                    return True
            elif key == Qt.Key.Key_F12:
                if window_active or fs_window_active:
                    self._toggle_devtools()
                    return True
            elif key == Qt.Key.Key_F11:
                # NEDEN burada? `action_fullscreen` yalnızca ana menüde
                # bulunuyor; pencereye addAction() ile EKLENMEDİĞİ için
                # QAction kısayolu güvenilir değil. Ölçüldü: ilk F11 tam
                # ekrana geçiyordu, ikinci F11 hiçbir şey yapmıyordu —
                # çünkü tam ekrana girince üst satırlar gizleniyor ve
                # odak web görünümüne düşüyor, tuş oraya gidiyordu.
                # Bu filtre, teslimatın EN ERKEN noktasında olduğu için
                # odak nereye düşerse düşsün yakalar.
                if window_active or fs_window_active:
                    self._toggle_window_fullscreen()
                    return True
            elif ctrl and key == Qt.Key.Key_P:
                if window_active:
                    self._print_page()
                    return True
            elif ctrl and key == Qt.Key.Key_D:
                if window_active:
                    self._toggle_bookmark()
                    return True
            elif ctrl and key == Qt.Key.Key_S:
                if window_active:
                    self._save_page()
                    return True
            elif ctrl and key == Qt.Key.Key_U:
                if window_active:
                    self._view_source()
                    return True
            elif ctrl and key == Qt.Key.Key_M:
                if window_active:
                    self._toggle_tab_mute()
                    return True
            elif ctrl and shift and key == Qt.Key.Key_A:
                if window_active:
                    self._tab_search()
                    return True
            elif ctrl and shift and key == Qt.Key.Key_Delete:
                if window_active:
                    self._open_clear_data()
                    return True
            elif ctrl and key == Qt.Key.Key_W:
                if window_active:
                    self.close_tab(self.tab_widget.currentIndex())
                    return True
            elif ctrl and key == Qt.Key.Key_L:
                if window_active:
                    self._focus_url_bar()
                    return True
            elif ctrl and key == Qt.Key.Key_Tab:
                if window_active:
                    self._cycle_tab(1)
                    return True
            elif ctrl and key == Qt.Key.Key_Backtab:
                if window_active:
                    self._cycle_tab(-1)
                    return True
            elif key == Qt.Key.Key_Left and event.modifiers() & Qt.KeyboardModifier.AltModifier:
                if window_active or fs_window_active:
                    self._navigate_back()
                    return True
            elif key == Qt.Key.Key_Right and event.modifiers() & Qt.KeyboardModifier.AltModifier:
                if window_active or fs_window_active:
                    self._navigate_forward()
                    return True
            elif ctrl and Qt.Key.Key_1 <= key <= Qt.Key.Key_9:
                if window_active:
                    self._goto_tab_number(key - Qt.Key.Key_0)
                    return True
        return super().eventFilter(obj, event)

    def _open_new_window(self):
        # NOT: _active_windows kaydı MainWindow.__init__ içinde yapılır
        # (window.py:504). Burada tekrar eklemek pencereyi LİSTEDE İKİ KEZ
        # buluyordu; closeEvent yalnız BİR kopyayı sildiği için kapanmış
        # pencere listede kalıyor, oturum kaydı kalıcı olarak atlanıyor ve
        # main.py:268 ölü pencereye URL açıyordu.
        MainWindow().show()

    def _open_incognito_window(self):
        MainWindow(profile=QWebEngineProfile()).show()

    def _create_page_for_new_window(self, window_type):
        if window_type in (QWebEnginePage.WebWindowType.WebBrowserWindow, QWebEnginePage.WebWindowType.WebDialog):
            # MainWindow, kurucudaki _startup_initial_url sayesinde zaten TEK
            # bir about:blank sekmesiyle açılır; eskiden hem kurucu hem de
            # aşağıdaki add_new_tab birer sekme açtığı için her popup/target=
            # _blank penceresi fazladan bir "Yeni Sekme" ile gelirdi.
            blank = QUrl("about:blank")
            new_win = (MainWindow(profile=self.shared_profile, initial_url=blank)
                       if self.is_incognito else MainWindow(initial_url=blank))
            new_win.show()
            tab = new_win.current_tab()
            return tab.web_page if tab is not None else new_win.add_new_tab(blank).web_page
        else:
            return self.add_new_tab(QUrl("about:blank"), switch_to=(window_type != QWebEnginePage.WebWindowType.WebBrowserBackgroundTab)).web_page

    def _find_or_create_internal_tab(self, gem_url: str, switch_to: bool = True):
        """gem:// sayfasını AÇIK bir sekmede bul, yoksa yeni sekme aç.

        Chrome davranışı: "Ayarlar" ikinci kez tıklandığında yeni sekme
        açılmaz, zaten açık olan sekmeye odaklanılır. Karşılaştırma
        şema+host üzerinden yapılır (tam URL değil: gem://settings ile
        gem://settings/clear-data aynı sayfa ailesidir).
        """
        target = QUrl(gem_url)
        host = (target.host() or "").lower()
        for i in range(self.tab_widget.count()):
            t = self.tab_widget.widget(i)
            if not isinstance(t, BrowserTab) or getattr(t, "view", None) is None:
                continue
            try:
                cur = t.view.url()
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                continue
            if cur.scheme().lower() == target.scheme().lower() \
                    and (cur.host() or "").lower() == host:
                if switch_to:
                    self.tab_widget.setCurrentIndex(i)
                    # Askıya alınmış sekme ise uyandır (aksi halde boş görünür)
                    if getattr(t, "is_suspended", False):
                        t.restore()
                    self._push_internal_page_data(t)
                return t
        tab = self.add_new_tab(target, switch_to=switch_to)
        return tab

    def _open_downloads_dialog(self):
        return self._find_or_create_internal_tab("gem://downloads")

    def _open_history(self):
        return self._find_or_create_internal_tab("gem://history")

    def _open_settings(self):
        return self._find_or_create_internal_tab("gem://settings")

    def _open_bookmarks_manager(self):
        """Ctrl+Shift+O: favoriler yöneticisi (gem://bookmarks).

        Chrome/Firefox standardı aynı tuşu kullanır. Sayfa YOKSA açılır;
        varsa o sekmeye odaklanılır. Seçili klasör pencerede saklanır ki
        sayfa kapatılıp yeniden açıldığında kullanıcı aynı yere dönsün
        (bkz. internal_pages.bookmarks_payload).
        """
        if not hasattr(self, "_bookmarks_page_folder"):
            self._bookmarks_page_folder = ""
        return self._find_or_create_internal_tab("gem://bookmarks")

    def _open_shortcuts(self):
        """Ctrl+/ : klavye kısayolları yardım sayfası."""
        return self._find_or_create_internal_tab("gem://shortcuts")

    def _open_settings_at(self, anchor: str):
        """gem://settings'i aç ve sayfa hazır olunca verilen bölüme kaydır.

        Yeni sekmedeki "Vurgu rengini değiştir" bağlantısı buraya bağlanır.
        Sekme YENİ açıldığında sayfa henüz yüklenmemiş olabileceği için
        odaklama `loadFinished` sonrasına bırakılır; hazır bir sekme bulunursa
        doğrudan uygulanır."""
        tab = self._open_settings()
        if not isinstance(tab, BrowserTab) or getattr(tab, "view", None) is None:
            return tab
        script = "try{location.hash='%s';}catch(e){}" % anchor
        try:
            if tab.view.url().toString().startswith("gem://"):
                tab.view.page().runJavaScript(script)
            else:
                tab.view.loadFinished.connect(
                    lambda ok: tab.view.page().runJavaScript(script) if ok else None)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        return tab

    def _open_clear_data(self):
        # Chrome'da olduğu gibi gem://settings sayfası İÇİNDE bir bölüm;
        # ayrı sekme/pencere açılmıyor.
        return self._find_or_create_internal_tab("gem://settings")

    def _zoom_in(self): tab = self.current_tab(); (tab.zoom_in() if isinstance(tab, BrowserTab) and not tab.is_suspended else None)
    def _zoom_out(self): tab = self.current_tab(); (tab.zoom_out() if isinstance(tab, BrowserTab) and not tab.is_suspended else None)
    def _zoom_reset(self): tab = self.current_tab(); (tab.zoom_reset() if isinstance(tab, BrowserTab) and not tab.is_suspended else None)

    def _set_as_default_browser(self):
        try: gem_default_browser.set_as_default_browser()
        except gem_default_browser.DefaultBrowserError as exc:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            show_modern_info(self, str(exc), lang=self.lang, warning=True)
            return
        show_modern_info(self, _t("window.gem_browser_is_now_set_as_the_default_brow", self.lang), lang=self.lang)

    def _setup_tabs(self):
        # QTabWidget YERİNE TabStack: sekme şeridi ile içerik ayrı
        # widget'larda durur, böylece şerit pencerenin en üst satırına
        # taşınabiliyor (bkz. tab_widgets.TabStack gerekçesi).
        self.tab_widget = TabStack(self)
        self._tab_left_align_style = _LeftAlignedTabStyle()
        self.tab_widget.tabBar().setStyle(self._tab_left_align_style)
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.setDocumentMode(True)
        self.tab_widget.setMovable(True)
        self.tab_widget.tabCloseRequested.connect(self.close_tab)
        self.tab_widget.currentChanged.connect(self._on_tab_changed)
        self.tab_widget.tabBar().pin_toggle_requested.connect(self._toggle_pin_tab)

        self.new_tab_btn = _PlusToolButton(self.tab_widget.tabBar())
        self.tab_widget.tabBar().new_tab_btn = self.new_tab_btn
        self.new_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_tab_btn.setFixedSize(28, 28)
        self.new_tab_btn.setObjectName("chromeBtn")

        self.new_tab_btn.clicked.connect(lambda: self.add_new_tab())
        self.tab_widget.tabBar()._update_btn_pos()

        self._vertical_mode = bool(self.settings.current.get("vertical_tabs", False))

        self.tabs_container = QWidget(self)
        self.tabs_container.setObjectName("tabsContainer")
        container_layout = QHBoxLayout(self.tabs_container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(0)

        self.vertical_sidebar = _CollapsibleSidebar(self.tabs_container)

        self._sidebar_content = QWidget()
        # Panel dar (simge) hâlinde başlar; açılınca içeriğin genişliğini
        # _CollapsibleSidebar._sync_rail_mode günceller.
        self._sidebar_content.setMinimumWidth(self.vertical_sidebar.width())
        self._sidebar_layout = QVBoxLayout(self._sidebar_content)
        self._sidebar_layout.setContentsMargins(6, 8, 6, 8)
        self._sidebar_layout.setSpacing(2)

        self._sidebar_new_tab_btn = _PlusToolButton(self._sidebar_content)
        self._sidebar_new_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sidebar_new_tab_btn.setFixedSize(28, 28)
        self._sidebar_new_tab_btn.setObjectName("chromeBtn")
        self._sidebar_new_tab_btn.clicked.connect(lambda: self.add_new_tab())

        # Sidebarı sabitleme butonu (+ ikonunun bulunduğu üst sıranın sağında)
        self.sidebar_pin_btn = QToolButton(self._sidebar_content)
        self.sidebar_pin_btn.setFixedSize(28, 28)
        self.sidebar_pin_btn.setObjectName("chromeBtn")
        self.sidebar_pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_pin_btn.setToolTip(_t("sidebar.pin", self.lang))
        self.sidebar_pin_btn.clicked.connect(self._toggle_sidebar_pin)
        # Sabitleme tercihi artık kalıcı (eskiden her açılışta sıfırlanıyordu).
        self._sidebar_pinned = bool(self.settings.current.get("sidebar_pinned", False))

        btn_layout = QHBoxLayout()
        # Sol 3px: 28px'lik düğmenin merkezi sekme simgeleriyle aynı eksende.
        btn_layout.setContentsMargins(3, 0, 3, 4)
        btn_layout.addWidget(self._sidebar_new_tab_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(self.sidebar_pin_btn)

        self._sidebar_layout.addLayout(btn_layout)
        self._sidebar_layout.addStretch(1)

        # Alt İkonlar İçin Responsive Dock Widget
        self._sidebar_dock = QWidget(self._sidebar_content)
        self._sidebar_dock.setObjectName("sidebarDock")
        self._sidebar_dock.setStyleSheet("QWidget#sidebarDock { background: transparent; }")
        dock_layout = QHBoxLayout(self._sidebar_dock)
        dock_layout.setContentsMargins(3, 6, 3, 0)
        dock_layout.setSpacing(4)

        self.sidebar_dl_btn = QToolButton(self._sidebar_dock)
        self.sidebar_dl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_dl_btn.setFixedSize(28, 28)
        self.sidebar_dl_btn.setObjectName("chromeBtn")
        self.sidebar_dl_btn.clicked.connect(self._open_downloads_dialog)

        self.sidebar_hist_btn = QToolButton(self._sidebar_dock)
        self.sidebar_hist_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_hist_btn.setFixedSize(28, 28)
        self.sidebar_hist_btn.setObjectName("chromeBtn")
        self.sidebar_hist_btn.clicked.connect(self._open_history)

        self.sidebar_set_btn = QToolButton(self._sidebar_dock)
        self.sidebar_set_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_set_btn.setFixedSize(28, 28)
        self.sidebar_set_btn.setObjectName("chromeBtn")
        self.sidebar_set_btn.clicked.connect(self._open_settings)

        for btn in (self.sidebar_pin_btn, self.sidebar_dl_btn,
                    self.sidebar_hist_btn, self.sidebar_set_btn):
            btn.setIconSize(QSize(16, 16))
        dock_layout.addWidget(self.sidebar_dl_btn)
        dock_layout.addWidget(self.sidebar_hist_btn)
        dock_layout.addWidget(self.sidebar_set_btn)
        dock_layout.addStretch()

        self._sidebar_layout.addWidget(self._sidebar_dock)

        self.vertical_sidebar.setWidget(self._sidebar_content)
        self._sidebar_dock_layout = dock_layout
        self.vertical_sidebar.set_expanded_width(
            int(self.settings.current.get("sidebar_width") or _CollapsibleSidebar.DEFAULT_WIDTH))
        self.vertical_sidebar.width_committed.connect(self._save_sidebar_width)
        self.vertical_sidebar.rail_mode_changed.connect(self._on_sidebar_rail_mode)
        self._on_sidebar_rail_mode(self.vertical_sidebar.width() < 100)
        self.vertical_sidebar.hide()

        container_layout.addWidget(self.vertical_sidebar)
        container_layout.addWidget(self.tab_widget, 1)

        # İçerik alanı: kendi satırında, en altta.
        self.content_row = _LayoutRow("contentRow", self.central_widget)
        # Web içeriği pencere kenarına kadar uzanır (eskiden 4px boşluk
        # sayfanın etrafında ince bir çerçeve gibi görünüyordu).
        self.content_row.hbox.setContentsMargins(0, 0, 0, 0)
        self.content_row.hbox.addWidget(self.tabs_container)
        self.main_layout.addWidget(self.content_row)

        # Sıra: [başlık/sekme] [gezinme] [favoriler] [içerik]
        # (gezinme satırı _setup_toolbar'da eklenmişti; başlık en üste,
        #  favoriler araya yerleştirilir.)
        self._setup_title_row()
        self._setup_bookmarks_bar()
        self.main_layout.setStretch(self.main_layout.indexOf(self.content_row), 1)

        self._apply_tab_layout_mode()

    # ------------------------------------------------------------------
    # 1) BAŞLIK SATIRI — sekme çubuğu + pencere düğmeleri
    # ------------------------------------------------------------------
    def _setup_title_row(self):
        """Sekme çubuğunu pencerenin en üst satırına taşır.

        Sekme çubuğu QTabWidget'in parçasıyken hem sekme şeridi hem de
        içerik yığını aynı widget'ta duruyordu. Sekme şeridi, yerleşime
        yeniden eklenerek AYRI bir satıra taşınır; QTabWidget yalnız
        içeriği tutmaya devam eder. `self.tab_widget.*` çağrılarının
        tamamı çalışmaya devam eder (count/indexOf/currentWidget/…).

        Pencere artık ÇERÇEVESİZ DEĞİLDİR: FramelessWindowHint
        ayarlanmaz, dolayısıyla işletim sisteminin yerleşik başlık çubuğu
        (başlık metni + küçült/büyüt/kapat düğmeleri) ekranda durur ve
        boyutlandırma da tamamen pencere yöneticisine aittir.

        Yine de sekme şeridinin boş alanından pencere sürüklenebilir
        (Chrome/Firefox davranışı): `_TitleDragFilter` şeridi, `top_drag_strip`
        ise şeridin ÜSTÜNDEKİ 16px boşluğu sürükleme alanına çevirir. İkisi
        de `startSystemMove()` çağırır; hiçbiri pencere boyutuna ya da
        düğmelere dokunmaz."""
        self.title_row = _TitleRow(self.central_widget)
        hl = self.title_row.hbox
        # 8px sol boşluk: ilk sekme pencere kenarına yapışmasın.
        hl.setContentsMargins(8, 0, 8, 0)
        hl.setSpacing(0)

        self.tab_bar_row = self.tab_widget.tabBar()
        self.tab_bar_row.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.title_row.set_tab_bar(self.tab_bar_row)
        hl.addWidget(self.tab_bar_row, 1)

        self.title_row.setFixedHeight(self.tab_bar_row.tab_height)
        self.main_layout.insertWidget(0, self.title_row)

        # Sekme şeridinin üstünde 16px boşluk: şerit pencere üst kenarına
        # yapışmasın (hem görsel nefes payı, hem de sürükleme alanı).
        self.top_drag_strip = _DragStrip(self, height=10, parent=self.central_widget)
        self.main_layout.insertWidget(0, self.top_drag_strip)

        # "+" düğmesinden sonraki boş alan pencereyi sürükler / çift tık
        # büyütür.
        self._title_drag_filter = _TitleDragFilter(self)
        self.tab_bar_row.installEventFilter(self._title_drag_filter)
        self._apply_compact_mode()

    def _toggle_maximize(self):
        """Büyüt / eski haline getir (sekme şeridi ve üst şeritten çift
        tık). Tam ekrandan çıkarken de normal pencereye döner."""
        if self.isFullScreen():
            self.showNormal()
        elif self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def changeEvent(self, event):
        """Tam ekrana girildiğinde/çıkıldığında üst satırları gizler.

        Pencere düğmeleri ve kenar şeritleri artık yerleşik olduğundan
        durum değişiminde yapılacak tek iş kalan şudur: video tam ekranına
        girildiğinde (F11 dışı yol) üst satırlar gizlenmeli."""
        super().changeEvent(event)
        try:
            if event.type() == QEvent.Type.WindowStateChange:
                self._sync_chrome_visibility()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    # ------------------------------------------------------------------
    # 3) FAVORİLER ÇUBUĞU — varsayılan gizli
    # ------------------------------------------------------------------
    def _setup_bookmarks_bar(self):
        self.bookmarks_row = _LayoutRow("bookmarksRow", self.central_widget)

        inner = QWidget(self.bookmarks_row)
        self._bookmarks_inner = inner
        self._bookmarks_layout = QHBoxLayout(inner)
        self._bookmarks_layout.setContentsMargins(8, 3, 8, 3)
        self._bookmarks_layout.setSpacing(2)

        self._bookmarks_scroll = QScrollArea(self.bookmarks_row)
        self._bookmarks_scroll.setWidget(inner)
        self._bookmarks_scroll.setWidgetResizable(True)
        self._bookmarks_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._bookmarks_scroll.setFixedHeight(34)
        # Tek satır: yatay kaydırma gerekiyorsa o, dikey asla.
        self._bookmarks_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._bookmarks_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.bookmarks_row.hbox.setContentsMargins(0, 0, 0, 0)
        self.bookmarks_row.hbox.addWidget(self._bookmarks_scroll, 1)

        # Gezinme satırından sonra, içerikten önce.
        self.main_layout.insertWidget(self.main_layout.indexOf(self.nav_row) + 1,
                                      self.bookmarks_row)
        self._refresh_bookmarks_bar()
        self.bookmarks_row.setVisible(bool(self.settings.current.get("bookmarks_bar")))

    def _refresh_bookmarks_bar(self):
        """Favoriler çubuğunu ağaçtan yeniden kurar.

        Kök seviyedeki KLASÖRLER de bir düğme olarak görünür; düğmenin menüsü
        klasörün içeriğini gösterir (iç içe klasörlerde alt menü). Favori
        düğmeleri eskisi gibi tıklanınca açılır.
        """
        layout = getattr(self, "_bookmarks_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for node in gem_bookmarks.load():
            if gem_bookmarks.is_folder(node):
                btn = QToolButton(self._bookmarks_inner)
                btn.setObjectName("bookmarkBarBtn")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                btn.setIconSize(QSize(14, 14))
                btn.setText(node.get("name") or "?")
                btn.setToolTip(node.get("name") or "")
                btn.setProperty("bmUrl", "")
                btn.setIcon(gem_icons.get_icon("folder", self._theme_colors()["icon_muted"],
                                               size=14))
                btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                btn.setMenu(self._bookmark_folder_menu(node))
                layout.addWidget(btn)
                continue
            url = (node.get("url") or "").strip()
            if not url:
                continue
            btn = QToolButton(self._bookmarks_inner)
            btn.setObjectName("bookmarkBarBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setIconSize(QSize(14, 14))
            btn.setText(node.get("name") or url)
            btn.setToolTip(url)
            btn.setProperty("bmUrl", url)
            btn.clicked.connect(lambda _=False, u=url: self._open_bookmark_url(u))
            icon = self._bookmark_icon(url, node.get("name") or url)
            if not icon.isNull():
                btn.setIcon(icon)
            layout.addWidget(btn)
        layout.addStretch(1)

    def _bookmark_folder_menu(self, folder_node) -> QMenu:
        """Bir klasör düğmesinin açılır menüsü (iç içe klasörler alt menü).

        NOT: menüdeki faviconlar o anki önbellekten gelir. Arka planda yeni
        inilen simgeler menüye YANSIMAZ (`_on_bookmark_icon_ready` yalnız çubuk
        düğmelerini günceller; menüyü yeniden kurmak, kullanıcı menü açıkken
        onu kapatırdı) — bir sonraki çubuk yenilenmesinde doğru simgeler
        görünür.
        """
        menu = QMenu(self._bookmarks_inner)

        def fill(target_menu, nodes):
            for node in nodes:
                if gem_bookmarks.is_folder(node):
                    sub = target_menu.addMenu(
                        gem_icons.get_icon("folder", self._theme_colors()["icon_muted"], size=14),
                        node.get("name") or "?")
                    fill(sub, node.get("children") or [])
                elif node.get("url"):
                    url = node["url"]
                    act = target_menu.addAction(
                        self._bookmark_icon(url, node.get("name") or url),
                        node.get("name") or url)
                    act.triggered.connect(
                        lambda _checked=False, u=url: self._open_bookmark_url(u))
        fill(menu, folder_node.get("children") or [])
        return menu

    def _bookmark_icon(self, url: str, name: str) -> QIcon:
        """Önbellekteki favicon; yoksa harf rozeti.

        Simge yeni sekme sayfasıyla AYNI kaynaktan (DuckDuckGo) gelir;
        bkz. favicons.duckduckgo_icon_url. Önbellekte yoksa arka planda
        indirilir (bkz. _ensure_favicon_loader) ve hazır olunca düğme
        yerinde güncellenir."""
        icon = QIcon()
        try:
            from gem_browser import favicons as gem_favicons
            icon = gem_favicons.cached_icon(url, size=14)
            if not icon.isNull() and self.settings.current["ui_theme"] != "light":
                icon = gem_favicons.legible_on_dark(icon)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            icon = QIcon()
        if icon.isNull():
            self._ensure_favicon_loader(url)
            try:
                icon = gem_favicons.fallback_icon(name, size=14)
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                icon = QIcon()
        return icon

    def _ensure_favicon_loader(self, url: str):
        """Favori çubuğu için arka plan favicon indiricisini başlat.

        ÖNCEKİ DURUM: FaviconLoader sınıfı var ama HİÇBİR YERDE oluşturulmuyordu
        — yani çubuk hiçbir zaman gerçek favicon indirmiyor, hep harf
        rozetini (ya da önbellekte oluşmuşsa onu) gösteriyordu.
        """
        try:
            loader = getattr(self, "_favicon_loader", None)
            if loader is None:
                from gem_browser.favicons import FaviconLoader
                loader = FaviconLoader(self)
                loader.icon_ready.connect(self._on_bookmark_icon_ready)
                self._favicon_loader = loader
            loader.request(url)
        except (RuntimeError, ImportError):
            log.exception("ImportError, RuntimeError — beklenmeyen hata (sessizce yutuldu)")
            pass
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _on_bookmark_icon_ready(self, url: str):
        """Arka planda inen favicon hazır olunca ilgili düğmeyi günceller.

        Slot, bir QThread sinyalinden geldiği için PENCERE KAPANMIŞ OLABİLİR;
        PyQt6 slot içindeki yakalanmayan istisnayı qFatal'a çevirip süreci
        ANIDEN SİLDİRİYOR. Bu yüzden her adım korumalı."""
        try:
            from gem_browser import favicons as gem_favicons
            if gem_favicons.cached_icon(url, size=14).isNull():
                return
            icon = self._bookmark_icon(url, "")
            bar = getattr(self, "_bookmarks_layout", None)
            if bar is None:
                return
            for i in range(bar.count()):
                btn = bar.itemAt(i).widget()
                if btn is None or btn.property("bmUrl") != url:
                    continue
                btn.setIcon(icon)
                btn.setProperty("bmIconLoaded", True)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass          # pencere/slot sahibi yok edilmiş
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _open_bookmark_url(self, url: str):
        """Favoriler çubuğundaki bir butonu açar.

        Ctrl (veya Cmd) basılıysa YENİ sekmede, normalde mevcut sekmede.
        Gezinme, uygulamanın geri kalanıyla aynı yolu izler: uyutulmuş
        sekme uyandırılır, canlı sekme sınırı uygulanır, sekme değiştirilir.
        (Önceden var olmayan bir `self.navigate()` çağrılıyordu; PyQt6 slot
        içinde yakalanmayan istisnayı qFatal'a çevirip SÜRECİ ANIDEN
        SİLDİRİYORDU — bu yüzden aşağıdaki koruma da var.)
        """
        try:
            from gem_browser.browser_tab import _WEB_SCHEMES
            q = QUrl(url)
            if (q.scheme() or "").lower() not in _WEB_SCHEMES:
                return
            if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
                self.add_new_tab(q)
                return
            tab = self.current_tab()
            if tab is None:
                self.add_new_tab(q)
                return
            if tab.is_suspended:
                tab.restore()
            self._enforce_max_live_tabs()
            tab.view.setUrl(q)
        except Exception as exc:   # noqa: BLE001
            # Slot içinde istisna kaçarsa PyQt6 qFatal çağırıp süreci
            # SİLDİRİR (ölçüldü: SIGABRT). Kullanıcıya bilgi verip akışı
            # kesintiye uğramak yerine sürdürüyoruz.
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            try:
                show_modern_info(
                    self,
                    ("Favori açılamadı: %s" % exc if self.lang == "tr"
                     else "Could not open bookmark: %s" % exc),
                    lang=self.lang, warning=True)
            except Exception:    # noqa: BLE001
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                pass

    def _toggle_bookmarks_bar(self, checked: bool = None):
        """Favoriler çubuğunu açar/kapatır; tercihi diske yazar."""
        if checked is None:
            current = not self.bookmarks_row.isVisible()
        else:
            current = bool(checked)
        # Tam ekranda üç çubuk da gizli olmalı; tercih yine de saklanır.
        if self.isFullScreen():
            self.bookmarks_row.setVisible(False)
        else:
            self.bookmarks_row.setVisible(current)
        self.settings.current["bookmarks_bar"] = bool(current)
        try:
            action = getattr(self, "action_bookmarks_bar", None)
            if action is not None and action.isChecked() != bool(current):
                action.blockSignals(True)
                action.setChecked(bool(current))
                action.blockSignals(False)
            self.settings.save()
        except (RuntimeError, OSError):
            log.exception("OSError, RuntimeError — beklenmeyen hata (sessizce yutuldu)")
            pass
        self._sync_chrome_visibility()

    def _sync_chrome_visibility(self):
        """Tam ekranda üst satırları gizler; dikey sekme modunda sekme
        şeridine ait satırları da gizler. Kurulum ekranı öndeyken hepsi gizlidir."""
        stage = getattr(self, "_setup_stage", False)
        full = self.isFullScreen() or stage
        for row in ("top_drag_strip", "title_row", "nav_row", "bookmarks_row"):
            w = getattr(self, row, None)
            if w is None:
                continue
            if full:
                w.hide()
            elif row == "bookmarks_row":
                w.setVisible(bool(self.settings.current.get("bookmarks_bar")))
            elif row in ("top_drag_strip", "title_row"):
                # Dikey sekme modunda sekme şeridi kenar çubuğuna taşınır;
                # bu iki satır o zaman içi boş kalır. Boş bir 38px şerit ya
                # da havada duran 16px bant göstermek yerine ikisi de
                # gizlenir (sürükleme artık WM başlık çubuğundan yapılır).
                w.setVisible(not self._vertical_mode)
            else:
                w.show()
        if self._vertical_mode and hasattr(self, "vertical_sidebar"):
            self.vertical_sidebar.setVisible(not stage)

    def _apply_tab_layout_mode(self):
        if self._vertical_mode:
            # Kenar çubuğu pencerenin en soluna dayanmalı; content_row'un
            # varsayılan 4px sol boşluğu yüzünden fare x=0..3 aralığındayken
            # hover alanının dışında kalıyor ve çubuk açılmıyordu.
            self.content_row.hbox.setContentsMargins(0, 0, 0, 0)
            self.tab_widget.tabBar().hide()
            # Kapalıyken 46px'lik ikon rayı görünür (favicon'lar); fareyle
            # üzerine gelince açılır, sabitleme düğmesiyle açık kalır.
            self.vertical_sidebar.show()
            self.vertical_sidebar.set_pinned(self._sidebar_pinned)
            self.vertical_sidebar.set_open(self._sidebar_pinned, animate=False)
            self._update_sidebar_pin_button()
            self._rebuild_vertical_sidebar()
        else:
            self.content_row.hbox.setContentsMargins(0, 0, 0, 0)
            self.tab_widget.tabBar().show()
            self.vertical_sidebar.hide()
            # Yatay moda dönünce hover-peek durumuna sıfırla.
            self.vertical_sidebar.set_open(False, animate=False)

        # Başlık satırı ve üst boşluk artık YALNIZCA sekme şubunu çevreleyen
        # dekor. Yatay modda ikisi de görünür (şerit aralarında boşluk
        # bırakır); dikey modda sekme şeridi kenar çubuğuna taşındığı için
        # ikisi de boş kalır ve gizlenir. Karar tek yerde —
        # _sync_chrome_visibility() — verilir; aynı zamanda tam ekranı da
        # o yöntem ele alır.
        self.title_row.hbox.activate()
        self._sync_chrome_visibility()
        self._style_vertical_sidebar()
        if hasattr(self, "vertical_tabs_btn"):
            self.vertical_tabs_btn.setProperty("active", "true" if self._vertical_mode else "false")
            self.vertical_tabs_btn.style().unpolish(self.vertical_tabs_btn)
            self.vertical_tabs_btn.style().polish(self.vertical_tabs_btn)

    def _style_vertical_sidebar(self) -> dict:
        pal = gem_styles_palette(self.settings.current["ui_theme"])
        # Kenar çubuğu sekme şeridiyle aynı zeminde ve içerikten ince bir
        # çizgiyle ayrılır (açık temada beyaz-beyaz birleşiyordu).
        if hasattr(self, "vertical_sidebar"):
            self.vertical_sidebar.setStyleSheet(
                f"QScrollArea {{ background: {pal['chrome_bg']}; border: none; }}"
                f"QScrollArea > QWidget > QWidget {{ background: {pal['chrome_bg']}; }}")
        return pal

    def _toggle_sidebar_pin(self):
        self._sidebar_pinned = not self._sidebar_pinned
        self.vertical_sidebar.set_pinned(self._sidebar_pinned)
        self._update_sidebar_pin_button()
        self.settings.current["sidebar_pinned"] = self._sidebar_pinned
        self.settings.save()

    def _save_sidebar_width(self, width: int):
        self.settings.current["sidebar_width"] = int(width)
        self.settings.save()

    def _on_sidebar_rail_mode(self, rail: bool):
        """İkon rayında (dar) alt düğmeler alt alta dizilir, sabitleme
        düğmesi gizlenir; böylece 46px'te de hepsi görünür kalır."""
        from PyQt6.QtWidgets import QBoxLayout
        lay = getattr(self, "_sidebar_dock_layout", None)
        if lay is not None:
            lay.setDirection(QBoxLayout.Direction.TopToBottom if rail
                             else QBoxLayout.Direction.LeftToRight)
        if hasattr(self, "sidebar_pin_btn"):
            self.sidebar_pin_btn.setVisible(not rail)
        self._sidebar_rail = rail
        for row in list(getattr(self, "_sidebar_rows", {}).values()):
            try:
                row.set_rail(rail)
            except RuntimeError:
                pass

    def _update_sidebar_pin_button(self):
        if not hasattr(self, "sidebar_pin_btn"):
            return
        accent = gem_theme.get_accent_color(self.settings.current)
        if self._sidebar_pinned:
            self.sidebar_pin_btn.setIcon(gem_icons.get_icon("pin", accent, size=16))
            self.sidebar_pin_btn.setToolTip(_t("sidebar.unpin", self.lang))
        else:
            muted = gem_styles_palette(self.settings.current["ui_theme"])["icon_muted"]
            self.sidebar_pin_btn.setIcon(gem_icons.get_icon("pin", muted, size=16))
            self.sidebar_pin_btn.setToolTip(_t("sidebar.pin", self.lang))

    def _toggle_vertical_tabs(self):
        self._vertical_mode = not self._vertical_mode
        self.settings.current["vertical_tabs"] = self._vertical_mode
        self.settings.save()
        self._apply_tab_layout_mode()

    def _rebuild_vertical_sidebar(self):
        if not getattr(self, "_vertical_mode", False):
            self._sidebar_rows = {}
            return

        # Sabit obje sayımız 3'e çıktığı için (Yeni Sekme, Boşluk, Alt İkonlar)
        # burayı > 3 yapıyoruz ki aradaki boşluğu (Stretch) silmesin.
        while self._sidebar_layout.count() > 3:
            item = self._sidebar_layout.takeAt(1)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        self._sidebar_rows = {}
        current = self.current_tab()
        pinned_rows, normal_rows = [], []
        is_light = self.settings.current["ui_theme"] == "light"
        accent = gem_theme.get_accent_color(self.settings.current)
        bar = self.tab_widget.tabBar()
        progress_map = bar.progress_map if isinstance(bar, ProgressTabBar) else {}

        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if not isinstance(tab, BrowserTab):
                continue
            pinned = bool(tab.property("pinned"))
            title = getattr(tab, "_gem_full_title", None) or self.tab_widget.tabText(i) or (_t("window.new_tab", self.lang))
            row = _SidebarTabRow(
                tab=tab, title=title, icon=self.tab_widget.tabIcon(i),
                pinned=pinned, selected=(tab is current), is_light=is_light, lang=self.lang,
                accent=accent,
            )
            # Yeniden kurulum yükleme ortasında olsa bile çizgi kaybolmasın
            row.set_progress(progress_map.get(tab))
            row.set_rail(getattr(self, "_sidebar_rail", False))
            row.activated.connect(lambda t=tab: self._activate_tab_from_sidebar(t))
            row.close_requested.connect(lambda t=tab: self.close_tab(self.tab_widget.indexOf(t)))
            row.pin_toggle_requested.connect(lambda t=tab: self._toggle_pin_tab(t))
            self._sidebar_rows[tab] = row
            (pinned_rows if pinned else normal_rows).append(row)

        insert_at = 1
        for row in pinned_rows + normal_rows:
            self._sidebar_layout.insertWidget(insert_at, row)
            insert_at += 1

    def _activate_tab_from_sidebar(self, tab):
        index = self.tab_widget.indexOf(tab)
        if index != -1:
            self.tab_widget.setCurrentIndex(index)

    def _toggle_pin_tab(self, tab):
        if tab is None:
            return
        bar = self.tab_widget.tabBar()
        pinned_now = not bool(tab.property("pinned"))
        tab.setProperty("pinned", pinned_now)
        index = self.tab_widget.indexOf(tab)
        if index == -1:
            return

        pinned_count = sum(
            1 for i in range(self.tab_widget.count())
            if bool(self.tab_widget.widget(i).property("pinned"))
        )
        if pinned_now:
            bar.setTabButton(index, QTabBar.ButtonPosition.RightSide, None)
            target = pinned_count - 1
            if index != target:
                bar.moveTab(index, target)
        else:
            bar.setTabButton(index, QTabBar.ButtonPosition.RightSide, self._make_close_button(tab))
            cur_index = self.tab_widget.indexOf(tab)
            if cur_index < pinned_count:
                bar.moveTab(cur_index, pinned_count)

        index = self.tab_widget.indexOf(tab)
        title = getattr(tab, "_gem_full_title", None) or self.tab_widget.tabText(index) or self.tab_widget.tabToolTip(index)
        self._update_tab_title(tab, title)

        bar.updateGeometry()
        bar._update_btn_pos()
        bar.update()
        self._rebuild_vertical_sidebar()

    def _ensure_vault_unlocked(self) -> bool:
        if self.is_incognito: return False
        if self.vault is not None: return True

        # Kasa VERİSİ var ama şifreleme meta dosyası kayıp. Bu durumda
        # "ilk kurulum" akışına düşmek yanlış olurdu: kullanıcı yeni bir
        # ana parola belirler, eski kayıtların hepsi "Error" olur ve
        # kısmen geri dönüşsüz veri kaybı yaşanırdı. Önce uyar, koda girme.
        if vault_needs_meta_restore():
            show_modern_info(
                self,
                ("Şifre kasası açılamıyor: kayıt veritabanı mevcut ama "
                 "şifreleme meta dosyası (gem_vault_meta.json) bulunamadı. "
                 "Mevcut kayıtlarınıza dokunulmadı ve hiçbir şey silinmedi — "
                 "lütfen bu dosyayı yedeğinizden geri yükleyin."
                 if self.lang == "tr" else
                 "The password vault cannot be opened: the records database "
                 "exists but the encryption metadata file "
                 "(gem_vault_meta.json) is missing. Nothing was deleted and "
                 "your entries are untouched — please restore that file "
                 "from your backup."),
                lang=self.lang, warning=True)
            return False

        mode = "unlock" if vault_exists() else "create"
        attempts = 3
        while attempts > 0:
            dlg = MasterPasswordDialog(mode=mode, lang=self.lang, parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted: return False
            try:
                self.vault = PasswordVault(dlg.get_password())
                self._reset_vault_lock_timer()
                return True
            except WrongMasterPassword:
                log.exception("WrongMasterPassword — beklenmeyen hata (sessizce yutuldu)")
                attempts -= 1
                mode = "unlock"
                show_modern_info(self, _t("window.wrong_master_password", self.lang), lang=self.lang, warning=True)
            except CorruptVault as exc:
                # Bozuk/eksik meta (ya da meta yokken kasa verisi var).
                # Parolayı tekrar sormak çözüm değil, yakalanmayan istisna
                # da uygulamayı çökertiyordu.
                log.exception("CorruptVault — beklenmeyen hata (sessizce yutuldu)")
                msg = ("Şifre kasası açılamadı (meta dosyası bozuk veya eksik). "
                       "Detay: " if self.lang == "tr" else
                       "The vault cannot be opened (metadata file is corrupt or "
                       "missing). Detail: ") + str(exc)
                show_modern_info(self, msg, lang=self.lang, warning=True)
                return False
        return False

    def _reset_vault_lock_timer(self):
        # "Oturum boyunca açık kalsın" seçiliyken otomatik kilitleme yok:
        # kasa yalnızca tarayıcı kapatılınca iner.
        if self.vault is not None and not self.settings.current.get("vault_session_unlock", False):
            self.vault_lock_timer.start()

    def _lock_vault(self):
        if self.vault is not None:
            try:
                self.vault.close()
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                pass
            self.vault = None

    def _open_password_manager(self):
        # Kasa kilidi açık değilse ÖNCE uygulama içi modal MasterPasswordDialog açılır.
        # Parola girişinin web katmanına taşınması güvenlik açığıdır (XSS /
        # ekran kaydı); bu yüzden sayfa yalnızca "kilitli" durumunu gösterir
        # ve kilidi açma isteğini bu modal yolla karşılar.
        if self.is_incognito:
            return None
        tab = self._find_or_create_internal_tab("gem://passwords")
        if tab is None:
            return None
        if self.vault is None and vault_exists():
            if self._ensure_vault_unlocked():
                self._push_internal_page_data(tab)
            else:
                self._push_internal_page_data(tab)   # kilitli görünüm
                return tab
        self._reset_vault_lock_timer()
        self._push_internal_page_data(tab)
        return tab

    def add_new_tab(self, url: QUrl = None, switch_to: bool = True):
        tab = BrowserTab(
            profile=self.shared_profile,
            initial_url=url or QUrl(self._new_tab_url()),
            parent=self.tab_widget,
            download_manager=self.download_manager,
            lang=self.lang,
            new_page_callback=self._create_page_for_new_window
        )
        # HTTPS-Only: yeni sekmenin sayfa katmanına anında uygulanır
        # (ayar sonradan değişirse _apply_settings_to_browser yapar).
        if getattr(tab, "web_page", None) is not None:
            tab.web_page.https_only = bool(
                self.settings.current.get("https_only", False))
            tab.web_page.nav_watch_enabled = self._nav_watch_enabled()

        self._apply_page_background(tab, url or QUrl(self._new_tab_url()))

        index = self.tab_widget.addTab(tab, _t("window.new_tab", self.lang))
        bar = self.tab_widget.tabBar()
        if isinstance(bar, ProgressTabBar): bar.animate_tab_in(tab)

        interval_ms = self._suspend_interval_ms()
        if interval_ms > 0:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(interval_ms)
            timer.timeout.connect(lambda t=tab: self._auto_suspend_tab(t))
            self.tab_timers[tab] = timer

        tab.title_changed.connect(lambda title, t=tab: self._update_tab_title(t, title))
        tab.url_changed.connect(lambda u, t=tab: self._update_tab_url(t, u))
        tab.url_changed.connect(lambda _u: self._schedule_session_save())
        tab.gem_action_triggered.connect(lambda u, t=tab: self._handle_gem_action(t, u))
        tab.pdf_open_requested.connect(lambda u, t=tab: self._open_pdf_flow(t, u))
        tab.audio_state_changed.connect(lambda m, a, t=tab: self._update_tab_audio(t, m, a))
        # HTTPS-Only geri dönüşü: kullanıcı şifresiz bağlantıya düşürüldü.
        tab.https_fallback.connect(lambda url, t=tab: self._warn_https_fallback(t, url))
        tab.password_submit_captured.connect(lambda u, user, pwd, t=tab: self._handle_password_capture(t, u, user, pwd))
        tab.zoom_changed.connect(lambda f, t=tab: self._save_site_zoom(t, f))
        tab.url_changed.connect(lambda u, t=tab: self._apply_site_zoom(t, u))
        tab.load_finished.connect(lambda ok, t=tab: self._apply_site_zoom(t, only_if_saved=True) if ok else None)
        # gem:// iç sayfaları ilk yüklenirken kendi verisini Python'dan alır
        # (HTML iskeleti boş gelir, liste/ayarlar JS'e gönderilir).
        tab.load_finished.connect(lambda ok, t=tab: self._push_internal_page_data(t))
        tab.load_finished.connect(lambda ok, t=tab: self._apply_internal_page_chrome(t))
        tab.load_finished.connect(lambda ok, t=tab: self._pw_save_check(t) if ok else None)
        tab.icon_changed.connect(lambda icon, t=tab: self._update_tab_icon(t, icon))
        tab.load_finished.connect(lambda ok, t=tab: self._schedule_autofill_check(t, ok))
        tab.load_finished.connect(lambda ok, t=tab: self._update_tab_progress(t, None))
        tab.load_finished.connect(lambda ok, t=tab: self._record_history(t) if ok else None)
        tab.load_progress.connect(lambda val, t=tab: self._update_tab_progress(t, val))
        tab.url_changed.connect(lambda u, t=tab: self._update_nav_buttons() if t == self.current_tab() else None)
        tab.load_finished.connect(lambda ok, t=tab: self._update_nav_buttons() if t == self.current_tab() else None)
        # Adres, sertifika kararından ÖNCE değişir; kilit/uyarı simgesi yükleme
        # bitince yeniden hesaplanmalı.
        tab.load_finished.connect(lambda ok, t=tab: self._update_url_extras() if t == self.current_tab() else None)

        self.tab_widget.setTabIcon(index, self._app_icon())
        self.tab_widget.tabBar().setTabButton(index, QTabBar.ButtonPosition.RightSide, self._make_close_button(tab))

        if switch_to:
            self.tab_widget.setCurrentIndex(index)
            self._update_nav_buttons()
        else:
            # ARKA PLAN sekmesi: uyutma sayacını HEMEN başlat.
            # Timer yalnız _on_tab_changed içinde başlatılıyordu; o
            # zamanlayıcı kullanıcı sekmeler arasında elle geçiş yapmadıkça
            # hiç çalışmıyordu. Oturum geri yüklerken ilk sekme zaten
            # current olduğundan setCurrentIndex(0) hiç sinyal yayınlamıyor
            # (QTabBar::setCurrentIndex aynı indekste erken dönüyor) ve
            # arka plandaki sekmeler hiç uyutulmuyordu — RAM tasarrufu
            # özelliği sessizce hiç çalışmıyordu.
            timer = self.tab_timers.get(tab)
            if timer is not None and not getattr(tab, "is_suspended", False):
                timer.start()
        self._rebuild_vertical_sidebar()
        self._enforce_max_live_tabs()
        return tab

    def _apply_page_background(self, tab, url=None):
        """Web sayfasının ARKA PLAN rengini ayarlar.

        Kendi arka planını belirtmeyen sayfalar CSS standardı gereği BEYAZ
        zemin üstüne siyah metin bekler. Eskiden koyu temada zemin #1a1a1a
        yapılıyordu: arka plan tanımlamayan her sayfada (düz HTML, birçok
        belge/dizin sayfası) metin koyu zeminde siyah kalıp okunmuyordu.
        Artık web içeriği HER ZAMAN beyaz zemindedir (Chrome/Firefox);
        yalnız gem:// dahili sayfalar yüklenirken beyaz parlama olmasın diye
        temanın zemin rengini alır. Koyu web isteyen kullanıcı için
        "force_dark_web" ayarı ayrıca vardır."""
        view = getattr(tab, "view", None)
        if view is None or view.page() is None:
            return
        url_str = url.toString() if isinstance(url, QUrl) else (url or "")
        if url_str and (_is_gem_internal_page(url_str) or url_str.startswith("gem:")):
            col = QColor(gem_styles_palette(self.settings.current["ui_theme"])["window_bg"])
        else:
            col = QColor("#ffffff")
        view.page().setBackgroundColor(col)

    def _close_button_style(self) -> str:
        pal = gem_styles_palette(self.settings.current["ui_theme"])
        return (
            "QToolButton { background: transparent; border: none; border-radius: 5px; "
            "padding: 0px; margin: 0px 6px 0px 0px; } "
            f"QToolButton:hover {{ background-color: {pal['close_hover_bg']}; }} "
            f"QToolButton:pressed {{ background-color: {pal['surface_pressed']}; }}"
        )

    def _close_button_icon(self) -> QIcon:
        pal = gem_styles_palette(self.settings.current["ui_theme"])
        return gem_icons.get_icon("close", pal["icon_muted"], size=14)

    def _make_close_button(self, tab: BrowserTab) -> QToolButton:
        # Metin "×" yerine ikon setinden çizilen ✕: kalın font glyph'i her
        # platformda farklı kalınlıkta ve hizada görünüyordu. Hover'da
        # kırmızı yerine nötr bir daire (Chrome/Edge).
        btn = QToolButton()
        btn.setIcon(self._close_button_icon())
        btn.setIconSize(QSize(14, 14))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(26, 20)
        btn.setToolTip(_t("tab.close", self.lang) + "  (Ctrl+W)")
        btn.setAccessibleName(_t("tab.close", self.lang))
        btn.setStyleSheet(self._close_button_style())
        btn.clicked.connect(lambda: self.close_tab(self.tab_widget.indexOf(tab)))
        return btn

    def _refresh_close_buttons(self):
        bar = self.tab_widget.tabBar()
        style, icon = self._close_button_style(), self._close_button_icon()
        for i in range(self.tab_widget.count()):
            btn = bar.tabButton(i, QTabBar.ButtonPosition.RightSide)
            if isinstance(btn, QToolButton):
                btn.setStyleSheet(style)
                btn.setIcon(icon)
                btn.setToolTip(_t("tab.close", self.lang) + "  (Ctrl+W)")
        if isinstance(bar, ProgressTabBar):
            pal = gem_styles_palette(self.settings.current["ui_theme"])
            bar.set_theme_colors(pal["separator"])
            bar.sync_close_buttons()

    def _update_tab_progress(self, tab: BrowserTab, value):
        # Yenile ↔ Durdur düğmesi için yükleme durumu (sekme başına).
        tab._gem_loading = value is not None and value < 100
        if tab is self.current_tab():
            self._update_reload_button()
        bar = self.tab_widget.tabBar()
        if isinstance(bar, ProgressTabBar):
            was_loading = bar.is_loading(tab)
            bar.set_progress(tab, None if value is not None and value >= 100 else value)
            now_loading = bar.is_loading(tab)
            if was_loading != now_loading:
                index = self.tab_widget.indexOf(tab)
                if index != -1:
                    if now_loading:
                        # Halka favicon'un yerine çizilir; ikon geçici
                        # olarak saydam yapılır (yerleşim aynı kalsın).
                        self.tab_widget.setTabIcon(index, _transparent_icon(16, 16))
                    else:
                        base = getattr(tab, "_gem_base_icon", None)
                        self.tab_widget.setTabIcon(index, base if base is not None else self._app_icon())
        # Dikey sidebar'daki yükleme çizgisi: yatay bar ile birebir aynı değer
        row = self._sidebar_rows.get(tab)
        if row is not None:
            try:
                row.set_progress(None if value is not None and value >= 100 else value)
            except RuntimeError:
                # satır az önce deleteLater edilmiş olabilir
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                self._sidebar_rows.pop(tab, None)

    # ---------------- Site bazlı kalıcı zoom ----------------

    def _site_zoom_map(self) -> dict:
        m = self.settings.current.get("site_zoom")
        if not isinstance(m, dict):
            m = {}
            self.settings.current["site_zoom"] = m
        return m

    @staticmethod
    def _zoom_host(url: QUrl) -> str:
        """Yalnızca http(s) siteleri için host; iç sayfalar/dosyalar için ''."""
        if url.scheme().lower() not in ("http", "https"):
            return ""
        return url.host().lower()

    def _save_site_zoom(self, tab, factor: float):
        """Kullanıcı zoom yaptığında host bazında sakla (1.0 = kayıt silinir)."""
        if self.is_incognito or not self._tab_is_live(tab):
            return
        try:
            host = self._zoom_host(tab.view.url())
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if not host:
            return
        zmap = self._site_zoom_map()
        # Aralık burada da kırpılır: normalde BrowserTab._set_zoom zaten
        # ZOOM_MIN/MAX ile sınırlar, ama site_zoom haritası diske yazılan
        # kalıcı durum olduğu için buraya bir de savunma katmanı konur
        # (settings._sanitize de aralık dışı girdiyi düşürüyor).
        try:
            factor = float(factor)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        factor = round(max(0.25, min(3.0, factor)), 2)
        if abs(factor - 1.0) < 0.005:
            zmap.pop(host, None)
        else:
            zmap[host] = factor
        self._site_zoom_save_timer.start()

    def _apply_site_zoom(self, tab, url: QUrl = None, only_if_saved: bool = False):
        """Host'a kayıtlı zoom'u uygula. Gezinmede (url_changed) kayıtsız bir
        siteye geçilirse 1.0'a dön — önceki sitenin zoom'u taşınmasın.
        load_finished'te (only_if_saved) yalnızca kayıtlı olan yeniden
        uygulanır; kullanıcının o sayfadaki geçici zoom'una dokunulmaz."""
        if not self._tab_is_live(tab):
            return
        try:
            host = self._zoom_host(url if url is not None else tab.view.url())
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if not host:
            return
        try:
            saved = float(self._site_zoom_map().get(host, 0) or 0)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            saved = 0.0
        if saved <= 0:
            if only_if_saved:
                return
            saved = 1.0
        if abs(tab.zoom_factor - saved) > 0.01:
            tab._set_zoom(saved, notify=False)

    # ---------------- Şifreyi kaydet teklifi ----------------

    _PW_SAVE_PENDING_TTL = 30.0  # sn: bu süreden eski yakalama düşer

    def _handle_password_capture(self, tab, url: str, username: str, password: str):
        """Sayfadaki form gönderimi yakalandı (BrowserTab.password_submit_captured).
        Giriş başarılı mı bilinmediği için hemen sormayız: sayfa gezinirse
        yükleme bitince, gezinmezse kısa bir gecikmeyle sayfada hâlâ şifre
        alanı olup olmadığına bakılır (alan kaldıysa giriş büyük olasılıkla
        başarısızdır → teklif edilmez)."""
        if self.is_incognito or not password:
            return
        if not (url.startswith("http://") or url.startswith("https://")):
            return
        host = QUrl(url).host().lower()
        if not host:
            return
        token = secrets.token_hex(6)
        tab._gem_pending_save = {
            "token": token, "host": host, "username": username,
            "password": password, "ts": time.monotonic(),
        }
        QTimer.singleShot(1800, lambda t=tab, tk=token: self._pw_save_check(t, tk, from_timer=True))

    def _pw_save_check(self, tab, token=None, from_timer: bool = False):
        pending = getattr(tab, "_gem_pending_save", None)
        if not pending or not self._tab_is_live(tab):
            return
        if token is not None and pending["token"] != token:
            return
        if time.monotonic() - pending["ts"] > self._PW_SAVE_PENDING_TTL:
            tab._gem_pending_save = None
            return
        if from_timer and tab.is_page_loading():
            return  # gezinme sürüyor: load_finished devralır
        try:
            tab.view.page().runJavaScript(
                "document.querySelectorAll('input[type=password]').length",
                lambda n, t=tab, tk=pending["token"]: self._pw_save_probe_done(t, tk, n))
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _pw_save_probe_done(self, tab, token, count):
        pending = getattr(tab, "_gem_pending_save", None)
        if not pending or pending["token"] != token or not self._tab_is_live(tab):
            return
        try:
            count = int(count) if count is not None else 0
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            count = 0
        tab._gem_pending_save = None  # her yakalama için en fazla bir teklif
        if count > 0:
            return  # şifre alanı hâlâ ekranda: giriş başarısız/ara adım sayılır
        self._offer_save_password(pending)

    def _offer_save_password(self, pending: dict):
        host, username, password = pending["host"], pending["username"], pending["password"]
        tr = self.lang == "tr"
        shown_user = username or ("(kullanıcı adı yok)" if tr else "(no username)")
        # Kasa açıksa önceden bak: aynı kayıt zaten varsa hiç sorma
        existing = None
        if self.vault is not None:
            existing = self._find_vault_entry(host, username)
            if existing is not None and existing["password"] == password:
                return
        if existing is not None:
            msg = (f"{host} için kayıtlı şifre farklı.\nHesap: {shown_user}\nŞifre güncellensin mi?"
                   if tr else
                   f"The saved password for {host} is different.\nAccount: {shown_user}\nUpdate it?")
            title = _t("window.update_password", self.lang)
        else:
            msg = (f"{host} için şifre kaydedilsin mi?\nHesap: {shown_user}"
                   if tr else
                   f"Save the password for {host}?\nAccount: {shown_user}")
            title = _t("window.save_password", self.lang)
        if not show_modern_confirm(self, msg, title=title, lang=self.lang):
            return
        # Kasa kilitliyse (ya da hiç yoksa) şimdi aç/oluştur
        if not self._ensure_vault_unlocked():
            return
        try:
            existing = self._find_vault_entry(host, username)
            if existing is None:
                self.vault.add_entry(host, username, password)
                done = _t("window.password_saved_to_the_vault", self.lang)
            elif existing["password"] != password:
                self.vault.update_entry(existing["id"], password=password)
                done = _t("window.saved_password_updated", self.lang)
            else:
                done = _t("window.this_password_is_already_saved", self.lang)
        except Exception as exc:  # sqlite/şifreleme hatası uygulamayı düşürmesin
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            show_modern_info(self, (f"Şifre kaydedilemedi: {exc}" if tr else f"Could not save password: {exc}"),
                             lang=self.lang, warning=True)
            return
        self._reset_vault_lock_timer()
        show_modern_info(self, done, lang=self.lang)

    def _find_vault_entry(self, host: str, username: str):
        """Aynı host + aynı kullanıcı adına sahip kasa kaydı (yoksa None)."""
        for e in self.vault.get_all_credentials_for_url(host):
            if (e.get("username") or "") == (username or ""):
                return e
        return None

    def _open_pdf_flow(self, tab, url: QUrl):
        """PDF gezinmesi: yerel dosya doğrudan görüntüleyicide; uzak PDF
        Qt tarafında sessizce indirilip (CORS'suz) yerel kopyadan açılır.
        (tab, url) — pdf_open_requested sinyalinden gelir."""
        if self.tab_widget.indexOf(tab) == -1:
            return
        if tab.is_suspended:
            tab.restore()
        if tab.view is None:
            return

        if url.scheme() == "file":
            local = url.toLocalFile()
            if not local or not os.path.exists(local):
                show_modern_info(
                    self,
                    _t("window.file_not_found", self.lang),
                    lang=self.lang, warning=True)
                return
            try:
                target = pdf_viewer.build_viewer_url(url.toString())
            except pdf_viewer.PdfViewerUnavailable:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                target = ""
            if target:
                BrowserTab._apply_internal_page_settings(tab.web_page, target)
                tab.view.load(QUrl(target))
            else:
                # Görüntüleyici üretilemedi: kullanıcı sessizce hiçbir şey
                # yaşamak yerine bilgilendirilsin (normal PDF akışına düş).
                self._notify_pdf_viewer_unavailable()
            return

        # http/https: arka planda indir. Bekleyen istek işareti: indirme
        # sürerken kullanıcı başka sayfaya giderse, indirme bitince
        # görüntüleyici yeni sayfanın ÜSTÜNE yüklenmesin.
        tab._gem_pdf_pending = url.toString()
        tab._gem_pdf_fetching = True
        if not hasattr(self, "_pdf_fetch_threads"):
            self._pdf_fetch_threads = []
        # bitenleri temizle (referans birikmesin)
        self._pdf_fetch_threads = [t for t in self._pdf_fetch_threads if t.isRunning()]
        thread = PdfFetchThread(url.toString(), self)
        self._pdf_fetch_threads.append(thread)
        thread.done_ok.connect(
            lambda src, path, t=tab: self._on_pdf_fetched(t, src, path))
        thread.done_err.connect(
            lambda src, err, t=tab: self._on_pdf_fetch_failed(t, src, err))
        thread.start()

    def _on_pdf_fetched(self, tab, source_url: str, local_path: str):
        if self.tab_widget.indexOf(tab) == -1:
            return
        tab._gem_pdf_fetching = False
        if getattr(tab, "_gem_pdf_pending", None) != source_url:
            return  # kullanıcı bu isteği beklemiyor artık (baska sayfaya gitti)
        tab._gem_pdf_pending = None
        if tab.is_suspended:
            tab.restore()
        if tab.view is None:
            return
        from urllib.parse import unquote as _unquote
        display = _unquote(os.path.basename(QUrl(source_url).path())) or "belge.pdf"
        try:
            target = pdf_viewer.build_viewer_url(
                QUrl.fromLocalFile(local_path).toString(), display_name=display,
                download_url=source_url)
        except pdf_viewer.PdfViewerUnavailable:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            target = ""
        if target:
            BrowserTab._apply_internal_page_settings(tab.web_page, target)
            tab.view.load(QUrl(target))
        else:
            self._notify_pdf_viewer_unavailable()

    def _notify_pdf_viewer_unavailable(self):
        msg = ("Bu sistemde PDF görüntüleyici kullanılamıyor (PDF.js kaynakları "
               "eksik veya geçici dosya yazılamıyor). Dosyayı indirip sistem "
               "görüntüleyicinizde açabilirsiniz."
               if self.lang == "tr" else
               "The PDF viewer is unavailable on this system (PDF.js resources "
               "are missing or the temporary file cannot be written). You can "
               "download the file and open it in your system viewer.")
        show_modern_info(self, msg, lang=self.lang, warning=True)

    def _on_pdf_fetch_failed(self, tab, source_url: str, error: str):
        if self.tab_widget.indexOf(tab) == -1:
            return
        tab._gem_pdf_fetching = False
        if getattr(tab, "_gem_pdf_pending", None) == source_url:
            tab._gem_pdf_pending = None
        msg = (_t("window.could_not_download_the_pdf", self.lang)) + error
        show_modern_info(self, msg, lang=self.lang, warning=True)

    def _handle_gem_action(self, tab, url):
        """gemaction:// kanalının tek giriş noktası.

        İki kaynak vardır:
          * YENİ SEKME sayfası  -> request_add_bookmark / request_remove_bookmark
          * gem:// iç sayfaları -> save_settings, toggle_download, …
        Eylem adı her zaman beyaz listeye karşı doğrulanır; liste dışı bir
        ad sessizce yoksayılır.
        """
        if url.scheme().lower() != "gemaction":
            return
        # gemaction şeması Syntax.Host DEĞİL (Path): eylem adı QUrl'in HOST
        # kısmında, veri ise ?url= sorgusunda durur. Daha önce eylem adı
        # sorgu dizesinden okunuyordu; orası her zaman boş geldiği için
        # kanal (hem favoriler hem iç sayfalar) sessizce ölüydü.
        action = (url.host() or "").lower()
        if not action:
            return
        payload = ""
        raw = url.query(QUrl.ComponentFormattingOption.FullyDecoded)
        if raw.startswith("url="):
            payload = raw[4:]
        elif " " in raw:
            _, _, payload = raw.partition(" ")
        if action in _BOOKMARK_ACTIONS:
            self._handle_bookmark_action(tab, action, payload)
        elif action in _INTERNAL_PAGE_ACTIONS:
            self._handle_internal_page_action(tab, action, payload)
        # liste dışı: sessizce yoksay

    def _handle_bookmark_action(self, tab, action: str, payload: str):
        """Yeni sekme sayfasının favori ekleme/silme istekleri.

        Bu sayfa YALNIZ KÖK seviyedeki kutucukları gösterir; bu yüzden
        ekleme köke, silme/düzenleme ise TÜM ağaçta (klasördeki bir kayıt
        da buradan silinebilmelidir) yapılır.
        """
        if action == "request_add_bookmark":
            dlg = BookmarkDialog(self)
            if dlg.exec():
                name, b_url = dlg.get_data()
                b_url = (b_url or "").strip()
                if name and b_url:
                    if not b_url.startswith(("http://", "https://")):
                        b_url = "https://" + b_url
                    if gem_bookmarks.add_bookmark(name, b_url) is None:
                        show_modern_info(
                            self,
                            (_t("window.could_not_save_the_bookmark", self.lang)),
                            lang=self.lang, warning=True)
                        return
                    self._bookmarks_refresh_ui(tab)
        elif action == "request_remove_bookmark":
            found = gem_bookmarks.find_by_url(payload) if payload else None
            if found is None:
                return
            if show_modern_confirm(
                    self,
                    _t("window.do_you_want_to_delete_this_bookmark", self.lang),
                    title=_t("window.delete_bookmark", self.lang),
                    lang=self.lang, danger=True):
                if gem_bookmarks.delete(found[0]["id"]):
                    self._bookmarks_refresh_ui(tab)
        elif action == "request_edit_bookmark":
            # Yeni sekmedeki kalem (düzenle) düğmesi.
            found = gem_bookmarks.find_by_url(payload) if payload else None
            if found is None:
                return
            old = found[0]
            dlg = BookmarkDialog(self, old.get("name", ""), old.get("url", ""),
                                 editing=True)
            if not dlg.exec():
                return
            name, b_url = dlg.get_data()
            b_url = (b_url or "").strip()
            # Boşluk kontrolü ŞEMA EKLEMEDEN ÖNCE yapılmalı: "https://"
            # ile birleştirmek boş bir alanı geçerli görünen ama ölü bir
            # favoriye çevirirdi.
            if not b_url:
                return
            if not b_url.startswith(("http://", "https://")):
                b_url = "https://" + b_url
            if gem_bookmarks.edit_bookmark(old["id"], name or old.get("name", ""),
                                           b_url):
                self._bookmarks_refresh_ui(tab)
        elif action == "reorder_bookmarks":
            # Yeni sekmedeki sürükle-bırak sıralaması. Sayfa, kutucukların
            # yeni sırasını URL listesi olarak yollar; burada KÖK seviyedeki
            # favoriler o sıraya göre dizilir, klasörler yerinde kalır.
            #
            # DİKKAT: URL değiştirilmişse yeni URL eskisini bulamaz; bu
            # durumda kullanıcının listesi eski haliyle korunur (sessizce
            # favorileri kaybetmektense hiçbir şey yapmamak yeğdir).
            try:
                order = json.loads(payload)
            except (ValueError, TypeError):
                log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
                return
            if not isinstance(order, list) or not order:
                return
            if gem_bookmarks.reorder_root(order):
                self._bookmarks_refresh_ui(tab)
        elif action == "open_accent_settings":
            # Yeni sekmenin sağ alt köşesindeki "Özelleştir" düğmesi:
            # Ayarlar'ı Görünüm bölümünde açar (tema, vurgu, arka plan).
            self._open_settings_at("sec-appearance")
        elif action == "omnibox_handoff":
            # Yeni sekme sayfasındaki kutuya yazılmaya başlandı: yazım adres
            # çubuğunda sürer (öneri listesi de orada açılır).
            if tab is not self.current_tab():
                return
            text = (payload or "")[:2048]
            self.url_bar.setFocus(Qt.FocusReason.OtherFocusReason)
            self.url_bar.setText(text)
            self.url_bar.deselect()
            self.url_bar.setCursorPosition(len(text))
            QTimer.singleShot(0, lambda: (self.url_bar.deselect(),
                                          self.url_bar.setCursorPosition(len(self.url_bar.text()))))
            self._on_url_text_edited(text)

    def _apply_internal_page_chrome(self, tab):
        """gem:// sekmelerine Chrome tarzı başlık ve favicon ver.

        HTML'den <title> gelmesi bekleniyor ama üretim hatasına karşı
        başlık/simge burada da sabitlenir.
        """
        if not isinstance(tab, BrowserTab) or getattr(tab, "view", None) is None:
            return
        try:
            u = tab.view.url()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if u.scheme().lower() != "gem":
            return
        host = (u.host() or "").lower()
        meta = gem_internal_pages.page_meta(self.lang).get(host)
        if not meta:
            return
        if host == "welcome" and "mode=import" not in u.query():
            meta = dict(meta, title="Kurulum" if self.lang == "tr" else "Setup")
        try:
            idx = self.tab_widget.indexOf(tab)
            if idx != -1:
                self.tab_widget.setTabToolTip(idx, meta["title"])
            self._update_tab_icon(tab, gem_icons.get_icon(
                meta["icon"], self._theme_colors()["icon"], size=16))
            self._update_tab_title(tab, meta["title"])
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _wire_internal_page_live_updates(self):
        """Açık gem://downloads sekmesini canlı tut.

        DownloadsDialog'ın bağlandığı sinyallerin YENİ karşılığı: sekme
        varken sayfa anlık güncellenir, yoksa hiçbir iş yapılmaz.
        """
        dm = getattr(self, "download_manager", None)
        if dm is None or getattr(self, "_gem_live_wired", False):
            return
        self._gem_live_wired = True
        try:
            dm.history_changed.connect(
                lambda: self._push_internal_page_data(
                    self._find_internal_tab_by_host("downloads")))
            dm.progress_changed.connect(
                lambda _rid: self._push_internal_page_data(
                    self._find_internal_tab_by_host("downloads")))
        except (RuntimeError, TypeError):
            log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    # ---------------- gem:// iç sayfaları ----------------

    def _internal_page_tab(self):
        """İçinde gem:// sayfası barındıran AKTİF sekme (yoksa None)."""
        tab = self.current_tab()
        if isinstance(tab, BrowserTab) and getattr(tab, "view", None) is not None:
            try:
                if tab.view.url().scheme().lower() == "gem":
                    return tab
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        return None

    def _push_internal_page_data(self, tab=None):
        """Python -> JS: açık iç sayfaya anlık veri gönder.

        Sayfa ilk yüklenirken loadFinished, sonrasında liste/ayar değiştiğinde
        (history_changed, progress_changed, ayar kaydı) çağrılır.
        """
        if tab is None:
            tab = self._internal_page_tab()
        if tab is None or getattr(tab, "view", None) is None:
            return
        try:
            cur = tab.view.url()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if cur.scheme().lower() != "gem":
            return
        host = (cur.host() or "").lower()
        try:
            if host == "settings":
                payload = gem_internal_pages.settings_payload(self)
            elif host == "downloads":
                payload = gem_internal_pages.downloads_payload(self)
            elif host == "history":
                payload = gem_internal_pages.history_payload(self)
            elif host == "passwords":
                payload = gem_internal_pages.passwords_payload(self)
            elif host == "bookmarks":
                payload = gem_internal_pages.bookmarks_payload(self)
            elif host == "welcome":
                payload = self._setup_payload()
            else:
                # "shortcuts" ve "error" sayfaları kendi verisini adresinde
                # taşır (statik liste / hata ayrıntısı); Python'dan veri
                # göndermeye gerek yoktur.
                return
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        try:
            tab.view.page().runJavaScript(
                "window.__gemApplyData(%s);" % json.dumps(
                    json.dumps(payload, ensure_ascii=False)))
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _handle_internal_page_action(self, tab, action: str, payload: str):
        """gem:// sayfalarından gelen eylemler. Eylem adı beyaz listeye
        girmiş olmalı (kontrol _handle_gem_action'ta yapılır)."""
        data = {}
        if payload:
            try:
                data = json.loads(payload)
            except (ValueError, TypeError):
                log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
                data = {}

        # SAYFA BAŞINA YETKİ. Güven kontrolü (_is_trusted_gem_source) yalnız
        # "sayfa bizim mi?" diye bakıyordu; eylem denetimi ise GLOBAL bir
        # beyaz listeydi. Sonuç: gem://history sayfası export_passwords_csv
        # gönderebiliyor, yeni sekme ve PDF görüntüleyici (ikisi de 0700
        # geçici dizinde ama SALDIRGAN İÇERİĞİ işleyen sayfalar) kasa
        # yetkilerine sahip oluyordu. Her eylem artık yalnız SAHİBİ OLDUĞU
        # sayfadan kabul edilir.
        if not _internal_action_allowed(self._internal_page_of(tab), action):
            return

        if (self._handle_feature_action(action, payload, data)
                or self._handle_setup_action(tab, action, payload, data)):
            return

        if action == "cancel":
            self._close_internal_tab(tab)

        elif action == "save_settings":
            self._action_save_settings(tab, data)

        elif action == "pick_background":
            self._action_pick_background(tab)

        elif action == "clear_data":
            self._action_clear_data(tab)

        elif action == "set_default_browser":
            self._action_set_default_browser()

        elif action == "set_accent":
            self._action_set_accent(payload)

        elif action == "toggle_download":
            self.download_manager.toggle_pause(payload)

        elif action == "cancel_download":
            self._action_cancel_download(payload)

        elif action == "open_path":
            self._action_open_path(payload, folder=False)

        elif action == "show_in_folder":
            self._action_open_path(payload, folder=True)

        elif action == "clear_downloads":
            self._action_clear_downloads()

        elif action == "open_url":
            self.add_new_tab(QUrl(payload))

        elif action == "clear_history":
            self._action_clear_history()

        elif action == "unlock_vault":
            self._action_passwords_unlock_prompt(tab)

        elif action == "add_password":
            self._action_passwords_add(tab)

        elif action == "delete_password":
            self._action_passwords_delete(tab, payload)

        elif action == "reveal_password":
            self._action_passwords_reveal(tab, payload)

        elif action == "change_password":
            self._action_passwords_change(tab, payload)

        elif action == "import_passwords_csv":
            self._action_passwords_import_csv(tab)

        elif action == "export_passwords_csv":
            self._action_passwords_export_csv()

        elif action == "error_retry":
            self._action_error_retry(tab, payload)

        elif action == "error_new_tab":
            self.add_new_tab()

        elif action in ("bookmark_add", "bookmark_add_folder", "bookmark_edit",
                        "bookmark_delete", "bookmark_move",
                        "bookmark_import_html", "bookmark_export_html",
                        "bookmark_select_folder"):
            self._action_bookmarks_page(tab, action, payload)

    def _internal_page_of(self, tab) -> str:
        try:
            return (tab.view.url().host() or "").lower()
        except (RuntimeError, AttributeError):
            log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return ""

    def _close_internal_tab(self, tab):
        """ESC/Cancel: sekmeyi kapat (chrome:// sayfalarında geri gitmek
        anlamsız olduğu için kapatılır).

        DİKKAT: doğrudan removeTab() KULLANILMAZ. O yol yalnız sekmeyi
        QTabWidget'ten ayırır; widget cleanup()/deleteLater() almaz,
        QWebEnginePage çalışmaya devam eder ve self.tab_timers girdisi
        kalıcı olarak sızıntı olur. Normal close_tab() yolu bunları
        yapıyor, üstelik SON sekmeyi kapatırken "tarayıcıyı kapat / yeni
        sekme aç" mantığını da uyguluyor."""
        if not isinstance(tab, BrowserTab):
            return
        try:
            if tab.view is None or tab.view.url().scheme().lower() != "gem":
                return
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        idx = self.tab_widget.indexOf(tab)
        if idx == -1:
            return
        # gem:// sekmesi sayfayı ürettiği için oturuma da yazılmaz; tek
        # fark, kapanışta "son sekme" uyarısı GÖSTERİLMEMELİ.
        self.close_tab(idx, internal=True)

    # ---- ayarlar ----

    def _action_set_accent(self, value: str):
        """gem://settings > Vurgu Rengi — seçim anında canlı uygulama.

        Sayfa kendi `--accent` değişkenini ANINDA günceller (yerel önizleme);
        bu eylem kalıcılığı sağlar ve renk tüm uygulamaya yayılır:
        QSS (sekme çubuğu, adres çubuğu, kaydırma çubukları), araç çubuğu
        ikonları, pencere/sekme simgeleri ve AÇIK yeni sekme sayfaları.

        `reload_tabs=False`: vurgu değişimi hiçbir web sayfasının
        davranışını etkilemez, bu yüzden o sayfalar yeniden yüklenmez."""
        hex_value = str(value or "").strip().lower()
        if not gem_theme.is_valid_hex_color(hex_value):
            return
        s = self.settings.current
        if s.get("accent_color", "").strip().lower() == hex_value:
            return          # aynı renk: gereksiz disk yazımı ve yeniden boyama yok
        s["accent_color"] = hex_value
        if not self.settings.save():
            show_modern_info(
                self,
                (_t("window.could_not_save_the_accent_color_file_syste", self.lang)),
                lang=self.lang, warning=True)
            return
        self._apply_settings_to_browser(reload_tabs=False)

    def _action_save_settings(self, tab, data: dict):
        """gem://settings "Kaydet".

        Kritik: buraya gelene kadar sayfadaki hiçbir değişiklik DİSKE
        YAZILMAMIŞTIR — form yalnızca kendi state'ini tutar. Kaydet'e
        basıldığında hepsi tek seferde uygulanır.
        """
        tr = self.lang == "tr"
        s = self.settings.current
        # Yeniden başlatma gereken ayarların ESKİ değerleri (uygulamadan
        # ÖNCE): sayfadan gelen yeni değerlerle karşılaştırılacak.
        old_restart = {
            "hardware_acceleration": bool(s.get("hardware_acceleration", True)),
            "low_ram_mode": bool(s.get("low_ram_mode", False)),
            "media_autoplay": bool(s.get("media_autoplay", False)),
        }
        # Aynı amaç: sayfa davranışını değiştiren ayarların ÖNCEki hâli
        # (yeniden yükleme kararı için, aşağıya bak).
        _pre = {k: s.get(k) for k in ("ui_theme", "force_dark_web", "js_enabled",
                                      "load_images", "media_autoplay",
                                      "vpn_enabled", "spellcheck_enabled")}

        # --- VPN portu doğrulaması (sayfa da kontrol ediyor, burada da) ---
        port = data.get("vpn_port", s.get("vpn_port", 9050))
        try:
            port = int(port)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            port = 9050
        if not (1 <= port <= 65535):
            show_modern_info(
                self,
                ("Geçersiz VPN portu: %s. Port 1-65535 aralığında olmalı; 9050 "
                 "kullanılacak." % port if tr else
                 "Invalid VPN port: %s. Must be between 1 and 65535; using 9050." % port),
                lang=self.lang, warning=True)
            port = 9050

        bool_fields = ("force_dark_web", "adblock_enabled", "search_suggestions",
                       "vault_session_unlock", "js_enabled", "load_images",
                       "auto_restore_tabs", "media_autoplay",
                       "hardware_acceleration", "low_ram_mode", "vpn_enabled",
                       "clear_data_on_exit", "https_only", "privacy_headers",
                       "spellcheck_enabled", "check_updates")
        for key in bool_fields:
            if key in data:
                s[key] = str(data[key]).lower() in ("true", "1", "on", "yes")

        # KAPALI DEĞER KÜMELERİYLE DOĞRULA. Bu alanlar gem_settings.json'a
        # düz metin olarak yazılıyor ve bazıları HTML'e OLDUĞU GİBİ
        # gömülüyor (bkz. internal_pages._shell: <html lang="...">). Doğrulanmazsa
        # bozuk/Elle düzenlenmiş bir ayar dosyası, gem:// kökeninde (tam
        # güvenilir bir origin) script çalıştırabiliyor.
        for key, allowed in (("language", ("tr", "en")),
                             ("ui_theme", ("dark", "light"))):
            if key in data:
                value = str(data[key])
                s[key] = value if value in allowed else s.get(key, allowed[0])

        if "search_engine" in data:
            value = str(data["search_engine"])
            from gem_browser.router import SEARCH_ENGINES
            s["search_engine"] = value if (value in SEARCH_ENGINES or value == "custom") \
                else s.get("search_engine", "brave")

        if "vpn_host" in data:
            # Yalnız bir alan adı/IP; şema veya yol içermemeli.
            host = str(data["vpn_host"]).strip()
            if "://" in host or "/" in host or len(host) > 255:
                host = ""
            s["vpn_host"] = host

        if "custom_search_url" in data:
            # Bu değer router.build_search_url içinde gezinme adresine
            # olduğu gibi giriyor; yalnız http(s) kabul edilsin.
            url = str(data["custom_search_url"]).strip()
            if url and not url.lower().startswith(("http://", "https://")):
                url = ""
            s["custom_search_url"] = url[:2048]

        # Sekme uyutma / canlı sekme sayıları sayısal olmalı
        try:
            s["tab_suspend_minutes"] = max(0.0, float(data.get("tab_suspend_minutes",
                                                             s["tab_suspend_minutes"])))
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        try:
            s["max_live_tabs"] = max(0, int(data.get("max_live_tabs", s["max_live_tabs"])))
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        s["vpn_port"] = port

        # Vurgu rengi: yalnızca gerçekten değiştiyse yazılır
        if "accent_color" in data:
            val = str(data["accent_color"] or "")
            s["accent_color"] = val if gem_theme.is_valid_hex_color(val) else ""

        # Arkaplan görseli: DOSYA YALNIZCA BURADA (Kaydet) kopyalanır.
        # Önceki dialogda seçim anında kopyalanıyordu; aynı uzantıda eski
        # dosyanın üstüne yazıldığı için "İptal" geri almıyordu.
        src = data.get("new_tab_background_src") or ""
        if src:
            try:
                ext = os.path.splitext(src)[1].lower() or ".png"
                dest = gem_paths.config_path("gem_new_tab_background%s" % ext)
                shutil.copyfile(src, dest)
                gem_paths.secure_chmod(dest, 0o600)
                old = s.get("new_tab_background") or ""
                s["new_tab_background"] = dest
                if old and old != dest and os.path.dirname(old) == gem_paths.CONFIG_DIR:
                    try:
                        os.remove(old)
                    except OSError:
                        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                        pass
            except Exception as exc:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                show_modern_info(self, (_t("window.could_not_copy_image", self.lang)) % exc,
                                 lang=self.lang, warning=True)
        elif data.get("_clear_bg"):
            old = s.get("new_tab_background") or ""
            s["new_tab_background"] = ""
            if old and os.path.dirname(old) == gem_paths.CONFIG_DIR:
                try:
                    os.remove(old)
                except OSError:
                    log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                    pass

        # İzinleri sıfırla — YALNIZCA Kaydet'e basılınca uygulanır
        if data.get("_clear_permissions"):
            s["origin_permissions"] = {}

        if not self.settings.save():
            show_modern_info(
                self,
                ("Ayarlar kaydedilemedi (disk dolu veya config klasörüne yazma "
                 "izni yok)." if tr else
                 "Settings could not be saved (disk full or the config folder is "
                 "not writable)."),
                lang=self.lang, warning=True)

        # Kaydedilen alanlardan bazıları çalışma anında uygulanabilir.
        # YALNIZCA gerçekten açık sekmelerin yeniden yüklenmesini gerektiren
        # ayarlar değiştiyse web sekmeleri reload edilir. Aksi halde vurgu
        # rengi gibi sunucu/oturumla ilgisi olmayan bir ayarı değiştirmek,
        # kullanıcının başka sekmede yazdığı metni yok ediyordu.
        _reload_keys = ("force_dark_web", "js_enabled", "load_images",
                        "media_autoplay")
        needs_reload = any(s.get(k) != _pre.get(k) for k in _reload_keys)
        self._sync_setting("spellcheck_enabled", "check_updates")
        self._apply_settings_to_browser(reload_tabs=needs_reload)
        if s["spellcheck_enabled"] and not _pre["spellcheck_enabled"]:
            self._apply_spellcheck(announce=True)
        self._refresh_new_tab_pages_all()
        if s.get("ui_theme") != _pre.get("ui_theme"):
            QTimer.singleShot(0, self._reload_gem_pages)

        # Yeniden başlatma uyarısı: Chromium bayrakları başlangıçta okunduğu
        # için bu üç ayar çalışma anında değiştirilemez.
        needs_restart = any(
            old_restart[k] != bool(s.get(k, default))
            for k, default in (("hardware_acceleration", True),
                               ("low_ram_mode", False),
                               ("media_autoplay", False))
        )
        # VPN yeni açıldıysa WebRTC'yi proxy'ye zorlayan bayrak ancak yeniden
        # başlatınca etkinleşir; o ana dek görüntülü arama siteleri gerçek
        # IP'yi görebilir.
        if (s.get("vpn_enabled") and not _pre["vpn_enabled"]
                and "webrtc-ip-handling-policy" not in os.environ.get(
                    "QTWEBENGINE_CHROMIUM_FLAGS", "")):
            needs_restart = True
        if needs_restart:
            show_modern_info(
                self,
                ("Bazı ayarların etkili olması için GEM Browser'ı yeniden "
                 "başlatmanız gerekiyor." if tr else
                 "You need to restart GEM Browser for some changes to take effect."),
                lang=self.lang)

        self._push_internal_page_data(tab)

    def _refresh_new_tab_pages_all(self):
        for i in range(self.tab_widget.count()):
            t = self.tab_widget.widget(i)
            if isinstance(t, BrowserTab) and not t.is_suspended and t.view is not None:
                try:
                    if "gem_browser_new_tab" in t.view.url().toString():
                        self._refresh_new_tab_page(t)
                except RuntimeError:
                    log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    pass

    def _action_pick_background(self, tab):
        """Görsel seçici AÇILIR ama seçim diske YAZILMAZ; seçilen yol
        sayfaya geri gönderilir ve yalnızca "Kaydet"te uygulanır."""
        tr = self.lang == "tr"
        flt = ("Görseller (*.png *.jpg *.jpeg *.webp *.bmp)" if tr
               else "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        path, _ = QFileDialog.getOpenFileName(
            self, "Arkaplan Görseli Seç" if tr else "Choose Background Image",
            os.path.expanduser("~"), flt)
        if not path:
            return
        try:
            tab.view.page().runJavaScript(
                "window.__gemBackgroundPicked(%s);" % json.dumps(path))
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _action_clear_data(self, tab):
        """Tarama verilerini temizle — gem://settings içinden, onay isteyerek."""
        tr = self.lang == "tr"
        msg = ("Çerezler, önbellek, gezinme geçmişi ve indirme listesi kalıcı "
               "olarak silinsin mi?" if tr else
               "Permanently delete cookies, cache, browsing history and the "
               "download list?")
        if not show_modern_confirm(self, msg,
                                   title=_t("window.clear_browsing_data", self.lang),
                                   lang=self.lang, danger=True):
            return
        try:
            self.shared_profile.cookieStore().deleteAllCookies()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        try:
            self.shared_profile.clearHttpCache()
        except (AttributeError, RuntimeError):
            log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        if not self.is_incognito:
            self.persistent_history = []
            gem_history.save_history([])
            self.session_history = []
        dm = self.download_manager
        dm.history = []
        dm._save_history()
        dm.history_changed.emit()
        show_modern_info(self,
                         _t("window.browsing_data_cleared", self.lang), lang=self.lang)
        self._push_internal_page_data(self._find_internal_tab_by_host("history"))
        self._push_internal_page_data(self._find_internal_tab_by_host("downloads"))

    def _action_set_default_browser(self):
        from gem_browser.default_browser import set_as_default_browser, DefaultBrowserError
        try:
            set_as_default_browser()
        except DefaultBrowserError as exc:
            log.exception("DefaultBrowserError — beklenmeyen hata (sessizce yutuldu)")
            show_modern_info(self, str(exc), lang=self.lang, warning=True)
        else:
            show_modern_info(self,
                             _t("window.gem_browser_is_now_the_default_browser", self.lang),
                             lang=self.lang)
        self._push_internal_page_data(self._find_internal_tab_by_host("settings"))

    def _find_internal_tab_by_host(self, host: str):
        for i in range(self.tab_widget.count()):
            t = self.tab_widget.widget(i)
            if isinstance(t, BrowserTab) and getattr(t, "view", None) is not None:
                try:
                    u = t.view.url()
                    if u.scheme().lower() == "gem" and (u.host() or "").lower() == host:
                        return t
                except RuntimeError:
                    log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    continue
        return None

    # ---- indirmeler ----

    def _action_cancel_download(self, req_id: str):
        dm = self.download_manager
        info = dm.active_downloads.get(req_id)
        if info is None:
            try:
                info = dm.active_downloads.get(int(req_id))
            except (TypeError, ValueError):
                log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
                info = None
        if not info:
            return
        try:
            if info.get("request") is not None:
                info["request"].cancel()
            elif callable(info.get("cancel_fn")):
                info["cancel_fn"]()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def _action_open_path(self, path: str, folder: bool = False):
        tr = self.lang == "tr"
        if not path:
            return
        target = os.path.dirname(path) if folder else path
        if not os.path.exists(target):
            show_modern_info(self, "Dosya bulunamadı." if tr else "File not found.",
                             lang=self.lang, warning=True)
            return
        self._open_in_system(target)

    def _action_clear_downloads(self):
        tr = self.lang == "tr"
        msg = ("İndirme listesi temizlensin mi? İndirilen DOSYALAR silinmez." if tr
               else "Clear the download list? The downloaded FILES are not deleted.")
        if not show_modern_confirm(self, msg,
                                   title=_t("window.clear_list", self.lang),
                                   lang=self.lang, danger=True):
            return
        self.download_manager.history = []
        self.download_manager._save_history()
        self.download_manager.history_changed.emit()

    # ---- geçmiş ----

    def _action_clear_history(self):
        msg = (_t("window.permanently_delete_all_browsing_history", self.lang))
        if not show_modern_confirm(self, msg,
                                   title=_t("window.clear_history", self.lang),
                                   lang=self.lang, danger=True):
            return
        if self.is_incognito:
            self.persistent_history = []
            self.session_history = []
        else:
            gem_history.clear_history()
            self.persistent_history = []
            self.session_history = []
        self._push_internal_page_data(self._find_internal_tab_by_host("history"))

    # ---- şifreler ----

    def _action_passwords_unlock_prompt(self, tab):
        """Sayfadaki "Kilidi aç" butonu → NATIVE dialog."""
        if self.is_incognito:
            return
        if self._ensure_vault_unlocked():
            self._reset_vault_lock_timer()
        self._push_internal_page_data(tab)

    def _action_passwords_confirm(self, message: str) -> bool:
        return show_modern_confirm(
            self, message,
            title=_t("window.password_manager", self.lang),
            lang=self.lang, danger=True)

    def _action_passwords_add(self, tab):
        if self.vault is None:
            self._action_passwords_unlock_prompt(tab)
            return
        tr = self.lang == "tr"
        site, ok = QInputDialog.getText(self, "Ekle" if tr else "Add", "Site:")
        if not (ok and site):
            return
        user, ok = QInputDialog.getText(self, "Ekle" if tr else "Add",
                                        "Kullanıcı adı:" if tr else "Username:")
        if not (ok and user):
            return
        pwd, ok = QInputDialog.getText(
            self, _t("window.add", self.lang), _t("window.password", self.lang),
            QLineEdit.EchoMode.Password)
        if not (ok and pwd):
            return
        self.vault.add_entry(site, user, pwd)
        self._reset_vault_lock_timer()
        self._push_internal_page_data(tab)

    def _action_passwords_delete(self, tab, entry_id: str):
        if self.vault is None:
            return
        if not self._action_passwords_confirm(
                (_t("window.delete_this_entry", self.lang))):
            return
        try:
            self.vault.remove_entry(int(entry_id))
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        self._push_internal_page_data(tab)

    def _action_passwords_reveal(self, tab, entry_id: str):
        """Parolayı göstermeden önce ANA PAROLA yeniden istenir — ekranı açık
        bırakılmış bir sekmeye bakanın parolaları görmesini engeller."""
        if self.vault is None:
            self._action_passwords_unlock_prompt(tab)
            return
        tr = self.lang == "tr"
        if not self._confirm_master_password():
            self._push_internal_page_data(tab)
            return
        try:
            entry = self.vault.get_entry_by_id(int(entry_id))
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            entry = None
        if not entry:
            return
        show_modern_info(
            self,
            ("Kullanıcı adı: %s\nŞifre: %s" % (entry.get("username", ""),
                                                entry.get("password", ""))
             if tr else
             "Username: %s\nPassword: %s" % (entry.get("username", ""),
                                             entry.get("password", ""))),
            title=entry.get("site") or (_t("window.passwords", self.lang)),
            lang=self.lang)

    def _action_passwords_change(self, tab, entry_id: str):
        if self.vault is None:
            self._action_passwords_unlock_prompt(tab)
            return
        if not self._confirm_master_password():
            return
        new_pwd, ok = QInputDialog.getText(
            self, _t("window.change_password", self.lang),
            _t("window.new_password", self.lang),
            QLineEdit.EchoMode.Password)
        if not (ok and new_pwd):
            return
        try:
            self.vault.update_entry(int(entry_id), password=new_pwd)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        self._push_internal_page_data(tab)

    def _action_passwords_import_csv(self, tab):
        if self.vault is None:
            self._action_passwords_unlock_prompt(tab)
            return
        path, _ = QFileDialog.getOpenFileName(
            self, _t("window.select_csv", self.lang), "", "CSV Files (*.csv)")
        if not path:
            return
        try:
            n = import_csv_entries(self.vault, path)
        except Exception as exc:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            show_modern_info(self, (_t("window.could_not_read_the_csv", self.lang)) % exc,
                             lang=self.lang, warning=True)
            return
        self._reset_vault_lock_timer()
        show_modern_info(self, (_t("window.passwords_imported", self.lang)) % n, lang=self.lang)
        self._push_internal_page_data(tab)

    def _action_passwords_export_csv(self):
        tr = self.lang == "tr"
        if self.vault is None:
            return
        # CSV şifreleri ŞİFRELENMEMİŞ düz metin olarak diske yazar — kullanıcı
        # bunu bilmeden bulut yedeğine koyabilir. Bu yüzden kırmızı uyarı +
        # ana parolanın tekrar doğrulanması (eski dialogdaki davranış korundu).
        warn = ("Bu dosya TÜM şifrelerinizi ŞİFRELENMEMİŞ (düz metin) olarak "
                "içerecek. Bulut yedeği, e-posta veya paylaşılan bir klasöre "
                "koymayın. Yine de devam etmek istiyor musunuz?"
                if tr else
                "This file will contain ALL your passwords UNENCRYPTED (plain "
                "text). Do not put it in a cloud backup, email, or a shared "
                "folder. Do you still want to continue?")
        title = "Şifreler Şifrelenmemiş Olacak" if tr else "Passwords Will Be Unencrypted"
        if not show_modern_confirm(self, warn, title=title, lang=self.lang, danger=True):
            return
        if not self._confirm_master_password():
            return
        path, _ = QFileDialog.getSaveFileName(
            self, _t("window.save_as_csv", self.lang), "", "CSV Files (*.csv)")
        if not path:
            return
        try:
            n = export_csv_entries(self.vault, path)
        except Exception as exc:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            show_modern_info(self, (_t("window.could_not_write", self.lang)) % exc,
                             lang=self.lang, warning=True)
            return
        show_modern_info(self, ("Dışa aktarma tamamlandı (%d kayıt). Bu dosyayı "
                                "güvenli bir yerde saklayın." if tr else
                                "Export complete (%d entries). Keep this file "
                                "somewhere secure.") % n,
                         lang=self.lang, warning=True)

    # ---------------- gem://error ----------------
    def _action_error_retry(self, tab, url_str: str):
        """Hata sayfasındaki "Yeniden Yükle".

        Adres gemaction ile gelir (sayfa kendi adresinden okuyor), bu yüzden
        şema KONTROLÜ ZORUNLU: aksi halde gemaction kanalına erişebilen bir
        sayfa keyfi şemayla gezindirebilirdi. Aynı kontrol
        _open_bookmark_url'da da yapılır.
        """
        if not isinstance(tab, BrowserTab) or getattr(tab, "view", None) is None:
            return
        try:
            from gem_browser.browser_tab import _WEB_SCHEMES
            q = QUrl(url_str or "")
            if (q.scheme() or "").lower() not in _WEB_SCHEMES:
                # Adres yoksa/şema reddedilirse: geçmişteki bir adrese dön.
                if tab.view.historyCount() > 0:
                    tab.view.back()
                return
            if tab.is_suspended:
                tab.restore()
            self._enforce_max_live_tabs()
            tab.view.setUrl(q)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    # ---------------- gem://bookmarks ----------------
    def _bookmarks_refresh_ui(self, tab=None):
        """Favori ağacı DEĞİŞTİ: her görünümü tazele.

        Üç ayrı yer favorileri gösterir (çubuk, yeni sekme kutucukları,
        adres çubuğundaki yıldız); bunlardan yalnız birini tazelemek,
        kullanıcıya "kaydım ama olmadı" gibi görünürdü.
        """
        try:
            self._refresh_bookmarks_bar()
            self._update_url_extras()
            self._refresh_new_tab_pages_all()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if isinstance(tab, BrowserTab):
            self._push_internal_page_data(tab)

    def _action_bookmarks_page(self, tab, action: str, payload: str):
        """gem://bookmarks sayfasından gelen tüm eylemler."""
        tr = self.lang == "tr"
        node_id = (payload or "").strip()

        if action == "bookmark_select_folder":
            # Kullanıcının sayfada seçtiği klasör pencerede saklanır; veri
            # her gönderimde (ör. içe aktarma sonrası) aynı klasörü açar.
            self._bookmarks_page_folder = node_id
            return

        if action == "bookmark_add":
            parent_id = node_id or None
            dlg = BookmarkDialog(self)
            if not dlg.exec():
                return
            name, url = dlg.get_data()
            url = (url or "").strip()
            if not url:
                return
            if not url.startswith(("http://", "https://", "file://", "gem://")):
                url = "https://" + url
            if gem_bookmarks.add_bookmark(name, url, parent_id) is None:
                show_modern_info(self, ("Favori kaydedilemedi." if tr
                                       else "Could not save the bookmark."),
                                 lang=self.lang, warning=True)
                return
            self._bookmarks_refresh_ui(tab)

        elif action == "bookmark_add_folder":
            parent_id = node_id or None
            name, ok = QInputDialog.getText(
                self, _t("window.new_folder", self.lang),
                _t("window.folder_name", self.lang))
            if not ok or not (name or "").strip():
                return
            node = gem_bookmarks.add_folder(name.strip(), parent_id)
            if node is None:
                return
            # Yeni klasör seçili olsun: kullanıcı içine eklemek üzeredir.
            self._bookmarks_page_folder = node["id"]
            self._bookmarks_refresh_ui(tab)

        elif action == "bookmark_edit":
            found = gem_bookmarks.find_node(node_id)
            if found is None:
                return
            node = found[0]
            if gem_bookmarks.is_folder(node):
                name, ok = QInputDialog.getText(
                    self, _t("window.rename_folder", self.lang), _t("window.name", self.lang),
                    text=node.get("name") or "")
                if not ok or not (name or "").strip():
                    return
                if not gem_bookmarks.edit_folder(node_id, name.strip()):
                    return
            else:
                dlg = BookmarkDialog(self, node.get("name", ""),
                                     node.get("url", ""), editing=True)
                if not dlg.exec():
                    return
                name, url = dlg.get_data()
                url = (url or "").strip()
                if not url:
                    return
                if not url.startswith(("http://", "https://", "file://", "gem://")):
                    url = "https://" + url
                if not gem_bookmarks.edit_bookmark(node_id, name, url):
                    return
            self._bookmarks_refresh_ui(tab)

        elif action == "bookmark_delete":
            found = gem_bookmarks.find_node(node_id)
            if found is None:
                return
            node = found[0]
            label = node.get("name") or node.get("url") or ""
            if gem_bookmarks.is_folder(node):
                question = (_t("window.delete_the_folder_and_all_bookmarks_inside", self.lang)) % label
                title = _t("window.delete_folder", self.lang)
            else:
                question = (_t("window.delete_the_bookmark", self.lang)) % label
                title = _t("window.delete_bookmark", self.lang)
            if not show_modern_confirm(self, question, title=title,
                                       lang=self.lang, danger=True):
                return
            if not gem_bookmarks.delete(node_id):
                return
            # Silinen klasör seçiliyse seçim kök'e döner; payload'a yansıması
            # için pencere durumu da sıfırlanır.
            if getattr(self, "_bookmarks_page_folder", "") == node_id:
                self._bookmarks_page_folder = ""
            self._bookmarks_refresh_ui(tab)

        elif action == "bookmark_move":
            found = gem_bookmarks.find_node(node_id)
            if found is None:
                return
            dest = self._pick_bookmark_folder(node_id)
            if dest is None:
                return          # kullanıcı vazgeçti
            if not gem_bookmarks.move(node_id, dest or None):
                return
            self._bookmarks_refresh_ui(tab)

        elif action == "bookmark_import_html":
            path, _ = QFileDialog.getOpenFileName(
                self, _t("window.select_bookmark_file", self.lang),
                "", _t("window.all_files", self.lang))
            if not path:
                return
            result = gem_bookmarks.import_html(path)
            if result.get("error"):
                show_modern_info(
                    self, (_t("window.could_not_read_the_file", self.lang)) % result["error"],
                    lang=self.lang, warning=True)
                return
            if not result["count"] and not result["folders"]:
                show_modern_info(
                    self, (_t("window.no_bookmarks_found_in_that_file", self.lang)),
                    lang=self.lang, warning=True)
                return
            message = ("%d favori içe aktarıldı" % result["count"]) if tr else \
                ("%d bookmarks imported" % result["count"])
            if result["skipped"]:
                message += (" (%d tanesi zaten vardı)" % result["skipped"]
                            if tr else " (%d already existed)" % result["skipped"])
            show_modern_info(self, message, lang=self.lang)
            self._bookmarks_refresh_ui(tab)

        elif action == "bookmark_export_html":
            path, _ = QFileDialog.getSaveFileName(
                self, _t("window.save_bookmarks", self.lang),
                os.path.join(os.path.expanduser("~"), "gem_bookmarks.html"),
                "HTML (*.html)")
            if not path:
                return
            try:
                gem_paths.atomic_write_text(path, gem_bookmarks.export_html())
            except OSError as exc:
                log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                show_modern_info(self, (_t("window.could_not_write", self.lang)) % exc,
                                 lang=self.lang, warning=True)
                return
            self._bookmarks_refresh_ui(tab)

    def _warn_https_fallback(self, tab, http_url: str):
        """https denemesi başarısız oldu, sayfa http ile açıldı.

        Kullanıcı bunu bilmezse "HTTPS açtım, şifreli" sanar. Uyarı kartı
        hem nedeni hem de ayarı gösterir.
        """
        tr = self.lang == "tr"
        message = ("%s adresi https ile açılamadı, şifresiz bağlantıyla "
                   "yeniden denendi. Ayarlar > Gizlilik > \"HTTPS önceliği\" "
                   "seçeneğini kapatabilirsiniz." % http_url if tr else
                   "%s could not be opened over https and was retried over an "
                   "unencrypted connection. You can turn off Settings > "
                   "Privacy > \"HTTPS first\"." % http_url)
        show_modern_info(self, message,
                         title="Bağlantı şifrelenemedi" if tr
                         else "Connection could not be encrypted",
                         lang=self.lang, warning=True)

    def _pick_bookmark_folder(self, node_id: str):
        """Bir düğümün taşınacağı klasörü sorar.

        Dönüş: klasör id'si, "" (kök seviye) veya None (iptal).
        Menüde kaynağın kendisi ve ALTINDAKİ tüm klasörler YOKTUR: taşıma
        böyle bir hedefe yapılırsa ağaç döngüye dönüşür (bkz. bookmarks.move).
        """
        tree = gem_bookmarks.load()
        located = gem_bookmarks.locate(node_id, tree)
        if located is None:
            return None
        blocked = set()

        def block_subtree(node):
            blocked.add(node["id"])
            for child in (node.get("children") or []):
                if gem_bookmarks.is_folder(child):
                    block_subtree(child)
        for node in tree:
            if node.get("id") == node_id and gem_bookmarks.is_folder(node):
                block_subtree(node)

        tr = self.lang == "tr"
        menu = QMenu(self)
        _fcol = self._theme_colors()["icon_muted"]
        root_act = menu.addAction(gem_icons.get_icon("folder", _fcol, size=16),
                                  "Kök seviye" if tr else "Top level")
        root_act.setCheckable(True)
        if located[1] is None:
            root_act.setChecked(True)
        folder_acts = {}
        for fid, label, _depth in gem_bookmarks.flatten_folders(tree):
            if fid in blocked:
                continue
            act = menu.addAction(gem_icons.get_icon("folder", _fcol, size=16), label)
            act.setCheckable(True)
            act.setData(fid)
            folder_acts[fid] = act
        if located[1] in folder_acts:
            folder_acts[located[1]].setChecked(True)
        chosen = menu.exec(self.cursor().pos())
        if chosen is None:
            return None
        if chosen is root_act:
            return ""
        return chosen.data() or ""

    def _confirm_master_password(self) -> bool:
        for _ in range(3):
            dlg = MasterPasswordDialog(mode="unlock", lang=self.lang, parent=self)
            dlg.setWindowTitle(_t("window.confirm_master_password", self.lang))
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            if verify_master_password(dlg.get_password()):
                return True
            show_modern_info(self,
                             _t("window.wrong_master_password", self.lang),
                             lang=self.lang, warning=True)
        return False

    def _open_in_system(self, path: str):
        import subprocess as _sp
        import sys as _sys
        try:
            if _sys.platform.startswith("win"):
                os.startfile(path)
            elif _sys.platform == "darwin":
                _sp.Popen(["open", path])
            else:
                _sp.Popen(["xdg-open", path])
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _find_in_page(self):
        tab = self.current_tab()
        if isinstance(tab, BrowserTab) and not tab.is_suspended:
            tab.show_find_bar()

    def _toggle_window_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            # Tam ekrana geçmeden önce ekranı kaplıyorsa o haline dön.
            if getattr(self, "_was_maximized", False):
                self.showMaximized()
        else:
            self._was_maximized = self.isMaximized()
            self.showFullScreen()
        # Tam ekranda üç çubuk da (sekme/gezinme/favoriler) gizlenir.
        self._sync_chrome_visibility()

    def _suspend_interval_ms(self) -> int:
        """Ayarlanan uyutma süresinin milisaniye karşılığı; 0 = asla
        uyutma. Düşük RAM modu süreyi yarıya indirir (4 dk -> 2 dk,
        eski davranışla uyumlu)."""
        try:
            mins = float(self.settings.current.get("tab_suspend_minutes", 4.0))
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            mins = 4.0
        if mins <= 0:
            return 0
        if self.settings.current.get("low_ram_mode", False):
            mins /= 2.0
        return int(mins * 60 * 1000)

    def _update_suspend_timers(self):
        """Ayar değişince mevcut sekmelerin uyutma zamanlayıcılarını
        (yeni süreye güncelle / tamamen kaldır / eksikse oluştur)."""
        interval_ms = self._suspend_interval_ms()
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if not isinstance(tab, BrowserTab):
                continue
            timer = self.tab_timers.get(tab)
            if interval_ms <= 0:
                if timer is not None:
                    timer.stop()
                    del self.tab_timers[tab]
            else:
                if timer is None:
                    timer = QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(lambda t=tab: self._auto_suspend_tab(t))
                    self.tab_timers[tab] = timer
                timer.setInterval(interval_ms)

    def _enforce_max_live_tabs(self):
        """Canlı sekme sınırı: sınır aşılırsa EN ESKİ arka plan sekmeleri
        anında uyutulur. Video oynatan sekmeler _auto_suspend_tab
        tarafından atlanır. Adaylar sekme çubuğu sırasından okunur —
        tab_timers'a BAKMA: 'asla uyutma' modunda zamanlayıcı hiç
        oluşturulmaz ve sınır mekanizması aday bulamazdı."""
        try:
            limit = int(self.settings.current.get("max_live_tabs", 0))
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            limit = 0
        if limit <= 0:
            return
        current = self.current_tab()
        bg_live = []
        for i in range(self.tab_widget.count()):
            t = self.tab_widget.widget(i)
            if (isinstance(t, BrowserTab) and t is not current
                    and not t.is_suspended and t.view is not None):
                bg_live.append(t)
        total_live = len(bg_live) + (1 if isinstance(current, BrowserTab) and not current.is_suspended else 0)
        while total_live > limit and bg_live:
            victim = bg_live.pop(0)
            if self._auto_suspend_tab(victim):
                total_live -= 1

    def _auto_suspend_tab(self, tab) -> bool:
        if tab.is_suspended or tab == self.current_tab():
            return False
        if tab.view is not None and tab.web_page is not None and tab.web_page.recentlyAudible():
            if tab in self.tab_timers: self.tab_timers[tab].start()
            return False
        tab.suspend()
        index = self.tab_widget.indexOf(tab)
        if index != -1:
            self.tab_widget.setTabIcon(index, gem_icons.get_icon("moon", self._theme_colors()["icon_muted"]))
        self._update_sleep_status()
        self._rebuild_vertical_sidebar()
        return True

    def _update_sleep_status(self):
        if not hasattr(self, "tab_widget") or not hasattr(self, "sleep_status_label"):
            return
        total = 0
        sleeping = 0
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if isinstance(tab, BrowserTab):
                total += 1
                if tab.is_suspended:
                    sleeping += 1
        if sleeping > 0:
            pal = gem_styles_palette(self.settings.current["ui_theme"])
            self.sleep_status_label.setIcon(gem_icons.get_icon("moon", pal["icon_muted"], size=14))
            self.sleep_status_label.setText(f"{sleeping}/{total}")
            self.sleep_status_label.setToolTip(_t("sleep.tooltip", self.lang, n=sleeping))
            self.sleep_status_label.show()
        else:
            self.sleep_status_label.hide()

    def _update_tab_icon(self, tab: BrowserTab, icon: QIcon):
        index = self.tab_widget.indexOf(tab)
        if index != -1:
            # Sıra dışı durumlarda (suspend/cleanup sonrası gelen kuyruktaki
            # sinyal) view None olabilir; silinmiş nesneye dokunma.
            url_str = tab.saved_url.toString() if tab.is_suspended else (tab.view.url().toString() if tab.view is not None else "")
            if _is_gem_internal_page(url_str):
                icon = self._app_icon()
            elif icon is None or icon.isNull():
                # favicon'suz harici sayfa: boş ikon yerine soluk küre
                muted_col = gem_styles_palette(self.settings.current["ui_theme"])["icon_muted"]
                icon = gem_icons.get_icon("globe", muted_col, size=16)
            # Ses göstergesi kapalıyken geri dönülebilsin diye son "normal"
            # ikonu sakla.
            tab._gem_base_icon = QIcon(icon)
            bar = self.tab_widget.tabBar()
            if not (isinstance(bar, ProgressTabBar) and bar.is_loading(tab)):
                self.tab_widget.setTabIcon(index, icon)
            row = self._sidebar_rows.get(tab)
            if row is not None:
                try:
                    row.set_icon(icon)
                except RuntimeError:
                    log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    self._sidebar_rows.pop(tab, None)
                    self._rebuild_vertical_sidebar()

    # ---------------- Otomatik doldurma (teklif tabanlı) ----------------

    def _tab_is_live(self, tab) -> bool:
        """Zamanlanmış yoklama/gecikme penceresi içinde sekme kapatılmış
        olabilir: silinmiş C++ nesnesine dokunmadan yaşadığını doğrula.
        (Kapatılan sekmenin 400/2000/5000 ms'lik doldurma yoklamaları
        ateşlenmeye devam ediyordu ve silinmiş BrowserTab'a erişim
        RuntimeError -> qFatal ile uygulamayı düşürüyordu.)"""
        try:
            return (isinstance(tab, BrowserTab)
                    and self.tab_widget.indexOf(tab) != -1
                    and not tab.is_suspended
                    and tab.view is not None)
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return False

    def _schedule_autofill_check(self, tab: BrowserTab, ok: bool):
        """Sayfa yüklendiğinde şifre alanlarını birkaç aşamada yokla:
        SPA'larda form sayfa yüklendikten SONRA DOM'a ekleniyor; tek deneme
        kaçırıyordu. Her yeni yükleme teklif hakkını sıfırlar."""
        if not ok or tab.is_suspended or tab.view is None:
            return
        url_str = tab.view.url().toString()
        if not (url_str.startswith("http://") or url_str.startswith("https://")):
            return
        tab._gem_autofill_offered_url = None
        for delay in (400, 2000, 5000):
            QTimer.singleShot(delay, lambda t=tab, u=url_str: self._autofill_probe(t, u))

    def _autofill_probe(self, tab: BrowserTab, expected_url: str):
        if not self._tab_is_live(tab):
            return  # sekme bu süreçte kapatılmış/gecikmiş
        try:
            if tab.view.url().toString() != expected_url:
                return  # kullanıcı bu sırada başka yere gitti
            tab.view.page().runJavaScript(
                "document.querySelectorAll('input[type=password]').length",
                lambda n: self._autofill_password_fields_found(tab, expected_url, n))
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass  # sekme ara olayda silindiyse sessizce çık

    def _autofill_password_fields_found(self, tab: BrowserTab, url: str, count):
        try:
            count = int(count) if count is not None else 0
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return
        if count <= 0 or not self._tab_is_live(tab):
            return
        try:
            if tab.view.url().toString() != url:
                return
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return  # sekme ara olayda silindi
        # GÜVENLİK: şifre yalnızca HTTPS sayfalara doldurulur — düz HTTP'de
        # doldurma, kimlik bilgilerinin ağda düz metin sızmasına yol açar.
        if QUrl(url).scheme() != "https":
            return
        if getattr(tab, "_gem_autofill_offered_url", None) == url:
            return  # bu yükleme için teklif gösterildi
        if self.is_incognito:
            return
        # Kasa kilitliyse (normalde 10 dk sonra kilitlenir) açılmasını TEKLİF ET
        if self.vault is None:
            if not vault_exists():
                return
            ok = show_modern_confirm(
                self,
                "Bu sayfada bir oturum formu algılandı. Kayıtlı şifreniz "
                "kasada saklı olabilir; doldurmak için kasanın kilidini açın."
                if self.lang == "tr" else
                "A login form was detected on this page. Your saved password "
                "may be in the vault; unlock the vault to fill it.",
                title=_t("window.autofill_password", self.lang),
                lang=self.lang)
            if not ok:
                tab._gem_autofill_offered_url = url
                return
            if not self._ensure_vault_unlocked():
                tab._gem_autofill_offered_url = url
                return

        accounts = self.vault.get_all_credentials_for_url(url)
        if not accounts:
            return  # bu site için kayıt yok: sessizce geç

        # KORUMA: teklif bu satırdan sonra yapılıyor, o yüzden "bu yükleme
        # için zaten teklif edildi" bayrağı BURADA yazılmalı.
        # _schedule_autofill_check her sayfa yüklemesi için 400/2000/5000
        # ms'de üç probe planlıyor; bayrağı yalnız yukarıdaki iki
        # BAŞARISIZ dolda set ediyordu, bu yüzden başarılı dolda üç
        # doldurma da çalışıyor ve kullanıcının yazdıkları 5 saniye
        # içinde eziliyordu. Çok hesaplı hostlarda seçici kartı üç kez
        # açılıp son seçim galip geliyordu.
        tab._gem_autofill_offered_url = url

        def _fill_with(entry):
            self._fill_login_form(tab, entry.get("username", ""), entry.get("password", ""))
            self._reset_vault_lock_timer()

        if len(accounts) == 1:
            _fill_with(accounts[0])
            return
        # Çoklu hesap: hesap başına bir buton taşıyan seçim kartı.
        # Kartın metni o sayfanın host'u olmalı; bu değişken önceden
        # tanımsızdı ve kart açılırken NameError veriyordu.
        host = QUrl(url).host() or url
        tr = self.lang == "tr"
        buttons = [((e.get("username") or e.get("site") or f"hesap {i+1}"), f"acct{i}")
                   for i, e in enumerate(accounts[:5])]
        buttons.append(("Vazgeç" if tr else "Cancel", "cancel"))
        role = show_modern_choice(
            self,
            "Hangi hesap doldurulsun?" if tr else "Which account to fill?",
            host, buttons, icon_glyph='🔑')
        if role and role.startswith("acct"):
            try:
                _fill_with(accounts[int(role[4:])])
            except (IndexError, ValueError):
                log.exception("IndexError, ValueError — beklenmeyen hata (sessizce yutuldu)")
                pass  # bozuk/elle üretilmiş rol değeri: sessizce geç

    def _fill_login_form(self, tab: BrowserTab, username: str, password: str):
        """Şifreyi + kullanıcı adını doldurur. input/change olaylarını da
        tetikler (React/Vue gibi framework'ler value atamasını yok sayar)."""
        if not self._tab_is_live(tab):
            return
        try:
            tab.view.page().runJavaScript(f"""(function() {{
            function setVal(el, v) {{
                el.value = v;
                el.dispatchEvent(new Event('input', {{bubbles: true}}));
                el.dispatchEvent(new Event('change', {{bubbles: true}}));
            }}
            var pw = document.querySelector('input[type=password]');
            if (!pw) return;
            setVal(pw, {json.dumps(password)});
            var user = null;
            var form = pw.closest('form');
            if (form) {{
                user = form.querySelector('input[type=email], input[type=text], input[type=tel], input:not([type])');
            }}
            if (!user) {{
                var els = document.querySelectorAll('input[type=email], input[type=text], input:not([type])');
                for (var i = 0; i < els.length; i++) {{
                    if (els[i].type === 'hidden') continue;
                    // DOM sırasında şifre alanından ÖNCE gelen son uygun alan
                    if (els[i].compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING) user = els[i];
                }}
            }}
            if (user) setVal(user, {json.dumps(username)});
        }})();""")
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

    def close_tab(self, index: int, internal: bool = False):
        """Sekmeyi kapat.

        internal=True: gem:// iç sayfası kapatılırken. Bu sayfalar
        tarayıcının kendi ürettiği geçici sekmelerdir; kapanışta "son
        sekmeyi kapat, tarayıcı da kapanacak" uyarısı GÖSTERİLMEZ, yoksa
        kullanıcı ayarlardan çıkmak için tarayıcıyı kapatmak zorunda kalır.
        Kalan sekme yoksa normal bir yeni sekme açılır."""
        # Açık olan sekme önizlemesini hemen kapat. Bu kart o sekmeye
        # BAĞLIYDI ve kapatma hiçbir yerden tetiklenmediği için, o
        # sekme kapanınca kart ekranda kalıyordu; bir sonraki önizleme
        # açılana dek de kalıyordu (ölçüldü). Sekme kapatma düğmesi bir
        # QToolButton olduğu için tıklama şeride ulaşıp mousePressEvent'i
        # tetiklemediği için önceki tek kapatma yolu buraya düşmüyordu.
        self.hide_hover_preview()
        widget = (self.tab_widget.widget(index)
                  if index != -1 else self.tab_widget.currentWidget())
        if widget is None:
            widget = self.tab_widget.currentWidget()
        if widget is None or getattr(widget, "_gem_closing", False):
            return

        live_tabs = [
            self.tab_widget.widget(i)
            for i in range(self.tab_widget.count())
            if not getattr(self.tab_widget.widget(i), "_gem_closing", False)
        ]
        if len(live_tabs) <= 1:
            # --- SON SEKME ---
            url_str = ""
            if isinstance(widget, BrowserTab):
                url_str = (widget.saved_url.toString() if widget.is_suspended
                           else (widget.view.url().toString() if widget.view is not None else ""))
            is_new_tab_page = _is_new_tab_page_url(url_str)
            if internal:
                # gem:// sayfası: pencere boş kalmasın, sıradan yeni sekme aç.
                self.add_new_tab()  # switch_to=True
                old_index = self.tab_widget.indexOf(widget)
                if old_index != -1:
                    self.close_tab(old_index)
                return
            if isinstance(widget, BrowserTab) and not is_new_tab_page:
                # Son sekme İÇERİK sekmesi: tarayıcıyı KAPATMA — yerine boş
                # bir yeni sekme aç ve onu kapat (Chrome davranışı).
                self.add_new_tab()  # switch_to=True: yeni sekme öne gelir
                old_index = self.tab_widget.indexOf(widget)
                if old_index != -1:
                    self.close_tab(old_index)
                return
            # Son sekme zaten "Yeni Sekme": kapatma uyarısı BURADA çıkar.
            if show_modern_confirm(
                    self,
                    _t("window.closing_this_tab_will_also_close_the_brows", self.lang),
                    title=_t("window.close_last_tab", self.lang),
                    lang=self.lang, danger=True):
                self.close()
            return

        widget._gem_closing = True

        def _do_remove(widget=widget):
            current_index = self.tab_widget.indexOf(widget)
            if current_index != -1:
                if isinstance(widget, BrowserTab):
                    url_str = (widget.saved_url.toString() if widget.is_suspended
                               else (widget.view.url().toString() if widget.view is not None else ""))
                    if url_str:
                        if _is_new_tab_page_url(url_str):
                            gem_new_tab.unregister_new_tab_file(QUrl(url_str).toLocalFile())
                        elif not _is_gem_internal_page(url_str) and not gem_internal_pages.is_internal_url(url_str):
                            self.closed_tabs_stack.append(url_str)
                            del self.closed_tabs_stack[:-20]
                if widget in self.tab_timers:
                    self.tab_timers[widget].stop()
                    del self.tab_timers[widget]
                bar2 = self.tab_widget.tabBar()
                if isinstance(bar2, ProgressTabBar):
                    bar2.set_progress(widget, None)
                self.tab_widget.removeTab(current_index)
            if isinstance(widget, BrowserTab) and not getattr(widget, "_gem_cleaned", False):
                widget._gem_cleaned = True
                widget.cleanup()
                widget.deleteLater()
            self._update_sleep_status()
            self._rebuild_vertical_sidebar()
            self._schedule_session_save()

        bar = self.tab_widget.tabBar()
        if isinstance(bar, ProgressTabBar):
            bar.animate_tab_out(widget, _do_remove)
        else:
            _do_remove()

    def _reopen_closed_tab(self):
        if self.closed_tabs_stack: self.add_new_tab(QUrl(self.closed_tabs_stack.pop()))

    def _on_tab_changed(self, index: int):
        self._reset_vault_lock_timer()
        self._hide_suggestions()
        self._sync_setup_stage()
        current_tab = self.current_tab()
        if not current_tab: return
        woke_up = False
        for i in range(self.tab_widget.count()):
            tab = self.tab_widget.widget(i)
            if isinstance(tab, BrowserTab):
                timer = self.tab_timers.get(tab)
                if tab == current_tab:
                    if timer: timer.stop()
                    if tab.is_suspended:
                        tab.restore()
                        woke_up = True
                else:
                    if not tab.is_suspended and timer and not timer.isActive(): timer.start()

        current_url = current_tab.saved_url.toString() if current_tab.is_suspended else (current_tab.view.url().toString() if current_tab.view is not None else "")
        if _is_gem_internal_page(current_url): self.url_bar.clear()
        else: self._set_url_bar_text(current_url)
        self._update_nav_buttons()
        self._update_reload_button()
        if woke_up: self._update_sleep_status()
        self._rebuild_vertical_sidebar()

        current_full_title = getattr(current_tab, "_gem_full_title", None)
        is_new_tab = _is_gem_internal_page(current_url)
        self._update_window_title(None if is_new_tab else current_full_title)
        self._update_url_extras()
        # Uyuyan sekme uyandırıldıysa canlı sayısı arttı; sınırı uygula.
        self._enforce_max_live_tabs()
        # Seçim vurgusunu satırlarda yerinde güncelle (sekme değişiminde tüm
        # sidebar'ı yeniden kurmak gereksizdi).
        for t, row in self._sidebar_rows.items():
            try:
                row.set_selected(t is current_tab)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        # Eski sekmelerde bekleyen izin kartları: sekme değişince reddet
        # (Chrome davranışı — baloncuk yalnızca kendi sekmesinde yaşar).
        for i in range(self.tab_widget.count()):
            t = self.tab_widget.widget(i)
            if isinstance(t, BrowserTab) and t is not current_tab:
                t._close_all_permission_popups()

    def _update_window_title(self, title: str = None):
        # Görev çubuğu / Alt+Tab önizlemesinde aktif sekmenin sayfa başlığı
        # görünsün diye, sabit "GEM Browser" yerine "Sayfa Başlığı - GEM
        # Browser" formatını kullanıyoruz (diğer tarayıcılardaki standart
        # davranış budur). Başlık yoksa (örn. yeni sekme) sadece uygulama
        # adına dönüyoruz.
        self.setWindowTitle(f"{title} - {self._base_title}" if title else self._base_title)

    def _update_tab_title(self, tab: BrowserTab, title: str):
        index = self.tab_widget.indexOf(tab)
        if index == -1: return
        default_title = _t("window.new_tab", self.lang)
        full_title = title or default_title
        tab._gem_full_title = full_title

        self.tab_widget.setTabToolTip(index, "")

        # Elle 25 karakterde kesme kaldırıldı: QTabBar elideMode ile
        # sekmenin GERÇEK genişliğine göre kısaltır (geniş sekmede tam
        # başlık görünür, darda "…" ile biter).
        pinned = bool(tab.property("pinned"))
        self.tab_widget.setTabText(index, "" if pinned else full_title)
        # Dikey sidebar: tam yeniden kurulum yerine satırda yerinde başlık
        # güncelle (her başlık değişiminde tüm satır widget'ları yeniden
        # yaratılıyordu — dikey moddaki en büyük takılma kaynağıydı).
        row = self._sidebar_rows.get(tab)
        if row is not None:
            try:
                row.set_title(full_title)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                self._sidebar_rows.pop(tab, None)
                self._rebuild_vertical_sidebar()
        else:
            self._rebuild_vertical_sidebar()

        if tab == self.current_tab():
            self._update_window_title(full_title)

    def _update_tab_url(self, tab: BrowserTab, url: QUrl):
        self._sync_setup_stage()
        # Bekleyen uzak-PDF isteği varken BAŞKA bir sayfaya gezinildi:
        # indirme bitse bile görüntüleyici o sayfanın üstüne yüklenmesin.
        # DİKKAT: urlChanged, acceptNavigationRequest ile ENGELLENMİŞ pdf
        # gezinmesi için de ateşlenir — bekleyen URL'in kendisi geldiğinde
        # işareti SİLME (aksi halde indirme bitince görüntüleyici hiç
        # yüklenmezdi).
        pending = getattr(tab, "_gem_pdf_pending", None)
        if pending and url.toString() != pending and not _is_gem_internal_page(url.toString()):
            # Koşuldaki internal-page muafiyeti: engellenen pdf gezinmesi
            # sonrası Chromium önceki sayfaya dönerken de urlChanged yayılır
            # (dahili sayfa) — bu geri-dönüş olayı bekleyen isteği SİLMEMELİ.
            tab._gem_pdf_pending = None
        # Otomatik doldurma teklifi: farklı bir adrese gezinildiğinde hakkı
        # sıfırlanır (kullanıcı çıkış yapıp aynı login sayfasına dönerse
        # tekrar teklif edilebilsin).
        offered = getattr(tab, "_gem_autofill_offered_url", None)
        if offered and url.toString() != offered:
            tab._gem_autofill_offered_url = None
        # İç sayfalara (yeni sekme / PDF görüntüleyici) dönüşte favicon
        # GERİ GELMEZ (favicon'suz sayfa) — Qt'nin boş iconChanged'i
        # urlChanged'den önce geldiğinde ikon boşalıp öyle kalıyordu.
        # urlChanged, sıralamada en sonda gelen güvenilir noktadır: ikonu
        # burada kesin olarak uygulama ikonuna döndür.
        if _is_gem_internal_page(url.toString()) and not tab.is_suspended:
            index = self.tab_widget.indexOf(tab)
            if index != -1:
                if getattr(tab, "_muted", False):
                    icon = gem_icons.get_icon("volume-off", self._theme_colors()["icon"], size=16)
                else:
                    icon = self._app_icon()
                tab._gem_base_icon = QIcon(icon)
                self.tab_widget.setTabIcon(index, icon)
                row = self._sidebar_rows.get(tab)
                if row is not None:
                    try:
                        row.set_icon(icon)
                    except RuntimeError:
                        log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                        self._sidebar_rows.pop(tab, None)
        if not tab.is_suspended:
            self._apply_page_background(tab, url)
        if tab == self.current_tab() and not (_is_gem_internal_page(url.toString())):
            self._set_url_bar_text(url.toString())
        if tab == self.current_tab():
            self._update_url_extras()

    def _current_page_url(self) -> QUrl:
        """Aktif sekmenin URL'si; askıdaysa kayıtlı adresi, yoksa boş QUrl."""
        tab = self.current_tab()
        if not isinstance(tab, BrowserTab):
            return QUrl("")
        if tab.is_suspended:
            return QUrl(getattr(tab, "saved_url", QUrl("")))
        if tab.view is not None:
            return tab.view.url()
        return QUrl("")

    def _update_url_extras(self):
        """Adres çubuğunun SOL göstergesini ve favori yıldızını, o anki
        sayfaya göre günceller.

        Solda HER ZAMAN tek bir ikon durur (kilit / uyarı / dosya / GEM
        logosu / arama). Eskiden ikon yalnız http(s) sayfalarında
        görünüyordu; diğer sayfalarda alan boş kalıyor ve metin sayfadan
        sayfaya farklı konumdan başlıyordu."""
        url = self._current_page_url()
        url_str = url.toString()
        is_new_tab_page = _is_new_tab_page_url(url_str)
        is_temp_internal = _is_gem_internal_page(url_str)
        scheme = url.scheme()
        is_gem = scheme == "gem"
        is_web = bool(url_str) and scheme in ("http", "https") and not is_temp_internal
        accent = gem_theme.get_accent_color(self.settings.current)
        theme = self.settings.current["ui_theme"]
        pal = gem_styles_palette(theme)
        L = self.lang

        self.url_bar.set_colors(pal["text_strong"], pal["text_subtle"])

        self.security_action.setVisible(True)
        self._address_icon_focuses = False
        if is_web and self._has_certificate_override(url):
            icon, tip = gem_icons.get_icon("warning", pal["warning"], size=14), _t("url.bad_certificate", L)
        elif is_web and scheme == "https":
            icon, tip = gem_icons.get_icon("lock", pal["icon_muted"], size=14), _t("url.secure", L)
        elif is_web:
            icon, tip = gem_icons.get_icon("warning", pal["warning"], size=14), _t("url.insecure", L)
        elif is_new_tab_page or not url_str or url_str == "about:blank":
            # Yeni sekmede güvenlik göstergesi yerine arama ikonu; tıklayınca
            # adres çubuğuna odaklanır.
            self._address_icon_focuses = True
            icon, tip = gem_icons.get_icon("search", pal["icon_muted"], size=14), _t("url.placeholder", L)
        elif is_gem or is_temp_internal:
            icon, tip = self._app_icon(), _t("url.internal", L)
        elif scheme == "file":
            icon, tip = gem_icons.get_icon("file", pal["icon_muted"], size=14), _t("url.local_file", L)
        else:
            icon, tip = gem_icons.get_icon("globe", pal["icon_muted"], size=14), ""
        self.security_action.setIcon(icon)
        self.security_action.setToolTip(tip)

        # Yıldız yalnız GERÇEK web sayfalarında (gem:// ayarlar/geçmiş gibi
        # dahili sayfaları favorilemek anlamsız).
        if is_web or (scheme == "file" and not is_temp_internal):
            self.star_action.setVisible(True)
            # Yıldız TÜM ağaçta arar (klasördeki bir kayıt da "favori"dir).
            is_bookmarked = gem_bookmarks.find_by_url(url_str) is not None
            if is_bookmarked:
                self.star_action.setIcon(gem_icons.get_icon("star", accent, size=16))
                self.star_action.setToolTip(_t("url.bookmark_remove", L))
            else:
                self.star_action.setIcon(gem_icons.get_icon("star-outline", pal["icon_muted"], size=16))
                self.star_action.setToolTip(_t("url.bookmark_add", L))
        else:
            self.star_action.setVisible(False)

    def _toggle_bookmark(self):
        """Adres çubuğundaki yıldız: o anki sayfayı favorilere ekler/kaldırır.

        Favoriler artık klasörlü bir ağaçta (bkz. gem_browser.bookmarks).
        Yıldız KÖK seviyeye ekler/çıkarır; "favoride var mı?" sorusu TÜM
        ağaç için yanıtlanır — aksi halde bir klasördeki kayıt için yıldız
        hep boş görünür, ikinci kez basınca kopya kayıt eklenirdi.
        """
        url = self._current_page_url()
        url_str = url.toString()
        if not url_str or url_str == "about:blank":
            return
        found = gem_bookmarks.find_by_url(url_str)
        if found is not None:
            if not gem_bookmarks.delete(found[0]["id"]):
                show_modern_info(
                    self,
                    (_t("window.could_not_remove_the_bookmark", self.lang)),
                    lang=self.lang, warning=True)
                return
        else:
            tab = self.current_tab()
            title = ""
            if isinstance(tab, BrowserTab):
                title = getattr(tab, "_gem_full_title", "") or (
                    tab.view.title() if tab.view is not None else "")
            if gem_bookmarks.add_bookmark(title or url_str, url_str) is None:
                show_modern_info(
                    self,
                    ("Favori kaydedilemedi (disk dolu veya config klasörüne "
                     "yazma izni yok)." if self.lang == "tr" else
                     "The bookmark could not be saved (disk full or the config "
                     "folder is not writable)."),
                    lang=self.lang, warning=True)
                return
        self._bookmarks_refresh_ui()

    def _has_certificate_override(self, url: QUrl) -> bool:
        page = getattr(self.current_tab(), "web_page", None)
        return page is not None and page.has_certificate_override(url)

    def _on_address_icon(self):
        if getattr(self, "_address_icon_focuses", False):
            self._focus_url_bar()
        else:
            self._show_security_info()

    def _show_security_info(self):
        url = self._current_page_url()
        host = url.host() or (url.toString()[:40] if url.toString() else "")
        bad_cert = self._has_certificate_override(url)
        if bad_cert:
            msg = (f"{host} geçersiz bir sertifika kullanıyor ve siz yine de devam ettiniz. "
                   "Sitenin kimliği doğrulanamıyor; gizli bilgilerinizi girmeyin.") if self.lang == "tr" else \
                  (f"{host} uses an invalid certificate and you chose to continue. "
                   "Its identity cannot be verified; avoid entering sensitive information.")
            title = _t("window.not_secure", self.lang)
        elif url.scheme() == "https":
            msg = (f"{host} güvenli bir HTTPS bağlantısı üzerinden yükleniyor. "
                   "Sitenin kimliği doğrulanır ve trafik şifrelenir.") if self.lang == "tr" else \
                  (f"{host} is loaded over a secure HTTPS connection. "
                   "Its identity is verified and traffic is encrypted.")
            title = _t("window.secure_connection", self.lang)
        else:
            msg = (f"{host} şifrelenmemiş bir HTTP bağlantısı üzerinden yükleniyor. "
                   "Verileriniz ağ üzerinde düz metin taşınabilir; gizli bilgilerinizi girmeyin.") if self.lang == "tr" else \
                  (f"{host} is loaded over an unencrypted HTTP connection. "
                   "Your data travels in plain text; avoid entering sensitive information.")
            title = _t("window.not_secure", self.lang)
        warning = bad_cert or url.scheme() != "https"
        if not self._show_site_card(title, msg, warning):
            show_modern_info(self, msg, title=title, lang=self.lang, warning=warning)

    def _open_file_dialog(self):
        """Ctrl+O: yerel dosya seçip sekmede aç (PDF'ler görüntüleyicide)."""
        lang = self.lang
        filter_str = (_t("window.pdf_pdf_html_htm_html_all_files", lang))
        path, _ = QFileDialog.getOpenFileName(
            self, _t("window.open_file", lang),
            os.path.expanduser("~"), filter_str)
        if path:
            self._open_local_path(path)

    def _open_local_path(self, path: str, tab=None):
        """Yerel dosyayı sekmede aç: PDF'ler görüntüleyicide, diğerleri
        doğrudan (file://) gezinilir."""
        if tab is None:
            tab = self.current_tab()
        if not isinstance(tab, BrowserTab):
            tab = self.add_new_tab(QUrl("about:blank"))
        if tab.is_suspended:
            tab.restore()
        if tab.view is None:
            return
        if path.lower().endswith(".pdf"):
            try:
                target = pdf_viewer.build_viewer_url(QUrl.fromLocalFile(path).toString())
            except pdf_viewer.PdfViewerUnavailable:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                target = ""
            if target:
                BrowserTab._apply_internal_page_settings(tab.web_page, target)
                tab.view.load(QUrl(target))
            else:
                self._notify_pdf_viewer_unavailable()
            # DİKKAT: burada `return` şart. PDF dalı düşmezse hemen
            # aşağıdaki satır ham file:// URL'ini yükler ve görüntüleyiciyi
            # EREDEKTE boş/bozuk bir sayfayla değiştirir (Chromium'un PDF
            # eklentisi yok → PDF hiç açılmaz).
            return
        tab.view.setUrl(QUrl.fromLocalFile(path))

    def _is_web_content_drop_source(self, event) -> bool:
        """Sürükleme bir web sayfasının (QWebEngineView) içinden mi başladı?
        Web sayfası içerisinden başlatılan sürüklemelerde kötü amaçlı bir
        sayfa dataTransfer içine file:// URI enjekte edebilir; bu yüzden
        web görünümünden gelen sürüklemelerde yerel dosya (file://) açılması
        reddedilir, yalnızca dışarıdan (dosya yöneticisinden, source=None)
        bırakılan yerel dosyalar açılır."""
        from PyQt6.QtWebEngineWidgets import QWebEngineView
        w = event.source()
        while w is not None:
            if isinstance(w, QWebEngineView):
                return True
            try:
                w = w.parentWidget()
            except (RuntimeError, AttributeError):
                log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                break
        return False

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            from_web = self._is_web_content_drop_source(event)
            for u in event.mimeData().urls():
                if u.toString().startswith(("http://", "https://")):
                    event.acceptProposedAction()
                    return
                if not from_web and u.isLocalFile() and os.path.exists(u.toLocalFile()):
                    event.acceptProposedAction()
                    return
            event.ignore()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls:
            return super().dropEvent(event)
        from_web = self._is_web_content_drop_source(event)
        first = True
        handled = False
        for u in urls:
            local = u.toLocalFile() if u.isLocalFile() else ""
            if local and not from_web and os.path.exists(local):
                if first:
                    self._open_local_path(local)
                    first = False
                else:
                    self._open_local_path(local, tab=self.add_new_tab(QUrl("about:blank")))
                handled = True
            elif u.toString().startswith(("http://", "https://")):
                if first:
                    tab = self.current_tab()
                    if isinstance(tab, BrowserTab) and tab.view is not None:
                        tab.view.setUrl(u)
                    first = False
                else:
                    self.add_new_tab(u)
                handled = True
        if handled:
            event.acceptProposedAction()
        else:
            event.ignore()

    # ---------------- Sayfa/sekme eylemleri ----------------

    def _active_page_tab(self):
        """Eylemlerin uygulanacağı (görünür, askıda olmayan) sekmeyi döndürür."""
        tab = self.current_tab()
        if isinstance(tab, BrowserTab) and not tab.is_suspended and tab.view is not None:
            return tab
        return None

    def _toggle_devtools(self):
        tab = self._active_page_tab()
        if tab is not None:
            tab.toggle_devtools()

    def _print_page(self):
        if QPrinter is None:
            show_modern_info(self, "Yazdırma modülü (QtPrintSupport) kurulu değil.",
                             lang=self.lang, warning=True)
            return
        tab = self._active_page_tab()
        if tab is None:
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dlg = QPrintDialog(printer, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            # QPrinter asenkron yazdırma boyunca hayatta kalmalı (GC koruması)
            self._active_printer = printer
            if hasattr(tab.view, "print"):
                tab.view.print(printer)
            elif hasattr(tab.web_page, "print"):
                tab.web_page.print(printer, lambda _ok: None)

    def _save_page_as_pdf(self):
        tab = self._active_page_tab()
        if tab is None or tab.web_page is None:
            return
        lang = self.lang
        title = getattr(tab, "_gem_full_title", "") or "sayfa"
        safe = "".join(c for c in title if c not in '\\/:*?"<>|').strip() or "sayfa"
        default_path = os.path.join(os.path.expanduser("~"), f"{safe}.pdf")
        path, _ = QFileDialog.getSaveFileName(
            self, _t("window.save_as_pdf", lang),
            default_path, "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"

        page = tab.web_page

        def _notify_result(file_path: str, success: bool):
            if success and os.path.exists(file_path) and os.path.getsize(file_path) > 0:
                show_modern_info(
                    self,
                    "PDF kaydedildi: " + file_path if lang == "tr" else "PDF saved: " + file_path,
                    lang=lang)
            else:
                show_modern_info(
                    self,
                    _t("window.could_not_write_the_pdf_the_target_folder", lang),
                    lang=lang, warning=True)

        # PyQt6'da printToPdf(path) void (None) döner ve işlem bittiğinde
        # pdfPrintingFinished(filePath, success) sinyalini yayınlar.
        if hasattr(page, "pdfPrintingFinished"):
            def _on_pdf_done(out_path, ok):
                if out_path == path:
                    try:
                        page.pdfPrintingFinished.disconnect(_on_pdf_done)
                    except (TypeError, RuntimeError):
                        log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                        pass
                    _notify_result(out_path, bool(ok))
            page.pdfPrintingFinished.connect(_on_pdf_done)

        try:
            page.printToPdf(path)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            _notify_result(path, False)

    def _save_page(self):
        tab = self._active_page_tab()
        if tab is not None and tab.web_page is not None:
            tab.web_page.triggerAction(QWebEnginePage.WebAction.SavePage)

    def _view_source(self):
        tab = self._active_page_tab()
        if tab is not None and tab.web_page is not None:
            tab.web_page.triggerAction(QWebEnginePage.WebAction.ViewSource)

    def _duplicate_tab(self, tab=None):
        tab = tab or self.current_tab()
        if not isinstance(tab, BrowserTab):
            return
        if tab.is_suspended:
            url = QUrl(getattr(tab, "saved_url", QUrl("")))
        elif tab.view is not None:
            url = tab.view.url()
        else:
            return
        if not url.toString() or _is_gem_internal_page(url.toString()):
            return
        self.add_new_tab(QUrl(url))

    def _toggle_tab_mute(self, tab=None):
        tab = tab or self.current_tab()
        if isinstance(tab, BrowserTab):
            tab.set_muted(not tab.is_muted())

    def _update_tab_audio(self, tab, muted: bool, audible: bool):
        """Ses durumuna göre sekme ikonu: susturulmuş → çizgili hoparlör,
        ses çıkarıyor → hoparlör, değilse normal favicon."""
        index = self.tab_widget.indexOf(tab)
        if index == -1:
            return
        if muted:
            icon = gem_icons.get_icon("volume-off", self._theme_colors()["icon"], size=16)
        elif audible:
            icon = gem_icons.get_icon("volume", self._theme_colors()["icon"], size=16)
        else:
            base = getattr(tab, "_gem_base_icon", None)
            icon = base if base is not None else self._app_icon()
        self.tab_widget.setTabIcon(index, icon)
        # Sidebar satırının ikonunu yerinde güncelle (ses durumu anında
        # yansısın; context menü etiketi de tab._muted'dan okur)
        row = self._sidebar_rows.get(tab)
        if row is not None:
            try:
                row.set_icon(icon)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                self._sidebar_rows.pop(tab, None)

    def _tab_search(self):
        dlg = TabSearchDialog(self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.exec()

    def _focus_url_bar(self):
        self._hide_suggestions()
        self.url_bar.setFocus()
        self.url_bar.selectAll()

    def _cycle_tab(self, delta: int):
        count = self.tab_widget.count()
        if count <= 1:
            return
        idx = (self.tab_widget.currentIndex() + delta) % count
        self.tab_widget.setCurrentIndex(idx)

    def _goto_tab_number(self, number: int):
        """Ctrl+1..8 -> o sıradaki sekme; Ctrl+9 -> SON sekme (Chrome gibi)."""
        count = self.tab_widget.count()
        if count == 0:
            return
        index = count - 1 if number == 9 else number - 1
        if 0 <= index < count:
            self.tab_widget.setCurrentIndex(index)

    def _flush_history(self):
        if getattr(self, "_history_dirty", False):
            self._history_dirty = False
            gem_history.save_history(self.persistent_history)

    def _record_history(self, tab: BrowserTab):
        if self.is_incognito or tab.is_suspended or tab.view is None: return
        url_str = tab.view.url().toString()
        if not url_str or tab.view.url().scheme() not in ("http", "https") or (_is_gem_internal_page(url_str)): return
        self.persistent_history = gem_history.add_entry(
            self.persistent_history, url_str, tab.view.title() or url_str, save=False)
        if not self.session_history or self.session_history[-1] != url_str:
            self.session_history.append(url_str)
            if len(self.session_history) > 500: self.session_history = self.session_history[-500:]
        # Diske yazımı geciktir: her sayfa yüklemesinde tüm geçmiş dosyasını
        # yazmak yerine 3 sn'de bir (ve kapanışta) yaz.
        self._history_dirty = True
        if not hasattr(self, "_history_flush_timer"):
            self._history_flush_timer = QTimer(self)
            self._history_flush_timer.setSingleShot(True)
            self._history_flush_timer.setInterval(3000)
            self._history_flush_timer.timeout.connect(self._flush_history)
        if not self._history_flush_timer.isActive():
            self._history_flush_timer.start()

    def current_tab(self) -> BrowserTab: return self.tab_widget.currentWidget()
    def _navigate_back(self): tab = self.current_tab(); (tab.view.back() if tab and not tab.is_suspended else None)
    def _navigate_forward(self): tab = self.current_tab(); (tab.view.forward() if tab and not tab.is_suspended else None)
    def _reload_page(self): tab = self.current_tab(); (tab.view.reload() if tab and not tab.is_suspended else None)

    def _set_url_bar_text(self, text: str) -> None:
        self.url_bar.set_url(text)

    def _load_url_from_bar(self):
        self._reset_vault_lock_timer()
        self._hide_suggestions()
        self._remote_suggester.cancel()
        input_text = self.url_bar.text().strip()
        if input_text:
            tab = self.current_tab()
            if tab:
                if tab.is_suspended: tab.restore()
                self._enforce_max_live_tabs()
                tab.view.setUrl(resolve_url(
                    input_text,
                    engine=self.settings.current.get("search_engine", "brave"),
                    custom_url=self.settings.current.get("custom_search_url", ""),
                    # HTTPS-Only: yazılan http:// adresi önce https:// ile
                    # denenir (router katmanı; sayfa katmanındaki yükseltme
                    # bağlantılar/başka kaynaklar için de geçerlidir).
                    https_only=bool(self.settings.current.get("https_only", False)),
                ))

    def closeEvent(self, event):
        self.vault_lock_timer.stop()
        self._lock_vault()
        # Pencere durumunu kaydet (minimize durumundaysa son bilinen boyut).
        s = self.settings.current
        if self.windowState() & Qt.WindowState.WindowMinimized:
            pass  # minimize edilmişse mevcut değerleri koru
        elif self.windowState() & Qt.WindowState.WindowMaximized:
            s["win_maximized"] = True
        else:
            s["win_maximized"] = False
            s["win_x"] = self.x(); s["win_y"] = self.y()
            s["win_w"] = self.width(); s["win_h"] = self.height()
        self.settings.save()
        # Çalışan PDF indirme thread'leri: eskenden hiç beklenmiyordu ve
        # thread'ler pencereye parent'lı olduğu için pencere kapanırken
        # "QThread: Destroyed while thread is still running" -> abort oluyordu.
        # Artık iptal isteği gönderilip kısa süre bekleniyor (bkz.
        # PdfFetchThread.stop); yazım atomik (.part -> os.replace) olduğundan
        # yarım kalan indirme dosyayı bozmaz.
        for t in list(getattr(self, "_pdf_fetch_threads", []) or []):
            try:
                t.stop()
            except (RuntimeError, AttributeError):
                log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        self._pdf_fetch_threads = []
        # Açık geliştirici araçlarını kapat (sayfalar yok edilmeden).
        for i in range(self.tab_widget.count()):
            t = self.tab_widget.widget(i)
            if isinstance(t, BrowserTab):
                t.close_devtools()
        # Bekleyen geçmiş yazımını diske boşalt.
        self._flush_history()
        # Profili (çerezler, önbellek) kullanan başka pencere var mı? Varsa
        # silme işlemleri yapılmaz: ikinci pencereyi ya da bir giriş
        # açılır penceresini kapatmak tüm oturumları kapatıyordu.
        profile_in_use = any(w is not self and w.shared_profile is self.shared_profile
                             for w in _live_windows)
        # "Kapanışta temizle" ayarı işaretliyse çerezler + önbellek
        # (çalışırken) ve localStorage/IndexedDB/Session Storage
        # (kapanış sonrası, bir sonraki açılışta profil kurulmadan önce
        # silinmek üzere bayrak diskte saklanır — Qt bu depoları
        # çalışırken silmeye izin vermez).
        if (self.settings.current.get("clear_data_on_exit", False)
                and not self.is_incognito and not profile_in_use):
            self.shared_profile.cookieStore().deleteAllCookies()
            try:
                self.shared_profile.clearHttpCache()
            except AttributeError:
                log.debug("AttributeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
            try:
                flag = os.path.join(gem_paths.config_path(""), "clear_storage_on_next_start")
                from gem_browser.paths import atomic_write_text
                atomic_write_text(flag, "1")
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                pass
        # Ortak VPN yöneticisi: bu pencerenin bağlantıları kesilir, Tor ise
        # yalnız SON pencere kapanırken durdurulur. Proxy kaldırılmaz; kapanış
        # sırasındaki son istekler de doğrudan çıkmasın.
        for signal, slot in ((self.tor_vpn.status_changed, self._on_vpn_status_changed),
                             (self.tor_vpn.error, self._on_vpn_error),
                             (proxy_guard.settled, self._on_proxy_settled)):
            try:
                signal.disconnect(slot)
            except TypeError:
                log.debug("TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        if self.tor_vpn.is_active and not any(w is not self for w in _live_windows):
            self.tor_vpn.disconnect()
        if self._blocklist_thread is not None and self._blocklist_thread.isRunning():
            # Sadece "son pencere" koşulunda bekleniyordu; başka bir pencere
            # açıkken kapatılan pencere, çalışan thread'iyle birlikte yok
            # edilince süreç çöküyordu. Artık HER ZAMAN durduruluyor.
            self._blocklist_thread.stop()
        # Bağlam menüsünden başlatılan URL indirmelerinin thread'leri de
        # DownloadManager'ın ÇOCUĞUDUR. Durdurulmazl pencere kapanırken
        # parent zinciri onları da yok eder ve çalışan thread için Qt
        # qFatal verip süreci serbest bırakır.
        try:
            self.download_manager.shutdown()
        except (AttributeError, RuntimeError):
            log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

        # Favori simgesi indirici thread'leri de aynı nedenle sonlandırılır
        # (bkz. favicons.FaviconLoader.shutdown). Pencere kapanırken bir
        # favicon isteği sürüyorsa QThread qFatal'ı süreci düşürürdü.
        try:
            loader = getattr(self, "_favicon_loader", None)
            if loader is not None:
                loader.shutdown()
        except (AttributeError, RuntimeError):
            log.debug("AttributeError, RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass

        # İndirme sinyali sahipliğini, aynı profili kullanan başka bir
        # pencere varsa devret — aksi halde bu pencere kapanınca indirmeler
        # artık hiç diyaloğa bağlanmaz.
        if getattr(self, "_owns_download_signal", False):
            self._owns_download_signal = False
            try:
                self.shared_profile.downloadRequested.disconnect(self.download_manager.handle_download)
            except TypeError:
                log.debug("TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
            if self.shared_profile in _download_connected_profiles:
                _download_connected_profiles.remove(self.shared_profile)
            successor = next(
                (w for w in _active_windows if w is not self and w.shared_profile is self.shared_profile),
                None,
            )
            if successor is not None:
                _download_connected_profiles.append(self.shared_profile)
                successor._owns_download_signal = True
                self.shared_profile.downloadRequested.connect(successor.download_manager.handle_download)

        # Reklam engelleme interceptor'ı için AYNI sahiplik devri. Profil
        # interceptor'ı sahiplenmediği için, bu pencere profildeki ham
        # pointer'ın sahibi olduğu hâlde kapanırsa AdblockInterceptor'ın C++
        # nesnesi pencerele birlikte yok olur ve profilde BOŞALMIŞ pointer
        # kalır → sonraki ağ isteğinde çökme. Devredilecek başka pencere
        # yoksa bağlantı temizlenir (setUrlRequestInterceptor(None)).
        # Aday araması _active_windows üzerinden değil, profildeki sahiplik
        # kaydından yapılır: ana pencere _active_windows'a kayıtlı değildir.
        profile_key = id(self.shared_profile)
        if getattr(self, "_owns_interceptor", False) or _interceptor_owner.get(profile_key) is self:
            self._owns_interceptor = False
            _interceptor_owner.pop(profile_key, None)
            interceptor_successor = next(
                (w for w in _live_windows
                 if w is not self
                 and getattr(w, "shared_profile", None) is self.shared_profile
                 and getattr(w, "adblock_interceptor", None) is not None),
                None,
            )
            if interceptor_successor is not None:
                interceptor_successor._owns_interceptor = True
                _interceptor_owner[profile_key] = interceptor_successor
                self.shared_profile.setUrlRequestInterceptor(
                    interceptor_successor.adblock_interceptor)
            else:
                # Başka pencere yok: profilde asılı kalan pointer'ı temizle.
                # (Profil hâlâ yaşıyorsa bu şart; yoksa Qt sessizce yok sayar.)
                try:
                    self.shared_profile.setUrlRequestInterceptor(None)
                except (RuntimeError, TypeError):
                    log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    pass

        self._session_save_timer.stop()
        self._shutdown_features()
        if self.is_incognito:
            if not profile_in_use:
                self.shared_profile.cookieStore().deleteAllCookies()
        else:
            # OTURUM KAYDI: kriter "başka NORMAL pencere var mı" olmalı.
            # Önceden _active_windows'ta GİZLİ pencereler de sayılıyordu:
            # normal pencere + gizli pencere açıkken normali kapatmak
            # kaydı atlatıyor, gizliyi kapatmak da is_incognito dalına
            # düşüyordu → oturum HİÇBİR ZAMAN kaydedilmiyor, "sekmeleri
            # geri yükle" hiç çıkmıyordu (sessiz veri kaybı).
            if not [w for w in _active_windows
                    if w is not self and not getattr(w, "is_incognito", False)]:
                global _last_saved_session
                _last_saved_session = None  # dosya aşağıda doğrudan yazılıyor
                tab_urls = self._collect_session_tab_urls()
                gem_session.save_session(tab_urls) if tab_urls else gem_session.clear_session()

        # TÜM kopyaları temizle: list.remove() yalnız İLK eşleşmeyi siler,
        # bu yüzden geçmişteki bir çift kayıt kapanmış pencereyi listede
        # bırakıyordu (oturum kaydı atlanıyor, main.py ölü pencereyi seçiyor).
        while self in _active_windows: _active_windows.remove(self)
        while self in _live_windows: _live_windows.remove(self)
        if not profile_in_use:
            proxy_guard.forget_profile(self.shared_profile)
        # Kapanan pencerenin sekmeleri kayıttan düşsün.
        successor = next((w for w in _live_windows if not w.is_incognito), None)
        if successor is not None:
            successor._schedule_session_save()
        event.accept()
