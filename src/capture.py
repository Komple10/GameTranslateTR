"""Ultra düşük gecikmeli ekran yakalama modülü.

Öncelik sırası:
1. Windows'ta dxcam (DirectX DXGI Desktop Duplication — GPU hızlandırmalı, ~2-5 ms)
2. Yedek: mss (GDI BitBlt — her sistemde kararlı, ~8-15 ms)
"""

from __future__ import annotations

import logging
import sys
import threading
from typing import List, Optional, Tuple

from PIL import Image

from .models import BBox, MonitorInfo

logger = logging.getLogger(__name__)


def list_monitors() -> List[MonitorInfo]:
    """Sistemdeki monitörleri 1'den başlayarak listeler."""
    monitors: List[MonitorInfo] = []
    try:
        import mss

        with mss.mss() as sct:
            # sct.monitors[0] tüm ekranların birleşimi; 1..N tekil monitörler
            for idx, mon in enumerate(sct.monitors[1:], start=1):
                left = int(mon["left"])
                top = int(mon["top"])
                width = int(mon["width"])
                height = int(mon["height"])
                is_primary = left == 0 and top == 0
                if is_primary:
                    pos_label = "Ana Ekran"
                elif left < 0:
                    pos_label = "Sol Ekran"
                elif left > 0:
                    pos_label = "Sağ Ekran"
                elif top < 0:
                    pos_label = "Üst Ekran"
                else:
                    pos_label = "Alt Ekran"
                monitors.append(
                    MonitorInfo(
                        index=idx,
                        name=f"Monitör {idx} — {pos_label} ({width}x{height})",
                        left=left,
                        top=top,
                        width=width,
                        height=height,
                        is_primary=is_primary,
                    )
                )
    except Exception as exc:
        logger.debug("mss ile monitör listesi alınamadı: %s", exc)

    if not monitors:
        monitors.append(
            MonitorInfo(
                index=1,
                name="Monitör 1 (1920x1080)",
                left=0,
                top=0,
                width=1920,
                height=1080,
                is_primary=True,
            )
        )
    return monitors


class ScreenCapturer:
    """Seçilen monitörün anlık karesini RGB PIL.Image olarak yakalar.

    Çoklu monitörde DXGI/dxcam indeks sıralaması Windows monitör sırasıyla ters düşebildiğinden
    birebir piksel koordinatlarıyla (left, top, width, height) çalışan mss birincil motordur.
    """

    def __init__(self, monitor_index: int = 1, prefer_dxcam: bool = False) -> None:
        self.monitor_index = max(1, monitor_index)
        self.prefer_dxcam = prefer_dxcam and sys.platform.startswith("win")
        self.backend_name: str = "mss"
        self._dxcam_camera = None
        self._mss = None
        self._monitor_rect: Optional[dict] = None
        self._owner_thread_id: int = threading.get_ident()
        self._init_backend()

    def _init_backend(self) -> None:
        self.close()
        self._owner_thread_id = threading.get_ident()

        # Monitör geometrisini mss üzerinden birebir koordinatla al
        try:
            import mss

            self._mss = mss.mss()
            if self.monitor_index < len(self._mss.monitors):
                self._monitor_rect = dict(self._mss.monitors[self.monitor_index])
            else:
                self.monitor_index = 1
                self._monitor_rect = dict(self._mss.monitors[1])
            logger.info(
                "Ekran yakalama başlatıldı: mss (Monitör %d -> %dx%d @ %d,%d)",
                self.monitor_index,
                self._monitor_rect["width"],
                self._monitor_rect["height"],
                self._monitor_rect["left"],
                self._monitor_rect["top"],
            )
        except Exception as exc:
            logger.warning("mss başlatılamadı: %s", exc)
            self._mss = None
            self._monitor_rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}

        self.backend_name = "mss"

    @property
    def monitor_geometry(self) -> Tuple[int, int, int, int]:
        """(left, top, width, height) döndürür."""
        rect = self._monitor_rect or {"left": 0, "top": 0, "width": 1920, "height": 1080}
        return int(rect["left"]), int(rect["top"]), int(rect["width"]), int(rect["height"])

    def switch_monitor(self, monitor_index: int) -> None:
        if monitor_index != self.monitor_index:
            self.monitor_index = max(1, monitor_index)
            self._init_backend()

    def grab(self) -> Optional[Image.Image]:
        """Seçili monitörden tek bir RGB kare yakalar (Windows mss thread-local korumalı)."""
        # Windows'ta mss GDI kaynakları thread-local olduğu için yeni bir thread'den çağrılırsa yenile
        if self._mss is None or threading.get_ident() != self._owner_thread_id:
            self._init_backend()

        if self._mss is not None and self._monitor_rect is not None:
            for attempt in range(2):
                try:
                    raw = self._mss.grab(self._monitor_rect)
                    return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                except Exception as exc:
                    if attempt == 0:
                        logger.info("mss yeniden başlatılıyor (%s)", exc)
                        self._init_backend()
                        if self._mss is None:
                            return None
                    else:
                        logger.warning("mss grab hatası: %s", exc)
                        return None

        return None

    def close(self) -> None:
        if self._dxcam_camera is not None:
            try:
                self._dxcam_camera.release()
            except Exception:
                pass
            self._dxcam_camera = None
        if self._mss is not None:
            try:
                self._mss.close()
            except Exception:
                pass
            self._mss = None


def sample_background_color(
    image: Image.Image, bbox: BBox
) -> Tuple[Tuple[int, int, int], bool]:
    """Metin kutusunun kenar piksellerinden baskın arka plan rengini ve parlaklığını örnekler.

    Döndürür: ((r, g, b), is_light_background)
    """
    img_w, img_h = image.size
    pad = 2
    x1 = max(0, bbox.x - pad)
    y1 = max(0, bbox.y - pad)
    x2 = min(img_w, bbox.x2 + pad)
    y2 = min(img_h, bbox.y2 + pad)

    if x2 <= x1 or y2 <= y1:
        return (18, 20, 26), False

    # Kenar şeritlerinden hızlı örnekleme (metnin kendi piksellerini değil, arka planı almak için)
    samples: List[Tuple[int, int, int]] = []
    step_x = max(1, (x2 - x1) // 8)
    step_y = max(1, (y2 - y1) // 4)

    for px in range(x1, x2, step_x):
        samples.append(image.getpixel((px, y1))[:3])
        samples.append(image.getpixel((px, max(y1, y2 - 1)))[:3])
    for py in range(y1, y2, step_y):
        samples.append(image.getpixel((x1, py))[:3])
        samples.append(image.getpixel((max(x1, x2 - 1), py))[:3])

    if not samples:
        return (18, 20, 26), False

    # Medyan renk — kenardaki tekil parlak piksel veya yazı kenarlarından etkilenmez
    rs = sorted(c[0] for c in samples)
    gs = sorted(c[1] for c in samples)
    bs = sorted(c[2] for c in samples)
    mid = len(samples) // 2
    r, g, b = rs[mid], gs[mid], bs[mid]

    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return (r, g, b), (luminance > 155.0)


def rgb_color_distance(
    c1: Tuple[int, int, int], c2: Tuple[int, int, int]
) -> float:
    """İki RGB rengi arasındaki algısal mesafeyi döndürür (0 - ~442)."""
    dr = c1[0] - c2[0]
    dg = c1[1] - c2[1]
    db = c1[2] - c2[2]
    return (dr * dr + dg * dg + db * db) ** 0.5


def sample_text_color(
    image: Image.Image,
    bbox: BBox,
    bg_color: Optional[Tuple[int, int, int]] = None,
    is_light_bg: Optional[bool] = None,
) -> Tuple[int, int, int]:
    """Metin kutusunun içindeki harf piksellerinden orijinal oyun yazı rengini (yeşil/mavi/altın/beyaz vb.) örnekler."""
    img_w, img_h = image.size
    x1 = max(0, min(img_w - 1, bbox.x))
    y1 = max(0, min(img_h - 1, bbox.y))
    x2 = max(x1 + 1, min(img_w, bbox.x2))
    y2 = max(y1 + 1, min(img_h, bbox.y2))

    if bg_color is None or is_light_bg is None:
        sampled_bg, sampled_light = sample_background_color(image, bbox)
        if bg_color is None:
            bg_color = sampled_bg
        if is_light_bg is None:
            is_light_bg = sampled_light

    crop = image.crop((x1, y1, x2, y2)).convert("RGB")
    cw, ch = crop.size
    # Çok büyük kutularda örnekleme hızı için küçült (<0.1 ms)
    if cw > 72 or ch > 28:
        scale = min(72.0 / max(1, cw), 28.0 / max(1, ch))
        crop = crop.resize(
            (max(4, int(round(cw * scale))), max(4, int(round(ch * scale)))),
            Image.Resampling.BILINEAR,
        )

    br, bg, bb = bg_color
    pixels = list(crop.getdata())
    if not pixels:
        return (18, 20, 26) if is_light_bg else (245, 247, 250)

    # Arka plandan en belirgin ayrışan üst %14 piksel doğrudan harf çizgileridir
    scored = [
        (abs(r - br) + abs(g - bg) + abs(b - bb), r, g, b)
        for (r, g, b) in pixels
    ]
    scored.sort(key=lambda item: item[0], reverse=True)

    top_k = max(3, min(len(scored), int(len(scored) * 0.14)))
    top_pixels = scored[:top_k]

    # Harf ile zemin arasında yeterli ayrım yoksa güvenli varsayılan renge dön
    if top_pixels[0][0] < 45:
        return (18, 20, 26) if is_light_bg else (245, 247, 250)

    # Medyan renk + hafif canlılık koruması (anti-aliasing kararmasını telafi eder)
    rs = sorted(p[1] for p in top_pixels)
    gs = sorted(p[2] for p in top_pixels)
    bs = sorted(p[3] for p in top_pixels)
    mid = len(top_pixels) // 2
    r, g, b = rs[mid], gs[mid], bs[mid]

    # Koyu temada aşırı sönük kaldıysa tonu (hue) koruyarak okunaklı parlaklığa çıkar
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    if not is_light_bg and lum < 120.0:
        max_c = max(r, g, b, 1)
        boost = min(2.0, max(1.15, 165.0 / max(40.0, float(max_c))))
        r = min(255, int(round(r * boost)))
        g = min(255, int(round(g * boost)))
        b = min(255, int(round(b * boost)))
    elif is_light_bg and lum > 145.0:
        r = max(0, int(round(r * 0.45)))
        g = max(0, int(round(g * 0.45)))
        b = max(0, int(round(b * 0.45)))

    return (r, g, b)
