"""
DRM (Widevine) Content Decryption Module keşfi.

Chromium, korumalı içerik oynatmak için sistemdeki `libwidevinecdm.so`
kütüphanesine ihtiyaç duyar ve onu `--widevine-path=<DİZİN>` bayrağıyla
arar (DİZİN, dosyanın kendisi değil!). Bu modül o kütüphaneyi bulur.

NEDEN AYRI BİR MODÜL
--------------------
DRM'in çalışmamasının sebebi genellikle "sistemde CDM yok" sanılır ama
gerçek neden çoğunlukla iki sessiz hatadır:

  1. CDM'nin bulunduğu DİZİNİN yanlış eşleştirilmesi. Chromium sabit ada
     (`libwidevinecdm.so`) bakar; yanlış dizin verilirse hiçbir şey
     bulunamaz ve konsolda da bir hata çıkmaz.
  2. Dosyanın VAR OLMAKTAN ÇIKARILAMAMASI. Bir CDM dosyası başka bir
     kullanıcıya ait ve 0700 olabilir (örn. root'un kurduğu paketten).
     `exists()` True döner, `os.access(R_OK)` False döner; Chromium
     dlopen'ı sessizce başarısız olur.

Bu modül ikisini de ele alır: adayları sırayla dener, HER BİRİNİ hem
dosya düzeyinde hem de DİZİN GEÇİLEBİLİRLİĞİ düzeyinde doğrular ve
neden bulunamadığını/nelerin reddedildiğini açıkça raporlar.
"""

import glob
import os
import sys

from gem_browser.paths import log  # noqa: E402

# Chromium'un beklediği dosya adı. --widevine-path verilen dizinde bu ad
# aranır; farklı bir ad olursa CDM sessizce yüklenmez.
CDM_FILENAME = "libwidevinecdm.so"


class CdmResult:
    """Keşif sonucu. `directory` None ise DRM bu oturumda çalışmayacak."""

    def __init__(self, path=None, directory=None, source=None, rejected=None):
        self.path = path              # libwidevinecdm.so'nun tam yolu (ya da None)
        self.directory = directory    # bulunduğu dizin (ya da None)
        self.source = source          # nereden bulundu (kısa etiket)
        self.rejected = rejected or []  # [(dosya, neden), ...] — teşhis için
        self.staged_directory = None  # yerleştirilmiş kopya (varsa)
        self.staged_path = None       # yerleştirilmiş DOSYA yolu
        self.flag_path = None         # --widevine-path için verilecek değer

    @property
    def flag_path_or_dir(self):
        return self.flag_path or self.path

    @property
    def found(self):
        return bool(self.path and self.directory)

    def __repr__(self):
        if self.found:
            return "<CdmResult %s from %s>" % (self.path, self.source)
        return "<CdmResult not found; %d candidate(s) rejected>" % len(self.rejected)


def _pkg_root() -> str:
    """gem_browser paketinin bulunduğu dizin."""
    return os.path.dirname(os.path.abspath(__file__))


def _home() -> str:
    return os.path.expanduser("~")


def _candidate_dirs():
    """(dizin, kaynak-etiketi) çiftleri, öncelik sırasıyla.

    Öncelik mantığı:
      1. Kullanıcının kendi koyduğu CDM (uygulamanın config dizini) —
         paketlenen CDM'yi geçersiz kılmanın en kolay yolu.
      2. PAKETLENMİŞ CDM: gem_browser/widevine/ ve gem_browser'un bir üst
         dizinindeki widevine/ (kurulumda /usr/lib/gem-browser/widevine).
         Dağıtım paketleri CDM'i buraya koyar; kullanıcının hiçbir şey
         yapmasına gerek kalmaz.
      3. Sistemdeki Chromium/Chrome kurulumları.
      4. Kullanıcının dizinindeki DİĞER tarayıcıların CDM kopyaları
         (Zen/Firefox gmp-widevinecdm, Spotify önbelleği vb.). Bunlar
         kullanıcıya aittir ve okunabilirdir — sistem paketinden çok daha
         güvenilir bir kaynaktır.
    """
    home = _home()
    pkg = _pkg_root()
    out = [
        (os.path.join(home, ".config", "gem_browser", "widevine"), "kullanici-yapilandirmasi"),
        (os.path.join(pkg, "widevine"), "paket-ici"),
        (os.path.join(os.path.dirname(pkg), "widevine"), "paket-yaninda"),
        ("/usr/lib/widevine", "sistem"),
        ("/usr/lib64/widevine", "sistem"),
        ("/usr/lib/chromium", "sistem-chromium"),
        ("/usr/lib/chromium-browser", "sistem-chromium"),
        ("/opt/google/chrome", "sistem-chrome"),
        ("/opt/google/chrome/WidevineCdm/_platform_specific/linux_x64", "sistem-chrome"),
        ("/usr/lib/qt6/libexec", "sistem-qt"),
        ("/usr/lib64/qt6/libexec", "sistem-qt"),
        ("/opt/microsoft/msedge", "sistem-edge"),
    ]
    return out


def _candidate_globs():
    """(glob-deseni, kaynak-etiketi) — wildcard içeren konumlar.

    Bunlar sabit listede bulunamaz: sürüm numarası/dağıtım adı klasör
    adına giriyor (örn. gmp-widevinecdm/4.10.3050.0/).
    """
    home = _home()
    return [
        (os.path.join(home, ".config", "*", "*", "gmp-widevinecdm", "*"), "kullanici-gmp-widevine"),
        (os.path.join(home, ".mozilla", "firefox", "*", "gmp-widevinecdm", "*"), "kullanici-firefox"),
        (os.path.join(home, ".cache", "*", "WidevineCdm", "*", "_platform_specific", "linux_x64"), "kullanici-onbellek"),
        (os.path.join(home, ".local", "share", "*", "widevine"), "kullanici-yaslan"),
        ("/usr/lib/*/widevine", "sistem-genel"),
        ("/opt/*/chrome/WidevineCdm/_platform_specific/linux_x64", "sistem-chrome"),
    ]


def _dir_is_usable(directory: str):
    """Chromium bu dizini (ve içindeki dosyayı) açabilir mi?

    Dizin için arama (x) izni olmazsa dlopen başarısız olur; dosyaya
    doğrudan `os.access` bakmak bu yüzden YETMEZ — üst dizinler de
    geçilebilir olmalı. Döner: (dosya_yolu, hata) ya da (None, hata).
    """
    if not directory:
        return None, "dizin belirtilmedi"
    if not os.path.isdir(directory):
        return None, "dizin yok"
    if not os.access(directory, os.R_OK | os.X_OK):
        return None, "dizin okunamaz/gecilemiyor (izinler: %s)" % \
            oct(os.stat(directory).st_mode & 0o777)
    path = os.path.join(directory, CDM_FILENAME)
    if not os.path.isfile(path):
        return None, "%s yok" % CDM_FILENAME
    if not os.access(path, os.R_OK):
        return None, "dosya okunamaz (izinler: %s, sahibi: %s)" % (
            oct(os.stat(path).st_mode & 0o777), _owner_of(path))
    try:
        if os.path.getsize(path) < 1024:
            return None, "dosya beklenmedik şekilde küçük (%d bayt)" % os.path.getsize(path)
    except OSError as exc:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return None, "boyut okunamadı: %s" % exc
    return path, None


def _owner_of(path: str) -> str:
    try:
        import pwd
        return pwd.getpwuid(os.stat(path).st_uid).pw_name
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return "?"


def resolve_cdm(verbose: bool = False) -> CdmResult:
    """Kullanılabilir Widevine CDM'ini bul.

    Adayları öncelik sırasıyla dener. İlk ERİŞİLEBİLİR olanı döndürür;
    erişilemeyenleri `rejected` listesine yazar (nedenleriyle birlikte),
    böylece "neden çalışmıyor?" sorusu cevaplanabilir olur.
    """
    rejected = []
    tried = []

    for directory, source in _candidate_dirs():
        tried.append(directory)
        path, err = _dir_is_usable(directory)
        if path:
            return CdmResult(path=path, directory=directory, source=source,
                             rejected=rejected)
        if err and "dizin yok" not in err:
            rejected.append((directory, err))

    for pattern, source in _candidate_globs():
        for directory in sorted(glob.glob(pattern)):
            if not os.path.isdir(directory):
                continue
            tried.append(directory)
            path, err = _dir_is_usable(directory)
            if path:
                return CdmResult(path=path, directory=directory, source=source,
                                 rejected=rejected)
            if err and "dizin yok" not in err:
                rejected.append((directory, err))

    if verbose:
        sys.stderr.write("[gem-browser] Widevine CDM bulunamadi. Denenen: %r\n"
                         % (tried,))
        for directory, err in rejected:
            sys.stderr.write("[gem-browser]   reddedildi %s -> %s\n" % (directory, err))
    return CdmResult(path=None, directory=None, source=None, rejected=rejected)


def widevine_flag(result: CdmResult = None):
    """Chromium bayrağı.

    ÖNEMLİ — bu QtWebEngine derlemesi `--widevine-path` için DİZİN DEĞİL,
    **DOSYA YOLU** bekliyor. Dizin verildiğinde şu hatayı basıp CDM'i
    sessizce yok sayıyor:
        Unable to load CDM <dizin> (error: cannot read file data: Is a directory)
    (Bu yüzden denendi ve ölçüldü; tahminle değil.)
    """
    result = result if result is not None else resolve_cdm()
    if not result.found:
        return None
    return "--widevine-path=%s" % result.flag_path


def stage_cdm(result: CdmResult = None):
    """CDM'yi BOŞLUKSUZ, kullanıcıya ait sabit bir dosya konumuna yerleştirir.

    Neden şart: Chromium bayrakları boşlukla ayrılır. Gerçek konumlar
    boşluk içerebiliyor (örn. Firefox profili:
    "…/.config/zen/kild8joh.Default (release)/gmp-widevinecdm/4.10.3050.0")
    ve o zaman "--widevine-path=… (release)/…" bayrağı ortadan ikiye
    bölünüp CDM yine yüklenmiyor.

    Yerleştirme ayrıca iki başka sorunu da çözer:
      * CDM başka bir uygulamaya ait özel dizinde duruyor; o uygulama
        silinince/sürdürülünce DRM sessizce bozulur. Kopyamız kalır.
      * Sistemdeki CDM root'a ait ve 0700 olabilir; okunamayan bir CDM
        var olsa bile seçilmemelidir (bkz. _dir_is_usable).

    Kopyalama yerine SİMBOLİK BAĞ kullanılır (21 MB'lık CDM'i her
    açılışta kopyalamak anlamsız); hedef okunamaz olursa gerçek kopyaya
    düşülür. Returns the staged file path, or None on failure.
    """
    result = result if result is not None else resolve_cdm()
    if not result.found:
        return None

    staging = os.path.join(_home(), ".config", "gem_browser", "widevine")
    try:
        os.makedirs(staging, exist_ok=True)
        os.chmod(staging, 0o700)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return None

    target = os.path.join(staging, CDM_FILENAME)
    try:
        if os.path.islink(target) or os.path.exists(target):
            # Zaten doğru CDM'a bağlıysa hiçbir şey yapma.
            if os.path.islink(target):
                if os.path.realpath(target) == os.path.realpath(result.path):
                    result.staged_path = target
                    return target
            else:
                try:
                    os.unlink(target)
                except OSError:
                    log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
                    result.staged_path = target
                    return target
        os.symlink(result.path, target)
        result.staged_path = target
        return target
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        pass
    # Sembolik bağ kurulamadıysa gerçek kopyaya düş (21 MB, seyrek).
    try:
        import shutil
        tmp = target + ".tmp%d" % os.getpid()
        shutil.copyfile(result.path, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        result.staged_path = target
        return target
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return None


def resolve_and_stage(verbose: bool = False):
    """(sonuç, --widevine-path değeri) ikilisini döndürür."""
    result = resolve_cdm(verbose=verbose)
    if not result.found:
        return result, None
    staged = stage_cdm(result)
    if staged:
        result.flag_path = staged
        return result, staged
    # Yerleştirilemediyse yine de doğrudan yolu kullan — boşluk yoksa.
    if not any(ch.isspace() for ch in result.path):
        result.flag_path = result.path
        return result, result.path
    if verbose:
        sys.stderr.write("[gem-browser] CDM yerlestirilemedi ve yol bosluk iceriyor: %s\n"
                         % result.path)
    return result, None