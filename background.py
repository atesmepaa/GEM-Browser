"""Kısa arka plan işleri: ağ çağrısı başka iş parçacığında, sonuç arayüzde.

Geri çağrılar HER ZAMAN arayüz iş parçacığında çalışır. Penceresi bu arada
kapanmış olabileceği için çağıran, geri çağrının içinde bunu denetlemelidir.
"""

import threading

from PyQt6.QtCore import QObject, Qt, pyqtSignal, pyqtSlot

from gem_browser.paths import log


class _Bridge(QObject):
    finished = pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        # Lambda değil QObject yuvası + kuyruklu bağlantı: aksi halde PyQt
        # geri çağrıyı işçi iş parçacığında çalıştırır.
        self.finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    @pyqtSlot(object, object)
    def _deliver(self, callback, value):
        try:
            callback(value)
        except RuntimeError:
            log.debug("arka plan sonucu teslim edilemedi (pencere kapanmış)", exc_info=True)


_bridge = _Bridge()


def run_async(work, on_ok, on_error) -> None:
    """work() arka planda; on_ok(sonuç) ya da on_error(istisna) arayüzde."""
    def runner():
        try:
            result, callback = work(), on_ok
        except Exception as exc:              # noqa: BLE001 - çağırana iletilir
            log.warning("arka plan işi başarısız: %s", exc)
            result, callback = exc, on_error
        try:
            _bridge.finished.emit(callback, result)
        except RuntimeError:
            pass                              # uygulama kapanıyor
    threading.Thread(target=runner, daemon=True).start()
