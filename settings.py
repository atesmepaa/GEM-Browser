import copy
import json
import os

from gem_browser.paths import config_path, secure_chmod, log

SETTINGS_FILE = config_path("gem_settings.json")


# ---------------------------------------------------------------------------
# Diskten okunan ayarların TİP DOĞRULAMASI
# ---------------------------------------------------------------------------
# Neden gerekli: `merged.update(data)` diskteki değeri olduğu gibi
# varsayılanın ÜZERİNE yazıyordu. Bozuk ya da elle düzenlenmiş bir
# gem_settings.json bu yüzden uygulamaya YANLIŞ TİPTE değerler sokabiliyordu
# ve bu değerler yüzlerce yerde doğrudan kullanılıyordu. Ölçülen çökmeler:
#
#   * {"ui_theme": null}      -> settings["ui_theme"] None olur; tema
#     kararları sessizce yanlış tarafa düşer.
#   * {"language": []}        -> window.py `self.lang = ...["language"]`
#     der; internal_pages'deki `_L10N.get(lang, ...)` "unhashable type:
#     'list'" TypeError'ı verir ve gem://settings sayfası hiç üretilemez.
#   * {"accent_color": 7}     -> theme.get_accent_color'da
#     `(value or "").strip()` -> AttributeError; TÜM gem:// sayfaları
#     (hepsi _theme_css çağırıyor) boş ekranla düşüyor.
#
# Kural basit ve muhafazakâr: varsayılanın TİPİyle uyuşmayan her değer
# varsayılana döner. Böylece "eksik anahtar" ile "bozuk anahtar" aynı
# güvenli sonucu üretir.
#
# bool, int'in alt sınıfı olduğu için bool anahtarları int'ten ÖNCE
# ele alınır; aksi halde True/False değerleri tamsayı kabul edilirdi.

# Değer kümesi kapalı olan alanlar. window.py:_handle_settings_save
# bunları KAYDETMEK üzere zaten doğruluyor; aynı kural burada OKUMA
# tarafına da uygulanır. Gerekçesi aynı: bu iki alan gem:// kökeninde
# (tam güvenilir origin) HTML'e gömülüyor.
ENUM_VALUES = {
    "language": ("tr", "en"),
    "ui_theme": ("dark", "light"),
}

# JSON'da "dict olmalı" ama içi serbest olan alanlar. Anahtarları da
# düz string, değerleri de düz string olmayan girdiler atılır: site_zoom
# {"host": factor} ve origin_permissions {"host|Feature": karar} biçiminde
# yaşar, bozuk bir içerik pencere açılışında okunduğunda çökertir.
_DICT_VALUE_TYPES = {
    "site_zoom": (float, int),
    "origin_permissions": str,
}


def _sanitize(merged: dict, defaults: dict) -> dict:
    """Diskten okunmuş ayar sözlüğünü tip/ değer kümesi bakımından denetler.

    Girdi DEĞİŞTİRİLMEZ; temizlenmiş bir kopya döner."""
    out = dict(merged)
    for key, default in defaults.items():
        if key not in out:
            continue
        value = out[key]

        # 1) KAPALI DEĞER KÜMELERİ (dil / tema)
        if key in ENUM_VALUES:
            if value not in ENUM_VALUES[key]:
                out[key] = default
            continue

        # 2) SÖZLÜK OLMASI GEREKEN ALANLAR
        if isinstance(default, dict):
            if not isinstance(value, dict):
                out[key] = default
                continue
            value_type = _DICT_VALUE_TYPES.get(key)
            if value_type is not None:
                cleaned = {}
                for dkey, dval in value.items():
                    if not isinstance(dkey, str) or not dkey:
                        continue
                    if value_type is str:
                        if isinstance(dval, str) and dval in ("granted", "denied"):
                            cleaned[dkey] = dval
                    elif isinstance(dval, value_type) and not isinstance(dval, bool):
                        try:
                            factor = float(dval)
                        except (TypeError, ValueError):
                            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
                            continue
                        # Zoom 0.25 – 3.0 aralığında; dışı çökertir.
                        if 0.25 <= factor <= 3.0:
                            cleaned[dkey] = factor
                out[key] = cleaned
            else:
                out[key] = {k: v for k, v in value.items() if isinstance(k, str)}
            continue

        # 3) bool
        if isinstance(default, bool):
            if not isinstance(value, bool):
                out[key] = default
            continue

        # 4) int  (bool zaten elendi; bool int'in alt sınıfı)
        if isinstance(default, int):
            if not isinstance(value, int) or isinstance(value, bool):
                out[key] = default
            continue

        # 5) float
        if isinstance(default, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                out[key] = default
            else:
                try:
                    out[key] = float(value)
                except (TypeError, ValueError):
                    log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
                    out[key] = default
            continue

        # 6) str
        if isinstance(default, str):
            if not isinstance(value, str):
                out[key] = default
            continue
    return out


class BrowserSettings:
    def __init__(self):
        self.default_settings = {
            # İlk açılış kurulumu bitti mi (gem://welcome). Bu anahtarı taşımayan
            # bir ayar dosyası ESKİ kullanıcıya aittir; ona gösterilmez.
            "setup_done": False,
            "ui_theme": "dark",
            "force_dark_web": False,
            "adblock_enabled": True,
            "js_enabled": True,
            "load_images": True,
            "search_suggestions": True,
            # Kapatılırsa QtWebEngine'in GPU sürecini devre dışı bırakan
            # Chromium bayrakları uygulanır (bkz. main.py). Zayıf/entegre
            # ekran kartlı sistemlerde RAM tüketimini belirgin şekilde
            # düşürür; güçlü ekran kartı olan kullanıcılarda KAPATILMASI
            # önerilmez (yazılımsal render daha yavaş olabilir). Bu yüzden
            # varsayılan AÇIK (True) — kullanıcı bilinçli olarak kapatmalı.
            # NOT: main.py bu değeri QApplication oluşturulmadan ÖNCE okur;
            # bu yüzden değişiklik ancak uygulama yeniden başlatılınca
            # etkili olur (window.py Ayarlar'da bunu kullanıcıya belirtir).
            "hardware_acceleration": True,
            # HTTPS-Only: http:// adresleri önce https:// ile denenir.
            # Başarısız olursa tarayıcı http://'ye GERİ DÖNER ve kullanıcıya
            # uyarı gösterir (bkz. browser_tab.CustomWebPage /
            # BrowserTab._on_https_upgrade_failed). localhost, 127.0.0.1 ve
            # özel ağ IP'leri (192.168.x.x, 10.x.x.x…) hiç yükseltilmez:
            # yerel geliştirme sunucularının çoğu yalnızca http:// üzerinde
            # çalışır ve bu adresler zaten router.py'de http olarak açılır.
            "https_only": False,
            # Her isteğe Sec-GPC: 1 ve DNT: 1 eklenir (reklam engellemeden
            # BAĞIMSIZ çalışır; bkz. adblock.AdblockInterceptor).
            "privacy_headers": False,
            # Reklam engellemenin kapalı olduğu siteler: host -> True
            "adblock_exceptions": {},
            # Sözlükler (~4 MB) ilk açılışında indirildiği için varsayılan kapalı.
            "spellcheck_enabled": False,
            # Günde bir kez GitHub'dan yeni sürüm var mı diye bakılır.
            "check_updates": True,
            "last_update_check": 0.0,
            "low_ram_mode": False,  # BÜTÜN BU OPTİMİZASYONLARI TETİKLEYECEK AYAR
            "language": "tr",
            # Boş string = "varsayılan" anlamına gelir (bkz. gem_browser/theme.py
            # get_accent_color). Kullanıcı Ayarlar'dan bir renk seçerse buraya
            # "#rrggbb" formatında yazılır; "Varsayılana Döndür" bu alanı
            # tekrar boşaltır.
            "accent_color": "",
            # Boş string = varsayılan gradyan arkaplan. Kullanıcı bir görsel
            # seçerse, görsel gem_browser config dizinine kopyalanır ve o
            # kopyanın tam yolu buraya yazılır (bkz. window.py
            # _pick_new_tab_background). "Varsayılana Döndür" bu alanı
            # tekrar boşaltır.
            "new_tab_background": "",
            # Sekme çubuğunu pencerenin solunda dikey liste olarak gösterir
            # (bkz. window.py _apply_tab_layout_mode / vertical sidebar).
            "vertical_tabs": False,
            # Favoriler çubuğu araç çubuğunun ALTINDA ayrı bir satır olarak
            # görünür. Varsayılan KAPALI (gizli): yeni sekme sayfasındaki
            # kutucuklar zaten favorileri gösterdiği için ayrı bir çubuk
            # ekranı doldurur. Ctrl+Shift+B veya menüden açılır, seçim
            # burada saklanır.
            "bookmarks_bar": False,
            "compact_mode": False,
            "sidebar_width": 220,
            "sidebar_pinned": False,
            # Açılışta önceki oturumdan kalan sekmeler bulunduğunda
            # (bkz. window.py _restore_session_or_new_tab):
            #   False (varsayılan) -> kullanıcıya "geri yüklensin mi?" diye
            #                         sorulur (mevcut/eski davranış).
            #   True               -> hiç sorulmadan sekmeler otomatik
            #                         olarak geri yüklenir.
            "auto_restore_tabs": False,
            # Arka plan sekmelerinin kaç dakika hareketsizlikte sonra RAM
            # için uyutulacağı. 0 = asla uyutma. Düşük RAM modu bu süreyi
            # yarıya indirir (4 dk -> 2 dk, eski davranışla uyumlu).
            "tab_suspend_minutes": 4.0,
            # Aynı anda canlı (uyumamış) sekme sayısı sınırı. Sınır aşılırsa
            # en eski arka plan sekmesi anında uyutulur. 0 = sınırsız.
            "max_live_tabs": 0,
            # Kapanışta çerezler + web önbelleğini otomatik temizle
            # (Tarama Verilerini Temizle penceresinden ayarlanır).
            "clear_data_on_exit": False,
            # True: şifre kasası oturum boyunca açık kalır (10 dk otomatik
            # kilitleme yok); tarayıcı kapatılınca iner. Ayarlar'dan açılır.
            "vault_session_unlock": False,
            # Pencere durumu hatırlaması: kapatırken x/y/w/h ve maksimize
            # bayrağı kaydedilir; açılışta geri yüklenir. x/y = -1 → WM'e bırak.
            "win_x": -1,
            "win_y": -1,
            "win_w": 1024,
            "win_h": 768,
            "win_maximized": False,
            # Sitede hatırlanan izin kararları: "host|FeatureAdı" -> granted/denied
            "origin_permissions": {},
            # Videolar tıklama beklemeden otomatik oynasın (Chromium
            # varsayılanı çapraz-origin için jest ister).
            "media_autoplay": False,
            # Site bazlı kalıcı zoom: host -> faktör (1.0 = normal)
            "site_zoom": {},
            # Arama motoru: "brave" (varsayılan) | "duckduckgo" |
            # "startpage" | "google" | "custom". "custom" seçiliyken
            # custom_search_url kullanılır (bkz. router.build_search_url).
            "search_engine": "brave",
            "custom_search_url": "",
            "vpn_enabled": False,
            # Boş string = otomatik mod: "vpn_enabled" açıldığında sistemde
            # kurulu Tor ağına otomatik bağlanılır (bkz. gem_browser/tor_vpn.py
            # ve window.py:_apply_vpn — Brave/Opera'nın tek tıkla VPN'ine en
            # yakın ücretsiz ve gerçek eşdeğer). Kullanıcı burayı doldurursa
            # (ör. kendi VPN sağlayıcısının SOCKS5 adresi) Tor devre dışı
            # kalır ve doğrudan o adrese bağlanılır.
            "vpn_host": "",
            "vpn_port": 9050,
        }
        self.current = self.load()
        # Bu örneğin YÜKLENDİĞİ andaki değerlerin anlık görüntüsü. save()
        # sırasında "bu pencere hangi anahtarları değiştirdi?" sorusunu
        # yanıtlamak için kullanılır (aşağıdaki çoklu-pencere notu).
        #
        # DERİN KOPYA ZORUNLU: dict() sığ kopyadır ve "site_zoom" /
        # "origin_permissions" gibi İÇ İÇE sözlüklerle PAYLAŞILIR.
        # window.py bu alanları YERİNDE değiştiriyor
        # (zmap[host] = factor / perms[key] = "granted"); sığ kopyada
        # baseline[key] ile current[key] AYNI nesne olduğu için karşılaştırma
        # her zaman eşit çıkıyor, anahtar "değişmemiş" sayılıyor ve
        # değişiklik diske HİÇ yazılmıyordu (site bazlı zoom ve izin
        # kararları kalıcı değildi). current yalnız JSON-uyumlu değerler
        # içerdiği için deepcopy güvenlidir.
        self._baseline = copy.deepcopy(self.current)

    def load(self):
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    # DERİN KOPYA: .copy() iç içe sözlükleri default_settings
                    # ile paylaşıyordu; çağıranın site_zoom'a yazması
                    # varsayılanları da kirletiyor ve "ilk yazım kazara
                    # çalışıyor" gibi görünüyordu.
                    merged = copy.deepcopy(self.default_settings)
                    merged["setup_done"] = True
                    merged.update(data)
                    return _sanitize(merged, self.default_settings)
            except Exception:
                log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
                return copy.deepcopy(self.default_settings)
        return copy.deepcopy(self.default_settings)

    def _changed_keys(self):
        """Bu pencerenin GERÇEKTEN değiştirdiği anahtarlar (baseline'a göre)."""
        changed = {}
        for key, value in self.current.items():
            if key not in self._baseline or self._baseline[key] != value:
                changed[key] = value
        return changed

    def save(self) -> bool:
        """Ayarları diske yazar. True: kaydedildi. False: KAYDEDİLEMEDİ.

        Dönüş değeri eklendi: önceden hata sessizce yutuluyordu, çağıran
        taraf "Kaydet"e basıldıktan sonra hiçbir şeyin değişmediğini
        (disk dolu / salt-okunur config dizini) ancak bir sonraki açılışta
        fark ediyordu. Çağıranlar artık kullanıcıyı uyarabilir.

        ÇOKLU PENCERE KORUMASI: her MainWindow kendi BrowserSettings()
        kopyasını tutar. Tüm sözlüğü olduğu gibi yazmak, B penceresi
        A'da yapılan değişiklikleri (tema, vurgu, adblock, izinler,
        site_zoom...) A penceresi eski bir anlık görüntüyle yazdığı için
        sessizce GERİ ALIYORDU — son kapanan pencere her zaman kazanıyordu.
        Bu yüzden önce diskteki güncel içerik yeniden okunur, üzerine
        YALNIZCA bu pencerenin değiştirdiği anahtarlar yazılır.
        """
        try:
            from gem_browser.paths import atomic_write_text
            changed = self._changed_keys()
            merged = self.load()
            merged.update(changed)
            # Yazmadan ÖNCE bir kez daha denetle. current bellekte
            # tutulduğu sürece içine JSON'a yazılamayan bir değer
            # girebilir (ör. site_zoom'a bir QSize/float yerine geçersiz
            # nesne). json.dumps o durumda TypeError fırlatıyor ve save()
            # sözleşmesi gereği "False dön, çökme" olmasına rağmen
            # istisna YAYILDI: çağıranlar (izin kaydı, pencere kapanışı,
            # site zoom zamanlayıcısı) beklenmedik bir hatayla düşüyordu.
            # _sanitize bozuk girdiyi varsayılana indirgeyip dosyayı
            # YİNE de geçerli tutar.
            merged = _sanitize(merged, self.default_settings)
            atomic_write_text(SETTINGS_FILE, json.dumps(merged, indent=4, ensure_ascii=False))
            secure_chmod(SETTINGS_FILE)
            # Yerel görünümü de diske eşitle — yerine GÜNCEL dict'i koy
            # (in-place: window.py yerel `s = self.settings.current`
            # referansları tutuyor, yeniden bağlama onları koparırdı).
            # Aksi halde _baseline diskteki, current eski değerde kalır ve
            # bir sonraki save() başka pencerenin işini yine bozardı.
            self.current.clear()
            self.current.update(merged)
            self._baseline = copy.deepcopy(merged)
            return True
        except Exception:
            # Disk dolu/izin hatasında ayarlar kaydedilemeyebilir; çağıran
            # tarafın (window.py) akışı bunu beklemez — çökmek yerine sessiz
            # geç. Kaydedilemeyen ayarlar bir sonraki açılışta eski haline
            # döner; bu, kullanıcıyı çökertmekten iyidir.
            #
            # Kapsam bilerek OSError ile sınırlı DEĞİL: save() bir "sözleşme"
            # fonksiyonu (True/False döner, istisna yaymaz) ve çağıranları
            # CloseEvent, izin kaydı ve site-zoom zamanlayıcısı gibi akışlar.
            # Yazma katmanı ayrıca json.dumps (TypeError/ValueError) ve
            # atomic_write_text içindeki fsync/fchmod (OSError dışı hatalar)
            # da yutabilir; hepsi aynı "kaydedemedim" sonucuna döner.
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            return False
