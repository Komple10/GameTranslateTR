"""Gerçek zamanlı ekran çeviri iş hattı (RealTimeTranslationPipeline).

Ayrı bir arka plan iş parçacığında çalışarak arayüzü ve oyunu hiç dondurmadan:
Yakala -> Kare Değişim Kontrolü -> AI OCR -> Paragraf Birleştir -> Sözlük/Önbellek/DeepL -> Overlay Güncelle
döngüsünü en düşük gecikmeyle yürütür.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, List, Optional

from .cache import fuzzy_text_similarity
from .capture import ScreenCapturer, sample_background_color, sample_text_color
from .config import AppConfig
from .diff import FrameDiffDetector, StationaryTextFilter, TextStabilityTracker
from .models import BBox, OCRLine, PipelineStats, TextBlock, TranslatedBlock
from .ocr import BaseOCREngine, create_ocr_engine
from .text_merger import merge_ocr_lines
from .translator import TranslationService

logger = logging.getLogger(__name__)


class RealTimeTranslationPipeline:
    """Tam ekran sürekli çeviri orkestratörü (GUI'den bağımsız, tamamen test edilebilir)."""

    def __init__(
        self,
        config: AppConfig,
        translator: TranslationService,
        capturer: Optional[ScreenCapturer] = None,
        ocr_engine: Optional[BaseOCREngine] = None,
        on_blocks_updated: Optional[Callable[[List[TranslatedBlock]], None]] = None,
        on_stats_updated: Optional[Callable[[PipelineStats], None]] = None,
        set_overlay_temp_hidden: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self.config = config
        self.translator = translator
        self.capturer = capturer
        self._owns_capturer = capturer is None
        self.ocr_engine = ocr_engine
        self.on_blocks_updated = on_blocks_updated
        self.on_stats_updated = on_stats_updated
        self.set_overlay_temp_hidden = set_overlay_temp_hidden

        self.diff_detector = FrameDiffDetector(
            pixel_threshold=config.frame_diff_threshold,
            changed_ratio_threshold=config.tile_changed_ratio,
        )
        self.stability_tracker = TextStabilityTracker(
            debounce_ms=config.stability_debounce_ms
        )
        self.stationary_filter = StationaryTextFilter(
            hold_ms=config.moving_filter_ms if config.ignore_moving_texts else 0
        )
        self.stats = PipelineStats()

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._force_scan_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._last_rendered_signature: Optional[tuple] = None
        self._active_translated_blocks: List[TranslatedBlock] = []
        self._grace_block_ids: set[int] = set()
        self._empty_ocr_streak: int = 0
        self._pending_ocr_reload = False
        self._pending_monitor_switch: Optional[int] = None
        self._sync_baseline_next = False

    def _ensure_backends(self) -> None:
        if self.capturer is None:
            self.capturer = ScreenCapturer(monitor_index=self.config.monitor_index)
        if self.ocr_engine is None:
            self.ocr_engine = create_ocr_engine(
                preference=self.config.ocr_engine,
                source_lang=self.config.source_lang,
            )
        self.stats.capture_backend = self.capturer.backend_name
        self.stats.ocr_backend = self.ocr_engine.name

    @property
    def is_running(self) -> bool:
        return self._running

    def set_capture_excluded(self, excluded: bool) -> None:
        self.stats.capture_excluded = excluded
        self._emit_stats()

    def set_overlay_visible(self, visible: bool) -> None:
        self.stats.overlay_visible = visible
        self._emit_stats()

    def update_config(self, new_config: AppConfig) -> None:
        with self._lock:
            ocr_changed = (
                new_config.ocr_engine != self.config.ocr_engine
                or new_config.source_lang != self.config.source_lang
            )
            monitor_changed = new_config.monitor_index != self.config.monitor_index
            self.config = new_config
            self.translator.refresh_config(new_config)
            self.diff_detector.update_thresholds(
                new_config.frame_diff_threshold,
                new_config.tile_changed_ratio,
            )
            self.stability_tracker.debounce_ms = new_config.stability_debounce_ms
            self.stationary_filter.hold_ms = (
                new_config.moving_filter_ms if new_config.ignore_moving_texts else 0
            )
            if ocr_changed:
                self._pending_ocr_reload = True
            if monitor_changed:
                self._pending_monitor_switch = new_config.monitor_index
            self._force_scan_event.set()

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._force_scan_event.set()
            self.diff_detector.reset()
            self.stability_tracker.reset()
            self.stationary_filter.reset()
            self._last_rendered_signature = None
            self._active_translated_blocks = []
            self._grace_block_ids.clear()
            self._empty_ocr_streak = 0
            self._sync_baseline_next = False
            self._running = True
            self.stats.is_running = True
            self._thread = threading.Thread(
                target=self._run_loop, name="GameTranslatePipeline", daemon=True
            )
            self._thread.start()
            self._emit_stats()

    def stop(self, clear_overlay: bool = True) -> None:
        with self._lock:
            self._running = False
            self.stats.is_running = False
            self._stop_event.set()
            self._force_scan_event.set()
            thread = self._thread
            self._thread = None

        if thread is not None and thread.is_alive():
            thread.join(timeout=2.5)

        self._active_translated_blocks = []
        self._grace_block_ids.clear()
        self._empty_ocr_streak = 0
        self.stationary_filter.reset()
        if clear_overlay and self.on_blocks_updated is not None:
            self.on_blocks_updated([])
        self.stats.active_blocks = 0
        self._emit_stats()

    def trigger_force_scan(self) -> None:
        """Kısayol tuşuyla (F9) beklemeden anlık tam tarama tetikler."""
        self.diff_detector.reset()
        self.stationary_filter.reset()
        self._last_rendered_signature = None
        self._active_translated_blocks = []
        self._grace_block_ids.clear()
        self._empty_ocr_streak = 0
        self._sync_baseline_next = False
        self._force_scan_event.set()

    def _find_sticky_match(self, blk: TextBlock) -> Optional[TranslatedBlock]:
        """Aynı ekrandaki bir önceki blokla konum + metin benzerliği yüksekse mevcut çeviriyi sabit tutar.

        Hareketli 3B arka plan (çimen/yol) yüzünden OCR'ın 1-2 harf farklı okuduğu aynı görev/HUD
        satırının sürekli başka cümlelere dönmesini ve gereksiz DeepL kotası harcamasını önler.
        """
        best: Optional[TranslatedBlock] = None
        best_score = 0.0
        for prev in self._active_translated_blocks:
            iou = blk.bbox.iou(prev.bbox)
            dx = abs(blk.bbox.cx - prev.bbox.cx)
            dy = abs(blk.bbox.cy - prev.bbox.cy)
            max_y_shift = max(28.0, prev.line_height * 1.4)
            max_x_shift = max(90.0, prev.bbox.w * 0.45)
            near_same_spot = iou >= 0.25 or (dy <= max_y_shift and dx <= max_x_shift)
            if not near_same_spot:
                continue

            sim = fuzzy_text_similarity(blk.text, prev.original_text)
            if sim >= 0.78 and sim > best_score:
                best_score = sim
                best = prev
        return best

    def _clear_overlay_immediately(self) -> None:
        """Menü kapandığında veya sahne değiştiğinde eski çeviri kutularını beklemeden anında temizler."""
        self._active_translated_blocks = []
        self._last_rendered_signature = ()
        self.stats.active_blocks = 0
        if self.on_blocks_updated is not None:
            self.on_blocks_updated([])

    def process_single_frame(self, force: bool = False) -> Optional[List[TranslatedBlock]]:
        """Tek bir ekran karesini işler. Testler ve ana döngü aynı metodu kullanır."""
        self._ensure_backends()
        assert self.capturer is not None
        assert self.ocr_engine is not None

        with self._lock:
            cfg = self.config
            if self._pending_monitor_switch is not None:
                self.capturer.switch_monitor(self._pending_monitor_switch)
                self.stats.capture_backend = self.capturer.backend_name
                self._pending_monitor_switch = None
                force = True
            if self._pending_ocr_reload:
                self.ocr_engine = create_ocr_engine(
                    preference=cfg.ocr_engine,
                    source_lang=cfg.source_lang,
                )
                self.stats.ocr_backend = self.ocr_engine.name
                self._pending_ocr_reload = False
                force = True

        t_start = time.perf_counter()

        use_include_mode = cfg.translation_mode == "include"
        active_include_zones = cfg.include_zones if use_include_mode else None

        # "Sadece Seçili Alanları Çevir" seçili ama henüz hiç yeşil alan çizilmediyse uyar ve bekle
        if use_include_mode and not cfg.include_zones:
            self.stats.active_blocks = 0
            self.stats.provider_status = "Önce 'Alanlar & Filtreler' sekmesinden çevrilecek yeşil alan seçin"
            if self._last_rendered_signature != ():
                self._clear_overlay_immediately()
            self._emit_stats()
            return []

        # 1. Ekran yakalama
        t0 = time.perf_counter()
        image = self.capturer.grab()
        t_cap = (time.perf_counter() - t0) * 1000.0
        if image is None:
            return None

        # WDA_EXCLUDEFROMCAPTURE desteklenmeyen eski Windows 10'da:
        # Çizim sonrası referans tabanını güncelle — kendi yeni çizdiğimiz kutular dışındaki alan
        # belirgin değiştiyse (örn. menü kapandıysa) kareyi atlama, doğrudan OCR'a geç!
        if self._sync_baseline_next and not force:
            self._sync_baseline_next = False
            own_masks = list(cfg.exclusion_zones) + [
                {
                    "x": max(0, tb.bbox.x - 10),
                    "y": max(0, tb.bbox.y - 8),
                    "w": tb.bbox.w + 20,
                    "h": tb.bbox.h + 16,
                }
                for tb in self._active_translated_blocks
            ]
            scene_changed, scene_ratio = self.diff_detector.has_changed(
                image,
                force=False,
                exclusion_zones=own_masks,
                include_zones=active_include_zones,
            )
            if not (scene_changed and scene_ratio >= 0.12):
                self.diff_detector.sync_baseline(
                    image,
                    exclusion_zones=cfg.exclusion_zones,
                    include_zones=active_include_zones,
                )
                return None
            force = True

        # 2. Hızlı piksel değişim kontrolü (<1 ms) — seçili alan dışındaki 3B çimen/sohbet OCR tetiklemez!
        changed, changed_ratio = self.diff_detector.has_changed(
            image,
            force=force,
            exclusion_zones=cfg.exclusion_zones,
            include_zones=active_include_zones,
        )
        promoted_static_blocks: Optional[List[TextBlock]] = None
        if not changed:
            if cfg.ignore_moving_texts and self.stationary_filter.has_pending:
                promoted_static_blocks = self.stationary_filter.promote_on_static_screen()
            if promoted_static_blocks is None:
                self.stats.frames_skipped_unchanged += 1
                self.stats.capture_ms = t_cap
                return None

        used_fallback_hide = False
        if promoted_static_blocks is not None:
            # Ekran tamamen sabit kaldığı için yeni OCR'a gerek yok; süresi dolan sabit menü/diyalogları geçir!
            t_ocr = 0.0
            blocks = promoted_static_blocks
        else:
            # WDA_EXCLUDEFROMCAPTURE aktif değilse ve ekranda kendi Türkçe kutularımız varsa,
            # yalnızca bu değişen kare için katmanı ~18 ms gizleyip temiz İngilizce kareyi yakala
            if (
                not self.stats.capture_excluded
                and self.set_overlay_temp_hidden is not None
                and self.stats.overlay_visible
                and self.stats.active_blocks > 0
            ):
                try:
                    self.set_overlay_temp_hidden(True)
                    time.sleep(0.018)
                    clean_image = self.capturer.grab()
                    if clean_image is not None:
                        image = clean_image
                        used_fallback_hide = True
                finally:
                    self.set_overlay_temp_hidden(False)

            # 3. Yerel AI OCR — "Sadece Seçili Alanlar" modunda yalnızca o küçük bölgeleri kırpıp okur (3-5x daha hızlı!)
            t1 = time.perf_counter()
            raw_lines: List[OCRLine] = []
            if active_include_zones:
                img_w, img_h = image.size
                for z in active_include_zones:
                    zx1 = max(0, min(img_w, int(z.get("x", 0))))
                    zy1 = max(0, min(img_h, int(z.get("y", 0))))
                    zx2 = max(0, min(img_w, zx1 + int(z.get("w", 0))))
                    zy2 = max(0, min(img_h, zy1 + int(z.get("h", 0))))
                    if zx2 - zx1 < 10 or zy2 - zy1 < 10:
                        continue
                    crop_img = image.crop((zx1, zy1, zx2, zy2))
                    zone_lines = self.ocr_engine.recognize(
                        crop_img,
                        min_confidence=cfg.ocr_min_confidence,
                        max_width=cfg.ocr_max_width,
                    )
                    for ln in zone_lines:
                        raw_lines.append(
                            OCRLine(
                                text=ln.text,
                                bbox=BBox(
                                    ln.bbox.x + zx1,
                                    ln.bbox.y + zy1,
                                    ln.bbox.w,
                                    ln.bbox.h,
                                ),
                                confidence=ln.confidence,
                            )
                        )
            else:
                raw_lines = self.ocr_engine.recognize(
                    image,
                    min_confidence=cfg.ocr_min_confidence,
                    max_width=cfg.ocr_max_width,
                )
            t_ocr = (time.perf_counter() - t1) * 1000.0

            # 3b. Orijinal yazı rengini birleştirmeden ÖNCE örnekle: böylece farklı renkteki satırlar
            # (örn. Diablo'da beyaz başlık, mavi stat, yeşil set bonusu, altın lore) asla birbirine yapışmaz!
            for ln in raw_lines:
                if ln.fg_color is None:
                    ln.fg_color = sample_text_color(image, ln.bbox)

            # 4. Satır/paragraf birleştirme, hariç bölgeler, lonca etiketleri ve combat/HUD filtresi
            blocks = merge_ocr_lines(
                raw_lines,
                merge_paragraphs=cfg.merge_paragraphs,
                filter_hud_numbers=cfg.filter_hud_numbers,
                min_text_length=cfg.min_text_length,
                source_lang=cfg.source_lang,
                exclusion_zones=cfg.exclusion_zones,
                ignored_texts=cfg.ignored_texts,
                ignore_guild_tags=cfg.ignore_guild_tags,
            )

            # Arka plan ve yazı rengi örnekleme (bekleyen sabit bloklara da kaydedilsin)
            for blk in blocks:
                if cfg.adaptive_background:
                    bg, is_light = sample_background_color(image, blk.bbox)
                    blk.bg_color = bg
                    blk.is_light_bg = is_light
                if blk.fg_color is None and cfg.match_text_color:
                    blk.fg_color = sample_text_color(
                        image, blk.bbox, bg_color=blk.bg_color, is_light_bg=blk.is_light_bg
                    )

            # 5a. Gezinen mob / oyuncu isimliği filtresi (yalnızca aynı konumda sabit kalan metinleri geçir)
            if not force and cfg.ignore_moving_texts and cfg.moving_filter_ms > 0:
                blocks = self.stationary_filter.filter_blocks(blocks)

            # 5b. İsteğe bağlı daktilo kararlılık filtresi
            if not force and cfg.stability_debounce_ms > 0:
                blocks = self.stability_tracker.filter_ready(blocks)

        if not blocks:
            # Yarı saydam panelin arkasından geçen hafif sis/kar yüzünden OCR tek karelik boş döndüyse
            # hemen silmek yerine 1 kare (~120 ms) tolerans tanı; sahne/menü değiştiyse anında temizle!
            if (
                not force
                and self._active_translated_blocks
                and changed_ratio < 0.15
                and self._empty_ocr_streak == 0
            ):
                self._empty_ocr_streak += 1
                self.stats.capture_ms = t_cap
                self.stats.ocr_ms = t_ocr
                self.stats.translate_ms = 0.0
                self.stats.total_ms = (time.perf_counter() - t_start) * 1000.0
                self._emit_stats()
                return self._active_translated_blocks

            self._empty_ocr_streak = 0
            self._grace_block_ids.clear()
            self.stats.capture_ms = t_cap
            self.stats.ocr_ms = t_ocr
            self.stats.translate_ms = 0.0
            self.stats.total_ms = (time.perf_counter() - t_start) * 1000.0
            self.stats.active_blocks = 0
            self._active_translated_blocks = []
            if self._last_rendered_signature != ():
                self._last_rendered_signature = ()
                if self.on_blocks_updated is not None:
                    self.on_blocks_updated([])
            if used_fallback_hide:
                self._sync_baseline_next = True
            self._emit_stats()
            return []

        self._empty_ocr_streak = 0

        # 6. Konum + benzerlik kilidi: aynı yerdeki 1-2 harf OCR titreşimli yazıları sabit tut
        t2 = time.perf_counter()
        translated_blocks: List[Optional[TranslatedBlock]] = [None] * len(blocks)
        to_translate_indices: List[int] = []
        to_translate_texts: List[str] = []
        sticky_hits = 0
        matched_prev_ids: set[int] = set()

        for idx, blk in enumerate(blocks):
            sticky = self._find_sticky_match(blk)
            if sticky is not None:
                sticky_hits += 1
                matched_prev_ids.add(id(sticky))
                translated_blocks[idx] = TranslatedBlock(
                    original_text=sticky.original_text,
                    translated_text=sticky.translated_text,
                    bbox=sticky.bbox if blk.bbox.iou(sticky.bbox) >= 0.65 else blk.bbox,
                    line_height=sticky.line_height,
                    bg_color=blk.bg_color,
                    is_light_bg=blk.is_light_bg,
                    fg_color=sticky.fg_color or blk.fg_color,
                    from_cache=True,
                    provider="Sabit Kilit (0 ms)",
                )
            else:
                to_translate_indices.append(idx)
                to_translate_texts.append(blk.text)

        # Bir menü/pencere kapandıysa ve yeni metinler ağ çevirisi bekliyorsa,
        # ekrandan kaybolan eski kutuları çeviri bitmesini beklemeden hemen düşür (kalanlar sabit kalır!)
        if to_translate_texts and len(self._active_translated_blocks) > sticky_hits:
            surviving = [tb for tb in translated_blocks if tb is not None]
            if self.on_blocks_updated is not None:
                self.on_blocks_updated(surviving)

        chars_sent = 0
        cache_hits = sticky_hits
        cache_misses = 0
        provider_used = "Sabit Kilit (0 ms)"
        provider_status = "Ekrandaki çeviriler sabit"
        last_error = ""

        if to_translate_texts:
            batch_res = self.translator.translate_batch(to_translate_texts)
            chars_sent = batch_res.chars_sent
            cache_hits += batch_res.cache_hits
            cache_misses = batch_res.cache_misses
            provider_used = batch_res.provider_used
            provider_status = batch_res.status_message
            last_error = batch_res.error

            for idx, tr_text, cached_flag in zip(
                to_translate_indices, batch_res.translations, batch_res.from_cache_flags
            ):
                blk = blocks[idx]
                translated_blocks[idx] = TranslatedBlock(
                    original_text=blk.text,
                    translated_text=tr_text,
                    bbox=blk.bbox,
                    line_height=blk.line_height,
                    bg_color=blk.bg_color,
                    is_light_bg=blk.is_light_bg,
                    fg_color=blk.fg_color,
                    from_cache=cached_flag,
                    provider=batch_res.provider_used,
                )

        t_trans = (time.perf_counter() - t2) * 1000.0
        final_blocks: List[TranslatedBlock] = [tb for tb in translated_blocks if tb is not None]

        # Hafif arka plan hareketliliğinde (changed_ratio < 0.25) tek karelik OCR kaçırmalarında
        # aynı paneldeki diğer bloklar duruyorsa kayıp bloğu 1 kare koru (menü kapanınca anında silinir)
        next_grace_ids: set[int] = set()
        if not force and changed_ratio < 0.25 and sticky_hits > 0:
            for prev in self._active_translated_blocks:
                pid = id(prev)
                if pid in matched_prev_ids or pid in self._grace_block_ids:
                    continue
                if any(prev.bbox.iou(cur.bbox) >= 0.2 for cur in final_blocks):
                    continue
                final_blocks.append(prev)
                next_grace_ids.add(pid)

        self._grace_block_ids = next_grace_ids
        self._active_translated_blocks = final_blocks

        # İstatistikleri güncelle
        self.stats.capture_ms = t_cap
        self.stats.ocr_ms = t_ocr
        self.stats.translate_ms = t_trans
        self.stats.total_ms = (time.perf_counter() - t_start) * 1000.0
        self.stats.active_blocks = len(final_blocks)
        self.stats.cache_hits += cache_hits
        self.stats.cache_misses += cache_misses
        self.stats.session_chars_sent += chars_sent
        self.stats.active_provider = provider_used
        self.stats.provider_status = provider_status
        self.stats.last_error = last_error

        # Aynı içerik + benzer konumdaysa gereksiz yeniden çizimi atla
        sig = tuple(
            (
                tb.translated_text,
                tb.bbox.x // 6,
                tb.bbox.y // 6,
                tb.bbox.w // 8,
                tb.bbox.h // 8,
            )
            for tb in final_blocks
        )
        if sig != self._last_rendered_signature or force:
            self._last_rendered_signature = sig
            if not self.stats.capture_excluded and self.set_overlay_temp_hidden is not None:
                self._sync_baseline_next = True
            if self.on_blocks_updated is not None:
                self.on_blocks_updated(final_blocks)
        elif used_fallback_hide:
            self._sync_baseline_next = True

        self._emit_stats()
        return final_blocks

    def _run_loop(self) -> None:
        logger.info("Gerçek zamanlı çeviri döngüsü başlatıldı.")
        try:
            try:
                self._ensure_backends()
                self._emit_stats()
            except Exception as exc:
                logger.exception("Motorlar başlatılamadı: %s", exc)
                self.stats.last_error = str(exc)
                self._emit_stats()
                return

            while not self._stop_event.is_set():
                loop_start = time.perf_counter()
                force = self._force_scan_event.is_set()
                if force:
                    self._force_scan_event.clear()

                try:
                    self.process_single_frame(force=force)
                except Exception as exc:
                    logger.exception("Kare işleme hatası: %s", exc)
                    self.stats.last_error = str(exc)
                    self._emit_stats()

                if self._stop_event.is_set():
                    break
                elapsed_ms = (time.perf_counter() - loop_start) * 1000.0
                sleep_sec = max(0.015, (self.config.scan_interval_ms - elapsed_ms) / 1000.0)
                self._force_scan_event.wait(timeout=sleep_sec)
        finally:
            # Windows'ta mss GDI kaynakları thread-local olduğundan durdurulurken bu thread'de kapat;
            # tekrar Başlat (F8) yapıldığında yeni thread kendi temiz yakalayıcısını oluşturur.
            if self._owns_capturer and self.capturer is not None:
                try:
                    self.capturer.close()
                except Exception:
                    pass
                self.capturer = None
            logger.info("Gerçek zamanlı çeviri döngüsü durduruldu.")

    def _emit_stats(self) -> None:
        if self.on_stats_updated is not None:
            self.on_stats_updated(self.stats)

    def shutdown(self) -> None:
        self.stop(clear_overlay=True)
        if self.capturer is not None:
            self.capturer.close()
        self.translator.close()
