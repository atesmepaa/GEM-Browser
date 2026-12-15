import os
import sys

# --- Doğrudan betik olarak çalıştırma desteği ---------------------------
# `python3 /usr/lib/gem-browser/gem_browser/main.py <pdf>` çağrısında Python
# sys.path[0]'e betiğin KENDİ dizinini (…/gem_browser) koyar, paketin ÜST
# dizinini değil. Bu yüzden alt satırdaki `from gem_browser.settings import …`
# ModuleNotFoundError ile patlıyor ve "Birlikte Aç" hiçbir şey açmıyordu.
# .desktop dosyasındaki Exec satırı tam olarak bu biçimde yazıldığı için
# dosya yöneticisinden gelen her tıklama sessizce başarısızdı.
#
# Burada paketin üst dizinini sys.path'e ekleyerek giriş noktasını
# "nereye konursa konsun çalışır" hale getiriyoruz. -m ile çalıştırıldığında
# da (gem-browser sarmalayıcısı) gereksizdir ama zararsız: yol zaten vardır.
_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)


# --- Günlük + faulthandler (HER ŞEYDEN ÖNCE) ---------------------------
# Bu blok PyQt6 importlarından, Chromium bayrak hesaplamasından ve
# `--gem-self-check` çıkışından ÖNCE gelir. Sıralamanın nedeni:
#
#   * QtWebEngine yerel kütüphaneleri yükler ve initialize edilirken
#     SEGV/ABORT verebilir. Python istisna zinciri bunu YAKALAMAZ —
#     faulthandler'in C++ sinyal işleyicisi yakalar. Ne kadar erken
#     açılırsa o kadar çok çökme izi yakalanır.
#   * Aşağıdaki herhangi bir import'un patlaması günlüğe düşmeli;
#     loglama bu yüzden modül enjekte edildikten hemen sonra kurulur.
#
# paths.py bilerek TADRİM ALAN modül: yalnızca os + logging içe aktarır,
# Qt'ye veya başka gem_browser modüllerine bağımlılığı yoktur.
from gem_browser.paths import (          # noqa: E402
    log,
    log_startup_banner,
    open_log_file,
    setup_logging,
)

# Faulthandler dosyası süreç ömrü boyunca AÇIK kalmalı; kapatılırsa
# sonraki çökmeler kaydedilmez. Modül seviyesinde referansta tutulur.
_faulthandler_file = None

try:
    setup_logging()
except Exception:                        # noqa: BLE001 - log kurulamazsa da devam et
    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
    pass

try:
    import faulthandler
    _faulthandler_file = open_log_file()
    if _faulthandler_file is not None:
        # all_threads=True: asılı kalmış bir iş parçacığındaki çökmede
        # tüm yığınlar yazılır, yoksa yalnız çöken parçacık görünür.
        faulthandler.enable(file=_faulthandler_file, all_threads=True)
    else:
        # Dosya açılamadıysa en azından stderr'a yaz (masaüstünden
        # başlatıldığında görünmez ama konsoldan çalıştırılınca işe yarar).
        faulthandler.enable()
except Exception:                        # noqa: BLE001
    log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
    _faulthandler_file = None

log_startup_banner()


# --- Kurulum doğrulama (PENCERE AÇMAZ) ---------------------------------
# .desktop dosyasının Exec satırı, dosya yöneticisinin "Birlikte Aç"
# akışında çalıştırdığı komuttur. O komut sessizce başarısız olursa
# (ModuleNotFoundError vb.) kullanıcı "listede görünüyor ama tıklayınca
# açılmıyor" durumuyla karşılaşır ve NEDENİ görünmez — Terminal=false
# olduğu için stderr de bir yere düşmez.
#
# Bu bayrak, Exec satırındaki komutun gerçekten bu paketi başlatıp
# başlatamadığını QApplication/PyQt YÜKLENMEDEN test eder (default_browser.py
# `_linux_self_check`). QtWebEngine'i hiç initialize etmediği için ~30 ms'de
# biter ve yan etkisizdir.
if "--gem-self-check" in sys.argv[1:2]:
    try:
        from gem_browser.settings import BrowserSettings  # noqa: F401
    except Exception:                                        # noqa: BLE001
        try:
            from gem_browser.paths import log as _log
            _log.exception("kendi kendine deneme basarisiz")
        except Exception:                                    # noqa: BLE001
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass
        sys.exit(1)
    sys.exit(0)

# ÖNEMLİ: QTWEBENGINE_CHROMIUM_FLAGS, QApplication (dolayısıyla QtWebEngine)
# ilk kez initialize edilmeden ÖNCE ortam değişkeni olarak set edilmiş
# olmalı — bu yüzden bu blok, PyQt importlarından bile önce, dosyanın en
# başında duruyor. Kullanıcı Ayarlar'dan bu seçenekleri sonradan değiştirirse
# (settings.py: "hardware_acceleration", "low_ram_mode", VPN ayarları) etki
# ancak bir sonraki açılışta görülür; window.py bu durumu kullanıcıya
# "yeniden başlatma gerekiyor" şeklinde açıkça belirtir.
from gem_browser.settings import BrowserSettings
from gem_browser.paths import config_path

# gem:// iç sayfaları (Ayarlar/İndirmeler/Geçmiş/Şifreler) için URL şeması
# kaydı. QWebEngineUrlScheme.registerScheme() QApplication OLUŞTURULMADAN
# ÖNCE çağrılmalıdır — bu yüzden en başta, PyQt6 widget importlarından
# hemen sonra yer alıyor. İçerik QWebEngineUrlSchemeHandler ile ANLIK
# üretilir; geçici dosya yazılmaz.
from gem_browser.internal_pages import register_scheme as _register_gem_scheme
_register_gem_scheme()

_startup_settings = BrowserSettings()
chromium_flags = []

# Donanım hızlandırma kapalıysa eklenecekler
if not _startup_settings.current.get("hardware_acceleration", True):
    chromium_flags.append("--disable-gpu --disable-gpu-compositing --disable-software-rasterizer")

# Düşük RAM Modu açıksa eklenecekler (Falkon Optimizasyonları)
if _startup_settings.current.get("low_ram_mode", False):
    falkon_flags = [
        "--disable-site-isolation-trials",
        "--enable-low-end-device-mode",
        "--process-per-site",
        "--renderer-process-limit=3",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-extensions",
        "--disable-speech-api",
        "--disable-breakpad",
        "--disable-client-side-phishing-detection"
    ]
    chromium_flags.extend(falkon_flags)

# VPN NOTU: QtWebEngine'de sayfa trafiği için QNetworkProxy KULLANILIR;
# window.py:_apply_vpn, Tor bağlandığında (veya manuel SOCKS5 girildiğinde)
# setApplicationProxy ile proxy'yi ÇALIŞMA ANINDA uygular — yeniden başlatma
# gerekmez. (Chromium'a --proxy-server bayrağı geçmek YANLIŞ olurdu: bayrak
# başlangıçta sabitlenir, VPN kapatıldığında geri alınamaz ve sayfalar ölü
# proxy'e takılırdı.)

# VPN/Tor etkinse WebRTC IP sızıntısını kapat: Chromium'un WebRTC
# ip-handling policy'sini "disable_non_proxied_udp"e sabitle — WebRTC,
# proxy'yi atlayarak doğrudan UDP üzerinden gerçek IP'yi sızdıramaz.
# (Bu bayrak ancak yeniden başlatmada etkin olur; çalışma anı anahtarı
# için window.py'deki WebRTCPublicInterfacesOnly özniteliğine bak.)
if _startup_settings.current.get("vpn_enabled", False):
    chromium_flags.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")

# --- Medya/GPU: TikTok tarzı medya-ağır siteler için ---
if _startup_settings.current.get("hardware_acceleration", True):
    # GPU rasterleştirme + zero-copy: kaydırma/video compositing'i GPU'ya
    # indirir; smooth scrolling ile birlikte akıcılığı artırır.
    chromium_flags.append("--enable-gpu-rasterization")
    chromium_flags.append("--enable-zero-copy")
    chromium_flags.append("--enable-smooth-scrolling")
    # Bilinen renderer çökmesi hafifletmesi: /dev/shm dolu olduğu durumda
    # paylaşılan bellek segmenti çökmelere yol açabiliyor.
    chromium_flags.append("--disable-dev-shm-usage")

# Otomatik oynatma politikası: bu bayrak TİKLANMA beklemez (TikTok/Instagram
# akışları) Chromium'un varsayılanıdır ve sitelerin veri indirmesini
# tetikleyebilir. Bu yüzden "media_autoplay" AYARINA bağlıdır.
# Daha önce yanlışlıkla "hardware_acceleration" bloğunun içindeydi; böylece
# kullanıcının Ayarlar'daki "otomatik oynatma" anahtarı hiç okunmuyor,
# seçenek ne olursa olsun otomatik oynatma daima açık kalıyordu.
if _startup_settings.current.get("media_autoplay", False):
    chromium_flags.append("--autoplay-policy=no-user-gesture-required")

# --- DRM (Widevine): CDM varsa QtWebEngine'e bildir ---
# NOT: Bu iş ESKİDEN dar bir sabit yol listesiyle yapılıyordu ve gerçek
# sistemlerde neredeyse hiçbir zaman CDM bulamıyordu: bulamadığında da
# HİÇBİR HATA VERMEDİĞİ için "DRM çalışmıyor" sessizce bir ayar
# problemi sanılıyordu. Ayrıca bulduğu dosyanın OKUNABİLİR olduğunu
# doğrulamıyordu (root'a ait 0700 bir CDM seçilebiliyordu) ve
# --widevine-path'a dosya yerine DİZİN veriyordu.
#
# gem_browser/widevine.py: gerçek konumları tarar, erişilebilirliği
# (dosya + dizin geçilebilirliği) doğrular, boşluk içeren yolları
# kullanıcı dizinine yerleştirir (bayraklar boşlukla ayrılır!) ve
# neden bulunamadığını raporlar.
from gem_browser import widevine as gem_widevine

_cdm_result, _cdm_dir = gem_widevine.resolve_and_stage()
if _cdm_dir:
    chromium_flags.append(f"--widevine-path={_cdm_dir}")

# Eğer listemizde flag varsa bunları işletim sistemine bildir.
# Mevcut değer DEĞİŞTİRİLMEZ, EKLENİR: dağıtım/AppImage sarmalayıcısı ya da
# sistem geneli ayar bu değişkene bayrak enjekte edebiliyor (ör. bozuk GPU
# sisteminde --disable-gpu, kısıtlı ortamda --no-sandbox). Üzerine yazmak
# o bayrakları sessizce siliyordu.
if chromium_flags:
    _existing_flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "").strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
        (_existing_flags + " ") if _existing_flags else "") + " ".join(chromium_flags)

from gem_browser.spellcheck import prepare_environment as _prepare_spellcheck
_prepare_spellcheck()

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QUrl
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from gem_browser.window import MainWindow, _active_windows
from gem_browser.router import resolve_url
from gem_browser.default_browser import ensure_file_associations_registered

# Tek örnek (single instance) anahtarı: varsayılan tarayıcı olarak çalışırken
# her dış bağlantı tıklaması yeni bir process başlatıyordu; ikinci örnek hem
# aynı QtWebEngine profil dizinine erişip Chromium profil kilidi sorunlarına
# yol açıyor hem de gereksiz yere "oturum geri yüklensin mi?" soruyordu.
# Artık ikinci örnek, URL'yi çalışan örneğe iletip sessizce kapanır.
_INSTANCE_KEY = "gem_browser_single_instance"


def _local_file_path(text: str) -> str:
    """Verilen metin VAR OLAN bir yerel dosya yolunu gösteriyorsa mutlak
    yolunu döner, yoksa boş string döner.

    Neden ayrı bir fonksiyon: dosya yöneticileri "Birlikte Aç" (Open With)
    ile uygulamayı çalıştırırken DÜZ YOL değil, çoğunlukla URI gönderir
    (örn. `file:///home/kullanici/belge.pdf` — .desktop dosyasındaki %u
    alan kodu böyle davranır). `os.path.exists("file:///...")` her zaman
    False döndüğü için PDF, dosya yöneticisinden geldiğinde "bulunamadı"
    sanılıp arama sorgusuna dönüşüyordu. QUrl.toLocalFile() ayrıca %20 gibi
    percent-kodlamalarını da çözer (yol boşluk içerdiğinde bu şart)."""
    text = (text or "").strip()
    if not text:
        return ""
    if text.lower().startswith("file:"):
        local = QUrl(text).toLocalFile()
    elif text.startswith("/") or text.startswith("~"):
        local = os.path.expanduser(text)
    else:
        return ""
    if not local:
        return ""
    try:
        if os.path.exists(local):
            return os.path.abspath(local)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return ""
    return ""


def _forward_to_running_instance(url_text: str) -> bool:
    """Çalışan bir GEM Browser örneği varsa URL'yi ona iletir; True dönerse
    bu süreç hiç pencere açmadan çıkmalıdır.

    300 ms TEK BAĞLANTI DENEMESİ YETERSİZDİ: sistem yavaşken (ağ diskli,
    yük altında, QtWebEngine tam initialize oluyorken) çalışan örnek
    yanlışlıkla "yok" sayılıyor ve bu süreç İKİNCİ BİR TAM ÖRNEK açıyordu.
    Aynı profil kilidi için çekişen ikinci örnek "Database IO error" verip
    sonsuza kadar boşta kalıyor (kullanıcı "uzun süre bekliyor, açılmıyor"
    diyordu). İki deneme + toplam ~800 ms, geçici gecikmeleri yutuyor ama
    kullanıcıyı gözle görülür şekilde bekletmiyor."""
    for attempt in (300, 500):
        sock = QLocalSocket()
        sock.connectToServer(_INSTANCE_KEY)
        if sock.waitForConnected(attempt):
            try:
                sock.write((url_text or "").encode("utf-8"))
                sock.flush()
                sock.waitForBytesWritten(500)
                sock.disconnectFromServer()
                if sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
                    sock.waitForDisconnected(500)
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                pass  # gönderim başarısız olsa bile süreç YALNIZCA
                  # bu dosyayı açmaya çalışıyordu; çıkması yine de doğru.
            return True
        sock.abort()
    return False


# Dinleyen QLocalServer'ı TUTAN REFERANS — kritik.
#
# NEDEN: `server = QLocalServer()` fonksiyon içinde yerel değişkendi. Python
# GC, referans sayacı düşünce nesneyi yok eder; QLocalServer C++ tarafında
# listen() ile açtığı UNIX soketi de kapanır. Yani fonksiyon DÖNDÜKTEN SONRA
# "çalışan örnek" soketi ortadan kalkıyor ve `_forward_to_running_instance()`
# her seferinde başarısız oluyor. Ölçüldü: `_start_instance_server(app)`
# çağrısından hemen sonra bağlantı kurulabiliyor, `gc.collect()` sonrası ise
# KURULAMIYOR.
#
# SONUÇ (kullanıcıya görünen hata): "Birlikte Aç" ile PDF açıldığında ikinci
# bir TAM örnek açılıyor, o da aynı QtWebEngine profiline erişmeye çalışıyor
# ve "Failed to delete the database: Database IO error" vererek sonsuza
# kadar boşta (ppoll) kalıyor — kullanıcı "uzun süre bekliyor, PDF hiç
# açılmıyor" diyordu. Tek örnek mekanizması hiç çalışmamış.
_instance_server = None


def _start_instance_server(app: QApplication) -> bool:
    """Bu süreç 'birincil' örnek olarak dinlemeye başlar; sonraki örneklerden
    gelen URL'ler son pencerede yeni sekme olarak açılır.

    True: bu süreç dinliyor (birincil). False: başka bir süreç dinliyor."""
    global _instance_server
    _instance_server = QLocalServer()
    server = _instance_server

    # Yalnızca GERÇEKTEN ölü bir artığı temizle. `removeServer` çalışan bir
    # örneğin soketini de siler; iki süreç aynı anda başladığında ikisi de
    # kendini "birincil" sanabilirdi. Sıralama: önce bağlanmayı DENE, ancak
    # bağlanılamıyorsa artığı temizle ve yeniden dinlemeye başla.
    probe = QLocalSocket()
    probe.connectToServer(_INSTANCE_KEY)
    if probe.waitForConnected(250):
        probe.abort()
        # Gerçekten çalışan bir örnek var — bu süreç yalnızca ileteç olacak.
        # (main() bu durumda zaten çoktan çıkmış olmalı.)
        _instance_server = None
        server.deleteLater()
        return False

    QLocalServer.removeServer(_INSTANCE_KEY)  # ölü artık varsa temizle
    if not server.listen(_INSTANCE_KEY):
        _instance_server = None
        return False
    buffers = {}

    def _handle_message(text: str):
        windows = list(_active_windows)
        win = windows[-1] if windows else None
        if win is None:
            return
        if text:
            local = _local_file_path(text)
            if local:
                # Dosya yöneticisinden gelen PDF/görsel: doğrudan file://
                # gezinmek yerine iç PDF.js görüntüleyicisinde açılır.
                win._open_local_path(local, tab=win.add_new_tab(QUrl("about:blank")))
            else:
                win.add_new_tab(resolve_url(
                    text, https_only=bool(win.settings.current.get("https_only"))))
        win.show()
        win.raise_()
        win.activateWindow()

    def _on_new_connection():
        conn = server.nextPendingConnection()
        if conn is None:
            return
        buffers[conn] = bytearray()

        def _ready_read(c=conn):
            buffers[c].extend(bytes(c.readAll()))

        def _on_disconnected(c=conn):
            text = bytes(buffers.pop(c, bytearray())).decode("utf-8", errors="ignore").strip()
            c.deleteLater()
            _handle_message(text)

        conn.readyRead.connect(_ready_read)
        conn.disconnected.connect(_on_disconnected)

    server.newConnection.connect(_on_new_connection)
    return True


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("GEM Browser")
    app.setDesktopFileName("gem-browser")

    # EĞER DIŞARIDAN BİR URL İLE BAŞLATILDIYSA (Varsayılan tarayıcı olarak çalışıyorsa)
    target_url = sys.argv[1] if len(sys.argv) > 1 else ""

    # Zaten çalışan bir örnek varsa: URL'yi ona devret ve çık.
    if _forward_to_running_instance(target_url):
        sys.exit(0)

    # Bu süreç "birincil" oldu: dinlemeye başla. _start_instance_server
    # artık referansı modül seviyesinde TUTTUĞU için soket süresiz açık
    # kalır (önceden GC ile yok oluyordu).
    if not _start_instance_server(app):
        # Birincil olamadıysak (başka bir süreç dinliyor) pencere açmak
        # profil kilidi çekişmesi demek. Kullanıcıya bunu sessizce
        # bırakmak yerine mevcut örneğe bir kez daha uğraşıp, o da
        # başarısız olursa anlaşılır bir mesajla çık.
        if _forward_to_running_instance(target_url):
            sys.exit(0)
        print("GEM Browser zaten çalışıyor, ancak pencere açılamadı. "
              "Açık olan pencereye geçmeyi deneyin.", file=sys.stderr)
        sys.exit(1)

    # Dosya ilişkilendirmesi kaydını (örn. "Birlikte Aç" listesinde görünme)
    # sessizce tazele. Kullanıcı onayı GEREKMEZ ve varsayılan tarayıcı
    # durumuna dokunmaz. Pencere gösterildikten SONRA, event loop'a
    # devredilerek çalışır: yavaş olsa bile pencereyi geciktirmez.
    from PyQt6.QtCore import QTimer
    QTimer.singleShot(0, ensure_file_associations_registered)

    window = MainWindow()
    # NOT: _active_windows kaydı MainWindow.__init__ içinde yapılır; burada
    # tekrar eklemek pencereyi listede iki kez buluyordu ve closeEvent tek
    # kopyayı sildiği için kapanmış pencere listede kalıyordu.

    # MainWindow varsayılan olarak boş bir sekme açar, biz o sekmeyi dışarıdan
    # gelen linke yönlendiriyoruz. Dosya yöneticisinden gelen YEREL DOSYALAR
    # (PDF vb.) router.resolve_url() ile düz file:// sayfası olarak açılıyordu
    # (Chromium'un PDF eklentisi olmadığı için boş/bozuk ekran); bunlar
    # MainWindow._open_local_path ile iç PDF.js görüntüleyicisine yönlendirilir.
    if target_url:
        local = _local_file_path(target_url)
        if local:
            window._open_local_path(local)
        else:
            tab = window.current_tab()
            if tab is not None and getattr(tab, "view", None) is not None:
                tab.view.setUrl(resolve_url(
                    target_url,
                    https_only=bool(window.settings.current.get("https_only"))))

    # Kullanıcı son kapatışta maksimize bıraktıysa tam ekran boyutunda
    # (maximized) aç; aksi halde kayıtlı normal pencere boyutu zaten
    # __init__ içinde uygulanır. Kayıt yoksa normal pencere (tam ekran DEĞİL).
    if window.settings.current.get("win_maximized", False):
        window.showMaximized()
    else:
        window.show()

    log.info("uygulama calistiriliyor (acilis tamam)")
    try:
        code = app.exec()
    except Exception:                        # noqa: BLE001
        # event loop içinde yutulmayan istisna: kalıcı iz bırak.
        log.exception("olay dongusu istisna ile sonlandi")
        raise
    log.info("olay dongusu bitti, cikis kodu=%s", code)
    sys.exit(code)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:                    # noqa: BLE001
        # Başlatma sırasındaki istisna: pencere hiç açılmadan düşerse
        # buraya düşer. Pencere yokken kullanıcı yalnızca "bir şey
        # açılmadı" görür; günlük tek kanıttır.
        try:
            from gem_browser.paths import log as _log
            _log.exception("acilis sirasinda beklenmeyen istisna")
        except Exception:                    # noqa: BLE001
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass
        raise
