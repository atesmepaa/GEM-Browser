"""gem:// iç sayfalarının gönderebileceği EYLEM beyaz listeleri.

window.py'den AYRILDI: saf veri + saf fonksiyon. MainWindow'a, Qt'ye veya
başka bir modüle bağımlı değildir.

İki katman vardır ve İKİSİ DE ŞART:
  * _INTERNAL_PAGE_ACTIONS — "bu eylem adı hiçbir yerde geçerli mi?"
  * _INTERNAL_PAGE_ACTION_MAP — "ŞU sayfa bu eylemi gönderebilir mi?"
Tek başına global liste kullanılsaydı gem://history parola kasasını dışa
aktarabilir, yeni sekme ve PDF görüntüleyici (saldırgan içeriği işleyen
sayfalar) kasa yetkilerine erişirdi.
"""


_BOOKMARK_ACTIONS = frozenset({"request_add_bookmark", "request_remove_bookmark",
                               "request_edit_bookmark", "reorder_bookmarks",
                               "open_accent_settings", "omnibox_handoff"})
_INTERNAL_PAGE_ACTIONS = frozenset({
    "cancel",
    # ayarlar
    "save_settings", "pick_background", "clear_data", "set_default_browser",
    "set_accent",
    "ext_add_file", "ext_add_folder", "ext_toggle", "ext_remove",
    "adblock_exception_remove", "check_updates_now",
    # indirmeler
    "toggle_download", "cancel_download", "open_path", "show_in_folder",
    "clear_downloads",
    # geçmiş
    "open_url", "clear_history",
    # şifreler
    "unlock_vault", "add_password", "delete_password", "reveal_password",
    "change_password", "import_passwords_csv", "export_passwords_csv",
    # ilk açılış kurulumu ve veri aktarma
    "open_import", "setup_language", "setup_look", "setup_import",
    "setup_import_reset", "setup_close", "setup_finish",
    # hata sayfası
    "error_retry", "error_new_tab",
    # favoriler
    "bookmark_add", "bookmark_add_folder", "bookmark_edit", "bookmark_delete",
    "bookmark_move", "bookmark_import_html", "bookmark_export_html",
    "bookmark_select_folder",
    # gem://shortcuts
    "cancel",
})

# Sayfa BAŞINA yetki haritası. _INTERNAL_PAGE_ACTIONS "bu eylem var mı?"
# sorusunu yanıtlar; bu tablo "BU SAYFA bu eylemi gönderebilir mi?" sorusunu
# yanıtlar. İkisi gereklidir: yalnız global liste kullanılırsa gem://history
# parola kasasını dışa aktarabilir ve yeni sekme / PDF görüntüleyici
# (saldırgan içeriği işleyen sayfalar) kasa yetkilerine erişir.
# "cancel" tüm sayfalarda geçerlidir.
_INTERNAL_PAGE_ACTION_MAP = {
    "settings": frozenset({
        "cancel", "save_settings", "pick_background", "clear_data",
        "set_default_browser", "set_accent",
        "ext_add_file", "ext_add_folder", "ext_toggle", "ext_remove",
        "adblock_exception_remove", "check_updates_now", "open_import",
    }),
    # ESC ("cancel") bilerek yok: kurulum yanlışlıkla kapanmasın.
    "welcome": frozenset({
        "setup_language", "setup_look", "setup_import", "setup_import_reset",
        "setup_close", "setup_finish", "set_default_browser",
    }),
    "downloads": frozenset({
        "cancel", "toggle_download", "cancel_download", "open_path",
        "show_in_folder", "clear_downloads",
    }),
    "history": frozenset({"cancel", "open_url", "clear_history"}),
    "passwords": frozenset({
        "cancel", "unlock_vault", "add_password", "delete_password",
        "reveal_password", "change_password", "import_passwords_csv",
        "export_passwords_csv",
    }),
    # Favori yöneticisi: "open_url" yalnız YENİ SEKME açar (aynı eylem
    # geçmiş sayfasında da var); silme/taşıma yalnız kendi ağacını etkiler.
    "bookmarks": frozenset({
        "cancel", "open_url", "bookmark_add", "bookmark_add_folder",
        "bookmark_edit", "bookmark_delete", "bookmark_move",
        "bookmark_import_html", "bookmark_export_html",
        "bookmark_select_folder",
    }),
    # Kısayol yardımı salt-okunur: yalnız ESC (sekmeyi kapat) geçerli.
    "shortcuts": frozenset({"cancel"}),
    # Hata sayfası yalnız YENİDEN YÜKLEME yapabilir; "cancel" (ESC) bilerek
    # YOK: kullanıcı ESC'ye basınca sekme kapanıp hata sayfası kaybolur,
    # oysa geri gitmek/tekrar denemek daha anlamlı. Boş dönen ESC zararsız.
    "error": frozenset({"error_retry", "error_new_tab"}),
}


def _internal_action_allowed(host: str, action: str) -> bool:
    """Bu gem:// sayfası bu eylemi çalıştırabilir mi?

    host boşsa (sayfa gem:// değilse, ör. yeni sekme ya da PDF
    görüntüleyici) HİÇBİR iç eylem kabul edilmez — bu sayfalar yalnız
    _BOOKMARK_ACTIONS üzerinden konuşur."""
    return action in _INTERNAL_PAGE_ACTION_MAP.get(host or "", frozenset())
