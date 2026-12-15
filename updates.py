"""Yeni sürüm denetimi (GitHub Releases).

Yalnız HABER VERİR; indirme/kurma yapmaz: paketler dağıtımın paket
yöneticisiyle kuruluyor, kendi kendini güncellemek onunla çakışırdı.
İstek sürüm numarası dahil hiçbir kullanıcı bilgisi taşımaz ve VPN açıksa
proxy üzerinden gider.
"""

import json
import re
import ssl
import time
import urllib.request

import certifi

from gem_browser.tor_vpn import urlopen_with_proxy
from gem_browser.version import APP_VERSION

REPO_URL = "https://github.com/atesmepaa/GEM-Browser"
API_URL = "https://api.github.com/repos/atesmepaa/GEM-Browser/releases/latest"
CHECK_INTERVAL_S = 24 * 3600


def parse_version(text: str) -> tuple:
    """"v1.0.3-2" -> (1, 0, 3). Sayı yoksa boş demet."""
    match = re.match(r"\s*v?(\d+(?:\.\d+)*)", text or "", re.IGNORECASE)
    if not match:
        return ()
    parts = [int(p) for p in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:    # 1.1 == 1.1.0
        parts.pop()
    return tuple(parts)


def is_newer(candidate: str, current: str = APP_VERSION) -> bool:
    return parse_version(candidate) > parse_version(current)


def now() -> float:
    return time.time()


def is_due(last_check: float) -> bool:
    # abs: saat geri alınmışsa denetim sonsuza dek durmasın.
    return abs(now() - last_check) >= CHECK_INTERVAL_S


def fetch_latest() -> dict:
    """{"version", "url"}; ağ/ayrıştırma hatasında istisna fırlatır."""
    req = urllib.request.Request(API_URL, headers={
        "User-Agent": "GEM-Browser-Update-Checker",
        "Accept": "application/vnd.github+json",
    })
    ctx = ssl.create_default_context(cafile=certifi.where())
    with urlopen_with_proxy(req, timeout=20, context=ctx) as resp:
        data = json.loads(resp.read(1024 * 1024).decode("utf-8"))
    version = str(data.get("tag_name") or "")
    if not parse_version(version):
        raise ValueError("sürüm etiketi okunamadı: %r" % version)
    url = str(data.get("html_url") or "")
    if not url.startswith(REPO_URL + "/"):
        url = REPO_URL + "/releases"
    return {"version": version.lstrip("vV"), "url": url}
