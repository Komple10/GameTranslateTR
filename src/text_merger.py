"""Akıllı metin filtreleme ve paragraf/alt yazı birleştirici.

Neden önemli?
- OCR motorları 2-3 satırlık bir oyun alt yazısını ayrı ayrı satırlar olarak döndürür.
- İngilizce (SVO) ile Türkçe (SOV) söz dizimi ters olduğu için satır satır çeviri bozuk olur.
- Bu modül yakın ve hizalı satırları tek mantıksal blokta birleştirip DeepL'e bütün cümle verir.
- Ayrıca FPS sayaçları, saatler, saf sayılar ve OCR gürültüsünü eleyerek kotayı korur.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .models import BBox, OCRLine, TextBlock

# HUD / sayaç / anlamsız metin kalıpları
_RE_PURE_NUMERIC_OR_SYMBOL = re.compile(
    r"^[\s\d.,:/+\-×x%$€£₺#()\[\]{}<>|•·°'\"!?=*_~\\]+$"
)
_RE_FPS_OR_METRIC = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*(?:fps|ms|hz|mb|gb|kb|km/h|mph|px|hp|mp|xp|lv\.?|lvl\.?)|"
    r"(?:fps|ping|ms|lv\.?|lvl\.?)\s*[:=]?\s*\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
_RE_TIME_FORMAT = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]m)?$", re.IGNORECASE)
_RE_ASCII_LETTERS = re.compile(r"[A-Za-z]")
_RE_TURKISH_SPECIFIC = re.compile(r"[ğĞşŞıİçÇöÖüÜ]")
_RE_JAPANESE_CHARS = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]")
_RE_CJK_ANY = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uff66-\uff9f]")
_RE_CJK_BOUNDARY = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]")
_RE_POPUP_STRIP = re.compile(r"[^A-Za-z\s]+")
_RE_GUILD_TAG = re.compile(r"^[<\[«][^<>\[\]«»]{2,32}[>\]»]$")


def _join_text_parts(left: str, right: str) -> str:
    """İki metin parçasını birleştirir: Japonca/Çince karakter sınırında gereksiz boşluk eklemez."""
    a = left.strip()
    b = right.strip()
    if not a:
        return b
    if not b:
        return a
    if a.endswith("-") and not a.endswith(" -"):
        return a[:-1] + b
    if _RE_CJK_BOUNDARY.match(a[-1]) and _RE_CJK_BOUNDARY.match(b[0]):
        return a + b
    return f"{a} {b}"


def is_in_exclusion_zone(
    bbox: BBox, exclusion_zones: Optional[List[Dict[str, Any]]]
) -> bool:
    """Metin kutusu hariç tutulan bölgelerden (sohbet, harita vb.) birinin içindeyse True döndürür."""
    if not exclusion_zones:
        return False
    for z in exclusion_zones:
        zx = int(z.get("x", 0))
        zy = int(z.get("y", 0))
        zw = int(z.get("w", 0))
        zh = int(z.get("h", 0))
        if zw <= 0 or zh <= 0:
            continue
        zx2 = zx + zw
        zy2 = zy + zh
        # Merkez nokta bölgenin içindeyse veya alanın >=%45'i bölgenin içindeyse hariç tut
        if zx <= bbox.cx <= zx2 and zy <= bbox.cy <= zy2:
            return True
        ix1 = max(bbox.x, zx)
        iy1 = max(bbox.y, zy)
        ix2 = min(bbox.x2, zx2)
        iy2 = min(bbox.y2, zy2)
        inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if bbox.area > 0 and (inter / bbox.area) >= 0.45:
            return True
    return False


def is_ignored_text(text: str, ignored_texts: Optional[List[str]]) -> bool:
    """Metin yoksayılan anlık oyun/combat yazılarıyla (örn. 'Critical', 'Critical! 4520') eşleşirse True döndürür.

    Önemli: 'Critical Hit Rate +5%' gibi daha uzun eşya/yetenek açıklamaları yoksayılmaz;
    yalnızca metin (sayılar ve noktalama temizlendikten sonra) yoksayılan ifadeye eşitse elenir.
    """
    if not ignored_texts:
        return False
    stripped = re.sub(r"\s+", " ", _RE_POPUP_STRIP.sub(" ", text)).strip().lower()
    if not stripped:
        return False
    ignored_set = {
        re.sub(r"\s+", " ", _RE_POPUP_STRIP.sub(" ", item)).strip().lower()
        for item in ignored_texts
        if item and item.strip()
    }
    return stripped in ignored_set


def is_translatable_text(
    text: str,
    filter_hud_numbers: bool = True,
    min_length: int = 2,
    source_lang: str = "EN",
    ignored_texts: Optional[List[str]] = None,
    ignore_guild_tags: bool = False,
) -> bool:
    """Metnin çevrilmeye değer gerçek bir oyun metni olup olmadığını kontrol eder."""
    cleaned = text.strip()
    src = (source_lang or "EN").upper()
    has_cjk = bool(_RE_CJK_ANY.search(cleaned))

    # Japonca/Çince/Korece tek karakterli gerçek kelimelere ('剣'=Kılıç, '薬'=İksir, '次'=Sonraki) izin ver
    effective_min_len = 1 if (has_cjk and src in {"JA", "ZH", "KO", "AUTO"}) else min_length
    if len(cleaned) < effective_min_len:
        return False

    if ignore_guild_tags and _RE_GUILD_TAG.match(cleaned):
        return False

    if is_ignored_text(cleaned, ignored_texts):
        return False

    if _RE_PURE_NUMERIC_OR_SYMBOL.match(cleaned):
        return False

    if filter_hud_numbers:
        if _RE_FPS_OR_METRIC.match(cleaned) or _RE_TIME_FORMAT.match(cleaned):
            return False

    # Zaten yoğun Türkçe karakter içeriyorsa (örn. kendi katmanımızdan sızma) tekrar çevirme
    tr_chars = _RE_TURKISH_SPECIFIC.findall(cleaned)
    letters = _RE_ASCII_LETTERS.findall(cleaned)
    if len(tr_chars) >= 2 and not has_cjk and (len(tr_chars) / max(1, len(letters) + len(tr_chars))) > 0.15:
        return False

    # İngilizce kaynak seçiliyse en az bir Latin harfi içermeli
    if src.startswith("EN"):
        if len(letters) < 2 and len(cleaned) <= 2:
            # Tek harfli tuş ipuçlarını ("E", "F", "X") koru/çevirme
            return False
        if not letters:
            return False
    elif src in {"JA", "ZH", "KO"}:
        # JRPG/Asya oyunları Japonca/CJK yanında "NEW GAME", "SAVE" gibi İngilizce menü de içerir;
        # en az 1 CJK karakteri VEYA en az 2 Latin harfi içermeli.
        if not has_cjk and len(letters) < 2:
            return False

    return True


def _horizontal_overlap_ratio(a: BBox, b: BBox) -> float:
    ix1 = max(a.x, b.x)
    ix2 = min(a.x2, b.x2)
    overlap = max(0, ix2 - ix1)
    min_w = min(a.w, b.w)
    return overlap / min_w if min_w > 0 else 0.0


def _colors_compatible(
    c1: Optional[tuple], c2: Optional[tuple], max_dist: float = 78.0
) -> bool:
    """İki satırın yazı rengi (örn. beyaz başlık vs mavi affix vs yeşil set bonusu) uyumluysa True döndürür."""
    if c1 is None or c2 is None:
        return True
    dr = c1[0] - c2[0]
    dg = c1[1] - c2[1]
    db = c1[2] - c2[2]
    return (dr * dr + dg * dg + db * db) ** 0.5 <= max_dist


def _merge_fg_colors(lines: List[OCRLine]) -> Optional[tuple]:
    colors = [ln.fg_color for ln in lines if ln.fg_color is not None]
    if not colors:
        return None
    rs = sorted(c[0] for c in colors)
    gs = sorted(c[1] for c in colors)
    bs = sorted(c[2] for c in colors)
    mid = len(colors) // 2
    return (rs[mid], gs[mid], bs[mid])


def _should_merge_same_line(a: OCRLine, b: OCRLine) -> bool:
    """Aynı yatay satırda yan yana duran kelime/parçaları birleştirir."""
    if not _colors_compatible(a.fg_color, b.fg_color, max_dist=115.0):
        return False

    h_ref = max(1, min(a.bbox.h, b.bbox.h))
    h_max = max(a.bbox.h, b.bbox.h)
    if h_max > h_ref * 1.75:
        return False

    # Dikey merkezler neredeyse aynı hizada olmalı
    if abs(a.bbox.cy - b.bbox.cy) > h_ref * 0.45:
        return False

    # Yatay boşluk makul bir kelime aralığı kadar olmalı (ayrı menü sekmelerini birleştirmesin)
    left, right = (a, b) if a.bbox.x <= b.bbox.x else (b, a)
    gap = right.bbox.x - left.bbox.x2
    return -h_ref * 0.4 <= gap <= h_ref * 1.05


_RE_STAT_KV_LINE = re.compile(
    r"^(?:[A-Za-z][A-Za-z\s'\-]{1,24}:\s*[\+\-]?\d[\d.,/%]*|"
    r"[A-Za-z][A-Za-z\s'\-]{1,22}\s+[\+\-]\d[\d.,/%]*|"
    r"(?:HP|MP|SP|XP|AP|ATK|DEF|STR|DEX|INT|VIT|WIS|LVL|LV\.?)\s*[:=]?\s*\d[\d.,/%]*)$",
    re.IGNORECASE,
)

# Diablo / ARPG madde işaretleri, +817 Strength affix'leri ve (2) Set: / (4) Set: başlıkları
_RE_LIST_ITEM_START = re.compile(
    r"^(?:[\+•◆◇▪▸►★☆\*]\s*\S|"
    r"-\s+[A-Za-z0-9]|"
    r"\(\d+\)\s*(?:Set|Piece|Parça)|"
    r"(?:Set|Bonus)\s*\(\d+\))",
    re.IGNORECASE,
)

# Diablo set parça listesi: "Raekor's Wraps (Hands)", "Raekor's Breeches (Legs)"
_RE_SLOT_ITEM_LINE = re.compile(r"^.{3,42}\([A-Za-z][A-Za-z\s\-]{1,18}\)$")


def _is_stat_or_kv_line(text: str) -> bool:
    """'Level: 46', 'Strength: 12', 'Critical Hit Rate +5%' gibi istatistik satırlarını tanır."""
    cleaned = text.strip()
    if len(cleaned) > 36:
        return False
    return bool(_RE_STAT_KV_LINE.match(cleaned))


def _is_colon_label(text: str) -> bool:
    """'Level:', 'Strength:', 'レベル：', '攻撃力：' gibi iki nokta ile biten tekil etiketleri tanır."""
    cleaned = text.strip()
    if not cleaned.endswith((":", "：")):
        return False
    if _RE_CJK_ANY.search(cleaned):
        return len(cleaned) <= 16
    return len(cleaned) <= 32 and len(cleaned.split()) <= 4


def _starts_new_list_item(text: str) -> bool:
    """'+817 Strength', '◆ Furious Charge...', '(2) Set:' gibi yeni liste maddelerini tanır."""
    return bool(_RE_LIST_ITEM_START.match(text.strip()))


def _is_slot_item_line(text: str) -> bool:
    """'Raekor's Wraps (Hands)' gibi parantezli eşya/parça listesi satırlarını tanır."""
    return bool(_RE_SLOT_ITEM_LINE.match(text.strip()))


def _should_merge_vertical(
    block_bbox: BBox,
    block_max_h: int,
    prev_line: OCRLine,
    line: OCRLine,
    line_count: int = 1,
) -> bool:
    """Bir alt satırın üstteki paragrafa/alt yazıya ait olup olmadığını kontrol eder.

    - Farklı renkteki satırlar (beyaz başlık vs mavi stat vs yeşil set bonusu vs altın lore)
      ASLA birbirine yapıştırılmaz.
    - Diablo/ARPG madde işaretleri ('+817 Strength', '◆ ...', '(2) Set:', 'Raekor's Wraps (Hands)')
      ve 'Level:' / 'レベル：' etiketleri ayrı satırda kalır; ancak bir maddenin kendi devam
      satırları ('Furious Charge refunds ...' + 'enemy.') aynı renkteyse tek cümle birleşir.
    """
    prev_text = prev_line.text.strip()
    next_text = line.text.strip()
    if not prev_text or not next_text:
        return False

    # Farklı yazı rengine sahip satırlar (örn. Primary beyaz vs +817 Strength mavi vs Set yeşil) ASLA birleşmez!
    if not _colors_compatible(prev_line.fg_color, line.fg_color, max_dist=78.0):
        return False

    # Yeni liste maddesi / affix ('+640 Vitality', '◆ ...', '(4) Set:') asla üst bloğa yapışmaz!
    if _starts_new_list_item(next_text):
        return False

    # 'Level:', 'Strength:', 'レベル：', '(2) Set:' gibi iki nokta ile biten etiketler ASLA birleşmemeli!
    if _is_colon_label(prev_text) or _is_colon_label(next_text):
        return False

    # 'Raekor's Wraps (Hands)' gibi set parça listesi satırları birbirine yapışmamalı!
    if _is_slot_item_line(prev_text) or _is_slot_item_line(next_text):
        return False

    # İstatistik / anahtar-değer satırlarını (Level: 10 / Strength: 12) ayrı tut
    if _is_stat_or_kv_line(prev_text) and _is_stat_or_kv_line(next_text):
        return False

    # Tek kelimelik bölüm başlıkları ('Primary', 'Secondary', 'Sockets') alt satırla birleşmemeli
    if (
        line_count == 1
        and len(prev_text.split()) == 1
        and len(prev_text) <= 18
        and prev_text[0].isupper()
        and not _RE_CJK_ANY.search(prev_text)
        and not next_text[0].islower()
    ):
        return False

    h_min = max(1, min(block_max_h, line.bbox.h))
    ref_h = max(1, max(block_max_h, line.bbox.h))

    # Devam satırı küçük harfle başlıyorsa ('rain.', 'enemy.') x-height yüzünden
    # kutusu üst satırdan daha kısa olabilir; büyük harfli yeni satırda sıkı boyut kontrolü uygula.
    starts_lower = next_text[0].islower()
    max_height_ratio = 1.95 if starts_lower else 1.45
    if ref_h > h_min * max_height_ratio:
        return False

    # Dikey boşluk ve merkez-merkez satır adımı (leading)
    v_gap = line.bbox.y - prev_line.bbox.y2
    dy_centers = line.bbox.cy - prev_line.bbox.cy
    if v_gap < -ref_h * 0.35 or dy_centers <= 0:
        return False
    if v_gap > ref_h * 1.35 or dy_centers > ref_h * 2.35:
        return False

    # Başlık -> gövde koruması: üstteki tek satır daha büyük puntolu başlık ise ayır
    if (
        line_count == 1
        and prev_line.bbox.h >= line.bbox.h * 1.15
        and v_gap > line.bbox.h * 0.85
        and not starts_lower
    ):
        return False

    # Sol hizalı, ortalı (alt yazı) veya anlamlı yatay örtüşmeli olmalı;
    # belirgin girinti değişikliği (örn. başlık -> girintili alt liste) ayrı blok kalır.
    x_diff = abs(prev_line.bbox.x - line.bbox.x)
    left_aligned = x_diff <= ref_h * 1.15
    center_aligned = abs(block_bbox.cx - line.bbox.cx) <= max(
        ref_h * 2.4, block_bbox.w * 0.24
    )
    overlap = _horizontal_overlap_ratio(block_bbox, line.bbox) >= 0.35
    if not (left_aligned or center_aligned):
        if not (overlap and starts_lower and x_diff <= ref_h * 2.2):
            return False

    # Cümle devamı sinyali: alt satır küçük harfle başlıyor VEYA üst satır cümleyi bitirmemiş
    prev_ends_sentence = prev_text.endswith(
        (".", "!", "?", ":", "。", "！", "？", "：", "」", "』")
    )
    has_cjk_prev = bool(_RE_CJK_ANY.search(prev_text))
    is_continuation = starts_lower or (
        not prev_ends_sentence
        and (len(prev_text) >= 6 if has_cjk_prev else len(prev_text.split()) >= 3)
    )

    if is_continuation:
        return v_gap <= ref_h * 1.25 and dy_centers <= ref_h * 2.15

    # Kısa Japonca/CJK menü butonlarını ('セーブ' / 'ロード' / '設定') birleştirme
    if has_cjk_prev and len(prev_text) <= 5 and len(next_text) <= 5:
        return False

    # Alt alta dizilmiş 1-2 kelimelik büyük harfli menü/istatistik etiketlerini ('Strength' / 'Magic') ayır
    both_short_labels = (
        not has_cjk_prev
        and len(prev_text.split()) <= 2
        and len(next_text.split()) <= 2
        and not prev_ends_sentence
        and prev_text[0].isupper()
        and next_text[0].isupper()
    )
    if both_short_labels:
        return False

    return v_gap <= ref_h * 0.85 and dy_centers <= ref_h * 1.85


def merge_ocr_lines(
    lines: List[OCRLine],
    merge_paragraphs: bool = True,
    filter_hud_numbers: bool = True,
    min_text_length: int = 2,
    source_lang: str = "EN",
    exclusion_zones: Optional[List[Dict[str, Any]]] = None,
    ignored_texts: Optional[List[str]] = None,
    ignore_guild_tags: bool = False,
) -> List[TextBlock]:
    """Ham OCR satırlarını önce hariç bölgelerden ve yoksayılan combat yazılarından ayıklar, sonra birleştirir."""
    valid_lines = [
        ln
        for ln in lines
        if ln.text
        and ln.text.strip()
        and not is_in_exclusion_zone(ln.bbox, exclusion_zones)
        and not is_ignored_text(ln.text, ignored_texts)
        and not (ignore_guild_tags and _RE_GUILD_TAG.match(ln.text.strip()))
    ]
    if not valid_lines:
        return []

    # 1. Aşama: Aynı yatay satırdaki parçaları soldan sağa birleştir
    sorted_for_row = sorted(valid_lines, key=lambda ln: (ln.bbox.y, ln.bbox.x))
    row_lines: List[OCRLine] = []

    for ln in sorted_for_row:
        merged = False
        for i in range(len(row_lines) - 1, -1, -1):
            candidate = row_lines[i]
            if _should_merge_same_line(candidate, ln):
                if candidate.bbox.x <= ln.bbox.x:
                    combined_text = _join_text_parts(candidate.text, ln.text)
                else:
                    combined_text = _join_text_parts(ln.text, candidate.text)
                row_lines[i] = OCRLine(
                    text=combined_text,
                    bbox=candidate.bbox.union(ln.bbox),
                    confidence=(candidate.confidence + ln.confidence) * 0.5,
                    fg_color=candidate.fg_color or ln.fg_color,
                )
                merged = True
                break
        if not merged:
            row_lines.append(
                OCRLine(
                    text=ln.text.strip(),
                    bbox=ln.bbox,
                    confidence=ln.confidence,
                    fg_color=ln.fg_color,
                )
            )

    if not merge_paragraphs:
        blocks = [
            TextBlock(
                text=ln.text,
                bbox=ln.bbox,
                line_height=max(10, ln.bbox.h),
                confidence=ln.confidence,
                fg_color=ln.fg_color,
            )
            for ln in row_lines
            if not is_in_exclusion_zone(ln.bbox, exclusion_zones)
            and is_translatable_text(
                ln.text,
                filter_hud_numbers=filter_hud_numbers,
                min_length=min_text_length,
                source_lang=source_lang,
                ignored_texts=ignored_texts,
                ignore_guild_tags=ignore_guild_tags,
            )
        ]
        return blocks

    # 2. Aşama: Dikey paragraf ve çok satırlı alt yazı birleştirme
    row_lines.sort(key=lambda ln: (ln.bbox.y, ln.bbox.x))
    groups: List[dict] = []

    for ln in row_lines:
        target_group = None
        best_gap = float("inf")
        for grp in groups:
            prev_ln: OCRLine = grp["lines"][-1]
            if _should_merge_vertical(
                grp["bbox"],
                grp["max_line_height"],
                prev_ln,
                ln,
                line_count=len(grp["lines"]),
            ):
                gap = abs(ln.bbox.y - prev_ln.bbox.y2)
                if gap < best_gap:
                    best_gap = gap
                    target_group = grp

        if target_group is not None:
            target_group["lines"].append(ln)
            target_group["bbox"] = target_group["bbox"].union(ln.bbox)
            heights = [x.bbox.h for x in target_group["lines"]]
            target_group["line_height"] = int(round(sum(heights) / len(heights)))
            target_group["max_line_height"] = max(heights)
        else:
            groups.append(
                {
                    "lines": [ln],
                    "bbox": ln.bbox,
                    "line_height": max(10, ln.bbox.h),
                    "max_line_height": max(10, ln.bbox.h),
                }
            )

    result: List[TextBlock] = []
    for grp in groups:
        grp_lines: List[OCRLine] = grp["lines"]
        joined = ""
        for idx, ln in enumerate(grp_lines):
            part = ln.text.strip()
            if idx == 0:
                joined = part
            else:
                joined = _join_text_parts(joined, part)

        joined = re.sub(r"\s+", " ", joined).strip()
        if is_in_exclusion_zone(grp["bbox"], exclusion_zones):
            continue
        if not is_translatable_text(
            joined,
            filter_hud_numbers=filter_hud_numbers,
            min_length=min_text_length,
            source_lang=source_lang,
            ignored_texts=ignored_texts,
            ignore_guild_tags=ignore_guild_tags,
        ):
            continue

        avg_conf = sum(x.confidence for x in grp_lines) / len(grp_lines)
        result.append(
            TextBlock(
                text=joined,
                bbox=grp["bbox"],
                line_height=grp["line_height"],
                confidence=avg_conf,
                fg_color=_merge_fg_colors(grp_lines),
            )
        )

    return result
