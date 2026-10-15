import base64
import json
import secrets
import sqlite3
import csv
import os
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLineEdit, QLabel
from gem_browser.paths import config_path, secure_chmod

DB_FILE = config_path("gem_passwords.db")
# Şifreleme anahtarının kendisi ARTIK diske yazılmıyor (eskiden DB ile aynı
# dizinde duruyordu, bu da şifrelemenin amacını geçersiz kılıyordu). Bunun
# yerine burada sadece anahtarı bir ana paroladan türetmek için gereken KDF
# parametreleri (salt) ve parolayı doğrulamak için bir "canary" (kontrol
# değeri) tutuluyor. Bu iki bilgi tek başına şifreleri çözmeye yetmez.
META_FILE = config_path("gem_vault_meta.json")

PBKDF2_ITERATIONS = 480_000
_CANARY = b"GEM_BROWSER_VAULT_OK"


class WrongMasterPassword(Exception):
    """Girilen ana parola, kasanın kilidini açmak için yanlış."""
    pass


class CorruptVault(Exception):
    """Kasa meta dosyası (gem_vault_meta.json) okunamıyor/bozuk; parola
    ne olursa olsun kasa açılamaz. Çağıran taraf bunu WrongMasterPassword'dan
    AYRI yakalamalıdır — parolayı tekrar sormak çözüm değildir."""
    pass


def vault_exists() -> bool:
    """Daha önce bir ana parola ile kasa oluşturulmuş mu?"""
    return os.path.exists(META_FILE)


def _db_has_entries() -> bool:
    """META_FILE yokken çağrılır: veritabanı dosyasında kayıt var mı?

    Erişilemeyen/bozuk dosyada False döner — bu durumda zaten
    PasswordVault.__init__ içindeki _init_db normal akışta sorunu
    gösterecektir; buradaki amaç YANLIŞLIKLA "ilk kurulum" sanıp
    yeni anahtar üretmemek."""
    if not os.path.exists(DB_FILE):
        return False
    conn = None
    try:
        conn = sqlite3.connect(DB_FILE)
        row = conn.execute("SELECT 1 FROM passwords LIMIT 1").fetchone()
        return row is not None
    except Exception:
        # Tablo yoksa/bozuksa "kayıt yok" say: kullanıcıya meta uyarısı
        # yerine normal ilk-kurulum akışı gösterilsin.
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def vault_needs_meta_restore() -> bool:
    """Kasa verisi var ama şifreleme meta dosyası yok.

    window.py bunu kasa açılmadan ÖNCE sorar: aksi halde kullanıcıya
    "ana parola belirle" (ilk kurulum) ekranı gösterilir, parolayı
    girer ve o an öğrenir ki kayıtları çözülemiyor."""
    return not os.path.exists(META_FILE) and _db_has_entries()


def _derive_key(master_password: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master_password.encode("utf-8")))


def verify_master_password(master_password: str) -> bool:
    """
    Kasayı tam olarak yeniden açmadan (yeni bir SQLite bağlantısı kurmadan),
    yalnızca meta dosyasındaki "canary" değerini kontrol ederek verilen
    parolanın doğru ana parola olup olmadığını söyler. Şifre yöneticisi
    zaten açıkken hassas bir işlemi (site/kullanıcı adı/şifre değişikliği)
    onaylatmak için kullanılır — kasa açık olsa bile bu tür değişiklikler
    ana parolanın tekrar girilmesini gerektirir.
    """
    if not master_password or not os.path.exists(META_FILE):
        return False
    try:
        with open(META_FILE, "r", encoding="utf-8") as f:
            meta = json.load(f)
        salt = base64.b64decode(meta["salt"])
        key = _derive_key(master_password, salt)
        cipher = Fernet(key)
        cipher.decrypt(base64.b64decode(meta["check"]))
        return True
    except Exception:
        return False


class PasswordVault:
    """
    Şifre kasası artık bir ANA PAROLA olmadan açılamaz. Şifreleme anahtarı
    hiçbir zaman diske yazılmaz; her seferinde ana paroladan + rastgele bir
    salt'tan (PBKDF2 ile) türetilir. Böylece sadece veritabanı dosyasına
    erişen biri (yedekleme, senkronizasyon, vs.) şifreleri çözemez.
    """

    def __init__(self, master_password: str):
        if not master_password:
            raise ValueError("master_password boş olamaz")

        cipher = None
        if os.path.exists(META_FILE):
            try:
                with open(META_FILE, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                salt = base64.b64decode(meta["salt"])
                key = _derive_key(master_password, salt)
                cipher = Fernet(key)
                cipher.decrypt(base64.b64decode(meta["check"]))
            except InvalidToken:
                raise WrongMasterPassword()
            except WrongMasterPassword:
                raise
            except Exception as exc:
                # Bozuk/eksik meta (geçersiz JSON, kayıp "salt"/"check"
                # anahtarı, bozuk base64...): eskiden buradaki yakalanmamış
                # istisna çağıranın (window.py) except WrongMasterPassword
                # bloğunu aşıp uygulamayı çökertiyordu. Bilinçli olarak
                # CorruptVault olarak yeniden fırlat.
                raise CorruptVault(str(exc)) from exc
        else:
            # META YOK AMA VERİ TABANI VAR: kasa zaten kurulmuş demektir.
            # Bu durum META_FILE'ın silinmesi, kısmi geri yükleme ya da
            # yalnız .db dosyasını yedekleyen kullanıcıyla oluşur (modül
            # docstring'i bu senaryoyu açıkça öngörüyordu).
            #
            # ÖNCE bu dalda yeni salt/anahtar üretip meta'yı ÜSTÜNE
            # yazmak sessiz ve GERİ DÖNÜŞSÜZ bir veri kaybıydı: aynı
            # tablodaki mevcut satırların hepsi çözülemez olup "Error"
            # olarak görünüyor, sonradan eklenenler eski meta geri
            # konulsa bile kurtarılamıyordu. Bunun yerine durup kullanıcıya
            # "meta dosyasını geri koy" demesi gerekiyor.
            if _db_has_entries():
                raise CorruptVault(
                    "Kasa verisi (%s) mevcut ama şifreleme meta dosyası "
                    "(%s) bulunamadı. Kayıtlarınızın şifresi ÇÖZÜLEMEZ; lütfen "
                    "meta dosyasını geri yükleyin (yedek klasörü: %s). Yeni bir "
                    "kasa oluşturulmadı, mevcut kayıtlarınıza dokunulmadı."
                    % (DB_FILE, META_FILE, os.path.dirname(META_FILE) or ".")
                )
            # İlk kurulum: yeni salt üret, canary'i şifreleyip kaydet.
            salt = secrets.token_bytes(16)
            key = _derive_key(master_password, salt)
            cipher = Fernet(key)
            meta = {
                "salt": base64.b64encode(salt).decode(),
                "check": base64.b64encode(cipher.encrypt(_CANARY)).decode(),
            }
            try:
                with open(META_FILE, "w", encoding="utf-8") as f:
                    json.dump(meta, f)
            except OSError as exc:
                raise CorruptVault(str(exc)) from exc
            secure_chmod(META_FILE)

        self.cipher = cipher
        self._init_db()

    def _init_db(self):
        self.conn = sqlite3.connect(DB_FILE)
        self.cursor = self.conn.cursor()
        self.cursor.execute("CREATE TABLE IF NOT EXISTS passwords (id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT NOT NULL, username TEXT NOT NULL, password TEXT NOT NULL)")
        self.conn.commit()
        secure_chmod(DB_FILE)

    def close(self):
        """Kasa kilitlenirken veya pencere kapanırken SQLite bağlantısını kapatır."""
        conn = getattr(self, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self.conn = None
            self.cursor = None

    def _decrypt_row(self, row) -> dict:
        try:
            decrypted_pwd = self.cipher.decrypt(row[3].encode()).decode()
        except Exception:
            # bozuk/eski kayıt: satırı düşürmek yerine maskeli göster
            decrypted_pwd = "Error"
        return {"id": row[0], "site": row[1], "username": row[2], "password": decrypted_pwd}

    def get_all_entries(self):
        self.cursor.execute("SELECT id, site, username, password FROM passwords")
        rows = self.cursor.fetchall()
        return [self._decrypt_row(row) for row in rows]

    def get_entry_by_id(self, entry_id: int):
        """Tek bir kaydın şifresini çözerek döndürür (gem://passwords 'Göster' için)."""
        self.cursor.execute(
            "SELECT id, site, username, password FROM passwords WHERE id = ?",
            (int(entry_id),),
        )
        row = self.cursor.fetchone()
        return self._decrypt_row(row) if row is not None else None

    def add_entry(self, site, username, password):
        encrypted_pwd = self.cipher.encrypt(password.encode()).decode()
        self.cursor.execute("INSERT INTO passwords (site, username, password) VALUES (?, ?, ?)", (site, username, encrypted_pwd))
        self.conn.commit()

    def add_entries_bulk(self, entries_list):
        data = [(s, u, self.cipher.encrypt(p.encode()).decode()) for s, u, p in entries_list]
        self.cursor.executemany("INSERT INTO passwords (site, username, password) VALUES (?, ?, ?)", data)
        self.conn.commit()

    def remove_entry(self, entry_id):
        self.cursor.execute("DELETE FROM passwords WHERE id = ?", (entry_id,))
        self.conn.commit()

    def update_entry(self, entry_id, site=None, username=None, password=None):
        """
        Var olan bir kaydı kısmen günceller (yalnızca None olmayan alanlar
        değiştirilir). Şifre verilmişse, kaydedilmeden önce yeniden
        şifrelenir — düz metin asla diske yazılmaz.
        """
        fields, values = [], []
        if site is not None:
            fields.append("site = ?")
            values.append(site)
        if username is not None:
            fields.append("username = ?")
            values.append(username)
        if password is not None:
            fields.append("password = ?")
            values.append(self.cipher.encrypt(password.encode()).decode())
        if not fields:
            return
        values.append(entry_id)
        self.cursor.execute(f"UPDATE passwords SET {', '.join(fields)} WHERE id = ?", values)
        self.conn.commit()

    @staticmethod
    def _netloc(value: str) -> str:
        """'site' alanını (şema olsun olmasın) normalize edilmiş bir domain'e çevirir.

        `.hostname` KULLANILIR, `.netloc` DEĞİL: netloc KULLANICI BİLGİSİNİ
        (userinfo) de içerir. "https://alice:pw@example.com/login" için netloc
        "alice:pw@example.com" idi ve split(':')[0] ile "alice" dönüyordu —
        hem example.com kaydı bulunamıyordu (autofill sessizce çalışmıyor)
        hem de "alice" adlı bir kayıt TAMAMEN İLGİŞSİZ bir origin'de
        doldurulabiliyordu. `.hostname` userinfo'yu düşürür, IPv6
        köşeli parantezlerini açar ve host'u küçük harfe indirir."""
        value = (value or "").strip().lower()
        if not value:
            return ""
        if "://" not in value:
            value = "https://" + value
        host = urlparse(value).hostname or ""
        return host.lower()

    def get_all_credentials_for_url(self, url) -> list:
        """Host'a uyan TÜM kayıtlar (çoklu hesap seçici için).
        Performans: tüm tablonun şifresini çözmek yerine yalnızca host
        eşleşen satırların şifresi çözülür."""
        target = self._netloc(url)
        if not target:
            return []
        self.cursor.execute("SELECT id, site, username, password FROM passwords")
        out = []
        for row in self.cursor.fetchall():
            if self._netloc(row[1]) == target:
                out.append(self._decrypt_row(row))
        return out

    def get_credentials_for_url(self, url):
        """
        Kayıtlı 'site' alanı ile ziyaret edilen sayfanın domain'ini birebir
        (tam host) karşılaştırır. Alt-domain eşleşmesi BİLEREK yapılmaz:
        "example.com" kaydı, "evil.example.com" adresine otomatik
        doldurulmaz — eski endswith() yaklaşımı, ele geçirilmiş/low-trust bir
        alt-domain'in ana domainin şifresini süzmesine izin veriyordu (ana
        tarayıcıların hepsi tam host eşleştirmesi yapar).
        """
        target = self._netloc(url)
        if not target:
            return None
        self.cursor.execute("SELECT id, site, username, password FROM passwords")
        for row in self.cursor.fetchall():
            if self._netloc(row[1]) == target:
                return self._decrypt_row(row)
        return None


class MasterPasswordDialog(QDialog):
    """
    Kasa ilk kez oluşturuluyorsa yeni bir ana parola belirlemeyi, zaten
    varsa kilidini açmak için parolayı sormayı sağlar. Girilen parola hiçbir
    yere yazılmaz; sadece anahtar türetmek için anlık olarak kullanılır.
    """

    def __init__(self, mode="unlock", lang="tr", parent=None):
        super().__init__(parent)
        self.mode = mode
        self.lang = lang
        self._password = ""
        create = mode == "create"

        if create:
            title = "Ana Parola Oluştur" if lang == "tr" else "Create Master Password"
        else:
            title = "Ana Parola" if lang == "tr" else "Master Password"
        self.setWindowTitle(title)
        self.setStyleSheet(
            "QDialog { background-color: #1a1a1a; color: #ffffff; } "
            "QLineEdit { background-color: #242424; color: #ffffff; border: 1px solid #333333; border-radius: 4px; padding: 6px; } "
            "QPushButton { background-color: #2a2a2a; color: #ffffff; border: 1px solid #333333; padding: 6px 12px; border-radius: 4px; } "
            "QPushButton:hover { background-color: #3b3b3b; border: 1px solid #3daee9; } "
            "QLabel { color: #d4d4d4; }"
        )

        layout = QVBoxLayout(self)

        if create:
            info = ("Şifre yöneticinizi korumak için bir ana parola belirleyin.\n"
                    "Bu parolayı unutursanız kayıtlı şifreleriniz kurtarılamaz.") if lang == "tr" else \
                   ("Set a master password to protect your password manager.\n"
                    "If you forget it, saved passwords cannot be recovered.")
        else:
            info = "Şifre yöneticisinin kilidini açmak için ana parolanızı girin:" if lang == "tr" \
                else "Enter your master password to unlock the password manager:"
        info_lbl = QLabel(info)
        info_lbl.setWordWrap(True)
        layout.addWidget(info_lbl)

        self.pwd_input = QLineEdit()
        self.pwd_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pwd_input.setPlaceholderText("Ana Parola" if lang == "tr" else "Master Password")
        layout.addWidget(self.pwd_input)

        self.confirm_input = None
        if create:
            self.confirm_input = QLineEdit()
            self.confirm_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.confirm_input.setPlaceholderText("Parolayı Onayla" if lang == "tr" else "Confirm Password")
            layout.addWidget(self.confirm_input)

        self.error_lbl = QLabel("")
        self.error_lbl.setStyleSheet("color: #ff5555;")
        self.error_lbl.setWordWrap(True)
        layout.addWidget(self.error_lbl)

        btn_row = QHBoxLayout()
        if create:
            ok_text = "Oluştur" if lang == "tr" else "Create"
        else:
            ok_text = "Aç" if lang == "tr" else "Unlock"
        ok_btn = QPushButton(ok_text)
        ok_btn.clicked.connect(self._on_accept)
        cancel_btn = QPushButton("İptal" if lang == "tr" else "Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        self.pwd_input.returnPressed.connect(self._on_accept)

    def _on_accept(self):
        pwd = self.pwd_input.text()
        if not pwd:
            self.error_lbl.setText("Parola boş olamaz." if self.lang == "tr" else "Password cannot be empty.")
            return
        if self.mode == "create":
            if len(pwd) < 6:
                self.error_lbl.setText(
                    "Parola en az 6 karakter olmalı." if self.lang == "tr" else "Password must be at least 6 characters.")
                return
            if pwd != self.confirm_input.text():
                self.error_lbl.setText("Parolalar eşleşmiyor." if self.lang == "tr" else "Passwords do not match.")
                return
        self._password = pwd
        self.accept()

    def get_password(self) -> str:
        return self._password


# ---------------------------------------------------------------------------
# CSV içe / dışa aktarma
#
# Bu yardımcılar eskiden PasswordManagerDialog'ın içindeydi; dialog
# kaldırılıp aynı işlev gem://passwords iç sayfasına taşındığı için
# Python tarafında modül düzeyine alındı (kasa mantığına bağlı, UI'dan bağımsız).
# ---------------------------------------------------------------------------

CSV_HEADERS_TR = ("site", "username", "password")

# Excel / LibreOffice / Google Sheets bir hücreyi FORMÜL olarak değerlendirir
# ve baştaki = + - @ (ayrıca TAB/CR) karakterlerini tetikleyici sayar.
# Alanlar keyfi web içeriğinden geliyor (kayıt, kullanıcının gezdiği herhangi
# bir siteden gelir), dolayısıyla dışa aktarılan "normal görünen" CSV
# kullanıcı Excel'de açtığında =IMPORTXML(... ) gibi bir yükün çalışmasına
# ve kalan kasanın saldırgana sızmasına yol açabilirdi.
_CSV_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: str) -> str:
    """CSV hücresini formül enjeksiyonuna karşı etkisizleştirir.

    OWASP önerisi: hücre başı bir formül tetikleyicisiyle başlıyorsa tek
    tırnak (') eklenir — Excel/LibreOffice bunu metin işareti olarak
    yorumlar, hücre içeriği GÖRÜNTÜDE AYNEN korunur."""
    text = "" if value is None else str(value)
    if text.startswith(_CSV_FORMULA_TRIGGERS):
        return "'" + text
    return text


def _csv_restore(value: str) -> str:
    """_csv_safe'in eklediği tek tırnağı, YALNIZCA dışa aktarımın
    işaretlediği yerden geri alır.

    Koşullu olmanın nedeni: "'hello" gibi GERÇEKTEN tırnakla başlayan bir
    değeri bozmamak. Yalnız tırnak + formül tetikleyicisi düzeni, dışa
    aktarımın ürettiği tek örüntüdür, dolayısıyla gidiş-dönüş birebir."""
    text = "" if value is None else str(value)
    if text.startswith("'") and text[1:2] in _CSV_FORMULA_TRIGGERS:
        return text[1:]
    return text


def import_csv_entries(vault, path: str) -> int:
    """CSV'yi kasaya yazar, eklenen kayıt sayısını döndürür.

    encoding='utf-8-sig': Chrome/Brave dışa aktarımları UTF-8 BOM ile
    başlar; düz 'utf-8' bu BOM'u ilk sütun adının başına ekleyip o sütunu
    bulunamaz hâle getiriyordu.
    """
    batch = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            # Farklı tarayıcılar farklı sütun adları kullanır:
            #   GEM:  site, username, password
            #   Chrome/Brave/Edge: name, url, username, password, note
            site = _csv_restore(row.get("url") or row.get("site") or row.get("name") or "").strip()
            user = _csv_restore(row.get("username") or row.get("login")
                                or row.get("login_username") or "").strip()
            # Parola .strip() EDİLMEZ: boşluk geçerli bir parola
            # karakteridir ve sıyırma onu sessizce değiştiriyordu.
            pwd = _csv_restore(row.get("password") or row.get("login_password") or "")
            if site and user:
                batch.append((site, user, pwd))
    if batch:
        vault.add_entries_bulk(batch)
    return len(batch)


def export_csv_entries(vault, path: str) -> int:
    """Kasadaki tüm kayıtları DÜZ METİN CSV'ye yazar, satır sayısını döner.

    Güvenlik: dosya DÜZ METİN tüm parolaları içerdiği için 0600 izinle
    oluşturulur (yazma tamamlanınca chmod etmek, yazma süresince
    dünya-okunur kalan bir dosya bırakıyordu) ve her hücre formül
    enjeksiyonuna karşı _csv_safe ile etkisizleştirilir."""
    entries = vault.get_all_entries()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADERS_TR)
        for entry in entries:
            writer.writerow([_csv_safe(entry.get("site", "")),
                             _csv_safe(entry.get("username", "")),
                             _csv_safe(entry.get("password", ""))])
    secure_chmod(path)
    return len(entries)
