import os
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import ssl
import urllib.request
from urllib.parse import unquote, urlparse

import certifi
from PyQt6.QtCore import QObject, Qt, pyqtSignal, QUrl, QThread, QTimer
from PyQt6.QtWidgets import QFileDialog, QProgressBar
from PyQt6.QtWebEngineCore import QWebEngineDownloadRequest

from gem_browser.i18n import t as _t  # noqa: E402
from gem_browser.paths import config_path, secure_chmod, log
from gem_browser.modern_popup import (
    show_modern_confirm, show_modern_info, OverlayPopup,
    _popup_theme, _popup_accent,
)
from gem_browser.tor_vpn import urlopen_with_proxy

HISTORY_FILE = config_path("gem_downloads.json")

# Python tarafından çekilen kaynaklar (bağlam menüsü) için üst sınır.
URL_FETCH_MAX = 25 * 1024 * 1024
URL_FETCH_TIMEOUT = 30
_URL_DOWNLOAD_ID = -1  # Qt'nin indirme kimlikleriyle çakışmayan sayaç

# Parent'ı yok edilmiş ama hâlâ çalışan _UrlFetchThread örnekleri.
# QThread bir QObject'tir; parent'ı yok edilirken o da yok edilir ve
# çalışıyorsa Qt "QThread: Destroyed while thread is still running"
# qFatal'ıyla süreci SERBEST BIRAKIR (bkz. DownloadManager.shutdown).
_DETACHED_URL_THREADS = set()


def _forget_detached_url_thread(thread):
    _DETACHED_URL_THREADS.discard(thread)
    safe_delete_thread(thread)


class DownloadCancelled(Exception):
    """Kullanıcı "İptal" dedi (bilinçli eylem; hata değil)."""
    pass


def guess_mime(name: str, data: bytes = b"") -> str:
    """Dosya adı ve/veya baytlardan MIME türü tahmini."""
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    by_ext = {
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "gif": "image/gif", "webp": "image/webp", "avif": "image/avif",
        "svg": "image/svg+xml", "bmp": "image/bmp", "ico": "image/x-icon",
        "pdf": "application/pdf", "zip": "application/zip",
        "txt": "text/plain", "json": "application/json",
        "css": "text/css", "js": "text/javascript", "html": "text/html",
    }
    if ext in by_ext:
        return by_ext[ext]
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"%PDF":
        return "application/pdf"
    return "application/octet-stream"


def suggest_name(url: str, mime: str) -> str:
    """URL'den anlamlı bir dosya adı üretir."""
    try:
        path = urlparse(url).path
        name = os.path.basename(unquote(path)) or ""
        name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip()
        if not name or name in (".", ".."):
            ext = (mime or "").split("/")[-1].split("+")[0] or "bin"
            name = "gorsel.%s" % ext
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        name = "gorsel"
    return name[:120] or "gorsel"


def fetch_url_bytes(url: str, referer: str = "", max_bytes: int = URL_FETCH_MAX,
                    cancel_check=None, on_progress=None, timeout: int = URL_FETCH_TIMEOUT,
                    on_response=None):
    """URL'nin baytlarını (dosya veya ağ) indirir; (bayt, mime) döner.

    Neden Python tarafı: Chromium'un CORS'u ağdan doğrudan okumayı
    engelliyor (pdf_viewer.fetch_pdf_to_temp ile aynı gerekçe) ve bu
    QtWebEngine kurulumunda bağlam menüsü verisi PyQt'ye gelmediği için
    standart kopyalama/indirme yolları da kullanılamıyor.

    cancel_check: çağrıldığında True dönerse DownloadCancelled yükseltilir.
    on_progress: (alınan bayt, toplam bayt) geri çağrımı.
    timeout: saniye. Varsayılan URL_FETCH_TIMEOUT; favicon gibi "çabuk
        vazgeç" isteyen çağıranlar daha kısa bir değer verir.
    on_response: açılan yanıt nesnesi. İptal, bloklanmış read()'ı
        kırmak için bu nesne.close() çağırır."""
    q = QUrl(url)
    scheme = (q.scheme() or "").lower()
    if cancel_check and cancel_check():
        raise DownloadCancelled()
    if scheme == "file":
        local = q.toLocalFile()
        if not local or not os.path.exists(local):
            raise OSError("dosya bulunamadı")
        size = os.path.getsize(local)
        if size > max_bytes:
            raise OSError("dosya çok büyük")
        with open(local, "rb") as f:
            data = f.read()
        if on_progress:
            on_progress(len(data), len(data))
        return data, guess_mime(local, data)
    if scheme not in ("http", "https"):
        raise OSError("desteklenmeyen adres: %s" % (scheme or "boş"))

    headers = {
        # Bazı sunucular bot trafiğini reddeder; tarayıcıyla aynı UA ve
        # sayfanın adresi Referer olarak gönderilir (hotlink koruması).
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) GEM-Browser/1.0",
        "Accept": "*/*",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    ctx = ssl.create_default_context(cafile=certifi.where())
    parts = []
    got = 0
    with urlopen_with_proxy(req, timeout=timeout, context=ctx) as resp:
        if on_response:
            on_response(resp)
        try:
            total = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            total = 0
        mime = (resp.headers.get_content_type() or "").lower()
        while True:
            if cancel_check and cancel_check():
                raise DownloadCancelled()
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            got += len(chunk)
            if got > max_bytes:
                raise OSError("kaynak çok büyük")
            parts.append(chunk)
            if on_progress:
                on_progress(got, total)
    data = b"".join(parts)
    if not data:
        raise OSError("boş yanıt")
    return data, (mime or guess_mime(url, data))


class DownloadPopup(OverlayPopup):
    """
    Sağ üst köşede beliren, kapatılsa bile indirmeyi durdurmayan küçük
    indirme bildirimi. Kartı kapatmak (X) yalnızca gizler; indirme
    yalnızca "İptal" butonuna basılınca durur.
    Duraklat/Devam butonu pause_toggled sinyali verir; karar manager'da.
    """

    pause_toggled = pyqtSignal()

    def __init__(self, file_name, lang="tr", parent=None):
        self.lang = lang
        self._paused = False

        starting = _t("downloads.starting", lang)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setFixedHeight(8)

        super().__init__(
            parent,
            file_name,
            starting,
            [(_t("downloads.pause", lang), "pause"),
             (_t("downloads.cancel", lang), "cancel")],
            icon_glyph="⬇️",
            theme=_popup_theme(parent),
            accent=_popup_accent(parent),
            placement="top_right",
            extra_widget=bar,
            close_behavior="hide",
            focusable=False,
            role_keeps_open={"pause", "cancel"},
        )
        self.label = self.card.message_label
        self.bar = bar
        self.pause_btn = self.card.button_for_role("pause")
        self.cancel_btn = self.card.button_for_role("cancel")
        self.pause_btn.clicked.connect(self.pause_toggled.emit)

    def set_status_text(self, text):
        self.label.setText(text)
        self.refresh_layout()

    def set_paused(self, paused: bool):
        self._paused = bool(paused)
        if self.lang == "tr":
            self.pause_btn.setText("Devam Et" if self._paused else "Duraklat")
        else:
            self.pause_btn.setText("Resume" if self._paused else "Pause")

    def finish_and_close(self):
        self._dispose()


def _finish_popup(popup):
    if popup is None:
        return
    try:
        popup.finish_and_close()
    except RuntimeError:
        log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)


def safe_delete_thread(thread):
    """QThread nesnesini, GERÇEKTEN sonlandıktan sonra yok eder.

    NEDEN: `finished` sinyali run() döndükten SONRA ama thread hâlâ tam
    olarak sonlanmadan yayınlanır. `finished` işleyicisinden doğrudan
    deleteLater() çağırmak Qt'nin "QThread: Destroyed while thread is still
    running" qFatal'ına, yani uygulamanın ÇÖKMESİNE yol açıyor (ölçüldü:
    qFatal, QCoreApplication::sendPostedEvents içinden geliyordu).
    Bu yüzden isRunning() false olana kadar bekleniyor."""
    if thread is None:
        return
    try:
        if thread.isRunning():
            QTimer.singleShot(100, lambda: safe_delete_thread(thread))
            return
    except RuntimeError:
        log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
        return  # zaten yok edilmiş
    thread.deleteLater()


class _UrlFetchThread(QThread):
    """start_url_download() için ağdan/diskten bayt çeken thread."""

    progress_changed = pyqtSignal(int, int)
    done_ok = pyqtSignal(bytes)
    done_fail = pyqtSignal(str)
    done_cancel = pyqtSignal()

    def __init__(self, url, referer, state, parent=None):
        super().__init__(parent)
        self._url = url
        self._referer = referer
        self._state = state
        self._resp_lock = threading.Lock()
        self._resp = None
        self._sock = None

    def _set_resp(self, resp):
        """Açılan yanıtı (ve ARDINDAKİ ham soketi) sakla.

        Neden ham soket: HTTPResponse.close() -> fp.close() ->
        BufferedReader.close() iç kilidi ALMALI; o kilit, işçi
        thread'i recv() içinde BLOKLANMIŞKEN tutuluyor. Yani close()
        GUI thread'inde çağrılırsa soket zaman aşımı (30 sn) kadar
        BEKLER — ölçüldü: 29 sn. Yani close() ile iptal etmek, iptali
        hızlandırmak yerine arayüzü DONDURUYORDU.

        Bunun yerine sock.shutdown() kullanılır: bloklamaz ve diğer
        uçtaki recv()'i anında uyandırır."""
        with self._resp_lock:
            self._resp = resp
            try:
                self._sock = resp.fp.raw._sock
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                self._sock = None

    def request_stop(self):
        """GUI (ana) thread'inden çağrılır: iptal işaretini koy ve, eğer
        bir yanıt açıldıysa SOKETİ KAPAT.

        Neden soket: fetch_url_bytes parça parça okur ve 'resp.read()'
        veri gelene kadar BLOKLANIR; iptal yalnız chunk sınırlarında
        ölçüldüğü için takılı bir sunucuda en kötü 'timeout' saniye
        (30 sn) bekleniyordu. shutdown() bu bekleme anında sona erer.

        DİKKAT: resp.close() BURADA KULLANILMAZ; yukarıda anlatıldığı gibi
        GUI thread'ini bloklar."""
        self._state["cancelled"] = True
        with self._resp_lock:
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                log.exception("AttributeError, OSError — beklenmeyen hata (sessizce yutuldu)")
                pass

    def run(self):
        try:
            data, _mime = fetch_url_bytes(
                self._url, self._referer,
                cancel_check=lambda: bool(self._state.get("cancelled")),
                on_progress=lambda got, total: self.progress_changed.emit(got, total),
                on_response=self._set_resp)
        except DownloadCancelled:
            log.debug("DownloadCancelled — kontrol akışı, hata değil (kullanici iptal etti (bilinçli eylem))", exc_info=True)
            self.done_cancel.emit()
            return
        except Exception as exc:
            # Soket iptal edildiğinde okuma bir OSError/TimeoutError ile
            # düşer; bu bir HATA değil, kullanıcının (ya da kapanmanın)
            # iptalidir. İptal bayrağı önce kontrol ediliyor: aksi halde
            # kullanıcı "İndirme başarısız oldu: timed out" hata kartı
            # görüyordu.
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            if self._state.get("cancelled"):
                self.done_cancel.emit()
            else:
                self.done_fail.emit(str(exc) or exc.__class__.__name__)
            return
        if self._state.get("cancelled"):
            self.done_cancel.emit()
            return
        self.done_ok.emit(data)


class DownloadManager(QObject):
    # Bir indirme her eklendiğinde / güncellendiğinde bu sinyal tetiklenir,
    # açık olan İndirmeler penceresi anlık güncellenebilsin diye.
    history_changed = pyqtSignal()
    # Aktif bir indirmenin ilerleme metni değişti (İndirmeler penceresi
    # satırı yeniden kurmadan canlı güncellesin): req_id
    progress_changed = pyqtSignal(object)

    def __init__(self, parent=None, is_incognito: bool = False):
        super().__init__(parent)
        self.parent = parent
        self.active_downloads = {}
        # GİZLİ PENCERE: indirme geçmişi bellekte tutulur, ASLA diske
        # yazılmaz. Önceden gizli pencerede yapılan indirmeler
        # ~/.config/gem_browser/gem_downloads.json içine kalıcı olarak
        # yazılıyordu — dosya adı ve tam yolu uygulama kapansa da diskte
        # iz bırakıyordu. (Geçmiş/zoom/oturum/çerezlerde zaten koruma vardı.)
        self.is_incognito = bool(is_incognito)
        self.history = [] if self.is_incognito else self._load_history()
        # Bağlam menüsünden başlatılan indirmelerin thread'leri (referans
        # tutulmazsa GC işi yarıda keser) ve popup'ları (req_id ile).
        self._url_threads = []
        self._popups = {}

    # ---------------- Kalıcı geçmiş (JSON) ----------------
    def _load_history(self):
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, list) else []
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                return []
        return []

    def _save_history(self):
        if self.is_incognito:
            return  # gizli pencerede kalıcı iz bırakma
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(self.history, f, indent=4, ensure_ascii=False)
            secure_chmod(HISTORY_FILE)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def get_history(self):
        return sorted(self.history, key=lambda d: d.get("timestamp", 0), reverse=True)

    def _add_history_entry(self, req_id, file_name, full_path, status):
        entry = {
            "id": req_id,
            "name": file_name,
            "path": full_path,
            "status": status,
            "timestamp": time.time(),
        }
        self.history.insert(0, entry)
        self._save_history()
        self.history_changed.emit()
        return entry

    def _update_history_entry(self, req_id, **kwargs):
        """Geçmişteki indirme kaydını günceller.

        KAYIT BULUNAMAZSA yeniden eklenir: kullanıcı indirme sürerken
        listeyi temizlediğinde (bkz. _action_clear_downloads) history boşalıyor
        ama active_downloads dolu kalıyordu. Bu durumda güncelleme sessizce
        "break" ile hiçbir şey yapmıyordu ve indirme BİTİNCE dosya diskte
        olmasına rağmen İndirmeler sayfasında kalıcı olarak kayıp oluyordu —
        kullanıcı onu yalnız klasörden bulabiliyordu."""
        path = kwargs.get("path")
        name = kwargs.get("name")
        info = self.active_downloads.get(req_id) or {}
        if path is None:
            path = info.get("path")
        if name is None:
            name = info.get("name")
        if name is None and path:
            name = os.path.basename(path)
        for entry in self.history:
            if entry.get("id") == req_id:
                entry.update(kwargs)
                break
        else:
            # Kayıp: sürerken temizlenmiş. Tamamlanmış/kesilmiş indirmeyi
            # geri ekle ki sonuç kaybolmasın. Gerçek ad/yol active_downloads
            # girdisinde HÂLÂ duruyor; yalnız oradan okunmalı — aksi halde
            # "Tamamlandı" adında, yolu boş (Aç/Klasörde göster çalışmayan)
            # bir ölü satır ekleniyordu.
            recovered = {
                "id": req_id,
                "name": name or "bilinmiyor",
                "path": path or "",
                "status": kwargs.get("status", ""),
                "timestamp": time.time(),
            }
            self.history.insert(0, recovered)
        self._save_history()
        self.history_changed.emit()

    # ---------------- İndirme akışı ----------------
    @staticmethod
    def _open_path_system(path: str):
        """Dosyayı/klasörü işletim sisteminin varsayılan uygulamasıyla açar."""
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    @staticmethod
    def _is_pdf(download_request) -> bool:
        name = (download_request.downloadFileName() or "").lower()
        url_path = (download_request.url().toString() or "").split("?")[0].split("#")[0].lower()
        return name.endswith(".pdf") or url_path.endswith(".pdf")

    def _pdf_downloaded_open(self, state, path: str, lang: str):
        """Sessiz PDF indirmesi tamamlandığında sistem görüntüleyicide açar."""
        if state == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
            self._open_path_system(path)

    def _try_open_pdf_externally(self, download_request, default_name: str, lang: str) -> bool:
        """
        PDF'ler için sistem görüntüleyici akışı. True dönerse istek tüketildi
        (çağıran hiçbir şey yapmamalı).

        Neden: bu sistemdeki QtWebEngine paketi, Chromium'un yerleşik PDF
        görüntüleyicisinin kaynakları ÇIKARTILMIŞ şekilde derlenmiş
        (resources.pak içinde uzantı içeriği yok); PdfViewerEnabled ayarı bu
        yüzden etkisiz ve PDF'ler normal indirmeye düşüyor.
        """
        if not self._is_pdf(download_request):
            return False

        url_str = download_request.url().toString()
        # Görüntüleyicinin "İndir" düğmesi _gemview=1 işaretli istekle
        # indirmeyi başlatır: kullanıcı kasıtlı olarak indirmek istiyor —
        # sistem-görüntüleyici onayı olmadan normal "Kaydet" akışına düş.
        if "_gemview=" in url_str:
            return False

        # 1) Yerel dosya: indirmeye gerek yok, doğrudan sistemde aç.
        if url_str.startswith("file://"):
            local = QUrl(url_str).toLocalFile()
            if local and os.path.exists(local):
                download_request.cancel()
                self._open_path_system(local)
                return True

        # 2) Uzak PDF: kullanıcı isterse sessizce indirip sistemde aç.
        if self.parent is not None:
            self.parent.show()
            self.parent.raise_()
            self.parent.activateWindow()
        msg = (
            "GEM Browser bu sistemde PDF'leri sekme içinde açamıyor "
            "(QtWebEngine paketinde yerleşik PDF görüntüleyici kaynakları yok). "
            "Dosya sessizce indirilip sistem PDF görüntüleyicinizde açılsın mı?"
            if lang == "tr" else
            "GEM Browser cannot open PDFs in a tab on this system "
            "(the QtWebEngine package ships without built-in PDF viewer resources). "
            "Download the file silently and open it in your system PDF viewer?"
        )
        title = _t("downloads.pdf_viewer", lang)
        if show_modern_confirm(self.parent, msg, title=title, lang=lang):
            tmp_dir = tempfile.mkdtemp(prefix="gem_pdf_")
            safe_name = os.path.basename(default_name) or "belge.pdf"
            target = os.path.join(tmp_dir, safe_name)
            download_request.setDownloadDirectory(tmp_dir)
            download_request.setDownloadFileName(safe_name)
            download_request.stateChanged.connect(
                lambda state, p=target, l=lang: self._pdf_downloaded_open(state, p, l))
            download_request.accept()
            return True
        # Kullanıcı istemedi: False -> çağıran normal "Kaydet" akışına döner.
        return False

    def handle_download(self, download_request):
        lang = getattr(self.parent, "lang", "tr") if self.parent else "tr"
        default_name = download_request.downloadFileName()

        # PDF'ler önce özel akışa (sistem görüntüleyici); ele alındıysa
        # kaydetme diyaloğunu hiç açma.
        if self._try_open_pdf_externally(download_request, default_name, lang):
            return

        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")

        try:
            os.makedirs(default_dir, exist_ok=True)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

        default_path = os.path.join(default_dir, default_name)
        title = _t("downloads.save_file", lang)

        if self.parent:
            self.parent.show()
            self.parent.raise_()
            self.parent.activateWindow()

        dialog = QFileDialog(self.parent, title, default_path)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)

        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

        result = dialog.exec()
        file_path = dialog.selectedFiles()[0] if (result and dialog.selectedFiles()) else ""

        if file_path:
            directory = os.path.dirname(file_path)
            file_name = os.path.basename(file_path)

            download_request.setDownloadDirectory(directory)
            download_request.setDownloadFileName(file_name)

            popup = DownloadPopup(file_name, lang=lang, parent=self.parent)
            popup.show_top_right()

            req_id = download_request.id()
            self.active_downloads[req_id] = {
                "popup": popup,
                "request": download_request,
                "start_time": time.time(),
                "name": file_name,
                "lang": lang,
                "paused": False,
                "paused_total": 0.0,   # duraklatılmış toplam süre (hız hesabı için)
                "progress_text": "",
            }
            popup.pause_toggled.connect(lambda: self.toggle_pause(req_id))

            status_label = _t("downloads.downloading", lang)
            self._add_history_entry(req_id, file_name, file_path, status_label)

            # Sadece "İptal Et" butonu indirmeyi gerçekten durdurur.
            popup.cancel_btn.clicked.connect(download_request.cancel)
            download_request.receivedBytesChanged.connect(lambda: self.update_progress(req_id))
            download_request.stateChanged.connect(lambda state: self.state_changed(req_id, state))

            download_request.accept()
        else:
            download_request.cancel()

    # ---------------- URL ile indirme (bağlam menüsü) ----------------
    def start_url_download(self, url: str, suggested_name: str = "",
                           referer: str = ""):
        """Bağlam menüsünden gelen "görseli/bağlantıyı farklı kaydet".

        Neden ayrı bir yol: bu QtWebEngine kurulumunda sağ tık bağlam
        verisi PyQt'ye hiç gelmiyor (bkz. browser_tab bağlam menüsü
        notları) ve QWebEngineProfile.download() da PyQt'de sunulmuyor;
        dolayısıyla WebAction.DownloadImageToDisk kullanılamıyor.
        İndirme bu yüzden Python tarafında yapılır — ANCAK kullanıcıya
        görünen akış (kaydetme diyaloğu, indirme balonu, geçmiş kaydı ve
        gem://indirmeler sayfası) yine bu yöneticinin kendi parçalarıyla
        yürür; tutarsız/ikinci bir indirme yolu yoktur.

        İptal, popup'taki "İptal Et" düğmesiyle: indirme parça parça
        kontrol edilir ve yarıda bırakılır."""
        global _URL_DOWNLOAD_ID
        lang = getattr(self.parent, "lang", "tr") if self.parent else "tr"
        if not suggested_name:
            suggested_name = suggest_name(url, "")

        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        try:
            os.makedirs(default_dir, exist_ok=True)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass
        default_path = os.path.join(default_dir, suggested_name)

        if self.parent:
            self.parent.show()
            self.parent.raise_()
            self.parent.activateWindow()

        title = _t("downloads.save_image", lang)
        dialog = QFileDialog(self.parent, title, default_path)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        result = dialog.exec()
        file_path = dialog.selectedFiles()[0] if (result and dialog.selectedFiles()) else ""
        if not file_path:
            return

        req_id = _URL_DOWNLOAD_ID
        _URL_DOWNLOAD_ID -= 1

        popup = DownloadPopup(os.path.basename(file_path), lang=lang,
                              parent=self.parent)
        popup.pause_btn.setVisible(False)   # tek geçişli çekimde duraklatma anlamsız
        self._popups[req_id] = popup
        popup.show_top_right()

        state = {"cancelled": False}
        file_name = os.path.basename(file_path)
        # İptal hem kullanıcının "İptal Et" düğmesinden hem de
        # _action_cancel_download'dan aynı yoldan geçmeli. Önceden ikisi de
        # yalnız bayrağı flip ediyordu, soket açık kaldığı için takılı bir
        # sunucuda indirme TAM timeout (30 sn) boyunca "İndiriliyor"
        # görünmeye devam ediyordu.
        _thread_holder = {}

        def _cancel():
            state["cancelled"] = True
            thread = _thread_holder.get("thread")
            if thread is not None:
                try:
                    thread.request_stop()
                except RuntimeError:
                    log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    pass

        self.active_downloads[req_id] = {
            "popup": popup,
            "request": None,
            "cancel_fn": _cancel,
            "path": file_path,
            "start_time": time.time(),
            "name": file_name,
            "lang": lang,
            "paused": False,
            "paused_total": 0.0,
            "progress_text": "",
            "received": 0,
            "total": 0,
        }

        status = _t("downloads.downloading", lang)
        self._add_history_entry(req_id, file_name, file_path, status)

        popup.cancel_btn.clicked.connect(_cancel)
        popup.cancel_btn.clicked.connect(lambda *_: _finish_popup(popup))

        def progress(received, total):
            try:
                if total > 0:
                    popup.bar.setRange(0, 100)
                    popup.bar.setValue(int(received * 100 / total))
                    text = "%.1f MB / %.1f MB" % (received / 1048576.0,
                                                  total / 1048576.0)
                else:
                    popup.bar.setRange(0, 0)
                    text = "%.1f MB" % (received / 1048576.0)
                popup.set_status_text(text)
                info = self.active_downloads.get(req_id)
                if info is not None:
                    info["received"] = received
                    info["total"] = total
                    info["progress_text"] = text
                self.progress_changed.emit(req_id)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass  # popup/pencere kapanmış

        thread = _UrlFetchThread(url, referer, state, self)
        _thread_holder["thread"] = thread   # _cancel() bunu kullanır
        self._url_threads.append(thread)
        thread.progress_changed.connect(progress)
        thread.done_ok.connect(
            lambda data: self._finish_url_download(req_id, thread, file_path,
                                                   data, lang))
        thread.done_fail.connect(
            lambda msg: self._fail_url_download(req_id, thread, msg, lang))
        thread.done_cancel.connect(
            lambda: self._cancel_url_download(req_id, thread, lang))
        thread.finished.connect(lambda: self._drop_url_thread(thread))
        thread.start()

    def _drop_url_thread(self, thread):
        try:
            self._url_threads.remove(thread)
        except ValueError:
            log.debug("ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        safe_delete_thread(thread)

    def shutdown(self):
        """Pencere kapanırken çağrılır (window.closeEvent).

        Neden şart: _UrlFetchThread, bu yöneticinin QObject ÇOCUĞUDUR ve
        yönetici de MainWindow'ın çocuğu. İndirme sürerken pencere
        kapanırsa parent zinciri thread'i de yok eder; thread hâlâ
        çalışıyorsa Qt "QThread: Destroyed while thread is still running"
        qFatal'ı verir ve SÜREÇ SERBEST BIRAKILIR (kullanıcının açık
        sekmeleri/oturumu kaybolur).

        Burada iki şey yapılır:
          1. Sürüyen çekimlere 'request_stop()' ile iptal + socket
             kapatma gönderilir (bloklanmış read() hemen kırılır).
          2. Yine de bitmemişse thread'ler parent'tan AYRILIR ve bitene
             kadar modül seviyesinde tutulur; finished'de yok edilir.
             Böylece kapanma beklemeden olur, yine de qFatal olmaz."""
        threads = list(self._url_threads)
        for thread in threads:
            try:
                thread.request_stop()
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                pass  # zaten yok edilmiş
        for thread in threads:
            try:
                if not thread.isRunning():
                    continue
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                continue
            try:
                thread.setParent(None)
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                continue
            _DETACHED_URL_THREADS.add(thread)
            try:
                thread.finished.connect(
                    lambda th=thread: _forget_detached_url_thread(th))
            except RuntimeError:
                log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
                _DETACHED_URL_THREADS.discard(thread)
        self._url_threads = [t for t in self._url_threads
                             if t in _DETACHED_URL_THREADS]

    def _finish_url_download(self, req_id, thread, file_path, data, lang):
        popup = self._popups.get(req_id)
        try:
            with open(file_path, "wb") as f:
                f.write(data)
        except OSError as exc:
            log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
            self._fail_url_download(req_id, thread, str(exc), lang)
            return
        if popup is not None:
            _finish_popup(popup)
            self._popups.pop(req_id, None)
        self._cleanup_active(req_id, close_popup=False)
        self._update_history_entry(
            req_id, status=(_t("downloads.completed", lang)))
        self._restack()

    def _fail_url_download(self, req_id, thread, message, lang):
        popup = self._popups.get(req_id)
        if popup is not None:
            _finish_popup(popup)
            self._popups.pop(req_id, None)
        self._cleanup_active(req_id, close_popup=False)
        self._update_history_entry(
            req_id, status=(_t("downloads.failed", lang)))
        self._restack()
        try:
            # non_blocking + coalesce_key ZORUNLU: bu slot, QThread'in
            # kuyruğa aldığı done_fail sinyalinden gelir, yani olay döngüsü
            # ZATEN çalışıyorken buraya düşüyoruz. Senkron show_modern_info
            # iç içe QEventLoop açtığı için her başarısız indirme bir
            # öncekini tetikliyordu: N hata → N iç içe döngü → N derinlikte
            # yığın, ~N×5 sn donma ve N=120'de çekirdek dökümü. Aynı hata
            # kartı zaten ekrandaysa yenisi de açılmıyor (tüm hatalar
            # gem://downloads sayfasında listeleniyor).
            show_modern_info(
                self.parent,
                ("İndirme başarısız oldu: %s" % message) if lang == "tr"
                else ("Download failed: %s" % message),
                title=(_t("downloads.download", lang)),
                lang=lang, warning=True,
                non_blocking=True, coalesce_key="download_failed")
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass

    def _cancel_url_download(self, req_id, thread, lang):
        popup = self._popups.get(req_id)
        if popup is not None:
            _finish_popup(popup)
            self._popups.pop(req_id, None)
        self._cleanup_active(req_id, close_popup=False)
        self._update_history_entry(
            req_id, status=(_t("downloads.cancelled", lang)))
        self._restack()

    def toggle_pause(self, req_id):
        """İndirmeyi duraklat / devam ettir (popup ve İndirmeler penceresi ortak)."""
        if req_id not in self.active_downloads:
            try:
                req_id = int(req_id)
            except (TypeError, ValueError):
                log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
                return
        info = self.active_downloads.get(req_id)
        if not info:
            return
        req = info.get("request")
        if req is None:
            return
        pausing = not info.get("paused", False)
        try:
            if pausing:
                req.pause()
            else:
                req.resume()
        except RuntimeError:
            log.debug("RuntimeError — beklenen durum (sessizce yutuldu)", exc_info=True)
            return  # istek bu sırada bitmiş/silinmiş olabilir
        now = time.time()
        if pausing:
            info["paused_at"] = now
        else:
            info["paused_total"] += now - info.pop("paused_at", now)
        info["paused"] = pausing
        popup = info.get("popup")
        if popup is not None:
            popup.set_paused(pausing)
        lang = info.get("lang", "tr")
        self._update_history_entry(
            req_id,
            status=((_t("downloads.paused", lang)) if pausing
                    else (_t("downloads.downloading", lang))))
        self.update_progress(req_id)

    def _set_progress_text(self, req_id, data, popup, text):
        data["progress_text"] = text
        popup.set_status_text(text)
        self.progress_changed.emit(req_id)

    def update_progress(self, req_id):
        if req_id not in self.active_downloads:
            return

        data = self.active_downloads[req_id]
        request = data["request"]
        popup = data["popup"]
        tr = data.get("lang") == "tr"

        if data.get("paused"):
            self._set_progress_text(req_id, data, popup,
                                    "Duraklatıldı" if tr else "Paused")
            return

        received = request.receivedBytes()
        total = request.totalBytes()

        # Hız: duraklatılmış süre hariç geçen süreye göre
        elapsed = time.time() - data["start_time"] - data.get("paused_total", 0.0)
        speed_mb_s = (received / elapsed) / (1024 * 1024) if elapsed > 0 else 0
        rec_mb = received / (1024 * 1024)

        if total > 0:
            pct = int((received / total) * 100)
            popup.bar.setRange(0, 100)
            popup.bar.setValue(pct)
            size_mb = total / (1024 * 1024)
            speed_lbl = "Hız" if tr else "Speed"
            text = f"{rec_mb:.1f} MB / {size_mb:.1f} MB (%{pct})  —  {speed_lbl}: {speed_mb_s:.1f} MB/s"
        else:
            popup.bar.setRange(0, 0)
            got_lbl = "İndirilen" if tr else "Downloaded"
            speed_lbl = "Hız" if tr else "Speed"
            text = f"{got_lbl}: {rec_mb:.1f} MB  —  {speed_lbl}: {speed_mb_s:.1f} MB/s"
        self._set_progress_text(req_id, data, popup, text)

    def state_changed(self, req_id, state):
        if req_id not in self.active_downloads:
            return

        data = self.active_downloads[req_id]
        lang = data["lang"]
        popup = data["popup"]
        S = QWebEngineDownloadRequest.DownloadState

        if state == S.DownloadCompleted:
            status = _t("downloads.completed", lang)
        elif state == S.DownloadCancelled:
            status = _t("downloads.cancelled", lang)
        elif state == S.DownloadInterrupted:
            status = _t("downloads.failed", lang)
        else:
            return

        # Bitti/iptal/hata: popup butona basılmasını BEKLEMEDEN hemen kapanır.
        # Önce aktif listeden çıkar, sonra geçmişi güncelle — böylece
        # İndirmeler penceresi yeniden çizilirken satırı iki kez göstermez.
        _finish_popup(popup)
        self._cleanup_active(req_id, close_popup=False)
        self._update_history_entry(req_id, status=status)
        self._restack()

    def _restack(self):
        """Bir popup kapanınca kalan görünür popup'ları yukarı topla."""
        idx = 0
        for info in self.active_downloads.values():
            popup = info.get("popup")
            if popup is not None and popup.isVisible():
                popup.position_top_right(self.parent, stack_index=idx)
                idx += 1

    def _cleanup_active(self, req_id, close_popup=True):
        if req_id in self.active_downloads:
            if close_popup:
                _finish_popup(self.active_downloads[req_id]["popup"])
            del self.active_downloads[req_id]
