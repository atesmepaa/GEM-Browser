"""
Favorilerin kalıcı deposu — KLASÖRLÜ AĞAÇ.

NEDEN AYRI BİR MODÜL
--------------------
Favoriler eskiden new_tab.py içinde DÜZ bir liste olarak tutuluyordu
([{"name":…, "url":…}]) ve yalnızca yeni sekme sayfasındaki kutucuklarda
görünüyordu. Başka tarayıcıdan geçiş yapan kullanıcı için klasör, arama,
sıralama ve HTML içe aktarma eksikti; bu modül o katmanı sağlar ve ESKİ
ÇAĞRILARLA UYUMLU kalır:
  * new_tab.load_bookmarks()  -> kök seviyedeki düz favori listesi
  * new_tab.save_bookmarks()  -> kök seviyeyi düz listeden kurar

DİSK BİÇİMİ
-----------
    {"version": 2, "tree": [node, …]}

    node (favori) : {"id", "name", "url", "added"}
    node (klasör) : {"id", "name", "children": [node, …], "added"}

ESKİ DOSYA (düz liste) otomatik olarak ağaca çevrilir; kullanıcının
favorileri kaybolmaz. Yeni biçim okunabilir ama YAZILMAZ (bkz. `load`):
aksi halde kullanıcının kaydı sessizce farklı bir şemaya dönüşür ve
`save_bookmarks` çağıran eski kod onu geri düz listeye indirgerdi.

GÜVENLİK
--------
* Ham HTML/SVG ASLA diske yazılmaz; içe aktarma yalnızca <a href> ve
  klasör adlarını okur (bkz. `_NetscapeHTMLParser`).
* Dosya 0600 izinle, atomik olarak yazılır (paths.atomic_write_text).
* Kimlikler (id) kullanıcı verisine karışmasın diye rastgele üretilir;
  gelişim/import süreçlerinde çakışma kontrolü yapılır.
"""

import html as html_mod
import json
import os
import time
import uuid
from html.parser import HTMLParser

from gem_browser.paths import atomic_write_text, config_path, secure_chmod, log

BOOKMARKS_FILE = config_path("bookmarks.json")
SCHEMA_VERSION = 2

# Dosya hiç yoksa kurulan başlangıç listesi (new_tab.py'deki eski varsayılan
# ile aynı: kullanıcı ilk açılışta kutucukları boş görmesin).
_DEFAULT_BOOKMARKS = [
    {"name": "GitHub", "url": "https://github.com"},
    {"name": "DuckDuckGo", "url": "https://duckduckgo.com"},
    {"name": "YouTube", "url": "https://youtube.com"},
]

# DÜĞÜM ALAN SINIRLARI. İçe aktarma/elle düzenleme sonrası hemen bozulmuş
# bir dosyayla uğraşmak yerine ilgili alanı sıfırlamak, sayfanın patlamasını
# engeller (aynı savunma password_manager.py'de de var).
_MAX_NAME = 200
_MAX_URL = 2048
_MAX_CHILDREN = 2000
_MAX_DEPTH = 12

_CACHE = None


# ---------------------------------------------------------------------------
# Düğüm yardımcıları
# ---------------------------------------------------------------------------

def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _now() -> int:
    return int(time.time())


def is_folder(node) -> bool:
    return isinstance(node, dict) and isinstance(node.get("children"), list)


def _clean_name(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:_MAX_NAME]


def _clean_url(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:_MAX_URL]


def _make_bookmark(name: str, url: str, added=None) -> dict:
    return {"id": _new_id(), "name": _clean_name(name) or _clean_url(url),
            "url": _clean_url(url), "added": int(added or _now())}


def _make_folder(name: str, added=None) -> dict:
    return {"id": _new_id(), "name": _clean_name(name) or "Klasör",
            "children": [], "added": int(added or _now())}


def _normalize(node, depth: int = 0) -> dict | None:
    """Tek bir ham düğümü kanonik biçime getirir; geçersizse None.

    Klasör özyinelemesi burada SINIRLANIR (derinlik + çocuk sayısı): içe
    aktarma HTML'i elle düzenlmişse on binlerce iç içe <DL> üretebilir ve
    Python'ın özyineleme sınırı (~1000) aşılınca tüm klasör ağacı
    yüklenemez hale gelirdi.
    """
    if not isinstance(node, dict) or depth > _MAX_DEPTH:
        return None
    raw_url = _clean_url(node.get("url"))
    raw_children = node.get("children")
    if isinstance(raw_children, list):
        folder = _make_folder(node.get("name") or "")
        folder["id"] = str(node.get("id") or folder["id"])
        try:
            folder["added"] = int(node.get("added") or folder["added"])
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            pass
        for child in raw_children[:_MAX_CHILDREN]:
            normalized = _normalize(child, depth + 1)
            if normalized is not None:
                folder["children"].append(normalized)
        return folder
    if not raw_url:
        return None
    bookmark = _make_bookmark(node.get("name") or "", raw_url, node.get("added"))
    # Kimlik korunur: yönetici sayfasındaki düğmeler (id ile çalışır)
    # yeniden yüklemeden sonra da aynı kaydı hedefleyebilsin.
    bookmark["id"] = str(node.get("id") or bookmark["id"])
    return bookmark


def _normalize_tree(raw) -> list:
    if not isinstance(raw, list):
        return []
    out = []
    for node in raw[:_MAX_CHILDREN * 4]:
        normalized = _normalize(node)
        if normalized is not None:
            out.append(normalized)
    return out


# ---------------------------------------------------------------------------
# Okuma / yazma
# ---------------------------------------------------------------------------

def _migrate(data) -> list:
    """Eski düz liste / bozuk veri -> kanonik ağaç."""
    if isinstance(data, dict):
        return _normalize_tree(data.get("tree"))
    return _normalize_tree(data)


def load() -> list:
    """Favori ağacını döndürür (kök düğüm listesi). Sonuç KOPYALANIR."""
    global _CACHE
    if _CACHE is not None:
        return _copy_tree(_CACHE)
    tree = []
    if os.path.exists(BOOKMARKS_FILE):
        try:
            with open(BOOKMARKS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            tree = _migrate(data)
        except Exception:
            log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
            tree = []
    if not tree:
        # Dosya yok, bozuk ya da tamamen geçersiz: kullanıcı favorilerini
        # SİLME, başlangıç listesine düş (new_tab.py'deki eski davranış).
        tree = [_make_bookmark(b["name"], b["url"]) for b in _DEFAULT_BOOKMARKS]
        _CACHE = tree
        return _copy_tree(tree)
    _CACHE = tree
    return _copy_tree(tree)


def _copy_tree(nodes) -> list:
    return json.loads(json.dumps(nodes))


def save(tree) -> bool:
    """Ağacı diske yazar. True: kaydedildi."""
    global _CACHE
    normalized = _normalize_tree(tree)
    payload = {"version": SCHEMA_VERSION, "tree": normalized}
    try:
        atomic_write_text(BOOKMARKS_FILE,
                          json.dumps(payload, indent=4, ensure_ascii=False))
        secure_chmod(BOOKMARKS_FILE)
    except OSError:
        log.exception("OSError — beklenmeyen hata (sessizce yutuldu)")
        return False
    _CACHE = normalized
    return True


def invalidate() -> None:
    """Önbelleği düşürür (bir başka pencerede değişiklik olduktan sonra)."""
    global _CACHE
    _CACHE = None


# ---------------------------------------------------------------------------
# Düz (uyumluluk) görünümler
# ---------------------------------------------------------------------------

def root_bookmarks() -> list:
    """Yalnızca KÖK seviyedeki favoriler, düz [{"name","url"}] biçiminde.

    Yeni sekme sayfası ve adres çubuğu önerileri klasör hiyerarşisini
    göstermez; onlar için bu görünüm kullanılır.
    """
    return [{"name": n.get("name") or n.get("url"),
             "url": n.get("url") or ""}
            for n in load() if not is_folder(n) and n.get("url")]


def all_bookmarks() -> list:
    """TÜM ağaçtaki favoriler, sıra korunarak düzleştirilmiş.

    Her kayıt: {"id","name","url","added","path": [klasör adları…],
    "parent": <üst klasör id'si veya None>}
    """
    out = []

    def walk(nodes, path, parent_id):
        for node in nodes:
            if is_folder(node):
                walk(node["children"], path + [node.get("name") or ""], node["id"])
            elif node.get("url"):
                out.append({"id": node["id"], "name": node.get("name") or node["url"],
                            "url": node["url"], "added": node.get("added") or 0,
                            "path": list(path), "parent": parent_id})
    walk(load(), [], None)
    return out


def flatten_folders(tree=None) -> list:
    """[(id, "Klasör / Alt", derinlik), …] — yönetici sayfasının kenar
    çubuğu ve "taşı" menüsü bunu kullanır."""
    tree = load() if tree is None else tree
    out = []

    def walk(nodes, prefix, depth):
        for node in nodes:
            if not is_folder(node):
                continue
            name = node.get("name") or ""
            label = f"{prefix}{name}" if prefix else name
            out.append((node["id"], label, depth))
            walk(node["children"], label + " / ", depth + 1)
    walk(tree, "", 0)
    return out


# ---------------------------------------------------------------------------
# Arama / düzenleme
# ---------------------------------------------------------------------------

def locate(node_id: str, tree=None):
    """(düğüm, üst klasör id'si, üst liste, indeks) döndürür; yoksa None.

    `find_node` bunun üzerine kuruludur; üst klasör id'si gereken yerlerde
    ("hangi klasördeyim?") kullanılır.
    """
    if not node_id:
        return None
    tree = load() if tree is None else tree

    def walk(nodes, parent_id):
        for index, node in enumerate(nodes):
            if node.get("id") == node_id:
                return node, parent_id, nodes, index
            if is_folder(node):
                found = walk(node["children"], node["id"])
                if found:
                    return found
        return None
    return walk(tree, None)


def find_node(node_id: str, tree=None):
    """(node, üst liste, indeks) döndürür; bulunamazsa None.

    Arama sonucu doğrudan ağaç nesnesine referans verir; çağıran değiştirmek
    isterse `save()` ile kalıcılaştırır (kopya döndürmek, yüzlerce çağrıda
    gereksiz JSON kopyası demek).
    """
    found = locate(node_id, tree)
    if found is None:
        return None
    return found[0], found[2], found[3]


def find_by_url(url: str):
    """URL'e göre ilk kaydı bulur: (node, üst liste, indeks)."""
    target = _clean_url(url)
    if not target:
        return None
    tree = load()

    def walk(nodes):
        for index, node in enumerate(nodes):
            if not is_folder(node) and node.get("url") == target:
                return node, nodes, index
            if is_folder(node):
                found = walk(node["children"])
                if found:
                    return found
        return None
    return walk(tree)


def add_bookmark(name: str, url: str, parent_id=None) -> dict | None:
    """Yeni favori ekler. parent_id None ise kök seviyeye."""
    url = _clean_url(url)
    if not url:
        return None
    tree = load()
    node = _make_bookmark(name, url)
    if parent_id:
        found = find_node(parent_id, tree)
        if found is None or not is_folder(found[0]):
            return None
        found[0]["children"].append(node)
    else:
        tree.append(node)
    if not save(tree):
        return None
    return node


def add_folder(name: str, parent_id=None) -> dict | None:
    tree = load()
    node = _make_folder(name)
    if parent_id:
        found = find_node(parent_id, tree)
        if found is None or not is_folder(found[0]):
            return None
        found[0]["children"].append(node)
    else:
        tree.append(node)
    if not save(tree):
        return None
    return node


def edit_bookmark(node_id: str, name: str, url: str) -> bool:
    url = _clean_url(url)
    if not url:
        return False
    tree = load()
    found = find_node(node_id, tree)
    if found is None or is_folder(found[0]):
        return False
    found[0]["name"] = _clean_name(name) or url
    found[0]["url"] = url
    return save(tree)


def edit_folder(node_id: str, name: str) -> bool:
    tree = load()
    found = find_node(node_id, tree)
    if found is None or not is_folder(found[0]):
        return False
    found[0]["name"] = _clean_name(name) or found[0].get("name") or "Klasör"
    return save(tree)


def delete(node_id: str) -> bool:
    tree = load()
    found = find_node(node_id, tree)
    if found is None:
        return False
    _, siblings, index = found
    siblings.pop(index)
    return save(tree)


def _is_descendant(ancestor_id: str, candidate_id: str, tree) -> bool:
    """`candidate_id`, `ancestor_id` altındaki bir düğüm mü?"""
    found = find_node(ancestor_id, tree)
    if found is None:
        return False

    def walk(nodes):
        for node in nodes:
            if node.get("id") == candidate_id:
                return True
            if is_folder(node) and walk(node["children"]):
                return True
        return False
    return walk(found[0].get("children") or [])


def move(node_id: str, dest_parent_id=None) -> bool:
    """Düğümü hedef klasöre taşır (None = kök).

    Klasörü kendi içine/altına taşımak ağacı DÖNGÜYE çevirir ve sonraki
    her yazma sonsuz özyinelemeye takılır; bu yüzden hedef, kaynağın kendisi
    ya da soyu olamaz.
    """
    tree = load()
    found = find_node(node_id, tree)
    if found is None:
        return False
    node, siblings, index = found
    dest_children = tree
    if dest_parent_id:
        if dest_parent_id == node_id:
            return False
        dest = find_node(dest_parent_id, tree)
        if dest is None or not is_folder(dest[0]):
            return False
        if is_folder(node) and _is_descendant(node_id, dest_parent_id, tree):
            return False
        dest_children = dest[0]["children"]
    siblings.pop(index)
    dest_children.append(node)
    return save(tree)


def reorder_root(urls) -> bool:
    """KÖK seviyedeki favorileri verilen URL sırasına göre yeniden diz.

    Klasörler yerinde kalır: yalnızca kök favorilerin DURDUĞU konumlar,
    yeni sırayla doldurulur. Aksi halde sürükle-bırak bir klasörü yeni bir
    ana klasörün altına "itmiş" gibi görünürdü.
    """
    order = [u for u in (urls or []) if isinstance(u, str)]
    if len(order) < 2:
        return False
    tree = load()
    slots = [i for i, node in enumerate(tree) if not is_folder(node)]
    if len(slots) < 2:
        return False
    by_url = {node["url"]: node for i, node in enumerate(tree)
              if not is_folder(node)}
    if any(u not in by_url for u in order):
        # Düzenleme sırasında bir kayıt silinmiş/yenilenmiş olabilir:
        # sıralamayı bozmak yerine işlemi reddet (mevcut davranış).
        return False
    for slot, url in zip(slots, order):
        tree[slot] = by_url[url]
    return save(tree)


def set_root_bookmarks(flat) -> bool:
    """ESKİ API: düz favori listesiyle kök seviyeyi kurar.

    new_tab.save_bookmarks() bunu çağırır. Klasörler korunur; yalnızca kök
    seviyedeki favoriler verilen listeyle değiştirilir.
    """
    wanted = []
    for item in (flat or []):
        if not isinstance(item, dict):
            continue
        url = _clean_url(item.get("url"))
        if url:
            wanted.append((_clean_name(item.get("name")) or url, url))
    tree = load()
    folders = [n for n in tree if is_folder(n)]
    rebuilt = [_make_bookmark(name, url) for name, url in wanted]
    return save(folders + rebuilt)


# ---------------------------------------------------------------------------
# HTML (Netscape) içe aktarma — Chrome & Firefox aynı biçimi dışa aktarır
# ---------------------------------------------------------------------------

class _NetscapeHTMLParser(HTMLParser):
    """Chrome/Firefox "Bookmarks" dışa aktarımını kayıt listesine çevirir.

    Biçim iç içe <DL> listeleri ve <H3> klasör başlıklarından oluşur; her
    <A HREF="..."> bir favoridir. Bir kaydın klasör yolu, gezerken tutulan
    yığındaki ("_stack") adlardan gelir.

    YIĞIN KURALI: <DL> açılışı derinliği 1 artırır ve arkasından gelen
    <H3> klasörünü yığına iter; </DL> derinliği azaltır ve yığın
    "derinlik-1"in üzerine düşene kadar boşaltılır. Böylece H3'ün hemen
    ardından <DL> GELMEYEN (boş klasör) durumunda yanlış yol kaydedilmez:
    o klasör `_empty_folders` listesine yazılır, yığını kirletmez.

    Ham HTML KOPYALANMAZ; öznitelik değerleri html.unescape ile temizlenir
    (Chrome "A & B" gibi başlıkları &amp; ile yazar).
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        # Tek SIRA koruyan liste: klasörler de bağlantılar da belgenin
        # geçtiği sırayla buraya yazılır. Böylece içe aktarımda bir klasörün
        # içindeki öğelerin SIRASI korunur (klasörleri ayrı bir listeye
        # toplamak, içeride "önce klasörler, sonra bağlantılar" diye
        # yeniden sıralardı).
        self.items = []         # [{"kind": "bookmark"|"folder", …}]
        self._stack = []
        self._depth = 0
        self._pending_h3 = None
        self._pending_url = None
        self._pending_added = None
        self._text = []
        self._in_h3 = False

    # -- etiket olayları ------------------------------------------------
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = {k.lower(): (v or "") for k, v in attrs}
        if tag == "dl":
            self._depth += 1
            if self._pending_h3 is not None:
                self._open_folder(self._pending_h3)
                self._pending_h3 = None
        elif tag == "dt":
            # <DT> geldiği hâlde <H3>'ün ardından <DL> yok: klasör boş.
            self._flush_empty_folder()
        elif tag == "h3":
            self._in_h3 = True
            self._text = []
        elif tag == "a":
            href = (attrs.get("href") or "").strip()
            if href and not href.lower().startswith(("place:", "javascript:", "about:")):
                self._pending_url = href
                self._pending_added = attrs.get("add_date")
                self._text = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "h3":
            self._in_h3 = False
            self._pending_h3 = self._clean(self._text)
            self._text = []
        elif tag == "dl":
            self._flush_empty_folder()
            if self._depth > 0:
                self._depth -= 1
            while len(self._stack) > max(self._depth - 1, 0):
                self._stack.pop()
        elif tag == "a":
            self._flush_link()

    def handle_data(self, data):
        if self._in_h3 or self._pending_url is not None:
            self._text.append(data)

    # -- iç durum --------------------------------------------------------
    def _open_folder(self, name: str):
        """Klasör bildirimi: belge sırasına yaz + bağlantı yoluna ekle."""
        if name:
            self.items.append({"kind": "folder", "path": list(self._stack),
                               "name": name})
            self._stack.append(name)

    def _flush_empty_folder(self):
        # <H3> görüldü ama arkasında <DL> GELMEDİ: iç içe olmayan klasör.
        # Yalnız belgeye yazılır, yığın kirletilmez (yoksa sonraki tüm
        # bağlantılar yanlış klasöre düşerdi).
        if self._pending_h3 is None:
            return
        name = self._pending_h3
        if name:
            self.items.append({"kind": "folder", "path": list(self._stack),
                               "name": name})
        self._pending_h3 = None

    def _flush_link(self):
        if self._pending_url is None:
            return
        name = self._clean(self._text) or self._pending_url
        try:
            added = int(self._pending_added or 0)
        except (TypeError, ValueError):
            log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
            added = 0
        self.items.append({"kind": "bookmark", "path": list(self._stack),
                           "name": name, "url": self._pending_url, "added": added})
        self._pending_url = None
        self._pending_added = None
        self._text = []

    @staticmethod
    def _clean(chunks) -> str:
        return _clean_name("".join(chunks))

    def close(self):
        super().close()
        self._flush_link()
        self._flush_empty_folder()


def parse_bookmarks_html(text: str) -> list:
    """Netscape biçimindeki HTML metninden ÖĞE listesi üretir.

    Her öge: {"kind": "bookmark", "path", "name", "url", "added"} veya
    {"kind": "folder", "path", "name"}. Klasörler de taşınır: içe aktarımda
    yalnızca bağlantılar gelirse kullanıcının klasör yapısı sessizce
    düzleşir (Chrome'dan geçen kullanıcı için en can sıkıcı sonuç).
    """
    parser = _NetscapeHTMLParser()
    try:
        parser.feed(text or "")
        parser.close()
    except Exception:
        log.exception("Exception — beklenmeyen hata (sessizce yutuldu)")
        pass
    out = []
    for entry in parser.items:
        if entry.get("kind") == "folder":
            out.append({"kind": "folder",
                        "path": [p for p in entry.get("path", []) if p],
                        "name": entry.get("name") or ""})
            continue
        url = _clean_url(entry.get("url"))
        if not url or not url.lower().startswith(("http://", "https://", "file://",
                                                 "ftp://", "gem://", "about:", "chrome://")):
            continue
        out.append({"kind": "bookmark",
                    "path": [p for p in entry.get("path", []) if p],
                    "name": entry.get("name") or url, "url": url,
                    "added": entry.get("added") or 0})
    return [item for item in out if item["kind"] == "folder" or item.get("name")]


def read_html_file(path: str) -> list:
    """HTML dosyasını okuyup öğe listesine çevirir.

    Kodlama: Chrome/Firefox UTF-8 yazar; eski dosyalarda UTF-16 çıkabilir,
    o durumda latin-1'e düşülür (dosyanın TAMAMINI kaybetmektense yanlış
    karakterli başlıklar daha iyidir).
    """
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:3] == b"\xef\xbb\xbf":
        text = raw[3:].decode("utf-8", "replace")
    elif raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "replace")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            log.exception("UnicodeDecodeError — beklenmeyen hata (sessizce yutuldu)")
            text = raw.decode("latin-1")
    lowered = text.lower()
    if "<a " not in lowered and "<dt" not in lowered:
        # Muhtemelen JSON dışa aktarımı (bazı araçlar .html uzantısı verir).
        stripped = html_mod.unescape(text.strip())
        if stripped[:1] in "[{":
            return _parse_json_export(stripped)
    return parse_bookmarks_html(text)


def _parse_json_export(text: str) -> list:
    """Firefox'un JSON biçimli dışa aktarımı (kök sözlük + children)."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        log.debug("TypeError, ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
        return []
    out = []

    def walk(nodes, path):
        if not isinstance(nodes, list):
            return
        for node in nodes[:_MAX_CHILDREN]:
            if not isinstance(node, dict):
                continue
            title = _clean_name(node.get("title"))
            if isinstance(node.get("children"), list):
                if title:
                    out.append({"kind": "folder", "path": list(path), "name": title})
                walk(node["children"], path + [title])
            else:
                url = _clean_url(node.get("uri") or node.get("url"))
                if url:
                    out.append({"kind": "bookmark",
                                "path": [p for p in path if p],
                                "name": title or url, "url": url, "added": 0})
    if isinstance(data, dict):
        walk(data.get("children"), [])
    else:
        walk(data, [])
    return out


def _canonical_url(url: str) -> str:
    """Yalnız AYNI kaydı saymak için kullanılan normalleştirme.

    Chrome dışa aktarımları kök adresi "/" ile yazar ("https://github.com/")
    ama kullanıcının elle eklediği kayıtta "/" yoktur. Bu fark görünmezse
    içe aktarma, kullanıcının zaten sahip olduğu her kök adresi ikinci kez
    ekler.
    """
    url = _clean_url(url)
    if not url:
        return ""
    lowered = url.lower()
    for scheme in ("https://", "http://", "ftp://"):
        if lowered.startswith(scheme):
            rest = url[len(scheme):]
            if "/" not in rest:
                return scheme + rest + "/"
            break
    return url


def import_html(path: str) -> dict:
    """HTML içe aktarır. Dönüş: {"count", "folders", "skipped", "error"}"""
    try:
        items = read_html_file(path)
    except (OSError, ValueError) as exc:
        log.exception("OSError, ValueError — beklenmeyen hata (sessizce yutuldu)")
        return {"count": 0, "folders": 0, "skipped": 0, "error": str(exc)}
    return import_items(items)


def import_items(items: list) -> dict:
    """[{"kind", "path", "name", "url", "added"}] listesini ağaca ekler; var
    olan adresler atlanır. Dönüş import_html ile aynıdır."""
    tree = load()
    existing_urls = {_canonical_url(n.get("url")) for n in all_bookmarks()}
    created_folders = 0
    # Aynı adlı klasörü iki kez yaratmamak için (yol, ad) -> düğüm haritası.
    folder_cache = {}

    def resolve_folder(path_parts):
        nonlocal created_folders
        children = tree
        parent = None
        for part in path_parts:
            key = (parent, part)
            cached = folder_cache.get(key)
            if cached is None:
                cached = None
                for node in children:
                    if is_folder(node) and node.get("name") == part:
                        cached = node
                        break
                if cached is None:
                    cached = _make_folder(part)
                    children.append(cached)
                    created_folders += 1
                folder_cache[key] = cached
            children = cached["children"]
            parent = cached["id"]
        return children

    added = skipped = 0
    for item in items:
        if item.get("kind") == "folder":
            resolve_folder(item["path"] + [item["name"]])
            continue
        url = item["url"]
        if _canonical_url(url) in existing_urls:
            skipped += 1
            continue
        children = resolve_folder(item["path"])
        children.append(_make_bookmark(item["name"], url, item.get("added")))
        existing_urls.add(_canonical_url(url))
        added += 1
    if added or created_folders:
        save(tree)
    return {"count": added, "folders": created_folders, "skipped": skipped,
            "error": ""}


def export_html(tree=None) -> str:
    """Favorileri Netscape HTML biçimine çevirir (yedek/taşıma için).

    Bu HTML'nin kendisi diske yazılmaz; çağıran (window.py) yalnızca
    kullanıcı bir dosya seçtiğinde yazar.
    """
    tree = load() if tree is None else tree
    out = ["<!DOCTYPE NETSCAPE-Bookmark-file-1>",
           "<!-- GEM Browser favorileri -->",
           '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
           "<TITLE>Bookmarks</TITLE>", "<H1>Bookmarks</H1>", "<DL><p>"]

    def escape(value):
        return html_mod.escape(value or "", quote=True)

    def walk(nodes, depth):
        for node in nodes:
            if is_folder(node):
                out.append("    <DT><H3>%s</H3>" % escape(node.get("name")))
                out.append("    <DL><p>")
                walk(node["children"], depth + 1)
                out.append("    </DL><p>")
            elif node.get("url"):
                added = int(node.get("added") or 0)
                out.append('    <DT><A HREF="%s" ADD_DATE="%d">%s</A>'
                           % (escape(node["url"]), added, escape(node.get("name"))))
    walk(tree, 0)
    out.append("</DL><p>")
    return "\n".join(out)