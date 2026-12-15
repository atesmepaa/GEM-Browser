from urllib.parse import urlparse
from PyQt6.QtWebEngineCore import QWebEngineUrlRequestInterceptor

from gem_browser.paths import log  # noqa: E402
from gem_browser.proxy_guard import guard as proxy_guard  # noqa: E402


class AdblockInterceptor(QWebEngineUrlRequestInterceptor):
    """
    Domain tabanlı reklam/izleyici engelleyici + gizlilik başlıkları.

    Asıl kural kaynağı `filter_lists.py` üzerinden indirilip önbelleğe
    alınan harici bir liste (StevenBlack/hosts — on binlerce domain).
    Aşağıdaki FALLBACK_DOMAINS ise yalnızca ilk açılışta/internet yokken,
    dış liste henüz hiç indirilememişse devreye giren küçük bir güvenlik
    ağıdır; `set_domains()` çağrıldığında (indirilen liste yüklendiğinde)
    onunla birleştirilir.

    Performans notu: engelleme kümesi on binlerce girdi içerebileceğinden,
    her istekte tüm kümede "endswith" ile gezmek (eski yaklaşım) O(n) olup
    her ağ isteğinde gözle görülür bir gecikmeye yol açar. Bunun yerine
    istek host'unun üst domain'leri tek tek (O(derinlik), tipik olarak 2-4
    adım) kümede aranır — bu O(1) küme üyelik testleriyle çalışır.

    GİZLİLİK BAŞLIKLARI
    -------------------
    Aynı katman (interceptor) isteğe `Sec-GPC: 1` ve `DNT: 1` ekleyebilir.
    İki nedenle burada:
      * Chromium'un bu başlıkları "gizlilik sinyali" olarak okur; sunucu
        davranışını değiştirir (kişiselleştirilmiş reklam azalır).
      * Adblock bayrağı KAPALI olsa bile header eklenmelidir — bu yüzden
        iki özellik BİRBİRİNDEN BAĞIMSIZ bayraklardır. (Eskiden
        `if not self.enabled: return` bloğu her şeyi kesiyordu.)
    """

    FALLBACK_DOMAINS = {
        "doubleclick.net", "googlesyndication.com", "googleadservices.com",
        "google-analytics.com", "googletagmanager.com", "adnxs.com",
        "adsrvr.org", "adroll.com", "criteo.com", "criteo.net",
        "outbrain.com", "taboola.com", "pubmatic.com", "rubiconproject.com",
        "openx.net", "smartadserver.com", "media.net", "advertising.com",
        "amazon-adsystem.com", "scorecardresearch.com", "quantserve.com",
        "hotjar.com", "mixpanel.com", "segment.io", "amplitude.com",
        "connect.facebook.net", "adsafeprotected.com", "doubleverify.com",
        "moatads.com", "adjust.com", "appsflyer.com", "branch.io",
        "yieldmo.com", "casalemedia.com", "sovrn.com",
    }

    # Gönderilen başlıklar. TÜM http/https isteklerine eklenir: sunucu
    # tarafındaki kararlılık için üst düzey sayfa + alt kaynak ayrımı
    # yapılmaz (Chromium'un kendi "Global Privacy Control" davranışı da
    # alt kaynaklarda göndermez ama eklemek zararsızdır).
    _PRIVACY_HEADERS = ((b"Sec-GPC", b"1"), (b"DNT", b"1"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.block_domains = set(self.FALLBACK_DOMAINS)
        # Interceptor HER ZAMAN takılı kalır (window.py); reklam engelleme
        # kapalıyken yalnızca bu bayrak kapatılır.
        self.enabled = True
        # Gizlilik başlıkları — reklam engellemeden bağımsız.
        self.privacy_headers = False
        # Reklam engellemenin kapalı olduğu siteler (alt alan adları dahil).
        self.exceptions = frozenset()

    def set_exceptions(self, hosts) -> None:
        self.exceptions = frozenset(hosts)

    def exception_for(self, host: str):
        """host'u kapsayan istisna kaydı ("m.ornek.com" -> "ornek.com")."""
        parts = host.split(".")
        for i in range(len(parts)):
            candidate = ".".join(parts[i:])
            if candidate in self.exceptions:
                return candidate
        return None

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)

    def set_privacy_headers(self, enabled: bool):
        self.privacy_headers = bool(enabled)

    def set_domains(self, domains) -> None:
        """
        Aktif engelleme kümesini değiştirir. `filter_lists.update_blocklist()`
        ile indirilen büyük listeyle, güvenlik ağı olarak her zaman
        FALLBACK_DOMAINS birleştirilir.
        """
        self.block_domains = set(domains) | self.FALLBACK_DOMAINS

    @staticmethod
    def _extract_host(url: str) -> str:
        try:
            host = urlparse(url).netloc.lower()
            return host.split(":")[0] if host else ""
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return ""

    def _is_blocked(self, host: str) -> bool:
        block_domains = self.block_domains
        parts = host.split(".")
        # "a.b.tracker.com" -> sırasıyla "a.b.tracker.com", "b.tracker.com",
        # "tracker.com", "com" denenir; her adım O(1) küme üyelik testi.
        for i in range(len(parts) - 1):
            candidate = ".".join(parts[i:])
            if candidate in block_domains:
                return True
        return False

    def interceptRequest(self, info):
        # VPN geçişi sürüyor: istek eski bağlantıyla çıkıp gerçek IP'yi
        # sızdırabilir (bkz. proxy_guard). Reklam engellemeden BAĞIMSIZ.
        if proxy_guard.should_block(info.requestUrl()):
            info.block(True)
            return
        url = info.requestUrl().toString()
        # Gizlilik başlıkları AD engellemesinden bağımsız: reklam engelleme
        # kapalı olsa da eklenir. Yalnızca http/https — gem:// ve file://
        # isteklerinde başlık eklemenin anlamı yok (ve yerel dosya
        # isteklerini bozma riski var).
        if self.privacy_headers:
            lowered = url.lower()
            if lowered.startswith("http://") or lowered.startswith("https://"):
                for name, value in self._PRIVACY_HEADERS:
                    try:
                        info.setHttpHeader(name, value)
                    except Exception:
                        # Qt sürümü setHttpHeader'ı bilmiyorsa geç: istek
                        # engellenmemeli, sadece başlık eksik kalır.
                        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                        pass
        if not self.enabled:
            return
        if self.exceptions and self.exception_for(info.firstPartyUrl().host().lower()):
            return
        host = self._extract_host(url)
        if not host:
            return
        if self._is_blocked(host):
            info.block(True)