"""
Bir önceki oturumda açık kalan sekmelerin (normal/gizli olmayan pencere
için) kaydedilip bir sonraki açılışta kullanıcıya "geri yükle" olarak
teklif edilmesini sağlayan küçük bir modül.

Akış:
- Sekmeler değiştikçe MainWindow._save_open_session tüm normal pencerelerin
  (gizli pencereler hiç dahil edilmez) anlamlı sekmelerini `save_session()`
  ile diske yazar; böylece çökmede de oturum kurtarılabilir. Son pencere
  kapanırken closeEvent bir kez daha yazar. Açık anlamlı sekme yoksa dosya
  temizlenir.
- Bir sonraki açılışta window.py, `load_session()` ile bu listeyi okur;
  liste doluysa kullanıcıya modern bir onay kartı gösterilir (ya da
  "auto_restore_tabs" açıksa sorulmaz). "Hayır" denirse dosya silinir.
  Dosya karar verilmeden SİLİNMEZ. Soru süreç başına bir kez sorulur,
  "Yeni Pencere" ile açılan pencerelerde tekrarlanmaz.
"""

import json
import os

from gem_browser.paths import config_path, secure_chmod, log

SESSION_FILE = config_path("gem_session.json")


def save_session(urls: list) -> None:
    try:
        from gem_browser.paths import atomic_write_text
        atomic_write_text(SESSION_FILE, json.dumps({"tabs": urls}, indent=2, ensure_ascii=False))
        secure_chmod(SESSION_FILE)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass


def load_session() -> list:
    if not os.path.exists(SESSION_FILE):
        return []
    try:
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        tabs = data.get("tabs", []) if isinstance(data, dict) else []
        return [t for t in tabs if isinstance(t, str) and t]
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        return []


def clear_session() -> None:
    try:
        if os.path.exists(SESSION_FILE):
            os.remove(SESSION_FILE)
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass
