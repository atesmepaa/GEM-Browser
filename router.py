from PyQt6.QtCore import QUrl
import os
import re
import urllib.parse

# localhost ve özel ağ IP'leri: tarayıcı bunları arama sorgusuna çevirmemeli
_LOCAL_RE = re.compile(r"^localhost(:\d+)?(/.*)?$", re.IGNORECASE)
_IPV4_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(:\d+)?(/.*)?$")
_IPV6_LOCAL_RE = re.compile(r"^\[::1\](:\d+)?(/.*)?$", re.IGNORECASE)

# Noktasal ama EKSİK oktetli girdi: "12.5", "1.2", "192.168.1".
# Dört oketli adres (_IPV4_RE) geçerli; 1–3 oketli olanlar DEĞİLDİR.
#
# Neden önemli: QUrl, "https://12.5" gibi bir adresi eski IPv4 kısaltma
# kuralıyla "12.0.0.5" olarak YENİDEN YAZAR. Yani sürüm numarası
# ("12.5", "3.4.5", "2.0") aratmak isteyen kullanıcı sessizce tamamen
# farklı bir IP adresine gönderiliyordu. Chrome da "1.2" gibi girdileri
# arama sayılıyor; yalnızca tam dört oketli adres gezinilir.
_SHORTHAND_IPV4_RE = re.compile(
    r"^\d{1,3}(?:\.\d{1,3}){1,2}(?::\d+)?(?:/.*)?$")


def _is_ipv4_shorthand(text: str) -> bool:
    """Noktasal ama eksik oktetli (IPv4 kısaltması) girdi mi?

    "localhost", "192.168.1.5", "github.com", "v1.2" False döner.
    """
    return bool(_SHORTHAND_IPV4_RE.match(text))


def _strip_scheme(text: str) -> str:
    """"http://host/yol" -> "host/yol" (https_only kararı için)."""
    for scheme in ("http://", "https://"):
        if text.lower().startswith(scheme):
            return text[len(scheme):]
    return text


def _is_local_or_private_target(text: str) -> bool:
    if _LOCAL_RE.match(text) or _IPV6_LOCAL_RE.match(text):
        return True
    m = _IPV4_RE.match(text)
    if m:
        octets = [int(m.group(i)) for i in range(1, 5)]
        if all(0 <= o <= 255 for o in octets):
            first = octets[0]
            # 127/8 loopback, 10/8, 172.16/12, 192.168/16, 169.254/16
            if first == 127 or first == 10 or (first == 192 and octets[1] == 168) \
               or (first == 172 and 16 <= octets[1] <= 31) \
               or (first == 169 and octets[1] == 254):
                return True
    return False

# Yerleşik arama motorları: anahtar -> (görünen ad, ?q= eklenmiş URL öneki).
# "custom" burada YOK: kullanıcı Ayarlar'dan kendi URL'ini girer (bkz.
# build_search_url).
SEARCH_ENGINES = {
    "brave": ("Brave Search", "https://search.brave.com/search?q="),
    "duckduckgo": ("DuckDuckGo", "https://duckduckgo.com/?q="),
    "startpage": ("Startpage", "https://www.startpage.com/sp/search?query="),
    "google": ("Google", "https://www.google.com/search?q="),
}


def search_engine_label(engine: str, lang: str = "tr") -> str:
    """Motor anahtarının kullanıcıya görünen adı."""
    if engine == "custom":
        return "Özel Arama" if lang == "tr" else "Custom Search"
    return SEARCH_ENGINES.get(engine, SEARCH_ENGINES["brave"])[0]


def build_search_url(query: str, engine: str = "brave", custom_url: str = "") -> str:
    """Verilen sorguyu seçili arama motorunun URL'ine dönüştürür.

    Özel motorda custom_url "{q}" yer tutucusu içerebilir (ör.
    "https://site.arama/?q={q}"); içermiyorsa URL sonuna sorgu eklenir.
    """
    encoded = urllib.parse.quote_plus(query)
    if engine == "custom":
        base = (custom_url or "").strip()
        if not base:
            return SEARCH_ENGINES["brave"][1] + encoded
        if "{q}" in base:
            return base.replace("{q}", encoded)
        return base + encoded
    prefix = SEARCH_ENGINES.get(engine, SEARCH_ENGINES["brave"])[1]
    return prefix + encoded


def resolve_url(input_text: str, engine: str = "brave", custom_url: str = "",
                https_only: bool = False) -> QUrl:
    """
    Kullanıcının girdiği metni analiz edip geçerli bir QUrl nesnesine dönüştürür.
    - Eğer '://' içeriyorsa doğrudan URL olarak kabul eder (javascript:/
      data:/vbscript: gibi betik şemaları güvenlik nedeniyle reddedilir).
    - Boşluk içermiyor ve '.' barındırıyorsa başına 'https://' ekler.
    - Aksi takdirde seçili arama motorunun sorgusuna dönüştürür.

    https_only=True (gem://settings > "HTTPS önceliği"): şemalı bir http://
    girdisi doğrudan https:// olarak açılır. Yerel/yönetilen adresler
    (localhost, özel ağ IP'leri, dosya yolları) DOKUNULMAZ — bkz.
    _is_local_or_private_target.
    """
    text = input_text.strip()
    if not text:
        return QUrl("")

    lowered = text.lower()
    # Güvenlik: adres çubuğundan betik şemalarıyla gezinme, sayfada
    # rastgele JS çalıştırma kapısıdır (self-XSS). Kontrol "://" kontrolünden
    # ÖNCE yapılır — "javascript:alert(1)" biçiminde şema "://" içermez.
    if lowered.startswith(("javascript:", "data:", "vbscript:")):
        return QUrl("")

    if "://" in text:
        if https_only and lowered.startswith("http://"):
            if not _is_local_or_private_target(_strip_scheme(text)):
                return QUrl("https://" + text[len("http://"):])
        return QUrl(text)

    # Yerel dosya yolu? Dosya yöneticisinden/başka uygulamadan
    # "/home/kullanici/belge.pdf" biçiminde gelen yollar ve adres çubuğuna
    # yazılan mevcut yollar (veya ~/ ile başlayanlar) file:// olarak
    # açılır — eskiden bu girdiler "https:///home/..." diye bozuk bir
    # https adresine dönüşüyordu ve hiçbir şey açılmıyordu. Yalnızca
    # GERÇEKTEN var olan yollar sayfa sayılır; aksi halde "example.com"
    # gibi bir adres yanlışlıkla yol sanılamaz.
    if text.startswith("/") or text.startswith("~"):
        expanded = os.path.expanduser(text)
        if os.path.exists(expanded):
            return QUrl.fromLocalFile(os.path.abspath(expanded))

    # localhost ve özel ağ IP'leri (+port): http:// olarak aç — bunlar
    # arama sorgusuna çevrilirse veya https:// zorlanırsa yerel
    # geliştirme sunucuları (localhost:3000, 192.168.1.1:8080) açılmaz.
    if _is_local_or_private_target(text):
        return QUrl(f"http://{text}")

    # Noktasal ama eksik oktetli girdi ("12.5", "3.4.5"): QUrl bunu IPv4
    # kısaltmasıyla bozuk bir adrese çevirirdi ("12.5" -> "12.0.0.5").
    # Kullanıcı büyük olasılıkla sürüm/versiyon aramak istiyor; Chrome da
    # öyle davranıyor. Tam dört oketli adresler yukarıda zaten ele alındı.
    if _is_ipv4_shorthand(text):
        return QUrl(build_search_url(text, engine, custom_url))

    if " " not in text and "." in text:
        return QUrl(f"https://{text}")

    return QUrl(build_search_url(text, engine, custom_url))
