"""Hızlı kare değişim algılama (Frame Diff) ve metin kararlılık (Debounce) takipçisi.

Amacı:
1. Ekranda hiçbir şey değişmediyse <1 ms içinde OCR'ı tamamen atlayarak CPU/GPU tasarrufu sağlar.
2. Oyun diyalogları harf harf yazılırken (typewriter efekti) isteğe bağlı kısa kararlılık beklemesi
   uygulayarak DeepL API kotasını boşa harcamaz.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw

from .models import TextBlock

try:
    import numpy as np
except ImportError:  # pragma: no cover - test ortamında numpy yoksa PIL yedeği çalışır
    np = None  # type: ignore


class FrameDiffDetector:
    """Küçültülmüş gri tonlama karşılaştırmasıyla ekrandaki görsel değişimi <1 ms'de tespit eder."""

    def __init__(
        self,
        pixel_threshold: float = 6.5,
        changed_ratio_threshold: float = 0.008,
        thumb_size: Tuple[int, int] = (320, 180),
    ) -> None:
        self.pixel_threshold = pixel_threshold
        self.changed_ratio_threshold = changed_ratio_threshold
        self.thumb_size = thumb_size
        self._last_thumb = None

    def reset(self) -> None:
        self._last_thumb = None

    def _make_thumb(
        self,
        image: Image.Image,
        exclusion_zones: Optional[List[dict]] = None,
        include_zones: Optional[List[dict]] = None,
    ) -> Tuple[Image.Image, float]:
        """Karşılaştırma küçük resmini ve aktif alan oranını (0-1) döndürür."""
        full_thumb = image.convert("L").resize(self.thumb_size, Image.Resampling.BILINEAR)
        img_w, img_h = image.size
        if img_w <= 0 or img_h <= 0:
            return full_thumb, 1.0

        sx = self.thumb_size[0] / float(img_w)
        sy = self.thumb_size[1] / float(img_h)

        if include_zones:
            # Yalnızca seçili (yeşil) bölgeleri kopyala; geri kalan tüm 3B ekran siyah kalır
            masked = Image.new("L", self.thumb_size, 0)
            active_area = 0
            for z in include_zones:
                x1 = max(0, min(self.thumb_size[0], int(round(int(z.get("x", 0)) * sx))))
                y1 = max(0, min(self.thumb_size[1], int(round(int(z.get("y", 0)) * sy))))
                x2 = max(0, min(self.thumb_size[0], int(round((int(z.get("x", 0)) + int(z.get("w", 0))) * sx))))
                y2 = max(0, min(self.thumb_size[1], int(round((int(z.get("y", 0)) + int(z.get("h", 0))) * sy))))
                if x2 > x1 and y2 > y1:
                    crop = full_thumb.crop((x1, y1, x2, y2))
                    masked.paste(crop, (x1, y1))
                    active_area += (x2 - x1) * (y2 - y1)
            thumb = masked
            active_ratio = max(0.02, min(1.0, active_area / float(self.thumb_size[0] * self.thumb_size[1])))
        else:
            thumb = full_thumb
            active_ratio = 1.0

        if exclusion_zones:
            draw = ImageDraw.Draw(thumb)
            for z in exclusion_zones:
                x1 = int(round(int(z.get("x", 0)) * sx))
                y1 = int(round(int(z.get("y", 0)) * sy))
                x2 = int(round((int(z.get("x", 0)) + int(z.get("w", 0))) * sx))
                y2 = int(round((int(z.get("y", 0)) + int(z.get("h", 0))) * sy))
                if x2 > x1 and y2 > y1:
                    draw.rectangle([x1, y1, x2, y2], fill=0)

        return thumb, active_ratio

    def sync_baseline(
        self,
        image: Image.Image,
        exclusion_zones: Optional[List[dict]] = None,
        include_zones: Optional[List[dict]] = None,
    ) -> None:
        """Mevcut görünür kareyi yeni referans tabanı olarak kaydeder (OCR tetiklemeden)."""
        thumb, _ = self._make_thumb(
            image, exclusion_zones=exclusion_zones, include_zones=include_zones
        )
        if np is not None:
            self._last_thumb = np.asarray(thumb, dtype=np.int16)
        else:
            self._last_thumb = thumb

    def update_thresholds(
        self, pixel_threshold: float, changed_ratio_threshold: float
    ) -> None:
        self.pixel_threshold = pixel_threshold
        self.changed_ratio_threshold = changed_ratio_threshold

    def has_changed(
        self,
        image: Image.Image,
        force: bool = False,
        exclusion_zones: Optional[List[dict]] = None,
        include_zones: Optional[List[dict]] = None,
    ) -> Tuple[bool, float]:
        """Karede anlamlı bir değişiklik olup olmadığını döndürür: (değişti_mi, değişen_oran)."""
        thumb, active_ratio = self._make_thumb(
            image, exclusion_zones=exclusion_zones, include_zones=include_zones
        )

        if np is not None:
            arr = np.asarray(thumb, dtype=np.int16)
            if self._last_thumb is None or force:
                self._last_thumb = arr
                return True, 1.0
            diff = np.abs(arr - self._last_thumb)
            raw_ratio = float(np.mean(diff > self.pixel_threshold))
            # Küçük bir alt yazı kutusu seçildiyse eşiği aktif alan oranına göre ölçekle
            changed_ratio = raw_ratio / active_ratio
            if changed_ratio >= self.changed_ratio_threshold:
                self._last_thumb = arr
                return True, changed_ratio
            return False, changed_ratio

        # NumPy yoksa saf Pillow yedeği
        if self._last_thumb is None or force:
            self._last_thumb = thumb
            return True, 1.0

        diff_img = ImageChops.difference(thumb, self._last_thumb)
        hist = diff_img.histogram()
        total_pixels = self.thumb_size[0] * self.thumb_size[1]
        cutoff = min(255, int(self.pixel_threshold) + 1)
        changed_pixels = sum(hist[cutoff:])
        raw_ratio = changed_pixels / max(1, total_pixels)
        changed_ratio = raw_ratio / active_ratio
        if changed_ratio >= self.changed_ratio_threshold:
            self._last_thumb = thumb
            return True, changed_ratio
        return False, changed_ratio


@dataclass
class _TrackedBlock:
    text: str
    first_seen_ts: float
    last_seen_ts: float


class TextStabilityTracker:
    """Harf harf akan diyaloglarda (typewriter efekti) yarım metinleri filtreler.

    debounce_ms == 0 iken tüm blokları anında (0 ms ek gecikmeyle) onaylar.
    """

    def __init__(self, debounce_ms: int = 0) -> None:
        self.debounce_ms = max(0, debounce_ms)
        self._tracked: Dict[str, _TrackedBlock] = {}

    def reset(self) -> None:
        self._tracked.clear()

    def filter_ready(
        self, blocks: List[TextBlock], now: Optional[float] = None
    ) -> List[TextBlock]:
        if self.debounce_ms <= 0:
            return blocks

        ts = time.monotonic() if now is None else now
        debounce_sec = self.debounce_ms / 1000.0
        ready: List[TextBlock] = []
        active_keys = set()

        for block in blocks:
            # Konum kovası (24px ızgara) ile aynı diyalog alanını takip et
            slot_key = f"{block.bbox.x // 24}:{block.bbox.y // 24}"
            active_keys.add(slot_key)
            prev = self._tracked.get(slot_key)

            if prev is None:
                self._tracked[slot_key] = _TrackedBlock(
                    text=block.text, first_seen_ts=ts, last_seen_ts=ts
                )
            elif prev.text != block.text:
                # Metin büyümeye/değişmeye devam ediyor -> zamanlayıcıyı sıfırla
                self._tracked[slot_key] = _TrackedBlock(
                    text=block.text, first_seen_ts=ts, last_seen_ts=ts
                )
            else:
                prev.last_seen_ts = ts
                if (ts - prev.first_seen_ts) >= debounce_sec:
                    ready.append(block)

        # Ekrandan kaybolan eski slotları temizle
        stale = [
            k
            for k, v in self._tracked.items()
            if k not in active_keys and (ts - v.last_seen_ts) > 1.5
        ]
        for k in stale:
            del self._tracked[k]

        return ready


@dataclass
class _StationaryEntry:
    block: TextBlock
    cx: float
    cy: float
    first_still_ts: float
    last_seen_ts: float
    promoted: bool = False


class StationaryTextFilter:
    """Ekranda gezinen mob/oyuncu isimliklerini eler; yalnızca sabit duran UI/menü/diyalogları geçirir.

    Nasıl çalışır?
    - Bir metin bloğu her karede >max_drift_px hareket ediyorsa (gezen mob, yürüyen oyuncu,
      kamera dönüşü) zamanlayıcısı sıfırlanır ve HİÇ çevrilmez.
    - Aynı piksel konumunda `hold_ms` (varsayılan 350 ms) sabit kalan menü, envanter, ipucu,
      görev ve alt yazılar onaylanıp çevrilir.
    - Ekran tamamen sabitken (menü açıldığında) yeni OCR gerektirmeden `promote_on_static_screen`
      ile bekleyen blokları süresi dolunca anında onaylar.
    """

    def __init__(self, hold_ms: int = 350, max_drift_px: float = 12.0) -> None:
        self.hold_ms = max(0, hold_ms)
        self.max_drift_px = max_drift_px
        self._entries: List[_StationaryEntry] = []

    def reset(self) -> None:
        self._entries.clear()

    @property
    def has_pending(self) -> bool:
        return any(not e.promoted for e in self._entries)

    def _similar_text(self, a: str, b: str) -> bool:
        from .cache import fuzzy_text_similarity

        if a.strip().lower() == b.strip().lower():
            return True
        return fuzzy_text_similarity(a, b) >= 0.78

    @staticmethod
    def _is_multiline_or_long_paragraph(blk: TextBlock) -> bool:
        """Çok satırlı açıklamalar/alt yazılar (İngilizce veya Japonca) asla gezinen mob isimliği değildir."""
        txt = blk.text.strip()
        if len(txt) >= 48 or blk.bbox.h > max(24, int(blk.line_height * 1.7)):
            return True
        cjk_count = sum(1 for ch in txt if "\u3040" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af")
        return cjk_count >= 16

    def filter_blocks(
        self,
        blocks: List[TextBlock],
        already_locked_texts: Optional[List[TextBlock]] = None,
        now: Optional[float] = None,
    ) -> List[TextBlock]:
        if self.hold_ms <= 0:
            self._entries.clear()
            return blocks

        ts = time.monotonic() if now is None else now
        hold_sec = self.hold_ms / 1000.0
        ready: List[TextBlock] = []
        new_entries: List[_StationaryEntry] = []
        used_prev = set()

        for blk in blocks:
            cx, cy = blk.bbox.cx, blk.bbox.cy
            # Uzun / çok satırlı paragraflar gezinen mob değildir — alt satır titremesinde asla gizlenmesin!
            if self._is_multiline_or_long_paragraph(blk):
                ready.append(blk)
                new_entries.append(
                    _StationaryEntry(
                        block=blk,
                        cx=cx,
                        cy=cy,
                        first_still_ts=ts - hold_sec,
                        last_seen_ts=ts,
                        promoted=True,
                    )
                )
                continue

            matched_idx = -1
            best_dist = float("inf")

            for idx, prev in enumerate(self._entries):
                if idx in used_prev:
                    continue
                if not self._similar_text(blk.text, prev.block.text):
                    continue
                dist_center = max(abs(cx - prev.cx), abs(cy - prev.cy))
                dist_tl = max(
                    abs(blk.bbox.x - prev.block.bbox.x),
                    abs(blk.bbox.y - prev.block.bbox.y),
                )
                dist = min(dist_center, dist_tl)
                if dist < best_dist:
                    best_dist = dist
                    matched_idx = idx

            if matched_idx >= 0:
                used_prev.add(matched_idx)
                prev = self._entries[matched_idx]
                same_spot = (
                    best_dist <= self.max_drift_px
                    or blk.bbox.iou(prev.block.bbox) >= 0.70
                )
                if same_spot:
                    # Aynı sabit konumda kaldı!
                    still_elapsed = ts - prev.first_still_ts
                    is_ready = prev.promoted or (still_elapsed >= hold_sec)
                    entry = _StationaryEntry(
                        block=blk,
                        cx=prev.cx,
                        cy=prev.cy,
                        first_still_ts=prev.first_still_ts,
                        last_seen_ts=ts,
                        promoted=is_ready,
                    )
                    new_entries.append(entry)
                    if is_ready:
                        ready.append(blk)
                else:
                    # Hareket etti (gezen mob veya kamera kayması!) -> zamanlayıcıyı sıfırla
                    new_entries.append(
                        _StationaryEntry(
                            block=blk,
                            cx=cx,
                            cy=cy,
                            first_still_ts=ts,
                            last_seen_ts=ts,
                            promoted=False,
                        )
                    )
            else:
                new_entries.append(
                    _StationaryEntry(
                        block=blk,
                        cx=cx,
                        cy=cy,
                        first_still_ts=ts,
                        last_seen_ts=ts,
                        promoted=False,
                    )
                )

        # Onaylanmış sabit blokları tek karelik OCR kaçırmasında hemen unutma (0.6 sn hafıza)
        for idx, prev in enumerate(self._entries):
            if idx not in used_prev and prev.promoted and (ts - prev.last_seen_ts) <= 0.6:
                new_entries.append(prev)

        self._entries = new_entries
        return ready

    def promote_on_static_screen(
        self, now: Optional[float] = None
    ) -> Optional[List[TextBlock]]:
        """Ekran tamamen sabit kaldığında yeni OCR yapmadan süresi dolan sabit blokları döndürür."""
        if not self.has_pending or self.hold_ms <= 0:
            return None

        ts = time.monotonic() if now is None else now
        hold_sec = self.hold_ms / 1000.0
        newly_promoted = False

        for e in self._entries:
            if not e.promoted and (ts - e.first_still_ts) >= hold_sec:
                e.promoted = True
                newly_promoted = True

        if not newly_promoted:
            return None

        return [e.block for e in self._entries if e.promoted]
