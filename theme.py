"""
Uygulama genelinde kullanılan "vurgu" (accent) rengini tek bir yerden
hesaplayan yardımcı modül.

Öncesinde bu renk (#3daee9 koyu temada, #0078d7 açık temada) window.py,
permissions.py, modern_popup.py, password_manager.py, new_tab.py gibi
birçok dosyaya tek tek sabit kodlanmıştı. Artık kullanıcı Ayarlar'dan
kendi rengini seçebildiği için hepsi bu modülden okuyor — böylece renk
her yerde tutarlı kalıyor ve "Varsayılana Döndür" tek bir yerde
(BrowserSettings.current["accent_color"] = "") yönetiliyor.
"""

import re

from gem_browser.paths import log  # noqa: E402

DEFAULT_ACCENT_DARK = "#3daee9"
DEFAULT_ACCENT_LIGHT = "#0078d7"

# Ayarlar > Görünüm > Vurgu Rengi için hazır yuva paleti.
# Sıra önemsiz; (hex, ad(tr), ad(en)) üçlüleri. Koyu zemin (#0e0e10)
# üzerinde okunacak kadar doygun ama AŞIRI parlak olmayan renkler seçildi:
# hepsi `--accent`ten türetilen %15/%35'lik katmanların okunabilirliğini
# bozmayacak kadar orta tonlu.
ACCENT_PRESETS = (
    ("#3daee9", "Elmas Mavisi", "Gem Blue"),
    ("#4f8ff7", "Kraliyet Mavisi", "Royal Blue"),
    ("#2bb3a3", "Turkuaz", "Teal"),
    ("#4bb87c", "Zümrüt", "Emerald"),
    ("#c2b23a", "Limon", "Lemon"),
    ("#e08b3c", "Kehribar", "Amber"),
    ("#d9605b", "Mercan", "Coral"),
    ("#c862b4", "Fuşya", "Magenta"),
    ("#9179d6", "Lavanta", "Lavender"),
    ("#9aa0a6", "Grafit", "Graphite"),
)

# Qt Style Sheet (QSS) `color-mix()`'i TANIMAZ — orada türevleri Python
# tarafında üretmek gerekir. Web tarafında (new_tab / gem:// sayfaları)
# türevler doğrudan `color-mix(in srgb, var(--accent) N%, transparent)`
# ile --accent'ten hesaplanır; buradaki yüzdeler aynı değerlerin QSS
# karşılığıdır. Tek kaynak olsun diye yüzdeler burada sabitleniyor.
ACCENT_SOFT_PCT = 0.15
ACCENT_GLOW_PCT = 0.35


def default_accent_for_theme(ui_theme: str) -> str:
    return DEFAULT_ACCENT_LIGHT if ui_theme == "light" else DEFAULT_ACCENT_DARK


def preset_hexes() -> list:
    """Ayarlar sayfasındaki hazır renk yuvası (yalnız hex değerleri)."""
    return [item[0] for item in ACCENT_PRESETS]


def preset_label(hex_color: str, lang: str = "tr") -> str:
    """Yuvanın görünen adı — eşleşme yoksa boş string."""
    want = hex_color.lower().strip() if isinstance(hex_color, str) else ""
    index = 2 if lang == "tr" else 1
    for item in ACCENT_PRESETS:
        if item[0].lower() == want:
            return item[index]
    return ""


def get_accent_color(settings_dict: dict) -> str:
    """`settings_dict`, tipik olarak `BrowserSettings().current` sözlüğüdür.
    Kullanıcı özel bir renk seçmediyse (alan boş/None ise) aktif temaya göre
    varsayılana döner — "Varsayılana Döndür" butonu sadece bu alanı
    boşaltmak kadar basit hale gelir.

    `accent_color` alanı BURAYA ÇEVRİLMEZ. Bu fonksiyon tema, yeni sekme
    ve gem:// sayfalarının CSS'ini üretirken çağrılır ve oradan gelen
    sözlük her zaman kullanıcı kontrollü değildir. Bozuk/elle düzenlenmiş
    bir ayar dosyasında `accent_color` sayı olursa `(value or "").strip()`
    AttributeError veriyordu; bu da `_theme_css` üzerinden TÜM gem://
    sayfalarını (ayarlar, geçmiş, indirmeler, parolalar, favoriler…) boş
    ekranla düşürüyordu — kullanıcı sayfayı açıyor, boş pencere görüyor,
    nedenini göremiyor. Bozuk tip sessizce yok sayılıp varsayılana döner."""
    settings_dict = settings_dict or {}
    custom = settings_dict.get("accent_color")
    if not isinstance(custom, str):
        custom = ""
    custom = custom.strip()
    if _is_valid_hex_color(custom):
        return custom
    return default_accent_for_theme(settings_dict.get("ui_theme", "dark"))


_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def is_valid_hex_color(value: str) -> bool:
    """Tam olarak #rrggbb biçiminde mi?

    int(value[1:], 16) üzerinden doğrulama YETERSİZDİ: Python 3.6+'da
    int() rakam ayırıcı olarak alt çizgiyi kabul eder, bu yüzden
    "#12_456" (uzunluk 7, '#' ile başlıyor) geçerli sayılıyordu. Ayar
    kabul edildikten sonra _rgb() "int('_4', 16)" üzerinde patlıyor ve
    lighten()/to_rgba()/readable_text_color() sessizce varsayılanlara
    düşüyordu — vurgu rengi arayüzün farklı yerlerinde tutarsız
    görünüyordu.

    `isinstance` kontrolü de eklenmiştir: `re.match()` bir sayıyı kabul
    etmez ve bozuk/elle düzenlenmiş bir ayar dosyasında accent_color sayı
    olduğunda burada TypeError veriyordu."""
    return (isinstance(value, str) and bool(value)
            and bool(_HEX_COLOR_RE.match(value)))


# Geri uyumluluk / modül içi kullanım için.
_is_valid_hex_color = is_valid_hex_color


def _rgb(hex_color: str):
    hex_color = (hex_color or "").lstrip("#")
    if len(hex_color) != 6:
        return None
    try:
        return int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
    except ValueError:
        log.debug("ValueError — beklenen durum (sessizce yutuldu)", exc_info=True)
        return None


def _clamp(v: int) -> int:
    return max(0, min(255, v))


def lighten(hex_color: str, amount: float = 0.18) -> str:
    """Hover durumları için basit hex renk açma (amount: 0..1)."""
    rgb = _rgb(hex_color)
    if rgb is None:
        return "#4dbef9"
    r, g, b = rgb
    r = _clamp(int(r + (255 - r) * amount))
    g = _clamp(int(g + (255 - g) * amount))
    b = _clamp(int(b + (255 - b) * amount))
    return f"#{r:02x}{g:02x}{b:02x}"


def to_rgba(hex_color: str, alpha: float) -> str:
    """CSS `rgba(...)` string'i — new_tab.py'deki "glow" efekti gibi
    yerlerde kullanılıyor."""
    rgb = _rgb(hex_color)
    if rgb is None:
        return f"rgba(61, 174, 233, {alpha})"
    r, g, b = rgb
    return f"rgba({r}, {g}, {b}, {alpha})"


def readable_text_color(hex_color: str) -> str:
    """Vurgu rengi ÜZERİNE konacak metnin rengi.

    Eşik değil, doğrudan KONTRAST ORANI karşılaştırması: koyu ve açık
    metin renklerinin hangisi daha yüksek oran verdiğine bakılır. Eşik
    yöntemi orta tonlarda yanılıyordu — ör. limon (#c2b23a) üzerinde beyaz
    metin yalnızca 2.16:1 verirken koyu metin 8.75:1 veriyor; eşik
    yüzünden yanlış taraf seçiliyordu.
    """
    if _rgb(hex_color) is None:
        return "#ffffff"
    dark, light = "#101012", "#ffffff"
    l_dark = relative_luminance(dark)
    l_light = relative_luminance(light)
    bg = relative_luminance(hex_color)
    dark_ratio = (max(bg, l_dark) + 0.05) / (min(bg, l_dark) + 0.05)
    light_ratio = (max(bg, l_light) + 0.05) / (min(bg, l_light) + 0.05)
    return dark if dark_ratio >= light_ratio else light


# ---------------------------------------------------------------------------
# Vurgu rengi türevleri
# ---------------------------------------------------------------------------
# Web katmanı (new_tab.py, internal_pages.py) türevleri CSS'in kendi
# `color-mix(in srgb, var(--accent) N%, ...)` ifadesiyle --accent'ten
# hesaplar. QSS'te color-mix yoktur, dolayısıyla aynı türevler burada
# elle üretilir. İki katmanın rengi örtüşmesi diye her ikisi de aynı
# yüzdeleri kullanır.


def relative_luminance(hex_color: str) -> float:
    """WCAG göreli parlaklık, 0.0 (siyah) – 1.0 (beyaz)."""
    rgb = _rgb(hex_color)
    if rgb is None:
        return 0.0
    channels = []
    for value in rgb:
        c = value / 255.0
        channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def is_light(hex_color: str) -> bool:
    """Renk yeterince aydınlık mı (koyu yazı gerekir mi)?"""
    return relative_luminance(hex_color) > 0.45


def mix(hex_color: str, hex_other: str, pct: float) -> str:
    """`hex_color`ı `hex_other` ile %pct oranında harmanlar (0..1)."""
    a = _rgb(hex_color)
    b = _rgb(hex_other)
    if a is None or b is None:
        return hex_color
    pct = max(0.0, min(1.0, pct))
    parts = []
    for i in range(3):
        value = int(round(a[i] * pct + b[i] * (1.0 - pct)))
        parts.append(_clamp(value))
    return "#%02x%02x%02x" % tuple(parts)


def accent_soft(hex_color: str) -> str:
    """%15 opaklıkta vurgu rengi — zemine gömülü ince vurgular için."""
    return to_rgba(hex_color, ACCENT_SOFT_PCT)


def accent_glow(hex_color: str) -> str:
    """%35 opaklıkta vurgu rengi — parıltı/seçim/odak halkaları için."""
    return to_rgba(hex_color, ACCENT_GLOW_PCT)


def accent_line(hex_color: str) -> str:
    """Sekme/başlık alt çizgisi gibi ince vurgular için %70 opaklık."""
    return to_rgba(hex_color, 0.7)


def accent_hover(hex_color: str, ui_theme: str = "dark") -> str:
    """Hover durumu: koyu temada rengi açar, açık temada koyulaştırır."""
    if ui_theme == "light":
        return mix(hex_color, "#000000", 0.14)
    return mix(hex_color, "#ffffff", 0.18)


def accent_muted(hex_color: str) -> str:
    """Soluk vurgu — pasif vurgu ikonları ve ince ayraçlar."""
    return to_rgba(hex_color, 0.55)


def neutral_border(hex_color: str) -> str:
    """Vurgudan türeyen ama nötr hissettiren ince ayraç rengi.

    Koyu temada vurgu renginin kendisi (%70) kullanılır; açık temada
    aynı renk arka planla kaybolduğu için metin yönünde karıştırılır."""
    return accent_line(hex_color)


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    """İki renk arasındaki WCAG kontrast oranı (1.0 – 21.0)."""
    a = relative_luminance(hex_a)
    b = relative_luminance(hex_b)
    lighter, darker = max(a, b), min(a, b)
    return (lighter + 0.05) / (darker + 0.05)


def is_readable_on(hex_text: str, hex_bg: str) -> bool:
    """Metin, arka plan üzerinde okunabilir mi (AA gövde metni ≥ 4.5)?"""
    return contrast_ratio(hex_text, hex_bg) >= 4.5
