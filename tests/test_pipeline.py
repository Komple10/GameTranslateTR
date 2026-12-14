"""Metin birleştirici, kare değişim algılama, DeepL/yedek çeviri ve uçtan uca iş hattı testleri."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import List, Optional

from PIL import Image, ImageDraw

from src.cache import TranslationCache
from src.capture import sample_background_color
from src.config import AppConfig
from src.diff import FrameDiffDetector, StationaryTextFilter, TextStabilityTracker
from src.glossary import GameGlossary
from src.models import BBox, OCRLine, TextBlock
from src.ocr import BaseOCREngine
from src.pipeline import RealTimeTranslationPipeline
from src.text_merger import is_translatable_text, merge_ocr_lines
from src.translator import (
    DeepLProvider,
    FreeFallbackProvider,
    QuotaExceededError,
    TranslationService,
    get_deepl_base_url,
)


class TestTextMergerAndFilters(unittest.TestCase):
    def test_hud_and_turkish_filters(self) -> None:
        self.assertFalse(is_translatable_text("60 FPS"))
        self.assertFalse(is_translatable_text("120/120"))
        self.assertFalse(is_translatable_text("14:35"))
        self.assertFalse(is_translatable_text("E"))
        self.assertFalse(is_translatable_text("Görevler güncellendi, ışığa doğru yürüyün"))
        self.assertTrue(is_translatable_text("Press E to open the door"))
        self.assertTrue(is_translatable_text("Inventory"))

    def test_merge_multiline_subtitle_and_same_line(self) -> None:
        lines = [
            # Aynı satırda iki parça
            OCRLine("The ancient", BBox(400, 880, 140, 28), 0.95),
            OCRLine("gate opens", BBox(550, 882, 130, 28), 0.92),
            # Hemen altındaki ikinci alt yazı satırı
            OCRLine("before your eyes.", BBox(440, 916, 200, 28), 0.94),
            # Ayrı bir HUD FPS sayacı (elenmeli)
            OCRLine("144 FPS", BBox(20, 20, 80, 22), 0.99),
            # Ayrı bir menü öğesi
            OCRLine("Inventory", BBox(50, 120, 120, 26), 0.97),
        ]

        blocks = merge_ocr_lines(lines, merge_paragraphs=True, filter_hud_numbers=True)
        texts = [b.text for b in blocks]
        self.assertEqual(len(blocks), 2)
        self.assertIn("The ancient gate opens before your eyes.", texts)
        self.assertIn("Inventory", texts)

    def test_merge_rpg_serif_paragraphs_and_preserve_headings_and_stats(self) -> None:
        # Gerçek RPG eşya açıklaması ölçümleri: başlık + 2 satırlı paragraf + 5 satırlı paragraf ('rain.' dahil)
        tooltip_lines = [
            OCRLine("Plate Mail", BBox(40, 15, 145, 26), 0.95),
            OCRLine("Plate-reinforced chainmail", BBox(56, 71, 310, 21), 0.95),
            OCRLine("of a low-ranking knight.", BBox(56, 107, 280, 22), 0.94),
            OCRLine("Smartly draped with a wool", BBox(56, 179, 318, 21), 0.94),
            OCRLine("cape which indicates a", BBox(56, 219, 250, 17), 0.93),
            OCRLine("noble rank and provides", BBox(56, 251, 278, 21), 0.94),
            OCRLine("protection from wind and", BBox(56, 291, 290, 17), 0.93),
            OCRLine("rain.", BBox(56, 331, 52, 13), 0.92),
        ]
        blocks = merge_ocr_lines(tooltip_lines, merge_paragraphs=True)
        texts = [b.text for b in blocks]
        self.assertEqual(
            texts,
            [
                "Plate Mail",
                "Plate-reinforced chainmail of a low-ranking knight.",
                "Smartly draped with a wool cape which indicates a noble rank and provides protection from wind and rain.",
            ],
        )

        # Karakter istatistik satırları (hem 'Level: 46' hem de sayı ayrı sütunda olan 'Level:'/'Strength:') ayrı kalmalı!
        stat_lines = [
            OCRLine("Level: 46", BBox(60, 100, 120, 20), 0.96),
            OCRLine("Strength: 18", BBox(60, 130, 140, 20), 0.96),
            OCRLine("Dexterity: 14", BBox(60, 160, 140, 20), 0.95),
        ]
        stat_blocks = merge_ocr_lines(stat_lines, merge_paragraphs=True)
        self.assertEqual([b.text for b in stat_blocks], ["Level: 46", "Strength: 18", "Dexterity: 14"])

        colon_stat_column = [
            OCRLine("New Player", BBox(40, 200, 120, 22), 0.95),
            OCRLine("Level:", BBox(40, 232, 70, 22), 0.96),
            OCRLine("Strength:", BBox(40, 264, 100, 22), 0.96),
            OCRLine("Endurance:", BBox(40, 296, 115, 22), 0.96),
            OCRLine("Dexterity:", BBox(40, 328, 105, 22), 0.96),
            OCRLine("Willpower:", BBox(40, 360, 110, 22), 0.96),
            OCRLine("Magic:", BBox(40, 392, 75, 22), 0.96),
            OCRLine("Wisdom:", BBox(40, 424, 95, 22), 0.96),
        ]
        colon_blocks = merge_ocr_lines(colon_stat_column, merge_paragraphs=True)
        self.assertEqual(
            [b.text for b in colon_blocks],
            [
                "New Player",
                "Level:",
                "Strength:",
                "Endurance:",
                "Dexterity:",
                "Willpower:",
                "Magic:",
                "Wisdom:",
            ],
        )

    def test_japanese_filtering_merging_and_fuzzy_match(self) -> None:
        from src.cache import fuzzy_text_similarity
        from src.ocr import clean_cjk_ocr_spaces, resolve_winrt_lang_tag
        from src.translator import build_llm_translation_prompt

        # 1. WinRT dil etiketi ve CJK boşluk temizleme
        self.assertEqual(resolve_winrt_lang_tag("JA"), "ja-JP")
        self.assertEqual(clean_cjk_ocr_spaces("勇 者 よ 、 剣 を 取 れ ！"), "勇者よ、剣を取れ！")
        self.assertEqual(clean_cjk_ocr_spaces("New Game"), "New Game")

        # 2. Japonca Unicode benzerlik (Sabit Kilit ve L1 önbellek için kritik!)
        self.assertGreaterEqual(
            fuzzy_text_similarity("勇者よ、剣を取れ！", "勇者よ、剣を取れ"), 0.95
        )

        # 3. Tek karakterli Kanji ('剣' = Kılıç) ve JRPG İngilizce menüsü geçmeli; FPS elenmeli
        self.assertTrue(is_translatable_text("剣", source_lang="JA"))
        self.assertTrue(is_translatable_text("SAVE", source_lang="JA"))
        self.assertFalse(is_translatable_text("60 FPS", source_lang="JA"))

        # 4. Japonca 2 satırlı diyalog boşluksuz tek cümle olmalı; '：' istatistikleri ve kısa menüler ayrı kalmalı
        ja_lines = [
            OCRLine("勇者よ、この剣を", BBox(200, 600, 260, 26), 0.95),
            OCRLine("受け取るのだ。", BBox(200, 640, 210, 26), 0.95),
            OCRLine("レベル：", BBox(40, 100, 100, 22), 0.96),
            OCRLine("攻撃力：", BBox(40, 134, 100, 22), 0.96),
            OCRLine("防御力：", BBox(40, 168, 100, 22), 0.96),
            OCRLine("セーブ", BBox(40, 300, 80, 22), 0.95),
            OCRLine("ロード", BBox(40, 336, 80, 22), 0.95),
        ]
        ja_blocks = merge_ocr_lines(ja_lines, merge_paragraphs=True, source_lang="JA")
        ja_texts = [b.text for b in ja_blocks]
        self.assertIn("勇者よ、この剣を受け取るのだ。", ja_texts)
        self.assertIn("レベル：", ja_texts)
        self.assertIn("攻撃力：", ja_texts)
        self.assertIn("防御力：", ja_texts)
        self.assertIn("セーブ", ja_texts)
        self.assertIn("ロード", ja_texts)

        # 5. LLM promptu Japonca->Türkçe örneği içermeli
        prompt = build_llm_translation_prompt("JA", "TR")
        self.assertIn("Japanese", prompt)
        self.assertIn("Turkish", prompt)
        self.assertIn("勇者よ", prompt)

    def test_diablo_tooltip_color_sampling_and_arpg_list_splitting(self) -> None:
        from src.capture import sample_text_color

        # 1. Koyu Diablo zemininden yeşil, mavi ve altın harf renklerini doğru örneklemeli
        img = Image.new("RGB", (300, 120), (14, 16, 20))
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 16, 120, 26], fill=(40, 235, 50))    # Set yeşili
        draw.rectangle([20, 50, 120, 60], fill=(110, 130, 250))  # Magic mavisi
        draw.rectangle([20, 84, 120, 94], fill=(220, 185, 110))  # Lore altını

        c_green = sample_text_color(img, BBox(16, 12, 110, 18))
        c_blue = sample_text_color(img, BBox(16, 46, 110, 18))
        c_gold = sample_text_color(img, BBox(16, 80, 110, 18))
        self.assertGreater(c_green[1], c_green[0] + 100)
        self.assertGreater(c_blue[2], c_blue[0] + 80)
        self.assertGreater(c_gold[0], c_gold[2] + 60)

        # 2. Diablo 3 eşya kartı: farklı renkler, +affix'ler, set parçaları ve (2) Set ayrı kalmalı;
        # aynı renkteki çok satırlı set bonusu açıklaması ise tek cümle olarak birleşmeli!
        WHITE = (238, 238, 238)
        BLUE = (115, 135, 250)
        GREEN = (45, 235, 55)
        GRAY = (155, 155, 155)
        GOLD = (218, 182, 112)

        d3_lines = [
            OCRLine("Primary", BBox(40, 100, 80, 18), 0.96, fg_color=WHITE),
            OCRLine("+817 Strength", BBox(56, 124, 140, 18), 0.96, fg_color=BLUE),
            OCRLine("+640 Vitality", BBox(56, 148, 130, 18), 0.96, fg_color=BLUE),
            OCRLine("Secondary", BBox(40, 184, 95, 18), 0.96, fg_color=WHITE),
            OCRLine("The Legacy of Raekor", BBox(40, 220, 190, 18), 0.96, fg_color=GREEN),
            OCRLine("Raekor's Wraps (Hands)", BBox(56, 244, 210, 18), 0.95, fg_color=WHITE),
            OCRLine("Raekor's Breeches (Legs)", BBox(56, 268, 220, 18), 0.95, fg_color=WHITE),
            OCRLine("(2) Set:", BBox(40, 298, 70, 18), 0.96, fg_color=GREEN),
            OCRLine("Furious Charge refunds a charge if it hits only 1", BBox(62, 322, 320, 18), 0.95, fg_color=GREEN),
            OCRLine("enemy.", BBox(62, 346, 65, 14), 0.94, fg_color=GREEN),
            OCRLine("(6) Set:", BBox(40, 376, 70, 18), 0.95, fg_color=GRAY),
            OCRLine("Hitting enemies with Furious Charge increases", BBox(62, 400, 310, 18), 0.95, fg_color=GRAY),
            OCRLine("damage by 2500%.", BBox(62, 424, 150, 18), 0.95, fg_color=GRAY),
            OCRLine("Originally part of Joritz the Mighty's armor,", BBox(40, 460, 310, 18), 0.95, fg_color=GOLD),
            OCRLine("worn into battle for the rest of her life.", BBox(40, 484, 290, 18), 0.95, fg_color=GOLD),
        ]
        blocks = merge_ocr_lines(d3_lines, merge_paragraphs=True)
        texts = [b.text for b in blocks]
        self.assertEqual(
            texts,
            [
                "Primary",
                "+817 Strength",
                "+640 Vitality",
                "Secondary",
                "The Legacy of Raekor",
                "Raekor's Wraps (Hands)",
                "Raekor's Breeches (Legs)",
                "(2) Set:",
                "Furious Charge refunds a charge if it hits only 1 enemy.",
                "(6) Set:",
                "Hitting enemies with Furious Charge increases damage by 2500%.",
                "Originally part of Joritz the Mighty's armor, worn into battle for the rest of her life.",
            ],
        )
        # Orijinal renkler her blokta korunmalı
        by_text = {b.text: b.fg_color for b in blocks}
        self.assertEqual(by_text["+817 Strength"], BLUE)
        self.assertEqual(by_text["The Legacy of Raekor"], GREEN)
        self.assertEqual(by_text["Furious Charge refunds a charge if it hits only 1 enemy."], GREEN)
        self.assertEqual(by_text["Hitting enemies with Furious Charge increases damage by 2500%."], GRAY)
        self.assertEqual(
            by_text["Originally part of Joritz the Mighty's armor, worn into battle for the rest of her life."],
            GOLD,
        )


class TestFrameDiffAndStability(unittest.TestCase):
    def test_frame_diff_skips_identical_and_detects_change(self) -> None:
        det = FrameDiffDetector(pixel_threshold=6.0, changed_ratio_threshold=0.005)
        img1 = Image.new("RGB", (640, 360), (20, 20, 25))
        changed1, _ = det.has_changed(img1)
        self.assertTrue(changed1)

        # Aynı kare -> atlanmalı
        changed2, _ = det.has_changed(img1.copy())
        self.assertFalse(changed2)

        # Belirgin yeni bir kutu çiz -> değişiklik algılanmalı
        img2 = img1.copy()
        draw = ImageDraw.Draw(img2)
        draw.rectangle([100, 260, 540, 330], fill=(240, 240, 240))
        changed3, _ = det.has_changed(img2)
        self.assertTrue(changed3)

    def test_typewriter_stability_tracker(self) -> None:
        tracker = TextStabilityTracker(debounce_ms=150)
        b1 = TextBlock("Hel", BBox(100, 800, 50, 24), 24)
        b2 = TextBlock("Hello world", BBox(100, 800, 140, 24), 24)

        self.assertEqual(tracker.filter_ready([b1], now=1.00), [])
        self.assertEqual(tracker.filter_ready([b2], now=1.05), [])
        self.assertEqual(tracker.filter_ready([b2], now=1.15), [])
        ready = tracker.filter_ready([b2], now=1.25)
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0].text, "Hello world")


class _FakeDeepL(DeepLProvider):
    def __init__(self, fail_quota: bool = False) -> None:
        self.api_key = "fake-key:fx"
        self.base_url = get_deepl_base_url(self.api_key)
        self.fail_quota = fail_quota
        self.calls: List[List[str]] = []

    def translate_batch(
        self,
        texts: List[str],
        source_lang: str = "EN",
        target_lang: str = "TR",
        formality: str = "default",
        use_xml_tags: bool = False,
    ) -> List[str]:
        self.calls.append(list(texts))
        if self.fail_quota:
            raise QuotaExceededError("Quota exceeded")
        return [f"DEEPL_TR({t})" for t in texts]

    def close(self) -> None:
        pass


class _FakeFree(FreeFallbackProvider):
    def __init__(self) -> None:
        self.calls: List[List[str]] = []

    def translate_batch(
        self, texts: List[str], source_lang: str = "EN", target_lang: str = "TR"
    ) -> List[str]:
        self.calls.append(list(texts))
        return [f"FREE_TR({t})" for t in texts]

    def close(self) -> None:
        pass


class _FakeCapturer:
    backend_name = "mock-dxcam"

    def __init__(self, frames: List[Image.Image]) -> None:
        self._frames = frames
        self._idx = 0

    def grab(self) -> Optional[Image.Image]:
        img = self._frames[min(self._idx, len(self._frames) - 1)]
        self._idx += 1
        return img

    def switch_monitor(self, monitor_index: int) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeOCR(BaseOCREngine):
    name = "MockOCR"

    def __init__(self, outputs: List[List[OCRLine]]) -> None:
        self._outputs = outputs
        self.calls = 0

    def recognize(
        self, image: Image.Image, min_confidence: float = 0.5, max_width: int = 1280
    ) -> List[OCRLine]:
        out = self._outputs[min(self.calls, len(self._outputs) - 1)]
        self.calls += 1
        return out


class TestTranslatorAndPipeline(unittest.TestCase):
    def test_deepl_url_detection(self) -> None:
        self.assertEqual(
            get_deepl_base_url("abc-123:fx"), "https://api-free.deepl.com/v2"
        )
        self.assertEqual(
            get_deepl_base_url("abc-123-pro"), "https://api.deepl.com/v2"
        )

    def test_quota_exceeded_auto_switches_to_free_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(deepl_api_key="fake-key:fx", enable_free_fallback=True)
            cache = TranslationCache(Path(tmp) / "c.db")
            glossary = GameGlossary(
                protected_terms=["Geralt"],
                custom_translations={"Inventory": "Envanter"},
            )
            fake_deepl = _FakeDeepL(fail_quota=True)
            fake_free = _FakeFree()

            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=fake_deepl, free_provider=fake_free
            )

            # İlk istek: Inventory sözlükten 0 ms, diğeri DeepL 456 -> Ücretsiz Yedek
            res1 = svc.translate_batch(["Inventory", "Follow Geralt now"])
            self.assertEqual(res1.translations[0], "Envanter")
            self.assertTrue(res1.from_cache_flags[0])
            self.assertIn("Geralt", res1.translations[1])
            self.assertTrue(res1.translations[1].startswith("FREE_TR("))
            self.assertEqual(res1.provider_used, "Ücretsiz Yedek")
            self.assertEqual(len(fake_deepl.calls), 1)
            self.assertEqual(len(fake_free.calls), 1)

            # İkinci istek aynı metin -> tamamen önbellekten (0 API çağrısı)
            res2 = svc.translate_batch(["Follow Geralt now"])
            self.assertTrue(res2.from_cache_flags[0])
            self.assertEqual(len(fake_free.calls), 1)
            cache.close()

    def test_end_to_end_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                deepl_api_key="fake-key:fx",
                adaptive_background=True,
                stability_debounce_ms=0,
                ignore_moving_texts=False,
            )
            cache = TranslationCache(Path(tmp) / "p.db")
            glossary = GameGlossary(
                protected_terms=["Mana"],
                custom_translations={"Settings": "Ayarlar"},
            )
            fake_deepl = _FakeDeepL(fail_quota=False)
            fake_free = _FakeFree()
            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=fake_deepl, free_provider=fake_free
            )

            frame1 = Image.new("RGB", (640, 360), (20, 24, 32))
            frame2 = frame1.copy()  # Aynı kare -> atlanmalı
            frame3 = Image.new("RGB", (640, 360), (235, 235, 240))  # Açık tema yeni sahne

            capturer = _FakeCapturer([frame1, frame2, frame3])
            ocr = _FakeOCR(
                [
                    [
                        OCRLine("Settings", BBox(40, 40, 90, 24), 0.99),
                        OCRLine("Restore your Mana", BBox(120, 280, 220, 26), 0.96),
                    ],
                    [
                        OCRLine("Settings", BBox(40, 40, 90, 24), 0.99),
                        OCRLine("Restore your Mana", BBox(120, 280, 220, 26), 0.96),
                        OCRLine("A new quest begins", BBox(120, 312, 220, 26), 0.95),
                    ],
                ]
            )

            emitted = []
            pipeline = RealTimeTranslationPipeline(
                config=cfg,
                translator=svc,
                capturer=capturer,
                ocr_engine=ocr,
                on_blocks_updated=lambda blks: emitted.append(blks),
            )

            # 1. Kare: OCR çalışır, Settings sözlükten, Mana DeepL'den çevrilir
            r1 = pipeline.process_single_frame()
            self.assertIsNotNone(r1)
            assert r1 is not None
            self.assertEqual(len(r1), 2)
            self.assertEqual(r1[0].translated_text, "Ayarlar")
            self.assertFalse(r1[0].is_light_bg)
            self.assertIn("Mana", r1[1].translated_text)
            self.assertEqual(len(fake_deepl.calls), 1)
            self.assertEqual(ocr.calls, 1)

            # 2. Kare (aynı): FrameDiff atlamalı -> OCR ve DeepL çağrılmamalı!
            r2 = pipeline.process_single_frame()
            self.assertIsNone(r2)
            self.assertEqual(ocr.calls, 1)
            self.assertEqual(len(fake_deepl.calls), 1)
            self.assertEqual(pipeline.stats.frames_skipped_unchanged, 1)

            # 3. Kare (açık arka plan + yeni alt yazı): Eski metinler önbellekten,
            # yalnızca yeni cümle DeepL'e gitmeli ve açık arka plan algılanmalı!
            r3 = pipeline.process_single_frame()
            self.assertIsNotNone(r3)
            assert r3 is not None
            self.assertEqual(len(r3), 2)  # Alt yazı 2 satırı tek blokta birleşti
            self.assertTrue(r3[0].is_light_bg)
            self.assertEqual(len(fake_deepl.calls), 2)

            # sample_background_color doğrulaması
            bg, is_light = sample_background_color(frame3, BBox(100, 100, 80, 30))
            self.assertTrue(is_light)
            self.assertGreater(bg[0], 200)

            cache.close()

    def test_fallback_hide_and_baseline_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                deepl_api_key="fake-key:fx",
                stability_debounce_ms=0,
                ignore_moving_texts=False,
            )
            cache = TranslationCache(Path(tmp) / "fb.db")
            glossary = GameGlossary(custom_translations={"Play": "Oyna"})
            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=_FakeDeepL(), free_provider=_FakeFree()
            )

            f_initial = Image.new("RGB", (640, 360), (15, 15, 20))
            f_with_overlay = f_initial.copy()
            ImageDraw.Draw(f_with_overlay).rectangle([26, 26, 114, 58], fill=(240, 240, 245))
            f_new_scene = Image.new("RGB", (640, 360), (180, 180, 190))

            hide_events: List[bool] = []
            capturer = _FakeCapturer([f_initial, f_with_overlay, f_with_overlay, f_new_scene, f_new_scene])
            ocr = _FakeOCR([[OCRLine("Play", BBox(30, 30, 80, 24), 0.99)]])

            pipeline = RealTimeTranslationPipeline(
                config=cfg,
                translator=svc,
                capturer=capturer,
                ocr_engine=ocr,
                on_blocks_updated=lambda _: None,
                set_overlay_temp_hidden=lambda h: hide_events.append(h),
            )
            pipeline.set_capture_excluded(False)

            # 1. Kare: ilk çeviri çizilir ve _sync_baseline_next aktif olur
            res1 = pipeline.process_single_frame()
            self.assertIsNotNone(res1)
            self.assertEqual(hide_events, [])

            # 2. Kare: katmanlı görüntü yeni taban olarak kaydedilir, OCR çalışmaz
            res2 = pipeline.process_single_frame()
            self.assertIsNone(res2)
            self.assertEqual(ocr.calls, 1)

            # 3. Kare: aynı katmanlı görüntü -> tamamen atlanır (0 titreme)
            res3 = pipeline.process_single_frame()
            self.assertIsNone(res3)
            self.assertEqual(ocr.calls, 1)
            self.assertEqual(hide_events, [])

            # 4. Kare: yeni sahne -> anlık gizle(True) -> temiz yakala -> göster(False)
            res4 = pipeline.process_single_frame()
            self.assertIsNotNone(res4)
            self.assertEqual(hide_events, [True, False])
            self.assertEqual(ocr.calls, 2)
            cache.close()

    def test_sticky_lock_prevents_retranslation_on_ocr_jitter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                deepl_api_key="fake-key:fx",
                stability_debounce_ms=0,
                ignore_moving_texts=False,
            )
            cache = TranslationCache(Path(tmp) / "sticky.db")
            glossary = GameGlossary()
            fake_deepl = _FakeDeepL()
            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=fake_deepl, free_provider=_FakeFree()
            )

            f1 = Image.new("RGB", (640, 360), (40, 50, 20))
            f2 = Image.new("RGB", (640, 360), (80, 90, 30))  # Hareketli arka plan

            capturer = _FakeCapturer([f1, f2])
            ocr = _FakeOCR(
                [
                    [
                        OCRLine("[Lv. 46] Waiting for the Nex...", BBox(400, 100, 220, 22), 0.95),
                        OCRLine("- Achieve Level 46", BBox(400, 145, 160, 20), 0.92),
                    ],
                    [
                        # Arka plan hareket ettiği için OCR 1-2 karakter farklı okuyor
                        OCRLine("[lv.46]Waiting for the Nex...", BBox(402, 101, 218, 22), 0.91),
                        OCRLine("-1 Achieve Level 46", BBox(398, 146, 165, 20), 0.89),
                    ],
                ]
            )

            pipeline = RealTimeTranslationPipeline(
                config=cfg,
                translator=svc,
                capturer=capturer,
                ocr_engine=ocr,
                on_blocks_updated=lambda _: None,
            )
            pipeline.set_capture_excluded(True)

            r1 = pipeline.process_single_frame()
            self.assertIsNotNone(r1)
            assert r1 is not None
            self.assertEqual(len(fake_deepl.calls), 1)
            first_texts = [b.translated_text for b in r1]

            # 2. Kare: 1-2 harf OCR titreşimi olmasına rağmen aynı çeviri sabit kalmalı,
            # DeepL'e yeni istek GİTMEMELİ!
            r2 = pipeline.process_single_frame()
            self.assertIsNotNone(r2)
            assert r2 is not None
            self.assertEqual([b.translated_text for b in r2], first_texts)
            self.assertEqual(len(fake_deepl.calls), 1)
            cache.close()

    def test_menu_close_clears_overlay_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                deepl_api_key="fake-key:fx",
                stability_debounce_ms=0,
                ignore_moving_texts=False,
            )
            cache = TranslationCache(Path(tmp) / "mc.db")
            glossary = GameGlossary(custom_translations={"Inventory": "Envanter"})
            events: List[str] = []

            class _TrackingDeepL(_FakeDeepL):
                def translate_batch(self, texts, **kwargs):
                    events.append("deepl")
                    return super().translate_batch(texts, **kwargs)

            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=_TrackingDeepL(), free_provider=_FakeFree()
            )

            f_menu = Image.new("RGB", (640, 360), (15, 15, 20))
            f_grass_1 = Image.new("RGB", (640, 360), (110, 130, 45))  # Menü kapandı, çimen göründü
            f_grass_2 = Image.new("RGB", (640, 360), (150, 170, 75))  # 3B hareketli çimen (HUD sabit)

            class _TrackingOCR(BaseOCREngine):
                name = "TrackOCR"

                def __init__(self) -> None:
                    self.n = 0

                def recognize(self, image, min_confidence=0.5, max_width=1280):
                    events.append("ocr")
                    self.n += 1
                    if self.n == 1:
                        return [
                            OCRLine("Inventory", BBox(40, 40, 100, 24), 0.99),
                            OCRLine("Quest Tracker", BBox(480, 100, 120, 22), 0.96),
                        ]
                    if self.n == 2:
                        # Menü kapandı (Inventory gitti), yeni bir HUD yazısı çıktı ama Quest Tracker kaldı
                        return [
                            OCRLine("Quest Tracker", BBox(480, 100, 120, 22), 0.96),
                            OCRLine("Silent Hill", BBox(480, 30, 100, 22), 0.96),
                        ]
                    # 3B çimen hareket ederken mevcut HUD aynı kalır
                    return [
                        OCRLine("Quest Tracker", BBox(480, 100, 120, 22), 0.96),
                        OCRLine("Silent Hill", BBox(480, 30, 100, 22), 0.96),
                    ]

            capturer = _FakeCapturer([f_menu, f_grass_1, f_grass_1, f_grass_2, f_grass_2])
            pipeline = RealTimeTranslationPipeline(
                config=cfg,
                translator=svc,
                capturer=capturer,
                ocr_engine=_TrackingOCR(),
                on_blocks_updated=lambda blks: events.append(f"emit:{len(blks)}"),
                set_overlay_temp_hidden=lambda _: None,
            )
            pipeline.set_capture_excluded(False)

            # 1. Kare: menü + HUD açılır
            pipeline.process_single_frame()
            events.clear()

            # 2. Kare: menü kapandı -> OCR biter bitmez, DeepL'i BEKLEMEDEN eski menü kutusu düşmeli
            # (emit:1 -> deepl -> emit:2) ve ASLA emit:0 ile tüm ekranı boşaltmamalı!
            pipeline.process_single_frame()
            self.assertEqual(events, ["ocr", "emit:1", "deepl", "emit:2"])

            # 3. Kare: 3B çimen hareket etse bile aktif HUD kutuları ASLA kaybolmamalı!
            events.clear()
            pipeline.process_single_frame()
            self.assertNotIn("emit:0", events)
            cache.close()

    def test_stationary_filter_blocks_wandering_mobs_and_guild_tags(self) -> None:
        # 1. Lonca etiketi <Abaddon> filtrelenmeli
        lines = [
            OCRLine("<Abaddon>", BBox(300, 120, 90, 20), 0.95),
            OCRLine("Inventory", BBox(40, 40, 100, 22), 0.98),
        ]
        blocks = merge_ocr_lines(lines, ignore_guild_tags=True)
        self.assertEqual([b.text for b in blocks], ["Inventory"])

        # 2. Gezinen mob her karede >12px hareket eder -> HİÇ onaylanmaz; sabit görev onaylanır!
        filt = StationaryTextFilter(hold_ms=350, max_drift_px=12.0)
        quest = TextBlock("Reach Level 46", BBox(500, 100, 120, 22), 22)

        r1 = filt.filter_blocks(
            [TextBlock("Wild Wolf", BBox(200, 200, 80, 20), 20), quest], now=1.00
        )
        self.assertEqual(r1, [])

        r2 = filt.filter_blocks(
            [TextBlock("Wild Wolf", BBox(222, 203, 80, 20), 20), quest], now=1.18
        )
        self.assertEqual(r2, [])

        r3 = filt.filter_blocks(
            [TextBlock("Wild Wolf", BBox(246, 199, 80, 20), 20), quest], now=1.38
        )
        # Sabit duran görev 0.38s > 0.35s ile onaylandı; gezinen Wild Wolf HİÇ geçmedi!
        self.assertEqual([b.text for b in r3], ["Reach Level 46"])

        # 3. Sabit menü ekranında yeni OCR olmadan promote_on_static_screen çalışmalı
        filt2 = StationaryTextFilter(hold_ms=300)
        menu_item = TextBlock("Settings", BBox(40, 40, 90, 24), 24)
        self.assertEqual(filt2.filter_blocks([menu_item], now=2.00), [])
        self.assertTrue(filt2.has_pending)
        self.assertIsNone(filt2.promote_on_static_screen(now=2.15))
        promoted = filt2.promote_on_static_screen(now=2.35)
        self.assertIsNotNone(promoted)
        assert promoted is not None
        self.assertEqual([b.text for b in promoted], ["Settings"])
        self.assertFalse(filt2.has_pending)

        # 4. Uzun çok satırlı eşya açıklaması alt satır titreyip bbox.cy > 12px kaydığında ASLA düşmemeli!
        long_a = TextBlock(
            "Varangian Spatha An unembellished longsword of highly-refined crucible steel.",
            BBox(700, 200, 340, 260),
            24,
        )
        long_b = TextBlock(
            "Varangian Spatha An unembellished longsword of highly-refined crucible steel increasingly widespread",
            BBox(700, 200, 340, 296),  # alt satır eklendi -> cy +18px kaydı (>12px)!
            24,
        )
        r_long1 = filt.filter_blocks([long_a], now=3.00)
        self.assertEqual(len(r_long1), 1)
        r_long2 = filt.filter_blocks([long_b], now=3.15)
        self.assertEqual(len(r_long2), 1)
        r_long3 = filt.filter_blocks([long_a], now=3.30)
        self.assertEqual(len(r_long3), 1)

    def test_exclusion_zones_and_ignored_combat_popups(self) -> None:
        chat_zone = [{"name": "Sol Alt Sohbet", "x": 0, "y": 220, "w": 240, "h": 140}]
        ignored = ["Critical", "Miss", "Block"]

        # 1. Sohbet alanındaki piksel değişimi FrameDiff'i tetiklememeli
        det = FrameDiffDetector(pixel_threshold=6.0, changed_ratio_threshold=0.005)
        img1 = Image.new("RGB", (640, 360), (20, 20, 25))
        changed1, _ = det.has_changed(img1, exclusion_zones=chat_zone)
        self.assertTrue(changed1)

        img2 = img1.copy()
        draw = ImageDraw.Draw(img2)
        draw.rectangle([10, 240, 220, 340], fill=(250, 250, 250))  # Sadece sohbet bölgesi değişti
        changed2, _ = det.has_changed(img2, exclusion_zones=chat_zone)
        self.assertFalse(changed2)

        # 2. Sohbet bölgesi + Critical/Miss hasar yazıları elenmeli; Critical Hit Rate korunmalı
        lines = [
            OCRLine("LFG dungeon healer", BBox(20, 280, 180, 20), 0.95),      # sohbet bölgesi -> elenmeli
            OCRLine("Critical", BBox(320, 140, 70, 22), 0.96),               # combat popup -> elenmeli
            OCRLine("CRITICAL! 4,520", BBox(330, 170, 120, 22), 0.95),       # hasarlı popup -> elenmeli
            OCRLine("Miss", BBox(350, 110, 50, 20), 0.94),                   # combat popup -> elenmeli
            OCRLine("Critical Hit Rate +5%", BBox(400, 60, 180, 22), 0.97),  # eşya özelliği -> KALMALI!
        ]
        blocks = merge_ocr_lines(
            lines,
            exclusion_zones=chat_zone,
            ignored_texts=ignored,
        )
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "Critical Hit Rate +5%")

    def test_include_zone_cropped_ocr_and_diff_masking(self) -> None:
        sub_zone = [{"name": "Alt Yazı", "x": 120, "y": 240, "w": 400, "h": 100}]

        # 1. Yeşil alan DIŞINDAKİ 3B çimen/sohbet değişimi FrameDiff'i tetiklememeli!
        det = FrameDiffDetector(pixel_threshold=6.0, changed_ratio_threshold=0.01)
        img1 = Image.new("RGB", (640, 360), (20, 20, 25))
        c1, _ = det.has_changed(img1, include_zones=sub_zone)
        self.assertTrue(c1)

        img_outside = img1.copy()
        ImageDraw.Draw(img_outside).rectangle([0, 0, 640, 200], fill=(240, 240, 240))
        c2, _ = det.has_changed(img_outside, include_zones=sub_zone)
        self.assertFalse(c2)

        # Yeşil alan İÇİNDEKİ metin değişimi anında tetiklemeli
        img_inside = img_outside.copy()
        ImageDraw.Draw(img_inside).rectangle([160, 260, 480, 310], fill=(240, 240, 240))
        c3, _ = det.has_changed(img_inside, include_zones=sub_zone)
        self.assertTrue(c3)

        # 2. Pipeline yalnızca kırpılmış 400x100 görüntüyü OCR'a vermeli ve koordinatları +120, +240 kaydırmalı!
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                deepl_api_key="fake-key:fx",
                translation_mode="include",
                include_zones=sub_zone,
                ignore_moving_texts=False,
            )
            cache = TranslationCache(Path(tmp) / "inc.db")
            glossary = GameGlossary(custom_translations={"Continue": "Devam Et"})
            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=_FakeDeepL(), free_provider=_FakeFree()
            )

            seen_sizes = []

            class _CropCheckOCR(BaseOCREngine):
                name = "CropOCR"

                def recognize(self, image, min_confidence=0.5, max_width=1280):
                    seen_sizes.append(image.size)
                    return [OCRLine("Continue", BBox(15, 20, 90, 24), 0.99)]

            pipeline = RealTimeTranslationPipeline(
                config=cfg,
                translator=svc,
                capturer=_FakeCapturer([img1]),
                ocr_engine=_CropCheckOCR(),
                on_blocks_updated=lambda _: None,
            )
            res = pipeline.process_single_frame()
            self.assertIsNotNone(res)
            assert res is not None
            self.assertEqual(seen_sizes, [(400, 100)])
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0].translated_text, "Devam Et")
            # Kırpma içi (15, 20) + bölge ofseti (120, 240) = ekran koordinatı (135, 260)
            self.assertEqual(res[0].bbox.x, 135)
            self.assertEqual(res[0].bbox.y, 260)
            cache.close()

    def test_start_stop_restart_multiple_times(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                deepl_api_key="fake-key:fx",
                scan_interval_ms=40,
                ignore_moving_texts=False,
            )
            cache = TranslationCache(Path(tmp) / "restart.db")
            glossary = GameGlossary(custom_translations={"Play": "Oyna"})
            svc = TranslationService(
                cfg, cache, glossary, deepl_provider=_FakeDeepL(), free_provider=_FakeFree()
            )
            frame = Image.new("RGB", (320, 180), (20, 20, 25))
            got_blocks = threading.Event()
            seen_counts: List[int] = []

            def _on_blocks(blks) -> None:
                seen_counts.append(len(blks))
                if len(blks) > 0:
                    got_blocks.set()

            pipeline = RealTimeTranslationPipeline(
                config=cfg,
                translator=svc,
                capturer=_FakeCapturer([frame]),
                ocr_engine=_FakeOCR([[OCRLine("Play", BBox(20, 20, 60, 22), 0.99)]]),
                on_blocks_updated=_on_blocks,
            )

            # 3 kez üst üste Başlat -> Durdur döngüsü sorunsuz çalışmalı
            for _ in range(3):
                got_blocks.clear()
                pipeline.start()
                self.assertTrue(got_blocks.wait(timeout=2.0), "Yeniden başlatma sonrası çeviri gelmedi")
                pipeline.stop(clear_overlay=True)
                self.assertFalse(pipeline.is_running)

            self.assertGreaterEqual(seen_counts.count(1), 3)
            cache.close()

    def test_llm_parser_and_multi_engine_routing(self) -> None:
        from src.translator import (
            GeminiProvider,
            OpenAICompatibleProvider,
            parse_llm_batch_response,
        )

        # 1. LLM yanıt ayrıştırıcı: JSON dizisi, markdown çiti, <think> etiketi ve nesne sarmalama
        self.assertEqual(
            parse_llm_batch_response('["Envanter", "Yeni Oyun"]', 2),
            ["Envanter", "Yeni Oyun"],
        )
        self.assertEqual(
            parse_llm_batch_response('<think>hmm</think>\n```json\n["Zafer", "Yenilgi"]\n```', 2),
            ["Zafer", "Yenilgi"],
        )
        self.assertEqual(
            parse_llm_batch_response('{"translations": ["Harita", "Ayarlar"]}', 2),
            ["Harita", "Ayarlar"],
        )

        # 2. Gemini ve Yerel AI (Ollama) yönlendirme + sözlük koruma doğrulaması
        class _FakeGemini(GeminiProvider):
            def __init__(self) -> None:
                self.api_key = "fake-gemini"
                self.model = "gemini-2.5-flash"
                self._client = None

            def translate_batch(self, texts, source_lang="EN", target_lang="TR"):
                return [f"GEMINI({t})" for t in texts]

        class _FakeOllama(OpenAICompatibleProvider):
            def __init__(self) -> None:
                self.name = "Yerel AI"
                self.base_url = "http://127.0.0.1:11434/v1"
                self.api_key = ""
                self.model = "qwen2.5:3b"
                self.require_api_key = False
                self._client = None

            def translate_batch(self, texts, source_lang="EN", target_lang="TR"):
                return [f"LOCAL_AI({t})" for t in texts]

        with tempfile.TemporaryDirectory() as tmp:
            cache = TranslationCache(Path(tmp) / "me.db")
            glossary = GameGlossary(protected_terms=["Geralt"])

            cfg_gem = AppConfig(
                translation_engine="gemini",
                gemini_api_key="fake-gemini",
                gemini_model="gemini-2.5-flash",
                enable_cache=False,
            )
            svc = TranslationService(
                cfg_gem,
                cache,
                glossary,
                deepl_provider=_FakeDeepL(),
                gemini_provider=_FakeGemini(),
                local_provider=_FakeOllama(),
                free_provider=_FakeFree(),
            )
            r_gem = svc.translate_batch(["Follow Geralt"])
            self.assertIn("GEMINI(", r_gem.translations[0])
            self.assertIn("Geralt", r_gem.translations[0])
            self.assertIn("Gemini", r_gem.provider_used)

            # Yerel AI (Ollama) moduna geçiş (API anahtarı gerektirmez)
            cfg_loc = AppConfig(
                translation_engine="ollama",
                local_ai_base_url="http://127.0.0.1:11434/v1",
                local_ai_model="qwen2.5:3b",
                enable_cache=False,
            )
            svc.refresh_config(cfg_loc)
            r_loc = svc.translate_batch(["Follow Geralt"])
            self.assertIn("LOCAL_AI(", r_loc.translations[0])
            self.assertIn("Geralt", r_loc.translations[0])
            self.assertIn("Yerel AI", r_loc.provider_used)
            cache.close()


if __name__ == "__main__":
    unittest.main()
