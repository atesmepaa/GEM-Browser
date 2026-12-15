"""
Uygulama geneli proxy'yi (VPN) SIZINTISIZ değiştirir.

SORUN: QtWebEngine, QNetworkProxy.setApplicationProxy() değişikliğini hemen
öğrenmez. Chromium yapılandırmayı bir istek geldiğinde tembelce yoklar ve yanıt
o isteğe yetişmez; değişiklikten sonraki İLK istek hâlâ ESKİ proxy ile çıkar.
Ölçüldü: VPN açıldıktan sonra açılan ilk sayfa gerçek IP ile yükleniyordu.

ÇÖZÜM: değişiklikten sonra her profilde, ağa çıkmayan (127.0.0.1, dinleyen
yok) iki yoklama isteği yapılır. İlki Chromium'a yapılandırmayı yeniden okutur,
ikincisi bunun yerleştiğini garanti eder. Bu arada gerçek web istekleri
AdblockInterceptor tarafından engellenir (bkz. should_block); bitince `settled`
yayınlanır ve pencereler engellenen sayfaları yeniden dener.
"""

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkProxy
from PyQt6.QtWebEngineCore import QWebEnginePage

_SYNC_URL = "http://127.0.0.1:65535/gem-proxy-sync"
_SYNC_ROUNDS = 2
_SYNC_TIMEOUT_MS = 3000
_WEB_SCHEMES = ("http", "https", "ws", "wss")
_SOCKS5 = QNetworkProxy.ProxyType.Socks5Proxy


def _key(proxy: QNetworkProxy):
    if proxy.type() != _SOCKS5:
        return None
    return proxy.hostName(), proxy.port()


# Dinleyeni olmayan ayrıcalıklı port: istekler anında başarısız olur, sıradan
# bir süreç orada dinleyip trafiği yakalayamaz.
_BLOCK = ("127.0.0.1", 1)


def vpn_proxy_active() -> bool:
    """Uygulama trafiği şu an proxy'ye (VPN ya da engelleme) mi gidiyor?"""
    return _key(QNetworkProxy.applicationProxy()) is not None


class ProxyGuard(QObject):
    # Yeni proxy tüm profillerde etkin; engellenen sayfalar denenebilir.
    settled = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._generation = 0
        self._pages = {}          # yoklama sayfası -> profil (referans tutar)

    @property
    def is_blocking(self) -> bool:
        return _key(QNetworkProxy.applicationProxy()) == _BLOCK

    def block(self, profiles) -> None:
        """VPN istendi ama hazır değil: tüm trafiği durdur."""
        self.use_socks5(*_BLOCK, profiles)

    def use_socks5(self, host: str, port: int, profiles) -> None:
        self._apply(QNetworkProxy(_SOCKS5, host, port), profiles)

    def use_direct(self, profiles) -> None:
        self._apply(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy), profiles)

    def should_block(self, url: QUrl) -> bool:
        """Geçiş sürerken gerçek web istekleri çıkmasın."""
        return (bool(self._pages) and url.scheme().lower() in _WEB_SCHEMES
                and not url.toString().startswith(_SYNC_URL))

    def _apply(self, proxy: QNetworkProxy, profiles) -> None:
        if _key(proxy) == _key(QNetworkProxy.applicationProxy()):
            return
        QNetworkProxy.setApplicationProxy(proxy)
        self._generation += 1
        old, self._pages = self._pages, {}
        for profile in {id(p): p for p in profiles}.values():
            page = QWebEnginePage(profile)
            self._pages[page] = profile
            self._start_round(page, self._generation, 1)
        for page in old:
            page.deleteLater()

    def _start_round(self, page, generation: int, number: int) -> None:
        fired = []

        def finish(advance: bool):
            if fired or generation != self._generation or page not in self._pages:
                return
            fired.append(True)
            page.loadFinished.disconnect(on_finished)
            # Sinyal yuvası içinden yeni yükleme başlatmak Qt'yi düşürebiliyor.
            # Zaman aşımında tur TEKRARLANIR: emin olmadan trafik açılmaz.
            QTimer.singleShot(0, lambda: self._next(
                page, generation, number + 1 if advance else number))

        def on_finished(_ok):
            finish(True)

        page.loadFinished.connect(on_finished)
        QTimer.singleShot(_SYNC_TIMEOUT_MS, lambda: finish(False))
        page.load(QUrl("%s?%d-%d" % (_SYNC_URL, generation, number)))

    def _next(self, page, generation: int, number: int) -> None:
        if generation != self._generation or page not in self._pages:
            return
        if number <= _SYNC_ROUNDS:
            self._start_round(page, generation, number)
            return
        del self._pages[page]
        page.deleteLater()
        if not self._pages:
            self.settled.emit()

    def forget_profile(self, profile) -> None:
        """Profil yok edilmeden önce yoklama sayfasını bırak."""
        for page in [p for p, owner in self._pages.items() if owner is profile]:
            del self._pages[page]
            page.deleteLater()


guard = ProxyGuard()
