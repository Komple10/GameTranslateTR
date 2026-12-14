"""Veri modelleri: koordinat kutuları, OCR blokları, çeviri sonuçları ve istatistikler."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Tuple


@dataclass(slots=True)
class BBox:
    """Ekrandaki dikdörtgen alan (piksel cinsinden, monitör koordinatları)."""

    x: int
    y: int
    w: int
    h: int

    @property
    def x2(self) -> int:
        return self.x + self.w

    @property
    def y2(self) -> int:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w * 0.5

    @property
    def cy(self) -> float:
        return self.y + self.h * 0.5

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    def iou(self, other: "BBox") -> float:
        """İki kutu arasındaki kesişim/birleşim (IoU) oranını hesaplar."""
        ix1 = max(self.x, other.x)
        iy1 = max(self.y, other.y)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if inter <= 0:
            return 0.0
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def union(self, other: "BBox") -> "BBox":
        """İki kutuyu kapsayan birleşik kutuyu döndürür."""
        nx1 = min(self.x, other.x)
        ny1 = min(self.y, other.y)
        nx2 = max(self.x2, other.x2)
        ny2 = max(self.y2, other.y2)
        return BBox(nx1, ny1, nx2 - nx1, ny2 - ny1)

    def scale(self, factor_x: float, factor_y: float) -> "BBox":
        """Küçültülmüş OCR görüntüsündeki kutuyu orijinal ekran koordinatlarına ölçekler."""
        return BBox(
            int(round(self.x * factor_x)),
            int(round(self.y * factor_y)),
            max(1, int(round(self.w * factor_x))),
            max(1, int(round(self.h * factor_y))),
        )


@dataclass(slots=True)
class OCRLine:
    """OCR motorunun tek satır/parça olarak okuduğu ham metin."""

    text: str
    bbox: BBox
    confidence: float = 1.0
    fg_color: Optional[Tuple[int, int, int]] = None


@dataclass(slots=True)
class TextBlock:
    """Birleştirilmiş mantıksal metin bloğu (paragraf, alt yazı, menü öğesi)."""

    text: str
    bbox: BBox
    line_height: int
    confidence: float = 1.0
    bg_color: Tuple[int, int, int] = (18, 20, 26)
    is_light_bg: bool = False
    fg_color: Optional[Tuple[int, int, int]] = None


@dataclass(slots=True)
class TranslatedBlock:
    """Ekranda çizilmeye hazır çevrilmiş metin bloğu."""

    original_text: str
    translated_text: str
    bbox: BBox
    line_height: int
    bg_color: Tuple[int, int, int] = (18, 20, 26)
    is_light_bg: bool = False
    fg_color: Optional[Tuple[int, int, int]] = None
    from_cache: bool = False
    provider: str = "deepl"


@dataclass
class PipelineStats:
    """Kontrol panelinde canlı gösterilen gecikme, önbellek ve API istatistikleri."""

    is_running: bool = False
    overlay_visible: bool = True
    capture_backend: str = "mss"
    ocr_backend: str = "auto"
    active_provider: str = "DeepL"
    provider_status: str = "Hazır"
    capture_ms: float = 0.0
    ocr_ms: float = 0.0
    translate_ms: float = 0.0
    total_ms: float = 0.0
    active_blocks: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    session_chars_sent: int = 0
    deepl_used_chars: int = -1
    deepl_limit_chars: int = -1
    capture_excluded: bool = False
    last_error: str = ""
    frames_skipped_unchanged: int = 0

    @property
    def cache_hit_rate(self) -> float:
        total = self.cache_hits + self.cache_misses
        return (self.cache_hits / total * 100.0) if total > 0 else 0.0


@dataclass
class MonitorInfo:
    """Bağlı ekran bilgisi."""

    index: int
    name: str
    left: int
    top: int
    width: int
    height: int
    is_primary: bool = False
