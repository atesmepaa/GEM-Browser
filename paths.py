"""
Kullanıcıya özel, kalıcı ve izinleri kısıtlı config/veri dizini.

GEM_BROWSER_CONFIG_DIR ortam değişkeni set edilirse config/veri dizini
oraya taşınır. Bu, testlerin ve geliştirme denemelerinin GERÇEK kullanıcı
verisine (~/.config/gem_browser) asla dokunmaması içindir — 2026-09'da
testlerin gerçek dizine karşı koşup kullanıcı favorilerini/ayarlarını
silmesi sonucu bu geçiş eklendi. Testler şöyle çalıştırılmalıdır:
    GEM_BROWSER_CONFIG_DIR=$(mktemp -d) python3 ...
"""

import os

CONFIG_DIR = os.environ.get("GEM_BROWSER_CONFIG_DIR") or os.path.join(
    os.path.expanduser("~"), ".config", "gem_browser"
)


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

