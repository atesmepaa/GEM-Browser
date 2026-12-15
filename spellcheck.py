"""Yazım denetimi sözlükleri (Türkçe + İngilizce).

QtWebEngine Chromium'un .bdic biçimini ister ve sözlükleri paketlemez.
Kullanıcı özelliği ilk açtığında Chromium'un resmi deposundan indirilir.
Sürüm commit ile, içerik SHA-256 ile SABİTTİR: sözlük, sayfa içeriğini
işleyen yerel (C++) kod tarafından okunur, doğrulanmamış dosya verilmez.
"""

import base64
import hashlib
import os
import ssl
import tempfile
import urllib.request

import certifi

from gem_browser.paths import config_path, log
from gem_browser.tor_vpn import urlopen_with_proxy

_ENV = "QTWEBENGINE_DICTIONARIES_PATH"
_SOURCE = ("https://chromium.googlesource.com/chromium/deps/hunspell_dictionaries/"
           "+/7829d0c2864eb4a17d3d28e09160621ed1f76728/%s?format=TEXT")
_DICTIONARIES = {
    "tr-TR": ("tr-TR-5-0.bdic",
              "7a3e172b0dedad1e5fb379783dc7fdb87c9d0421c687f10b218b026ade914b7d"),
    "en-US": ("en-US-10-2.bdic",
              "b0d80e6b6c5491879365e176ecbd98074602a663429bcfcfb0a5a8375c051f13"),
}


def dictionary_dir() -> str:
    return os.environ.get(_ENV) or config_path("dictionaries")


def prepare_environment() -> None:
    """QApplication'dan ÖNCE çağrılmalı (dağıtımın ayarına dokunmaz)."""
    os.environ.setdefault(_ENV, config_path("dictionaries"))
    try:
        # Chromium var olmayan klasörü listeden eler; sonradan inen sözlük
        # o zaman ancak yeniden başlatınca bulunurdu.
        os.makedirs(dictionary_dir(), mode=0o700, exist_ok=True)
    except OSError:
        log.exception("sözlük klasörü oluşturulamadı")


def _path(language: str) -> str:
    return os.path.join(dictionary_dir(), language + ".bdic")


def installed_languages() -> list:
    return [lang for lang in _DICTIONARIES if os.path.exists(_path(lang))]


def is_complete() -> bool:
    return len(installed_languages()) == len(_DICTIONARIES)


def download_missing() -> None:
    """Eksik sözlükleri indirir (arka plan iş parçacığında çağrılır)."""
    os.makedirs(dictionary_dir(), mode=0o700, exist_ok=True)
    ctx = ssl.create_default_context(cafile=certifi.where())
    for lang, (name, digest) in _DICTIONARIES.items():
        if os.path.exists(_path(lang)):
            continue
        req = urllib.request.Request(
            _SOURCE % name, headers={"User-Agent": "GEM-Browser-Dictionary"})
        with urlopen_with_proxy(req, timeout=60, context=ctx) as resp:
            data = base64.b64decode(resp.read(16 * 1024 * 1024))
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("%s sözlüğü doğrulanamadı" % lang)
        fd, tmp = tempfile.mkstemp(dir=dictionary_dir())
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, _path(lang))
        except BaseException:
            os.unlink(tmp)
            raise
