import copy
import json
import os

from gem_browser.paths import config_path, secure_chmod

SETTINGS_FILE = config_path("gem_settings.json")


class BrowserSettings:
    def __init__(self):
        self.default_settings = {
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
                    merged.update(data)
                    return merged
            except Exception:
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
        except OSError:
            # Disk dolu/izin hatasında ayarlar kaydedilemeyebilir; çağıran
            # tarafın (window.py) akışı bunu beklemez — çökmek yerine sessiz
            # geç. Kaydedilemeyen ayarlar bir sonraki açılışta eski haline
            # döner; bu, kullanıcıyı çökertmekten iyidir.
            return False
