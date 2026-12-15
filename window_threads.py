"""Pencere arka plan İŞ PARÇACIKLARI (worker threads).

window.py'den AYRILDI. İkisi de MainWindow'a hiçbir referans taşımaz; yalnız
sinyal yayar ve dışarıdan verilen bir çağrılabilir (stop) sunar. Bu yüzden
ayrı dosyada yaşayabilirler.
"""

from PyQt6.QtCore import QThread, pyqtSignal

from gem_browser import filter_lists, pdf_viewer
from gem_browser.paths import log


class BlocklistUpdateThread(QThread):
    finished_ok = pyqtSignal(int)
    finished_err = pyqtSignal(str)
    def run(self):
        try:
            self.finished_ok.emit(filter_lists.update_blocklist())
        except filter_lists.BlocklistUpdateInProgress:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            self.finished_err.emit("__IN_PROGRESS__")
        except Exception as e:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            self.finished_err.emit(str(e))

    def stop(self, timeout_ms: int = 3000) -> bool:
        """Thread'i durdur ve QThread nesnesinin yok edilmesini güvenli kıl.

        Bu thread pencereye PARENT'lıdır; pencere kapanırken hâlâ
        çalışıyorsa Qt "QThread: Destroyed while thread is still
        running" uyarısı verip süreci düşürür. Sinyal koparmak thread'i
        DURDURMAZ — bu yüzden burada her zaman wait() gerekiyor (eskiden
        yalnızca son pencere kapanırken bekleniyordu; başka bir pencere
        açıkken kapatılan pencere bu yüzden çökebiliyordu)."""
        for sig in ("finished_ok", "finished_err"):
            try:
                getattr(self, sig).disconnect()
            except (TypeError, RuntimeError):
                log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        self.requestInterruption()
        if self.wait(timeout_ms):
            return True
        # Sunucu yanıt vermiyorsa son çare: zorla durdur. Bu akış tamamen
        # arka plan bir iş (reklam listesi) — yarım kalan güncelleme bir sonraki
        # açılışta tekrar denenir, kayıp veri yok.
        self.terminate()
        self.wait(500)
        return not self.isRunning()

class PdfFetchThread(QThread):
    """Uzak PDF'i Qt tarafında (CORS'suz) sessizce indirip yerel kopyanın
    yolunu bildirir; görüntüleyici file:// üzerinden açar.

    İptal: requestInterruption() çağrılırsa indirme bir sonraki 1 MB'lık
    parçada kendiliğinden bırakılır (terminate() GEREKMEZ). Pencere
    kapanırken thread'in QThread nesnesi pencerenin parçası olarak yok
    edildiği için, hâlâ çalışan bir thread "QThread: Destroyed while
    thread is still running" uyarısıyla süreci düşürürdü (abort)."""
    done_ok = pyqtSignal(str, str)  # kaynak url, yerel yol
    done_err = pyqtSignal(str, str)  # kaynak url, hata

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self._url = url

    def run(self):
        try:
            path = pdf_viewer.fetch_pdf_to_temp(
                self._url, cancel_check=self.isInterruptionRequested)
        except pdf_viewer.PdfFetchInterrupted:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return  # iptal: kullanıcıya hata gösterme, sinyal de yayınlama
        except Exception as exc:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            self.done_err.emit(self._url, str(exc))
            return
        # İptal tam indirme sırasında geldiyse sonucu kullanıcıya gösterme.
        if not self.isInterruptionRequested():
            self.done_ok.emit(self._url, path)

    def stop(self, timeout_ms: int = 1500) -> bool:
        """Thread'i güvenle durdur; QThread yok edilmeden ÖNCE çağrılmalı.

        Sinyallerden kopar, kesilme ister ve bekler. Zaman aşımına
        uğrarsa (ör. soket recv'de takılı kalmış bir sunucu) terminate()
        ile son çare olarak zorlar — aksi halde pencerenin yok edilmesi
        abort'a yol açar. True: thread durdu, nesne güvenle yok edilebilir.
        """
        for sig in ("done_ok", "done_err"):
            try:
                getattr(self, sig).disconnect()
            except (TypeError, RuntimeError):
                log.debug("RuntimeError, TypeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass
        self.requestInterruption()
        if self.wait(timeout_ms):
            return True
        self.terminate()
        self.wait(500)
        return not self.isRunning()
