"""
GEM Browser'ı varsayılan web tarayıcısı olarak ayarlar. Linux (XDG uyumlu
masaüstleri) ve Windows (10/11) ayrı ayrı desteklenir; macOS şu an
desteklenmiyor (proje zaten "Linux odaklı" olarak tasarlandı, Windows
desteği ek olarak istendiği için eklendi).

ÖNEMLİ — kullanıcı onayı: `set_as_default_browser()` (ve onu çağıran
`_linux_set_default_browser` / `_windows_set_default_browser`) HİÇBİR ZAMAN
kendiliğinden çağrılmaz; yalnızca kullanıcı menüden "Varsayılan Tarayıcı
Yap" deyip window.py'deki onay penceresinde "Evet" dedikten SONRA
çalıştırılır. Bu yolun http/https için kullanıcı onayı ŞARTTIR.

İSTİSNA — `ensure_file_associations_registered()`: uygulama her açılışında
SESSİZCE ve ONAYSIZ çağrılır (main.py). O yalnızca "Birlikte Aç" (Open With)
listesi için dosya ilişkilendirmesi kaydını tazeler; varsayılan tarayıcı
durumuna dokunmaz. Ayrıntı için fonksiyonun docstring'ine bakın.

Linux: kullanıcının uygulama dizinine (~/.local/share/applications) bir
.desktop dosyası yazılır; `xdg-mime` ile http/https şema işleyicisi,
`xdg-settings` ile de "varsayılan tarayıcı" olarak bu dosya kaydedilir. Bu
işlem tamamen sessiz/otomatik yapılabilir.

Windows: Windows 8'den beri hiçbir uygulama kendini SESSİZCE varsayılan
yapamaz (bu, tarayıcı ele geçirme/hijacking saldırılarını önlemek için
Microsoft'un bilinçli bir güvenlik kararı). Yapılabilecek en fazla şey:
uygulamayı Windows'un "Varsayılan Uygulamalar" listesinde bir aday olarak
kayıt (registry) etmek, ardından o ekranı otomatik açmaktır — son seçimi
kullanıcının kendisinin tıklaması gerekir. Bu yüzden Windows'ta
`set_as_default_browser()` başarıyla dönse bile GEM Browser'ın gerçekten
varsayılan olması, kullanıcının açılan pencerede onu seçmesine bağlıdır.
"""

import os
import shutil
import subprocess
import sys

from gem_browser.paths import log  # noqa: E402

APP_NAME = "GEM Browser"

# --------------------------------------------------------------- ortak ----

class DefaultBrowserError(Exception):
    """Varsayılan tarayıcı ayarlanamadığında (platform desteklenmiyor, araç
    eksik, komut başarısız oldu vb.) fırlatılır. Çağıran taraf (window.py)
    bunu kullanıcıya açık bir mesajla gösterir — sessizce yutulmaz."""
    pass


def _resolve_icon_path() -> str:
    current_dir = os.path.dirname(os.path.abspath(__file__))
    icon_path = os.path.join(current_dir, "logo.png")
    return icon_path if os.path.exists(icon_path) else ""


def set_as_default_browser() -> None:
    """Platforma göre doğru uygulamayı çağırır. Desteklenmeyen platformda
    (ör. macOS) DefaultBrowserError fırlatır."""
    if sys.platform.startswith("linux"):
        _linux_set_default_browser()
    elif sys.platform.startswith("win"):
        _windows_set_default_browser()
    else:
        raise DefaultBrowserError(
            "Bu özellik şu an yalnızca Windows ve Linux'ta destekleniyor."
        )


def is_default_browser() -> bool:
    """Mevcut durumu (varsa) sorgular; belirlenemezse False döner. Bir hata
    göstermek için değil, sadece bilgi amaçlı (menüde durum göstermek gibi)
    kullanılmak üzere var — istisna fırlatmaz."""
    try:
        if sys.platform.startswith("linux"):
            return _linux_is_default_browser()
        elif sys.platform.startswith("win"):
            return _windows_is_default_browser()
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass
    return False


# -------------------------------------------------------------- linux -----

_DESKTOP_FILE_ID = "gem-browser.desktop"


def _linux_app_dir() -> str:
    """Uygulama dizini, XDG temel dizinine UYMALIDIR.

    Önceden sabit ~/.local/share/applications kullanılıyordu; XDG_DATA_HOME
    ayarlanmış sistemlerde (Sway/Hyprland vb.) xdg-mime/xdg-settings yazılan
    dosyayı arama yolunda bulamaz — buna rağmen exit code 0 döndüğü için
    kullanıcı "başarılı" mesajı görüp tarayıcının varsayılan olmadığını
    ancak sonradan anlıyordu."""
    data_home = os.environ.get("XDG_DATA_HOME") or ""
    if data_home.strip():
        base = os.path.expanduser(data_home.strip())
    else:
        base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "applications")


_LINUX_APP_DIR = _linux_app_dir()
_LINUX_DESKTOP_FILE_PATH = os.path.join(_LINUX_APP_DIR, _DESKTOP_FILE_ID)

_LINUX_MIME_TYPES = (
    "text/html",
    "text/xml",
    "application/xhtml+xml",
    "x-scheme-handler/http",
    "x-scheme-handler/https",
    # "Birlikte Aç" (Open With) listesi için. Bu satır yalnızca TARAYICI
    # ADAYI olmak içindir; varsayılanı DEĞİŞTİRMEZ (varsayılanı yalnızca
    # `xdg-mime default` / `xdg-settings set default-web-browser` yapar, o
    # da sadece kullanıcı "Varsayılan Tarayıcı Yap" dediğinde çalışır).
    # application/pdf olmadan dosya yöneticisi GEM Browser'ı PDF için aday
    # olarak hiç göstermiyordu.
    "application/pdf",
)


def _desktop_escape(value: str) -> str:
    """Desktop Entry Exec/Icon değeri için kaçış.

    GÜVENLİK: bu değerler tırnak içine alınmadan yazılıyordu. Spec'e göre
    Exec satırında: literal % -> %%, ters eğik çizgi ve çift tırnak
    kaçışlanmalı, backtick/$ ise zaten genişletilmez şekilde işaretlenmelidir.
    Aksi halde /home/kullanici/%20apps/main.py gibi bir yol Exec satırını
    bozar (alan kodu sanılır) ve /home/a"b/main.py yolu tırnağı erken
    kapatıp ARGÜMAN ENJEKSİYONU yapar — o komut işletim sistemi tarafından
    kullanıcının tarayıcıyı açmadan da çalıştırılır."""
    out = (value.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("`", "\\`")
                .replace("$", "\\$")
                .replace("%", "%%"))
    return out


def _linux_exec_candidates() -> list:
    """Exec satırı için aday komutları [(exec satırı, argv), ...] olarak
    döner. Sıra öncelik belirtir; ilk DOĞRULANAN aday kullanılır
    (bkz. `_linux_self_check`).

    Öncelik sırası:
      1) PATH'te kurulu `gem-browser` sarmalayıcısı → o (kurulumun taşıdığı
         PYTHONPATH'i kendisi ayarlar, `python3 main.py` biçiminin
         sys.path tuzağına düşmez),
      2) Manuel kurulum: python + main.py. main.py paketin üst dizinini
         kendisi sys.path'e eklediği için bu da çalışır.

    GÜVENLİK: shutil.which kullanıcı kontrolündeki PATH sırasına güvenir;
    PATH'e yazma yetkisi olan yerel bir saldırgan "gem-browser" adlı dosya
    bırakarak kalıcı açılış komutunu ele geçirebilirdi. Bu yüzden which
    sonucu yalnızca bu paketin kendi kurulum dizinine işaret ediyorsa
    kullanılır; aksi halde (geliştirici kaynaktan çalıştırılıyorsa) manuel
    komut tercih edilir."""
    candidates = []
    if getattr(sys, "frozen", False):
        # PyInstaller/PyInstaller-benzeri paket: sys.executable zaten uygulama.
        exe = os.path.abspath(sys.executable)
        return [(f'"{_desktop_escape(exe)}" %u', [exe])]

    # Kurulu sarmalayıcı GERÇEKTEN bu paketi çalıştırıyorsa onu tercih et.
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    installed = shutil.which("gem-browser")
    if installed:
        try:
            with open(installed, "r", encoding="utf-8", errors="ignore") as f:
                head = f.read(4096)
        except OSError:
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            head = ""
        # Sarmalayıcı bu paketi gösteriyorsa güvenilir; rastgele bir
        # "gem-browser" betiğini gösteriyorsa ele geçirme riski nedeniyle
        # KULLANILMAZ.
        if pkg_parent in head and "gem_browser" in head:
            real = os.path.realpath(installed)
            candidates.append((f'"{_desktop_escape(real)}" %u', [real]))

    exe = sys.executable or ""
    script = os.path.abspath(sys.argv[0] or "")
    candidates.append(
        (f'"{_desktop_escape(exe)}" "{_desktop_escape(script)}" %u', [exe, script]))
    return candidates


def _linux_self_check(argv: list) -> bool:
    """Exec komutunun bu paketi GERÇEKTEN başlatabildiğini, pencere açmadan
    doğrular (main.py'deki `--gem-self-check`).

    NEDEN GEREKLİ: `python3 <paket>/gem_browser/main.py` biçiminde Python
    sys.path[0]'e betiğin KENDİ dizinini koyar, paketin ÜST dizinini
    koymaz. main.py bu dizini kendisi eklediği için bugün çalışır — ama
    `/usr/lib` altındaki kurulu KOPYASI eski kaldığında (henüz bootstrap'ı
    içermeyen bir main.py) `ModuleNotFoundError` ile ÖLÜR ve "Birlikte
    Aç" sessizce hiçbir şey açmaz. Kullanıcı hatayı göremez çünkü .desktop
    `Terminal=false`; stderr de bir yere düşmez. Bu doğrulama o bozuk
    Exec satırının kaydedilmesini engeller.

    `shutil.which` ile çözümlenmeyen yollar için: Exec satırı mutlak yol
    yazdığı için burada yalnızca var olan bir dosya aranır."""
    if not argv:
        return False
    prog = argv[0]
    if not os.path.isabs(prog):
        prog = shutil.which(prog) or ""
    if not prog or not os.path.exists(prog):
        return False
    try:
        result = subprocess.run(
            [prog] + list(argv[1:]) + ["--gem-self-check"],
            capture_output=True, timeout=30,
        )
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return False
    return result.returncode == 0


def _linux_desktop_file_content(exec_line: str) -> str:
    icon = _resolve_icon_path() or "web-browser"
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        f"Exec={exec_line}\n"
        f"Icon={_desktop_escape(icon)}\n"
        "Terminal=false\n"
        "Categories=Network;WebBrowser;\n"
        f"MimeType={';'.join(_LINUX_MIME_TYPES)};\n"
    )


def _linux_write_desktop_file() -> None:
    # Aynı içerik zaten dosyadaysa YAZMA: uygulama her açılışta bu fonksiyon
    # çağrılacağı için gereksiz disk I/O'su ve (yazma sırasında kısa süreli
    # eksik/yarım dosya) riski oluşturmasın. launch komutu değiştiyse
    # (ör. uygulama yeni bir dizine taşındı) içerik de değişir ve yeniden yazılır.
    #
    # AYRICA: içerik değişmediyse hiçbir doğrulama subprocess'i ÇALIŞMAZ —
    # `_linux_self_check` yalnızca gerçekten bir Exec satırı yazılacağı anda
    # devreye girer, yani normal açılışta ek maliyeti sıfırdır.
    verified = None
    fallback = None
    for exec_line, argv in _linux_exec_candidates():
        content = _linux_desktop_file_content(exec_line)
        try:
            with open(_LINUX_DESKTOP_FILE_PATH, "r", encoding="utf-8") as f:
                if f.read() == content:
                    return  # zaten güncel, hiçbir şey yapma
        except OSError:
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            pass  # dosya yok/okunamıyor → aşağıda yazılacak
        if fallback is None:
            fallback = content
        if _linux_self_check(argv):
            verified = content
            break

    # YALNIZCA DOĞRULANMIŞ Exec satırı yazılır. Önceden `chosen` ilk adaya
    # doğrulama YAPILMADAN atanıyordu ve hepsi başarısız olduğunda bozuk bir
    # Exec satırı yazılıyordu — docstring'in (bozuk Exec'i önle) dediği şeyin
    # tam tersi. Hiçbir aday doğrulanamazsa mevcut dosyaya DOKUNULMAZ:
    # kullanıcının çalışan bir "Birlikte Aç" kaydı varsa bozulmaz.
    if verified is None:
        return

    os.makedirs(_LINUX_APP_DIR, exist_ok=True)

    # Yazma sırasında yarım kalan bir .desktop dosyası, dosya yöneticisinin
    # "Birlikte Aç" listesini bozabilir: önce aynı dizinde geçici dosyaya yazıp
    # os.replace ile atomik olarak taşıyoruz (paths.atomic_write_text ile aynı
    # desen).
    tmp = f"{_LINUX_DESKTOP_FILE_PATH}.tmp{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(verified)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o755)
        os.replace(tmp, _LINUX_DESKTOP_FILE_PATH)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            pass
        raise


def _linux_refresh_mime_database() -> None:
    """Uygulama listesini (ve dolayısıyla "Birlikte Aç" menüsünü) tazeler.

    GIO/Nautilus, uygulamaları mimeinfo.cache üzerinden listeler; bu önbellek
    yeni/bozulmuş .desktop dosyalarından hemen türetilmez. Komut kurulu
    değilse ya da hata verirse sessizce yoksayılır — kritik değil, çünkü
    uygulama bir sonraki oturumda zaten listede görünecektir."""
    exe = shutil.which("update-desktop-database")
    if exe is None:
        return
    try:
        subprocess.run([exe, _LINUX_APP_DIR], capture_output=True, timeout=5)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass


def ensure_file_associations_registered() -> None:
    """GEM Browser'ı dosya ilişkilendirme adayı olarak HER AÇILIŞTA, sessizce
    ve ONAYSIZ kaydeder.

    NEDEN AYRI BİR FONKSİYON: `set_as_default_browser()` kullanıcı onayı
    ister ve varsayılanı değiştirir. Bu fonksiyon ise yalnızca .desktop /
    registry KAYDINİ tazeler:
      * kullanıcı dosya yöneticisinde bir PDF'e "Birlikte Aç" dediğinde
        GEM Browser listede görünür,
      * "Varsayılan Tarayıcı Yap" akışına DOKUNMAZ: ne `xdg-mime default`
        ne `xdg-settings set default-web-browser` çağrılır, yani http/https
        varsayılan tarayıcısı olduğu gibi kalır.

    Hata fırlatmaz, kullanıcıya hiçbir şey göstermez (best-effort)."""
    try:
        if sys.platform.startswith("linux"):
            _linux_write_desktop_file()
            _linux_refresh_mime_database()
        elif sys.platform.startswith("win"):
            _windows_register_once()
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass


def _linux_set_default_browser() -> None:
    if shutil.which("xdg-settings") is None or shutil.which("xdg-mime") is None:
        raise DefaultBrowserError(
            "xdg-utils bulunamadı (xdg-settings / xdg-mime komutları). "
            "Dağıtımınızın paket yöneticisiyle 'xdg-utils' paketini kurup "
            "tekrar deneyin."
        )

    _linux_write_desktop_file()

    commands = [
        ["xdg-mime", "default", _DESKTOP_FILE_ID, "x-scheme-handler/http"],
        ["xdg-mime", "default", _DESKTOP_FILE_ID, "x-scheme-handler/https"],
        ["xdg-settings", "set", "default-web-browser", _DESKTOP_FILE_ID],
    ]
    for cmd in commands:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        except Exception as exc:
            raise DefaultBrowserError(f"'{' '.join(cmd)}' çalıştırılamadı: {exc}")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise DefaultBrowserError(f"'{' '.join(cmd)}' başarısız oldu: {detail}")

    # xdg-mime/xdg-settings dosyayı bulamasa bile exit code 0 dönebilir;
    # bu durumda kullanıcı "başarılı" mesajını görüp tarayıcının varsayılan
    # OLMADIĞINI sonradan anlıyordu. Gerçekten kaydedilmiş mi doğrula.
    if shutil.which("xdg-mime") is not None:
        try:
            check = subprocess.run(
                ["xdg-mime", "query", "default", "x-scheme-handler/https"],
                capture_output=True, text=True, timeout=10,
            )
            if check.returncode != 0 or check.stdout.strip() != _DESKTOP_FILE_ID:
                raise DefaultBrowserError(
                    "Sistem varsayılan tarayıcıyı kaydetmedi. Şu anda "
                    f"x-scheme-handler/https için şu atan: "
                    f"{(check.stdout or '').strip() or 'hiçbir şey'}. "
                    "Bu genellikle masaüstü ortamınızın xdg veri dizinlerini "
                    "farklı bir yerde tutmasından kaynaklanır."
                )
        except DefaultBrowserError:
            raise
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass  # doğrulama yapılamadıysa ayarı bozma


def _linux_is_default_browser() -> bool:
    if shutil.which("xdg-settings") is None:
        return False
    result = subprocess.run(
        ["xdg-settings", "get", "default-web-browser"],
        capture_output=True, text=True, timeout=5,
    )
    return result.returncode == 0 and result.stdout.strip() == _DESKTOP_FILE_ID


# ------------------------------------------------------------- windows ----

_WIN_PROG_ID = "GEMBrowserHTML"
_WIN_START_MENU_KEY = r"Software\Clients\StartMenuInternet\GEMBrowser"


def _windows_resolve_command() -> str:
    exe = sys.executable
    script = os.path.abspath(sys.argv[0])
    return f'"{exe}" "{script}" "%1"'


def _windows_register() -> None:
    """
    Windows'un "Varsayılan Uygulamalar" ekranında GEM Browser'ı bir aday
    olarak listelemesi için gereken standart registry yapısı. Sadece
    HKEY_CURRENT_USER altına yazılır — yönetici izni gerektirmez.
    """
    import winreg  # yalnızca Windows'ta mevcut

    command = _windows_resolve_command()
    icon = _resolve_icon_path()
    icon_value = f"{icon},0" if icon else f'"{sys.executable}",0'

    def _set(path: str, name, value: str):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    # 1) ProgID: http(s)/html dosyalarının hangi komutla açılacağı.
    _set(rf"Software\Classes\{_WIN_PROG_ID}\shell\open\command", None, command)
    _set(rf"Software\Classes\{_WIN_PROG_ID}\DefaultIcon", None, icon_value)

    # 2) StartMenuInternet girişi — "Varsayılan Uygulamalar" listesinde
    #    görünen tarayıcı adı ve komutu.
    _set(_WIN_START_MENU_KEY, None, APP_NAME)
    _set(rf"{_WIN_START_MENU_KEY}\shell\open\command", None, command)

    capabilities = rf"{_WIN_START_MENU_KEY}\Capabilities"
    _set(capabilities, "ApplicationName", APP_NAME)
    _set(capabilities, "ApplicationDescription", "GEM Browser — minimalist, Linux odaklı masaüstü tarayıcı")
    _set(rf"{capabilities}\URLAssociations", "http", _WIN_PROG_ID)
    _set(rf"{capabilities}\URLAssociations", "https", _WIN_PROG_ID)
    _set(rf"{capabilities}\FileAssociations", ".htm", _WIN_PROG_ID)
    _set(rf"{capabilities}\FileAssociations", ".html", _WIN_PROG_ID)
    # PDF: "Birlikte Aç" (Open With) listesinde görünmek için. Bu kayıt
    # yalnızca ADAY olmak içindir; varsayılanı değiştirmez (Windows 8+'da
    # bunu kullanıcı Ayarlar ekranından seçmeden yapmak mümkün değildir).
    _set(rf"{capabilities}\FileAssociations", ".pdf", _WIN_PROG_ID)
    # Dosya türü başına "Açık uygulama" listesi de bu kayıtla beslenir.
    _set(rf"Software\Classes\Applications\{_WIN_PROG_ID}\shell\open\command",
         None, command)
    _set(rf"Software\Classes\Applications\{_WIN_PROG_ID}\SupportedTypes", ".pdf", _WIN_PROG_ID)
    _set(rf"Software\Classes\Applications\{_WIN_PROG_ID}\SupportedTypes", ".htm", _WIN_PROG_ID)
    _set(rf"Software\Classes\Applications\{_WIN_PROG_ID}\SupportedTypes", ".html", _WIN_PROG_ID)
    _set(rf"Software\Classes\Applications\{_WIN_PROG_ID}\DefaultIcon", None, icon_value)

    # 3) Windows'un uygulamayı "Varsayılan Uygulamalar" listesinde bulması
    #    için bu kayıt şart.
    _set(r"Software\RegisteredApplications", APP_NAME, capabilities)


_WIN_REG_FLAG_VERSION = "2"


def _windows_register_once() -> None:
    """Registry kaydını EN FAZLA BİR KEZ, uygulama açılışında yapar.

    Windows tarafı Linux'taki kadar ucuz/zararsız değil: her açılışta
    registry'ye yazmak gereksiz I/O demek. Bu yüzden bir işaret dosyasıyla
    "bu kayıt zaten yapıldı mı" kontrolü yapılır. Sürüm numarası
    değişirse (yeni dosya ilişkilendirmesi eklendiğinde gibi) kayıt yeniden
    yapılır — mevcut içerik doğrudan kontrol edilip gereksizse atlanabilirdi,
    ama sürüm numarası daha basit ve güvenli.

    Hata durumunda işaret dosyası YAZILMAZ; bir sonraki açılışta tekrar denenir.
    """
    from gem_browser.paths import config_path

    flag = config_path("win_file_associations.flag")
    try:
        with open(flag, "r", encoding="utf-8") as f:
            if f.read().strip() == _WIN_REG_FLAG_VERSION:
                return
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass

    _windows_register()

    try:
        from gem_browser.paths import atomic_write_text
        atomic_write_text(flag, _WIN_REG_FLAG_VERSION)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass


def _windows_set_default_browser() -> None:
    try:
        _windows_register()
    except ImportError:
        raise DefaultBrowserError("winreg modülü bulunamadı (bu yalnızca Windows'ta çalışır).")
    except OSError as exc:
        raise DefaultBrowserError(f"Registry'ye yazılamadı: {exc}")

    # Windows 8+ güvenlik kısıtlaması: hiçbir uygulama kendini sessizce
    # varsayılan yapamaz. Kayıt tamamlandıktan sonra yapılabilecek en iyi
    # şey, kullanıcının son onayı vereceği sistem ekranını açmaktır.
    try:
        os.startfile("ms-settings:defaultapps")
    except Exception as exc:
        raise DefaultBrowserError(
            f"Kayıt tamamlandı ama Ayarlar penceresi açılamadı ({exc}). "
            "Ayarlar > Uygulamalar > Varsayılan Uygulamalar'ı elle açıp "
            f"web tarayıcısı olarak '{APP_NAME}' seçebilirsiniz."
        )


def _windows_is_default_browser() -> bool:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        ) as key:
            prog_id, _ = winreg.QueryValueEx(key, "ProgId")
            return prog_id == _WIN_PROG_ID
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return False
