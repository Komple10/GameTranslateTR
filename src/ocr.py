"""Ultra hızlı yerel AI OCR motorları:
1. Windows Native WinRT OCR (Windows 10/11 yerleşik — ~20-45 ms, neredeyse 0 RAM)
2. RapidOCR ONNX (PP-OCRv4 AI modeli — ~45-120 ms, stilize oyun fontlarında en yüksek doğruluk)
"""

from __future__ import annotations

import asyncio
import logging
import sys
from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

from PIL import Image, ImageEnhance, ImageOps, ImageStat

from .models import BBox, OCRLine

logger = logging.getLogger(__name__)


def prepare_ocr_image(
    image: Image.Image, max_width: int = 1280
) -> Tuple[Image.Image, float, float]:
    """4K/1440p ekranları OCR hızı için orantılı küçültür ve geri ölçekleme katsayılarını döndürür."""
    w, h = image.size
    if w <= max_width or max_width <= 0:
        return image, 1.0, 1.0
    scale = max_width / float(w)
    new_w = max_width
    new_h = max(1, int(round(h * scale)))
    resized = image.resize((new_w, new_h), Image.Resampling.BILINEAR)
    return resized, w / float(new_w), h / float(new_h)


def enhance_for_winrt_ocr(
    image: Image.Image, max_width: int = 1280
) -> Tuple[Image.Image, float, float]:
    """Koyu zeminli ve renkli (turuncu/yeşil/mor) serif oyun fontlarını Windows OCR için netleştirir.

    - HSV Value (max R,G,B) kanalı sayesinde turuncu/yeşil/mor yazılar tam kontrastla ayrışır.
    - Zemin koyuysa görüntüyü ters çevirir (Windows OCR siyah-üzeri-beyaz yerine beyaz-üzeri-siyah
      metinlerde çok daha yüksek doğruluk verir).
    - Küçük kırpılmış bölgelerde ince serif harfler bozulmasın diye 1.5x büyütür.
    """
    orig_w, orig_h = image.size
    work = image.convert("RGB")

    # Küçük kırpılmış alanlarda ince serif harfleri netleştir (1.5x).
    # Tam ekranda WinRT zaten çok hızlı (~30ms) olduğu için 1080p yazıları bulanıklaştırmamak adına
    # 1920px altına düşürme!
    is_small_crop = orig_w < 720 and orig_h < 720
    winrt_cap = max(max_width, 1920) if max_width > 0 else 0
    if is_small_crop:
        new_w = int(round(orig_w * 1.5))
        new_h = int(round(orig_h * 1.5))
        work = work.resize((new_w, new_h), Image.Resampling.BICUBIC)
    elif winrt_cap > 0 and orig_w > winrt_cap:
        scale = winrt_cap / float(orig_w)
        new_w = winrt_cap
        new_h = max(1, int(round(orig_h * scale)))
        work = work.resize((new_w, new_h), Image.Resampling.BILINEAR)
    else:
        new_w, new_h = orig_w, orig_h

    # Renkli yazıları (turuncu/yeşil/mor/sarı) kaybetmeden en yüksek parlaklık kanalını al
    v_chan = work.convert("HSV").split()[2]
    hist = v_chan.histogram()
    total_px = sum(hist)
    half_px = total_px // 2
    acc = 0
    median_v = 0
    for val, count in enumerate(hist):
        acc += count
        if acc >= half_px:
            median_v = val
            break

    # Küçük koyu kırpmalarda (veya gerçekten koyu tam ekranlarda) ters çevirme + keskinleştirme uygula;
    # yarı parlak/yarı koyu tam ekranlarda ham doğal görüntüyü bozmadan ver (ince serif harfler bozulmasın).
    if is_small_crop or median_v < 110:
        v_chan = ImageOps.autocontrast(v_chan, cutoff=2)
        if median_v < 135:
            v_chan = ImageOps.invert(v_chan)
        v_chan = ImageEnhance.Sharpness(v_chan).enhance(1.3)
        rgba = v_chan.convert("RGBA")
    else:
        rgba = work.convert("RGBA")

    return rgba, orig_w / float(new_w), orig_h / float(new_h)


class BaseOCREngine(ABC):
    name: str = "base"

    @abstractmethod
    def recognize(
        self, image: Image.Image, min_confidence: float = 0.5, max_width: int = 1280
    ) -> List[OCRLine]:
        """Görüntüdeki metin satırlarını orijinal piksel koordinatlarıyla döndürür."""


class RapidOCREngine(BaseOCREngine):
    """RapidOCR (ONNX Runtime tabanlı PaddleOCR PP-OCRv4 — DirectML/CUDA GPU destekli)."""

    name = "RapidOCR AI (ONNX)"

    def __init__(self, source_lang: str = "EN") -> None:
        import os
        from pathlib import Path

        from rapidocr_onnxruntime import RapidOCR

        threads = max(2, min(8, (os.cpu_count() or 4) // 2))
        providers: List[str] = []
        try:
            import onnxruntime as ort

            providers = list(ort.get_available_providers())
        except Exception:
            providers = []

        src = (source_lang or "EN").upper()
        extra_kwargs: dict = {}
        lang_suffix = ""
        if src == "JA":
            ja_dir = Path(__file__).resolve().parent.parent / "models" / "ja"
            ja_model = ja_dir / "japan_PP-OCRv3_rec_infer.onnx"
            ja_dict = ja_dir / "japan_dict.txt"
            if ja_model.exists() and ja_dict.exists():
                extra_kwargs["rec_model_path"] = str(ja_model)
                extra_kwargs["rec_keys_path"] = str(ja_dict)
                lang_suffix = " Japonca"

        self._engine = None

        # 1. Windows DirectML GPU (NVIDIA RTX / AMD / Intel — CUDA kurmadan 3-4x daha hızlı OCR!)
        if sys.platform.startswith("win") and "DmlExecutionProvider" in providers:
            try:
                self._engine = RapidOCR(
                    use_cls=False,
                    det_limit_side_len=736,
                    det_use_dml=True,
                    cls_use_dml=False,
                    rec_use_dml=True,
                    **extra_kwargs,
                )
                self.name = f"RapidOCR AI{lang_suffix} (GPU DirectML)"
                logger.info("RapidOCR DirectML GPU hızlandırması etkinleştirildi.")
            except Exception as exc:
                logger.warning("DirectML GPU başlatılamadı, CPU'ya geçiliyor: %s", exc)
                self._engine = None

        # 2. NVIDIA CUDA GPU (onnxruntime-gpu kuruluysa)
        if self._engine is None and "CUDAExecutionProvider" in providers:
            try:
                self._engine = RapidOCR(
                    use_cls=False,
                    det_limit_side_len=736,
                    det_use_cuda=True,
                    cls_use_cuda=False,
                    rec_use_cuda=True,
                    **extra_kwargs,
                )
                self.name = f"RapidOCR AI{lang_suffix} (GPU CUDA)"
                logger.info("RapidOCR CUDA GPU hızlandırması etkinleştirildi.")
            except Exception as exc:
                logger.warning("CUDA GPU başlatılamadı, CPU'ya geçiliyor: %s", exc)
                self._engine = None

        # 3. CPU (her bilgisayarda garantili yedek)
        if self._engine is None:
            try:
                self._engine = RapidOCR(
                    use_cls=False,
                    det_limit_side_len=736,
                    intra_op_num_threads=threads,
                    **extra_kwargs,
                )
            except TypeError:
                self._engine = RapidOCR(use_cls=False)
            self.name = f"RapidOCR AI{lang_suffix} (CPU)"

    def recognize(
        self, image: Image.Image, min_confidence: float = 0.5, max_width: int = 1280
    ) -> List[OCRLine]:
        import numpy as np

        orig_w, orig_h = image.size
        if orig_w < 720 and orig_h < 720:
            # Küçük kırpılmış bölgelerde dar serif kelime boşluklarını ('noble rank') korumak için 1.35x büyüt
            new_w = max(1, int(round(orig_w * 1.35)))
            new_h = max(1, int(round(orig_h * 1.35)))
            ocr_img = image.convert("RGB").resize((new_w, new_h), Image.Resampling.BICUBIC)
            sx = orig_w / float(new_w)
            sy = orig_h / float(new_h)
        else:
            ocr_img, sx, sy = prepare_ocr_image(image, max_width=max_width)
            ocr_img = ocr_img.convert("RGB")

        # İnce serif oyun yazılarını hafif netleştir ve RapidOCR'ın beklediği OpenCV BGR formatına çevir
        if ocr_img.size[0] <= 1000:
            ocr_img = ImageEnhance.Sharpness(ocr_img).enhance(1.3)
        arr = np.asarray(ocr_img)[:, :, ::-1].copy()
        try:
            result, _ = self._engine(arr, use_det=True, use_cls=False, use_rec=True)
        except TypeError:
            result, _ = self._engine(arr)
        if not result:
            return []

        lines: List[OCRLine] = []
        for item in result:
            # item = [box_points, text, confidence]
            if len(item) < 3:
                continue
            points, text, conf = item[0], str(item[1]), float(item[2])
            if conf < min_confidence or not text.strip():
                continue

            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            x1 = max(0, int(min(xs)))
            y1 = max(0, int(min(ys)))
            x2 = int(max(xs))
            y2 = int(max(ys))
            bbox = BBox(x1, y1, max(1, x2 - x1), max(1, y2 - y1)).scale(sx, sy)
            lines.append(OCRLine(text=text.strip(), bbox=bbox, confidence=conf))
        return lines


_WINRT_LANG_MAP = {
    "EN": "en-US",
    "JA": "ja-JP",
    "KO": "ko-KR",
    "ZH": "zh-Hans-CN",
    "DE": "de-DE",
    "FR": "fr-FR",
    "ES": "es-ES",
    "RU": "ru-RU",
}


def resolve_winrt_lang_tag(source_lang: str) -> str:
    src = (source_lang or "EN").upper()
    if src in _WINRT_LANG_MAP:
        return _WINRT_LANG_MAP[src]
    if src == "AUTO":
        return "en-US"
    return source_lang


def clean_cjk_ocr_spaces(text: str) -> str:
    """Windows WinRT OCR'ın Japonca/Çince karakterler arasına eklediği boşlukları temizler.

    Örnek: '勇 者 よ 、 剣 を 取 れ ！' -> '勇者よ、剣を取れ！'
    İngilizce kelimeler arasındaki boşlukları ('New Game', 'HP 100') korur.
    """
    import re

    return re.sub(
        r"(?<=[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef])\s+(?=[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef])",
        "",
        text.strip(),
    )


def _load_winrt_ocr_modules():
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter

        return "winrt", Language, BitmapPixelFormat, SoftwareBitmap, OcrEngine, DataWriter
    except ImportError:
        from winsdk.windows.globalization import Language
        from winsdk.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.storage.streams import DataWriter

        return "winsdk", Language, BitmapPixelFormat, SoftwareBitmap, OcrEngine, DataWriter


def is_winrt_language_available(source_lang: str) -> bool:
    """Windows'ta seçili dilin (örn. Japonca 'ja-JP') OCR paketinin kurulu olup olmadığını kontrol eder."""
    if not sys.platform.startswith("win"):
        return False
    try:
        _, Language, _, _, OcrEngine, _ = _load_winrt_ocr_modules()
        tag = resolve_winrt_lang_tag(source_lang)
        candidates = [tag]
        if "-" in tag:
            candidates.append(tag.split("-", 1)[0])
        for cand in candidates:
            if OcrEngine.is_language_supported(Language(cand)):
                return True
        return False
    except Exception:
        return False


class WinRTOCREngine(BaseOCREngine):
    """Windows 10/11 yerel WinRT OCR motoru (en düşük gecikme: ~20-45 ms, Japonca ja-JP tam destekli)."""

    name = "Windows OCR (WinRT)"

    def __init__(self, lang_tag: str = "en-US", strict_language: bool = False) -> None:
        if not sys.platform.startswith("win"):
            raise RuntimeError("Windows OCR yalnızca Windows üzerinde çalışır.")

        self._loop = asyncio.new_event_loop()
        self._loop_thread_id = __import__("threading").get_ident()
        self._ocr_engine = None
        self._lang_tag = lang_tag
        self._mode = ""

        (
            self._mode,
            Language,
            self._BitmapPixelFormat,
            self._SoftwareBitmap,
            OcrEngine,
            self._DataWriter,
        ) = _load_winrt_ocr_modules()

        candidates = [lang_tag]
        if "-" in lang_tag:
            candidates.append(lang_tag.split("-", 1)[0])

        for cand in candidates:
            lang = Language(cand)
            if OcrEngine.is_language_supported(lang):
                self._ocr_engine = OcrEngine.try_create_from_language(lang)
                if self._ocr_engine is not None:
                    self._lang_tag = cand
                    break

        if self._ocr_engine is None and not strict_language:
            self._ocr_engine = OcrEngine.try_create_from_user_profile_languages()

        if self._ocr_engine is None:
            raise RuntimeError(
                f"Windows OCR '{lang_tag}' dil paketi kurulu değil "
                f"(Windows Ayarları > Zaman ve Dil > Dil > İlgili dili ekleyin)."
            )

        self.name = f"Windows OCR ({self._lang_tag})"

    async def _recognize_async(self, rgba_bytes: bytes, w: int, h: int):
        writer = self._DataWriter()
        writer.write_bytes(rgba_bytes)
        buf = writer.detach_buffer()
        bitmap = self._SoftwareBitmap.create_copy_from_buffer(
            buf, self._BitmapPixelFormat.RGBA8, w, h
        )
        return await self._ocr_engine.recognize_async(bitmap)

    def recognize(
        self, image: Image.Image, min_confidence: float = 0.5, max_width: int = 1280
    ) -> List[OCRLine]:
        import threading

        cur_tid = threading.get_ident()
        if cur_tid != self._loop_thread_id or self._loop.is_closed():
            try:
                if not self._loop.is_closed():
                    self._loop.close()
            except Exception:
                pass
            self._loop = asyncio.new_event_loop()
            self._loop_thread_id = cur_tid

        rgba, sx, sy = enhance_for_winrt_ocr(image, max_width=max_width)
        w, h = rgba.size
        result = self._loop.run_until_complete(
            self._recognize_async(rgba.tobytes(), w, h)
        )
        is_cjk = self._lang_tag.lower().startswith(("ja", "zh"))
        lines: List[OCRLine] = []
        for line in result.lines:
            words = list(line.words)
            if not words:
                continue
            min_x = min(wd.bounding_rect.x for wd in words)
            min_y = min(wd.bounding_rect.y for wd in words)
            max_x = max(wd.bounding_rect.x + wd.bounding_rect.width for wd in words)
            max_y = max(wd.bounding_rect.y + wd.bounding_rect.height for wd in words)
            bbox = BBox(
                int(round(min_x)),
                int(round(min_y)),
                max(1, int(round(max_x - min_x))),
                max(1, int(round(max_y - min_y))),
            ).scale(sx, sy)
            text = str(line.text).strip()
            if is_cjk:
                text = clean_cjk_ocr_spaces(text)
            if text:
                lines.append(OCRLine(text=text, bbox=bbox, confidence=0.95))
        return lines


class DummyOCREngine(BaseOCREngine):
    """Hiçbir OCR motoru kurulu olmadığında uygulamanın çökmesini önleyen boş motor."""

    name = "OCR Kurulu Değil"

    def recognize(
        self, image: Image.Image, min_confidence: float = 0.5, max_width: int = 1280
    ) -> List[OCRLine]:
        return []


def create_ocr_engine(preference: str = "auto", source_lang: str = "EN") -> BaseOCREngine:
    """Tercihe ve kaynak dile göre en uygun OCR motorunu oluşturur.

    - İngilizce/Latin oyunlarda 'auto' -> RapidOCR AI (GPU DirectML/CPU), yoksa Windows OCR.
    - Japonca ('JA') ve Korece ('KO') oyunlarda yerleşik RapidOCR Çince modeli Hiragana/Katakana
      karakterlerini atlayabileceği için özel Japonca ONNX modeli yoksa otomatik olarak Windows
      yerel OCR ('ja-JP' / 'ko-KR') önceliklendirilir.
    """
    from pathlib import Path

    pref = (preference or "auto").lower()
    src = (source_lang or "EN").upper()
    lang_tag = resolve_winrt_lang_tag(src)

    ja_model_ready = (
        src == "JA"
        and (Path(__file__).resolve().parent.parent / "models" / "ja" / "japan_PP-OCRv3_rec_infer.onnx").exists()
        and (Path(__file__).resolve().parent.parent / "models" / "ja" / "japan_dict.txt").exists()
    )
    strict_winrt = src in {"JA", "KO", "ZH", "RU"}

    order: List[str]
    if src in {"JA", "KO"} and not ja_model_ready:
        # Japonca/Korece için Windows yerel OCR (ja-JP / ko-KR) en isabetli ve en hızlıdır (~30 ms)
        order = ["winrt", "rapidocr"]
    elif pref == "winrt":
        order = ["winrt", "rapidocr"]
    elif pref == "rapidocr":
        order = ["rapidocr", "winrt"]
    else:
        order = ["rapidocr", "winrt"]

    winrt_missing_note = ""
    for candidate in order:
        if candidate == "rapidocr":
            try:
                engine = RapidOCREngine(source_lang=src)
                if winrt_missing_note:
                    engine.name = f"{engine.name} ({winrt_missing_note})"
                logger.info("OCR motoru yüklendi: %s", engine.name)
                return engine
            except Exception as exc:
                logger.info("RapidOCR yüklenemedi: %s", exc)
        elif candidate == "winrt":
            try:
                engine = WinRTOCREngine(lang_tag=lang_tag, strict_language=strict_winrt)
                logger.info("OCR motoru yüklendi: %s", engine.name)
                return engine
            except Exception as exc:
                logger.info("Windows WinRT OCR yüklenemedi (%s): %s", lang_tag, exc)
                if src == "JA":
                    winrt_missing_note = "Japonca için Windows Dil Paketi önerilir"

    logger.warning("Hiçbir OCR motoru bulunamadı; DummyOCREngine kullanılıyor.")
    return DummyOCREngine()
