"""Uygulama yapılandırması (JSON olarak yerel diskte saklanır)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from .version import DEFAULT_GITHUB_REPO


DEFAULT_CONFIG_FILENAME = "config.json"

DEFAULT_IGNORED_TEXTS: List[str] = [
    "Critical",
    "Crit",
    "Miss",
    "Block",
    "Dodge",
    "Parry",
    "Evade",
    "Immune",
    "Resist",
    "Absorb",
    "Combo",
]


@dataclass
class AppConfig:
    # Yapılandırma şema sürümü
    config_version: int = 11

    # Çeviri motoru seçimi:
    # "deepl" | "gemini" | "openai" | "openai_compatible" | "ollama" | "free"
    translation_engine: str = "deepl"

    # DeepL API ayarları
    deepl_api_key: str = ""
    source_lang: str = "EN"
    target_lang: str = "TR"
    deepl_formality: str = "default"  # default | more | less | prefer_more | prefer_less
    enable_free_fallback: bool = True
    prefer_free_engine: bool = False  # Geriye dönük uyumluluk için korunur

    # Google Gemini API ayarları
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # OpenAI (ChatGPT) API ayarları
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # Özel OpenAI-Uyumlu API (Groq, OpenRouter, DeepSeek, Together vb.)
    custom_api_base_url: str = "https://api.groq.com/openai/v1"
    custom_api_key: str = ""
    custom_api_model: str = "llama-3.3-70b-versatile"

    # Yerel Yapay Zeka (Ollama / LM Studio — %100 çevrimdışı ve ücretsiz)
    local_ai_base_url: str = "http://127.0.0.1:11434/v1"
    local_ai_model: str = "qwen2.5:3b"

    # Performans & Gecikme ayarları
    monitor_index: int = 1
    scan_interval_ms: int = 120       # Ekran tarama aralığı (ms) — düşük = daha az gecikme
    ocr_engine: str = "auto"          # auto | winrt | rapidocr
    ocr_max_width: int = 1280         # Yüksek çözünürlüklü ekranı OCR için ölçekle (hız artışı)
    ocr_min_confidence: float = 0.58  # Yarı saydam/hareketli zeminlerde metin düşmemesi için dengeli eşik
    frame_diff_threshold: float = 6.5 # Piksel değişim eşiği (0-255); düşük = daha hassas
    tile_changed_ratio: float = 0.008 # Karede değişen alan eşiği
    stability_debounce_ms: int = 0    # Daktilo efekti için bekleme (0 = en düşük gecikme)

    # Çeviri alanı modu ve metin filtreleri
    # "include": Yalnızca seçilen yeşil alanları kırpıp çevirir (en hızlı & en temiz)
    # "exclude": Tüm ekranı çevirir (hariç alanlar dışında)
    translation_mode: str = "exclude"
    include_zones: List[Dict[str, Any]] = field(default_factory=list)
    filter_hud_numbers: bool = True   # FPS, saat, HP/MP sayaçlarını çevirme
    merge_paragraphs: bool = True     # Alt yazı / paragraf satırlarını tek cümle olarak birleştir
    min_text_length: int = 2
    ignore_moving_texts: bool = True  # Gezinen mob/oyuncu isimlerini çevirme (sadece sabit metinler)
    moving_filter_ms: int = 350       # Bir metnin çevrilmesi için aynı konumda sabit kalma süresi (ms)
    ignore_guild_tags: bool = True    # <LoncaAdı> şeklindeki oyuncu lonca etiketlerini çevirme
    # Çevrilmeyecek ekran bölgeleri: [{"name": "Sohbet", "x": 0, "y": 720, "w": 520, "h": 360}]
    exclusion_zones: List[Dict[str, Any]] = field(default_factory=list)
    # Hiç çevrilmeyecek anlık oyun/combat yazıları (örn. Critical, Miss, Block)
    ignored_texts: List[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_TEXTS))

    # Katman (Overlay) görünümü
    overlay_opacity: float = 0.98     # Arka plan kutusu opaklığı (0.98 = alttaki İngilizce hiç görünmez)
    adaptive_background: bool = True  # Orijinal oyun arka plan rengine uyum sağla
    match_text_color: bool = True     # Orijinal oyun metin rengini koru (yeşil/mavi/turuncu/altın vb.)
    seamless_overlay: bool = True     # Kenarlıksız doğal görünüm (kutu çerçevesi olmadan oyuna karışır)
    font_family: str = "Segoe UI"
    font_scale: float = 1.0
    min_font_size: int = 11
    max_font_size: int = 24
    box_padding: int = 3

    # Önbellek & Sözlük
    enable_cache: bool = True
    cache_db_path: str = "translation_cache.db"
    glossary_path: str = "glossary.json"
    enable_glossary: bool = True

    # GitHub Otomatik Güncelleme
    github_repo: str = DEFAULT_GITHUB_REPO
    auto_check_updates: bool = True

    # Kısayol tuşları
    hotkey_toggle_running: str = "F8"
    hotkey_force_scan: str = "F9"
    hotkey_toggle_overlay: str = "F10"

    @classmethod
    def load(cls, path: str | Path = DEFAULT_CONFIG_FILENAME) -> "AppConfig":
        cfg_path = Path(path)
        if not cfg_path.exists():
            cfg = cls()
            cfg.save(cfg_path)
            return cfg
        try:
            raw: Dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()

        valid_fields = cls.__dataclass_fields__
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        raw_version = int(raw.get("config_version", 1))
        cfg = cls(**filtered)

        # Eski yapılandırmaları güncel temiz görünüm varsayılanlarına yükselt (API anahtarları ve monitör korunur)
        if raw_version < 11:
            if raw_version < 2:
                if cfg.overlay_opacity <= 0.65:
                    cfg.overlay_opacity = 0.98
                if cfg.font_scale <= 0.75:
                    cfg.font_scale = 1.0
                if not cfg.enable_cache and not cfg.enable_glossary:
                    cfg.enable_cache = True
                    cfg.enable_glossary = True
                    cfg.adaptive_background = True
                    cfg.merge_paragraphs = True
                    cfg.filter_hud_numbers = True
                    cfg.scan_interval_ms = 120
            if raw_version < 3:
                cfg.min_font_size = 11
                cfg.max_font_size = 24
                cfg.box_padding = 3
            if "ignored_texts" not in raw:
                cfg.ignored_texts = list(DEFAULT_IGNORED_TEXTS)
            if "exclusion_zones" not in raw:
                cfg.exclusion_zones = []
            if "ignore_moving_texts" not in raw:
                cfg.ignore_moving_texts = True
            if "moving_filter_ms" not in raw:
                cfg.moving_filter_ms = 350
            if "ignore_guild_tags" not in raw:
                cfg.ignore_guild_tags = True
            if "translation_mode" not in raw:
                cfg.translation_mode = "exclude"
            if "include_zones" not in raw:
                cfg.include_zones = []
            if "translation_engine" not in raw:
                cfg.translation_engine = "free" if cfg.prefer_free_engine else "deepl"
            if raw_version < 8:
                # Paragraf birleştirme (İngilizce->Türkçe tam cümle çevirisi için kritik) ve yarı saydam OCR eşiği
                cfg.merge_paragraphs = True
                if cfg.ocr_min_confidence >= 0.68:
                    cfg.ocr_min_confidence = 0.58
            if "match_text_color" not in raw:
                cfg.match_text_color = True
            if "seamless_overlay" not in raw:
                cfg.seamless_overlay = True
            if not cfg.github_repo and DEFAULT_GITHUB_REPO:
                cfg.github_repo = DEFAULT_GITHUB_REPO
            if "auto_check_updates" not in raw:
                cfg.auto_check_updates = True
            cfg.config_version = 11
            cfg.save(cfg_path)

        cfg.sanitize()
        return cfg

    def sanitize(self) -> None:
        self.scan_interval_ms = max(40, min(2000, int(self.scan_interval_ms)))
        self.ocr_max_width = max(640, min(3840, int(self.ocr_max_width)))
        self.ocr_min_confidence = max(0.1, min(0.99, float(self.ocr_min_confidence)))
        self.frame_diff_threshold = max(1.0, min(50.0, float(self.frame_diff_threshold)))
        self.stability_debounce_ms = max(0, min(1000, int(self.stability_debounce_ms)))
        self.moving_filter_ms = max(100, min(2000, int(self.moving_filter_ms)))
        if self.translation_mode not in {"include", "exclude"}:
            self.translation_mode = "exclude"
        if self.translation_engine not in {
            "deepl",
            "gemini",
            "openai",
            "openai_compatible",
            "ollama",
            "free",
        }:
            self.translation_engine = "deepl"
        self.overlay_opacity = max(0.25, min(1.0, float(self.overlay_opacity)))
        self.font_scale = max(0.6, min(2.0, float(self.font_scale)))
        self.min_font_size = max(8, min(32, int(self.min_font_size)))
        self.max_font_size = max(self.min_font_size, min(72, int(self.max_font_size)))
        if self.ocr_engine not in {"auto", "winrt", "rapidocr"}:
            self.ocr_engine = "auto"
        self.source_lang = (self.source_lang or "EN").upper()
        if self.source_lang not in {"EN", "JA", "KO", "ZH", "DE", "FR", "ES", "RU", "AUTO"}:
            self.source_lang = "EN"

    def save(self, path: str | Path = DEFAULT_CONFIG_FILENAME) -> None:
        self.sanitize()
        cfg_path = Path(path)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
