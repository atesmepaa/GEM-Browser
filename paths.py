"""
Kullanıcıya özel, kalıcı ve izinleri kısıtlı config/veri dizini.

GEM_BROWSER_CONFIG_DIR ortam değişkeni set edilirse config/veri dizini
oraya taşınır. Bu, testlerin ve geliştirme denemelerinin GERÇEK kullanıcı
verisine (~/.config/gem_browser) asla dokunmaması içindir — 2026-09'da
testlerin gerçek dizine karşı koşup kullanıcı favorilerini/ayarlarını
silmesi sonucu bu geçiş eklendi. Testler şöyle çalıştırılmalıdır:
    GEM_BROWSER_CONFIG_DIR=$(mktemp -d) python3 ...

Bu modül ayrıca uygulamanın GÜNLÜK (log) dosyasını yönetir: `gem.log`
(+ `gem.log.1`, `gem.log.2`, …). Dosya adı, boyut tabanlı döndürme
(rotating) politikası ve `setup_logging()` burada yaşar; böylece günlük
herhangi bir modülden bağımsız, aynı dosyaya yazılır.
"""

import logging
import logging.handlers
import os

CONFIG_DIR = os.environ.get("GEM_BROWSER_CONFIG_DIR") or os.path.join(
    os.path.expanduser("~"), ".config", "gem_browser"
)

# ---------------------------------------------------------------------------
# Günlük (log) dosyası
# ---------------------------------------------------------------------------
# Neden burada: `paths.py` zaten "config dizininde ne var" sorusunun tek
# sahibi; log dosyası da config dizininde kalıcı bir dosyadır. Ayrı bir
# modüle koymak, log'un yazılamadığı durumda (config dizini salt-okunur)
# diğer modüllerin bu modülü içe aktaramamasına yol açardı.

LOG_FILENAME = "gem.log"
LOG_MAX_BYTES = 2 * 1024 * 1024      # tek dosya en fazla 2 MB
LOG_BACKUP_COUNT = 4                 # gem.log.1 … gem.log.4 tutulur
# Toplam ~10 MB. Daha fazlası artık "eskisi" demektir.

# Konsol (stderr) çıktısı varsayılan KAPALI: uygulama normalde masaüstünden
# başlatıldığı için stderr kimseye gitmez ve Qt'nin mesajlarıyla karışır.
# Hata ayıklarken GEM_LOG_CONSOLE=1 ile açılır.
_LOG_CONSOLE = os.environ.get("GEM_LOG_CONSOLE", "").lower() in ("1", "true", "on", "yes")

# GEM_LOG_LEVEL=DEBUG gibi bir değerle seviye düşürülebilir (varsayılan INFO).
_LOG_LEVEL_NAME = (os.environ.get("GEM_LOG_LEVEL") or "INFO").upper()
_LOG_LEVEL = getattr(logging, _LOG_LEVEL_NAME, logging.INFO)

LOG_FORMAT = "%(asctime)s [%(levelname)-7s] %(module)s:%(lineno)d %(funcName)s: %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"

# Bu modül kendi log kaynağını üretir; propagate=False ile "gem_browser"
# logger'ına tekrar bağlanmasın (aynı satır iki kez yazılmasın).
log = logging.getLogger("gem_browser")

_setup_done = False


def log_path(filename: str = LOG_FILENAME) -> str:
    """Günlük dosyasının tam yolu."""
    return config_path(filename)


def open_log_file(mode: str = "a"):
    """Günlük dosyasını açar (faulthandler için kullanılır).

    `faulthandler.enable(file=...)` C++ tarafı çökmelerinin izini (SIGSEGV,
    SIGABRT, …) Python istisna zincirinden BAĞIMSIZ olarak buraya yazar.
    Dosya 'a' (append) kipiyle açılır ki mevcut günlük silinmesin.

    Açılamazsa None döner; çağıran taraf bunu kritik saymamalı."""
    try:
        return open(log_path(), mode, encoding="utf-8", errors="backslashreplace")
    except OSError:
        return None


def cleanup_old_logs(max_total_bytes: int = LOG_MAX_BYTES * (LOG_BACKUP_COUNT + 2)) -> None:
    """Beklenmedik büyümüş eski günlükleri toplam boyut sınırına indirir.

    Normal döndürme RotatingFileHandler'ın işidir; bu, elle
    LOG_MAX_BYTES/LOG_BACKUP_COUNT değiştirilmiş eski kurulumlardan ya da
    `gem.log` elle şişirilmiş bir durumdan sonra çalışır."""
    try:
        entries = []
        for name in os.listdir(CONFIG_DIR):
            if not name.startswith(LOG_FILENAME):
                continue
            full = os.path.join(CONFIG_DIR, name)
            try:
                entries.append((os.path.getmtime(full), os.path.getsize(full), full))
            except OSError:
                continue
        entries.sort()                      # en eski en başta
        total = sum(size for _, size, _ in entries)
        for _, size, full in entries:
            if total <= max_total_bytes:
                break
            try:
                os.remove(full)
                total -= size
            except OSError:
                pass
    except OSError:
        pass


class _SecureRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Döndürme yaparken de 0600 izni koruyan dosya işleyicisi.

    Neden: log dosyası kullanıcının gezdiği sitelerin alan adlarını, PDF
    dosya yollarını ve hata bağlamlarını içerebilir. Düz
    RotatingFileHandler dosyayı umask'a göre 0644 açar ve `doRollover`
    ile oluşturduğu gem.log.1/.2/.3 kopyaları da 0644 kalır. Config dizini
    0700 olduğu için dışarıdan erişilemez ama uygulamanın geri kalanıyla
    tutarlı olması için (bkz. secure_chmod) günlük de 0600 olmalı."""

    def _open(self):
        stream = super()._open()
        secure_chmod(self.baseFilename, 0o600)
        return stream

    def doRollover(self):
        super().doRollover()
        base = os.path.abspath(self.baseFilename)
        d = os.path.dirname(base)
        name = os.path.basename(base)
        for i in range(1, self.backupCount + 1):
            candidate = os.path.join(d, "%s.%d" % (name, i))
            if os.path.exists(candidate):
                secure_chmod(candidate, 0o600)


def setup_logging() -> str:
    """Uygulama günlüğünü kur; dosya yolunu döner.

    Tekrar çağrılırsa etkisiz (idempotent) — handler'lar iki kez eklenmez.

    Loglama kurulumu ASLA uygulamayı düşüremez: dosya açılamazsa (salt
    okunur config dizini, disk dolu) yalnızca konsola uyarı basılır ve
    uygulama normal şekilde çalışmaya devam eder. Bu yüzden buradaki
    except blokları BİLEREK günlüğe yazmaz — kendi hatasını kendi
    yakalayamaz."""
    global _setup_done
    if _setup_done:
        return log_path()

    path = log_path()
    cleanup_old_logs()

    root = logging.getLogger("gem_browser")
    root.setLevel(_LOG_LEVEL)
    root.propagate = False
    if root.handlers:                     # başka bir yol zaten kurdu
        _setup_done = True
        return path

    fmt = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATEFMT)
    try:
        handler = _SecureRotatingFileHandler(
            path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8", errors="backslashreplace", delay=True)
    except (OSError, ValueError):
        handler = None
    if handler is not None:
        handler.setFormatter(fmt)
        root.addHandler(handler)

    if _LOG_CONSOLE:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)

    if handler is None and not _LOG_CONSOLE:
        # Dosya açılamadı, konsol da kapalı: kullanıcı en azından bir iz
        # görebilsin diye stderr'e tek seferlik uyarı.
        import sys
        print("GEM Browser: günlük dosyası açılamadı (%s). "
              "Ayrıntılı hata günlüğü tutulamıyor." % path, file=sys.stderr)

    _setup_done = True
    return path


def log_startup_banner() -> None:
    """Açılış kaydı: sürüm, platform ve günlük yolu.

    Aynı zamanda log dosyasını EAGER oluşturur (RotatingFileHandler
    delay=True ile ilk yazımda açar), böylece 0600 izni en başta verilmiş
    olur ve kullanıcı "günlük nerede?" sorusunun cevabını dosyanın
    kendisinden görür."""
    try:
        import platform
        import sys
        from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR
        log.info("GEM Browser baslatildi | Python %s | PyQt %s | Qt %s | %s | gunluk=%s",
                 sys.version.split()[0], PYQT_VERSION_STR, QT_VERSION_STR,
                 platform.platform(), log_path())
    except Exception:
        # Banner yazılamazsa uygulama yine açılmalı.
        pass
    secure_chmod(log_path(), 0o600)


def ensure_config_dir() -> str:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        os.chmod(CONFIG_DIR, 0o700)
    except Exception:
        pass
    return CONFIG_DIR


def secure_chmod(path: str, mode: int = 0o600) -> None:
    try:
        os.chmod(path, mode)
    except Exception:
        pass


def config_path(filename: str) -> str:
    ensure_config_dir()
    return os.path.join(CONFIG_DIR, filename)


def secure_open(path: str, mode: str = "wb"):
    """YENİ dosyayı 0600 izinle, O_EXCL | O_NOFOLLOW ile açar.

    Neden gerekli: düz `open(path, "wb")` üç açıdan zayıftır.
      1. İzin umask'a bırakılır → dosya 0644 olur. Uygulamanın PDF ve
         yeni sekme dosyaları kullanıcının hassas içeriğini (banka
         ekstresi, parola dolu sayfa) içerir.
      2. O_EXCL yok → yarışta/sembolik bağla değiştirilmiş bir isme
         yazılır ve sembolik bağ İZLENİR (başka bir kullanıcının ya da
         kökün dosyası ezilir).
      3. Yazma yarıda kalırsa dosya bozuk kalır.

    `atomic_write_text` tam dosya yazımları için zaten doğru; bu
    yardımcı, parça parça AKITILAN dosyalar (büyük PDF indirmesi) için
    aynı güvenliği sağlar.

    DİKKAT: O_EXCL yalnızca YENİ dosya oluşturur. Var olan bir dosyayı
    yeniden yazmak isteyen çağıran `secure_truncate_open`'ı kullanmalı
    (bkz. aşağıda).
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW      # sembolik bağı izleme
    fd = os.open(path, flags, 0o600)
    try:
        if "b" in mode:
            return os.fdopen(fd, "wb")
        return os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


def atomic_write_text(path: str, text: str):
    """Metni ÖNCE aynı dizindeki geçici dosyaya yazıp os.replace ile
    hedefe taşır. Yazım sırasında çökerse hedef dosya (eski geçerli
    içerikle) bozulmaz — aksi halde JSON bozulur ve ayarlar sessizce
    varsayılana dönerdi.

    İZİNLER: geçici dosya YAZMA BAŞLAMADAN 0600 ile oluşturulur. Önceden
    open(tmp,'w') ile açılıyordu (umask'a göre 0644) ve kısıtlamasız
    chmod, çağıranların write() SONRASINDA yapılıyordu; yazma süresince
    geçmiş/oturum dosyaları dünya-okunur durumdaydı ve süreç rename ile
    chmod arasında ölürse kalıcı olarak 0644 kalıyordu.
    os.open O_EXCL kullanılır: rastgele olmayan bir tmp adı (süreç
    numarasına dayanır) çalışma zamanında bir symlink ile değiştirilmişse
    takip edilmesin."""
    tmp = f"{path}.tmp{os.getpid()}"
    # O_EXCL: çalışma zamanında aynı adı önceden doldurulmuş bir sembolik
    # bağla değiştirilmesi takip EDİLMESİN. Çökmüş bir çalışmadan kalan
    # bayat tmp dosyası her kaydı fail ettirmemesi için dosya varsa bir kez
    # silinip yeniden denenir.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | 0o600
    try:
        fd = os.open(tmp, flags, 0o600)
    except FileExistsError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o600)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    # Dizin girdisini de kalıcılaştır: yeniden adlandırma meta veri
    # kopyası, yeniden adlandırmadan SONRA çökerse kaybolabilir.
    try:
        dir_fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass

