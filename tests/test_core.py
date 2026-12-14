"""Config, Cache ve Glossary birim testleri."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.cache import TranslationCache, normalize_cache_key
from src.config import AppConfig
from src.glossary import GameGlossary


class TestConfig(unittest.TestCase):
    def test_save_load_and_sanitize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = AppConfig(
                deepl_api_key="test-key:fx",
                scan_interval_ms=5,       # alt sınır 40'a çekilmeli
                overlay_opacity=2.5,      # üst sınır 1.0'a çekilmeli
                ocr_engine="invalid",     # 'auto' olmalı
            )
            cfg.save(path)

            loaded = AppConfig.load(path)
            self.assertEqual(loaded.deepl_api_key, "test-key:fx")
            self.assertEqual(loaded.scan_interval_ms, 40)
            self.assertEqual(loaded.overlay_opacity, 1.0)
            self.assertEqual(loaded.ocr_engine, "auto")

    def test_auto_heal_corrupted_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            corrupted = AppConfig(
                config_version=1,
                deepl_api_key="my-key:fx",
                overlay_opacity=0.35,
                font_scale=0.70,
                enable_cache=False,
                enable_glossary=False,
                adaptive_background=False,
                github_repo="",
            )
            corrupted.save(path)

            healed = AppConfig.load(path)
            self.assertEqual(healed.config_version, 11)
            self.assertEqual(healed.translation_engine, "deepl")
            self.assertEqual(healed.deepl_api_key, "my-key:fx")
            self.assertEqual(healed.github_repo, "Komple10/GameTranslateTR")
            self.assertAlmostEqual(healed.overlay_opacity, 0.98)
            self.assertAlmostEqual(healed.font_scale, 1.0)
            self.assertAlmostEqual(healed.ocr_min_confidence, 0.58)
            self.assertTrue(healed.merge_paragraphs)
            self.assertTrue(healed.match_text_color)
            self.assertTrue(healed.seamless_overlay)
            self.assertTrue(healed.auto_check_updates)
            self.assertEqual(healed.max_font_size, 24)
            self.assertEqual(healed.box_padding, 3)
            self.assertIn("Critical", healed.ignored_texts)
            self.assertTrue(healed.ignore_moving_texts)
            self.assertTrue(healed.ignore_guild_tags)
            self.assertEqual(healed.translation_mode, "exclude")
            self.assertEqual(healed.include_zones, [])
            self.assertTrue(healed.enable_cache)
            self.assertTrue(healed.enable_glossary)
            self.assertTrue(healed.adaptive_background)


class TestCache(unittest.TestCase):
    def test_normalization_and_persistence(self) -> None:
        self.assertEqual(
            normalize_cache_key("  •  Press   E to  Interact  — "),
            "press e to interact",
        )

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cache.db"
            cache1 = TranslationCache(db_path=db)
            cache1.put("Press E to Interact", "Etkileşim için E'ye bas", glossary_sig="v1")
            self.assertEqual(
                cache1.get("  press   e to interact ", glossary_sig="v1"),
                "Etkileşim için E'ye bas",
            )
            # Farklı sözlük imzasında önbellek isabet etmemeli
            self.assertIsNone(cache1.get("Press E to Interact", glossary_sig="v2"))
            self.assertEqual(cache1.count(), 1)
            cache1.close()

            # Yeniden açıldığında L2 SQLite'tan gelmeli
            cache2 = TranslationCache(db_path=db)
            self.assertEqual(
                cache2.get("Press E to Interact", glossary_sig="v1"),
                "Etkileşim için E'ye bas",
            )
            cache2.clear()
            self.assertEqual(cache2.count(), 0)
            cache2.close()


class TestGlossary(unittest.TestCase):
    def test_exact_lookup_and_xml_protection(self) -> None:
        glossary = GameGlossary(
            protected_terms=["Geralt", "Novigrad", "Mana"],
            custom_translations={
                "Save Game": "Oyunu Kaydet",
                "Critical Hit": "Kritik Vuruş",
            },
        )

        self.assertEqual(glossary.lookup_exact("  save   game "), "Oyunu Kaydet")
        self.assertIsNone(glossary.lookup_exact("Unknown Sentence"))

        src = "Geralt used Mana & dealt a Critical Hit in Novigrad!"
        xml_text, mapping = glossary.prepare_for_deepl_xml(src)
        self.assertIn("<keep>", xml_text)
        self.assertIn("&amp;", xml_text)

        # DeepL'in sadece etiket dışını çevirdiğini simüle et
        simulated_deepl = xml_text.replace("used", "kullandı").replace(
            "dealt a", "yaptı"
        ).replace("in", "şehrinde")
        restored = glossary.restore_from_deepl_xml(simulated_deepl, mapping)
        self.assertIn("Geralt", restored)
        self.assertIn("Mana", restored)
        self.assertIn("Kritik Vuruş", restored)
        self.assertIn("Novigrad", restored)
        self.assertIn("&", restored)
        self.assertNotIn("<keep>", restored)

    def test_plain_placeholder_roundtrip(self) -> None:
        glossary = GameGlossary(
            protected_terms=["Elden Ring"],
            custom_translations={"Fast Travel": "Hızlı Seyahat"},
        )
        prepared, mapping = glossary.prepare_for_plain(
            "Use Fast Travel across Elden Ring."
        )
        # Ücretsiz motor yer tutucunun harf boyutunu değiştirse bile geri koyabilmeli
        simulated = prepared.lower().replace("use", "kullan")
        restored = glossary.restore_from_plain(simulated, mapping)
        self.assertIn("Hızlı Seyahat", restored)
        self.assertIn("Elden Ring", restored)


class TestOCRPreprocessing(unittest.TestCase):
    def test_winrt_dark_colored_serif_enhancement(self) -> None:
        from PIL import Image, ImageStat
        from src.ocr import enhance_for_winrt_ocr

        # Koyu gri zemin üzerinde parlak yeşil/turuncu metin simülasyonu
        dark_crop = Image.new("RGB", (400, 300), (45, 45, 50))
        rgba, sx, sy = enhance_for_winrt_ocr(dark_crop, max_width=1280)
        self.assertEqual(rgba.mode, "RGBA")
        # 400x300 küçük kırpma 1.5x -> 600x450 büyütülmeli ve koordinat geri ölçeği doğru olmalı
        self.assertEqual(rgba.size, (600, 450))
        self.assertAlmostEqual(sx, 400 / 600.0, places=4)
        self.assertAlmostEqual(sy, 300 / 450.0, places=4)
        # Koyu zemin ters çevrildiği için ortalama parlaklık artık yüksek (beyaz zemin) olmalı
        mean_l = ImageStat.Stat(rgba.convert("L")).mean[0]
        self.assertGreater(mean_l, 180.0)


class TestUpdater(unittest.TestCase):
    def test_version_compare_and_repo_slug(self) -> None:
        from src.updater import normalize_repo_slug
        from src.version import is_newer_version

        self.assertTrue(is_newer_version("v2.10.0", "2.4.0"))
        self.assertTrue(is_newer_version("2.5", "2.4.9"))
        self.assertFalse(is_newer_version("v2.4.0", "2.4.0"))
        self.assertFalse(is_newer_version("2.3.9", "2.4.0"))

        self.assertEqual(
            normalize_repo_slug("https://github.com/myuser/GameTranslateTR.git"),
            "myuser/GameTranslateTR",
        )
        self.assertEqual(
            normalize_repo_slug("myuser/GameTranslateTR/"),
            "myuser/GameTranslateTR",
        )
        self.assertEqual(normalize_repo_slug("invalid"), "")

    def test_apply_update_preserves_user_files_and_blocks_zipslip(self) -> None:
        import io
        import zipfile
        from src.updater import apply_update_from_zip

        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / "GameTranslateTR"
            inst.mkdir()
            (inst / "config.json").write_text('{"deepl_api_key": "SECRET:fx"}', encoding="utf-8")
            (inst / "glossary.json").write_text('{"custom": 1}', encoding="utf-8")
            (inst / "requirements.txt").write_text("PyQt6>=6.6\n", encoding="utf-8")
            (inst / "main.py").write_text("# old main\n", encoding="utf-8")

            # GitHub zipball yapısında güncelleme arşivi (içinde kişisel dosya ve zip-slip denemesi dahil)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("user-GameTranslateTR-abc123/main.py", "# new main v2.5\n")
                zf.writestr("user-GameTranslateTR-abc123/src/version.py", 'APP_VERSION = "2.5.0"\n')
                zf.writestr("user-GameTranslateTR-abc123/requirements.txt", "PyQt6>=6.6\nhttpx>=0.27\n")
                zf.writestr("user-GameTranslateTR-abc123/config.json", '{"deepl_api_key": "WIPED"}')
                zf.writestr("user-GameTranslateTR-abc123/glossary.json", '{}')
                zf.writestr("user-GameTranslateTR-abc123/../../evil.txt", "bad")

            count, reqs_changed = apply_update_from_zip(buf.getvalue(), inst)
            self.assertEqual(count, 3)
            self.assertTrue(reqs_changed)
            self.assertIn("new main v2.5", (inst / "main.py").read_text(encoding="utf-8"))
            self.assertIn("2.5.0", (inst / "src" / "version.py").read_text(encoding="utf-8"))
            # Kişisel dosyalar ASLA ezilmemeli ve dışarıya dosya yazılmamalı!
            self.assertIn("SECRET:fx", (inst / "config.json").read_text(encoding="utf-8"))
            self.assertIn("custom", (inst / "glossary.json").read_text(encoding="utf-8"))
            self.assertFalse((Path(tmp) / "evil.txt").exists())


if __name__ == "__main__":
    unittest.main()
