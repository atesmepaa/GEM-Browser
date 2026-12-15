"""
Kalıcı gezinme geçmişi.

bookmarks.json / gem_downloads.json ile aynı desen: basit bir JSON dosyası,
gem_browser config dizininde saklanıyor. Eskiden `session_history` sadece
bellekte tutuluyordu ve uygulama kapanınca kayboluyordu; artık disk
üzerinde kalıcı, tarih/başlıkla birlikte tutuluyor.

Gizlilik notu: gizli (incognito) pencerelerden hiçbir zaman buraya yazım
yapılmaz — bu çağıran taraf (window.py) tarafından garanti edilir.
"""

import json
import os
import time

from gem_browser.paths import config_path, secure_chmod, log

HISTORY_FILE = config_path("gem_history.json")

# Sınırsız büyümesin diye üst sınır. 10.000 girdi (url+başlık+zaman damgası)
# bile birkaç MB'ı geçmez, günlük kullanım için fazlasıyla yeterli.
MAX_HISTORY_ENTRIES = 10_000

# Kullanıcının geçmişi son kez TEMİZLEDİĞİ an. Bu süreçteki tüm pencereler
# aynı modülü paylaştığı için tek bir zaman damgası yeterlidir: temizleme
# sonrasında başka bir pencerenin bayat bellek listesi yazmaya çalışsa
# save_history bu damgadan eski girdileri eler (aksi halde "geçmişi temizle"
# sessizce kendini geri alıyordu).
_CLEARED_AT = 0.0


def load_history() -> list:
    """Diskteki geçmişi, en eskiden en yeniye sıralı liste olarak döndürür."""
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    # Bozuk/elle düzenlenmiş dosyada add_entry'in
                    # entries[-1].get(...) çağrısı AttributeError ile
                    # çökmesin; yalnızca geçerli girdileri kabul et.
                    return [e for e in data
                            if isinstance(e, dict) and isinstance(e.get("url"), str) and e["url"]]
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            pass
    return []


def save_history(entries: list) -> None:
    """Geçmişi diske yazar.

    ÇOKLU PENCERE KORUMASI: her normal pencere bellekte kendi tam kopyasını
    tutar ve üç saniyelik _flush_history ile yazar. Düz yazımda, daha önce
    açılmış bir pencere kendi bayat listesiyle yazınca diğer pencerenin
    o arada kaydettiği ziyaretler SILINIYORDU (sessiz veri kaybı).

    Bu yüzden yazmadan önce diskteki güncel içerik okunur ve birleştirilir.
    Birleştirme iki kurala uyar:

    1. TEKİLLEŞTİRME ANAHTARI SADECE 'url'. add_entry, aynı sayfa yeniden
       yüklendiğinde son satırı GÜNCELLEYİp timestamp'ı tazeler; yani
       (url, timestamp) anahtarı her F5'te yeni bir satır üretiyordu ve
       geçmiş aynı adres için tıklı tıklı şişiyordu. Artık url başına tek
       satır tutulur, en YENİ timestamp kazanır.

    2. TEMİZLEME KORUMASI. clear_history() bir zaman damgası kaydeder;
       bu damgadan ESKİ girdiler birleştirmede düşürülür. Aksi halde
       'geçmişi temizle' sonrasında başka bir pencerenin bayat bellek
       listesi yazınca silinen kayıtlar GERİ GELİYORDU — gizlilik
       özelliği sessizce kendini götürüyordu.

    Temizleme sonrası tüm listeler boş olduğundan (entries == []) kayıp
    girdi birleştirmesi yapılmaz."""
    try:
        from gem_browser.paths import atomic_write_text
        to_write = entries
        if entries:
            disk = load_history()
            pool = list(disk) + list(entries)
            # (1) temizleme damgasından eski olanları ele
            if _CLEARED_AT:
                pool = [e for e in pool
                        if (e.get("timestamp") or 0) >= _CLEARED_AT]
            # geçerli girdiler
            pool = [e for e in pool
                    if isinstance(e, dict) and isinstance(e.get("url"), str) and e["url"]]
            # (2) url başına tek satır: en yeni timestamp kazanır
            newest = {}
            for entry in pool:
                key = entry["url"]
                prev = newest.get(key)
                if prev is None or (entry.get("timestamp") or 0) > (prev.get("timestamp") or 0):
                    newest[key] = entry
            merged = sorted(newest.values(), key=lambda e: e.get("timestamp") or 0)
            if len(merged) > MAX_HISTORY_ENTRIES:
                merged = merged[-MAX_HISTORY_ENTRIES:]
            to_write = merged
        atomic_write_text(HISTORY_FILE, json.dumps(to_write, indent=2, ensure_ascii=False))
        secure_chmod(HISTORY_FILE)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass


def add_entry(entries: list, url: str, title: str = "", save: bool = True) -> list:
    """
    Verilen listeye (bellekteki güncel geçmiş) yeni bir ziyareti ekler;
    save=True ise diske yazar. Hızlı gezinmede her yüklemede tüm geçmiş
    dosyasını yazmamak için arayüz save=False geçirip gecikmeli olarak
    save_history() çağırabilir (bkz. window.py _flush_history).
    Aynı sayfada art arda gelen güncellemeler (ör. sekme başlığı sayfa
    yüklendikten sonra değişirse) yeni bir satır açmak yerine son satırı
    günceller. Güncellenmiş listeyi döndürür.
    """
    if entries and entries[-1].get("url") == url:
        entries[-1]["title"] = title or entries[-1].get("title", "")
        entries[-1]["timestamp"] = time.time()
    else:
        entries.append({"url": url, "title": title or url, "timestamp": time.time()})

    if len(entries) > MAX_HISTORY_ENTRIES:
        entries = entries[-MAX_HISTORY_ENTRIES:]

    if save:
        save_history(entries)
    return entries


def import_entries(entries: list) -> tuple:
    """Başka tarayıcının geçmişini ekler: (yeni kayıt sayısı, güncel liste).

    Bu oturumda geçmiş temizlendiyse save_history eski tarihli kayıtları eler;
    kullanıcı onları şimdi BİLEREK getirdiği için damga sıfırlanır. Çağıran,
    açık pencerelerin listesini dönen listeyle değiştirmelidir."""
    global _CLEARED_AT
    known = {e["url"] for e in load_history()}
    _CLEARED_AT = 0.0
    save_history(entries)
    merged = load_history()
    return sum(1 for e in merged if e["url"] not in known), merged


def clear_history() -> list:
    global _CLEARED_AT
    # Tam temizleme anı. Tampon EKLENMEZ: küçük bir marj, temizlemeden
    # hemen sonra yapılan meşru bir ziyareti de "eski" sayıp düşürürdü.
    # Karşılaştırma kesin "<" ile yapılır, böylece aynı anda kaydedilen
    # bir ziyaret korunur.
    _CLEARED_AT = time.time()
    save_history([])
    return []
