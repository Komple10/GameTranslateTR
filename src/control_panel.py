"""Türkçe karanlık temalı kontrol paneli, canlı gecikme/kota göstergeleri,
sözlük editörü ve sistem tepsisi (System Tray) entegrasyonu.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, List

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .cache import TranslationCache
from .capture import list_monitors
from .config import AppConfig
from .glossary import GameGlossary
from .models import MonitorInfo, PipelineStats, TranslatedBlock
from .ocr import is_winrt_language_available
from .pipeline import RealTimeTranslationPipeline
from .region_selector import RegionSelectorWindow
from .translator import TranslationService
from .updater import (
    UpdateInfo,
    check_for_updates,
    download_and_apply_update,
    normalize_repo_slug,
)
from .version import APP_VERSION

logger = logging.getLogger(__name__)

DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #11151d;
    color: #e6ecf5;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 13px;
}
QTabWidget::pane {
    border: 1px solid #252f42;
    border-radius: 8px;
    background-color: #161b26;
    padding: 8px;
}
QTabBar::tab {
    background-color: #1b2230;
    color: #9ba8be;
    padding: 9px 18px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #2563eb;
    color: #ffffff;
}
QGroupBox {
    border: 1px solid #263145;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #c8d5ec;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}
QLineEdit, QComboBox, QSpinBox, QListWidget, QTableWidget {
    background-color: #0d1118;
    border: 1px solid #2c3850;
    border-radius: 6px;
    padding: 6px 8px;
    color: #eef3fb;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 1px solid #3b82f6;
}
QPushButton {
    background-color: #232c3d;
    border: 1px solid #32405a;
    border-radius: 6px;
    padding: 8px 14px;
    font-weight: 600;
    color: #eef3fb;
}
QPushButton:hover {
    background-color: #2d3950;
}
QPushButton#PrimaryBtn {
    background-color: #16a34a;
    border: 1px solid #22c55e;
    color: #ffffff;
    font-size: 14px;
    padding: 10px 18px;
}
QPushButton#PrimaryBtn:hover {
    background-color: #15803d;
}
QPushButton#StopBtn {
    background-color: #dc2626;
    border: 1px solid #ef4444;
    color: #ffffff;
    font-size: 14px;
    padding: 10px 18px;
}
QPushButton#StopBtn:hover {
    background-color: #b91c1c;
}
QPushButton#AccentBtn {
    background-color: #2563eb;
    border: 1px solid #3b82f6;
    color: #ffffff;
}
QPushButton#AccentBtn:hover {
    background-color: #1d4ed8;
}
QProgressBar {
    border: 1px solid #2c3850;
    border-radius: 6px;
    text-align: center;
    background-color: #0d1118;
    color: #ffffff;
    height: 20px;
}
QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 5px;
}
QFrame#MetricCard {
    background-color: #0f141e;
    border: 1px solid #253047;
    border-radius: 8px;
    padding: 8px;
}
"""


def _create_app_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#2563eb"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setPen(QColor("#ffffff"))
    f = p.font()
    f.setBold(True)
    f.setPixelSize(26)
    p.setFont(f)
    p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "TR")
    p.end()
    return QIcon(pix)


class ControlPanelWindow(QMainWindow):
    """Ana kontrol penceresi."""

    # Arka plan thread'inden güvenli Qt sinyalleri
    blocks_signal = pyqtSignal(object)
    stats_signal = pyqtSignal(object)
    temp_hide_signal = pyqtSignal(bool, object)
    hotkey_toggle_running_signal = pyqtSignal()
    hotkey_force_scan_signal = pyqtSignal()
    hotkey_toggle_overlay_signal = pyqtSignal()
    update_check_signal = pyqtSignal(object, bool)
    update_apply_signal = pyqtSignal(bool, str)

    def __init__(
        self,
        config: AppConfig,
        config_path: Path,
        glossary: GameGlossary,
        glossary_path: Path,
        cache: TranslationCache,
        translator: TranslationService,
        pipeline: RealTimeTranslationPipeline,
        on_monitor_changed: Callable[[MonitorInfo], None],
        on_overlay_config_changed: Callable[[AppConfig], None],
        on_overlay_visibility_changed: Callable[[bool], None],
    ) -> None:
        super().__init__()
        self.config = config
        self.config_path = config_path
        self.glossary = glossary
        self.glossary_path = glossary_path
        self.cache = cache
        self.translator = translator
        self.pipeline = pipeline
        self.on_monitor_changed = on_monitor_changed
        self.on_overlay_config_changed = on_overlay_config_changed
        self.on_overlay_visibility_changed = on_overlay_visibility_changed

        self._monitors: List[MonitorInfo] = list_monitors()
        self._overlay_visible = True
        self._force_quit = False
        self._loading_ui = False
        self._region_selector: RegionSelectorWindow | None = None
        self._pending_update: UpdateInfo | None = None
        self._update_busy = False

        self.setWindowTitle(
            f"GameTranslateTR v{APP_VERSION} — Gerçek Zamanlı Tam Ekran Oyun Çevirmeni"
        )
        self.setMinimumSize(680, 620)
        self.setWindowIcon(_create_app_icon())
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._setup_tray()
        self._load_config_to_ui()
        self._refresh_glossary_views()
        self._refresh_filter_views()
        self._refresh_cache_count()

        # Kısayol ve güncelleme sinyallerini bağla
        self.hotkey_toggle_running_signal.connect(self.toggle_running)
        self.hotkey_force_scan_signal.connect(self.force_scan)
        self.hotkey_toggle_overlay_signal.connect(self.toggle_overlay_visibility)
        self.update_check_signal.connect(self._on_update_check_finished)
        self.update_apply_signal.connect(self._on_update_apply_finished)

        # Açılışta arka planda sessiz güncelleme kontrolü (GitHub deposu ayarlıysa)
        if self.config.auto_check_updates and self.config.github_repo.strip():
            QTimer.singleShot(2500, lambda: self._check_updates_async(manual=False))

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # Üst durum şeridi ve ana butonlar
        top_bar = QHBoxLayout()
        self.btn_toggle = QPushButton("▶  Çeviriyi Başlat (F8)")
        self.btn_toggle.setObjectName("PrimaryBtn")
        self.btn_toggle.clicked.connect(self.toggle_running)

        self.btn_force = QPushButton("⚡ Şimdi Çevir (F9)")
        self.btn_force.setObjectName("AccentBtn")
        self.btn_force.clicked.connect(self.force_scan)

        self.btn_overlay = QPushButton("👁 Katman: Açık (F10)")
        self.btn_overlay.clicked.connect(self.toggle_overlay_visibility)

        top_bar.addWidget(self.btn_toggle, 2)
        top_bar.addWidget(self.btn_force, 1)
        top_bar.addWidget(self.btn_overlay, 1)
        root.addLayout(top_bar)

        # Yeni sürüm bildirim şeridi (güncelleme varsa otomatik görünür)
        self.update_banner = QFrame()
        self.update_banner.setStyleSheet(
            "QFrame { background-color: #0f2e22; border: 1px solid #10b981; border-radius: 6px; }"
        )
        ub_row = QHBoxLayout(self.update_banner)
        ub_row.setContentsMargins(10, 6, 10, 6)
        self.lbl_update_banner = QLabel("")
        self.lbl_update_banner.setStyleSheet("color: #a7f3d0; border: none; font-weight: 600;")
        self.lbl_update_banner.setWordWrap(True)
        self.btn_apply_update = QPushButton("⬇ Şimdi Güncelle")
        self.btn_apply_update.setObjectName("PrimaryBtn")
        self.btn_apply_update.clicked.connect(self._apply_pending_update)
        ub_row.addWidget(self.lbl_update_banner, 1)
        ub_row.addWidget(self.btn_apply_update)
        self.update_banner.setVisible(False)
        root.addWidget(self.update_banner)

        # Önemli bilgi notu
        tip = QLabel(
            "İpucu: Şeffaf çeviri katmanının oyunun üstünde görünmesi için oyunu "
            "<b>Borderless / Çerçevesiz Pencere</b> modunda oynayın."
        )
        tip.setStyleSheet(
            "background-color: #182338; border: 1px solid #2b3f66; border-radius: 6px; "
            "padding: 7px 10px; color: #b9d1fa;"
        )
        tip.setWordWrap(True)
        root.addWidget(tip)

        # Sekmeler (Qt'de & kısayol karakteri olduğu için && ile yazılır)
        tabs = QTabWidget()
        tabs.addTab(self._build_general_tab(), "Genel && Çeviri Motoru")
        tabs.addTab(self._build_perf_tab(), "Hız && Görünüm")
        tabs.addTab(self._build_filters_tab(), "Alanlar && Filtreler")
        tabs.addTab(self._build_glossary_tab(), "Oyun Sözlüğü")
        root.addWidget(tabs, 1)

        # Alt durum çubuğu
        self.lbl_footer = QLabel("Durum: Hazır | Kısayollar: F8 Başlat/Durdur · F9 Yenile · F10 Gizle/Göster")
        self.lbl_footer.setStyleSheet("color: #8b9bb5; font-size: 12px;")
        root.addWidget(self.lbl_footer)

    def _make_metric_card(self, title: str, initial: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName("MetricCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(2)
        lbl_t = QLabel(title)
        lbl_t.setStyleSheet("color: #8899b5; font-size: 11px;")
        lbl_v = QLabel(initial)
        lbl_v.setStyleSheet("color: #ffffff; font-size: 16px; font-weight: 700;")
        v.addWidget(lbl_t)
        v.addWidget(lbl_v)
        return card, lbl_v

    def _make_password_row(self, placeholder: str) -> tuple[QHBoxLayout, QLineEdit]:
        row = QHBoxLayout()
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText(placeholder)
        btn = QPushButton("Göster")
        btn.setCheckable(True)
        btn.toggled.connect(
            lambda checked, target=edit: target.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        row.addWidget(edit, 1)
        row.addWidget(btn)
        return row, edit

    def _build_general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(8)

        # Çeviri Motoru ve Yapay Zeka Grubu
        api_group = QGroupBox("Çeviri Motoru ve Yapay Zeka Seçimi")
        api_layout = QVBoxLayout(api_group)
        api_layout.setSpacing(8)

        # Motor seçici üst satır
        lang_row = QHBoxLayout()
        lbl_lang = QLabel("Oyun Dili:")
        lbl_lang.setStyleSheet("font-weight: 600;")
        self.cmb_source_lang = QComboBox()
        self.cmb_source_lang.addItem("İngilizce → Türkçe (EN → TR)", "EN")
        self.cmb_source_lang.addItem("Japonca → Türkçe (JA → TR)", "JA")
        self.cmb_source_lang.addItem("Korece → Türkçe (KO → TR)", "KO")
        self.cmb_source_lang.addItem("Çince → Türkçe (ZH → TR)", "ZH")
        self.cmb_source_lang.addItem("Almanca → Türkçe (DE → TR)", "DE")
        self.cmb_source_lang.addItem("Fransızca → Türkçe (FR → TR)", "FR")
        self.cmb_source_lang.addItem("İspanyolca → Türkçe (ES → TR)", "ES")
        self.cmb_source_lang.addItem("Rusça → Türkçe (RU → TR)", "RU")
        self.cmb_source_lang.addItem("Otomatik Algıla → Türkçe", "AUTO")
        self.cmb_source_lang.currentIndexChanged.connect(self._on_source_lang_changed)
        lang_row.addWidget(lbl_lang)
        lang_row.addWidget(self.cmb_source_lang, 1)
        api_layout.addLayout(lang_row)

        self.lbl_lang_hint = QLabel("")
        self.lbl_lang_hint.setWordWrap(True)
        self.lbl_lang_hint.setVisible(False)
        api_layout.addWidget(self.lbl_lang_hint)

        eng_row = QHBoxLayout()
        lbl_eng = QLabel("Aktif Motor:")
        lbl_eng.setStyleSheet("font-weight: 600;")
        self.cmb_engine = QComboBox()
        self.cmb_engine.addItem("DeepL API (Free / Pro — En Doğal Çeviri)", "deepl")
        self.cmb_engine.addItem("Google Gemini API (Flash — Hızlı AI)", "gemini")
        self.cmb_engine.addItem("OpenAI / ChatGPT API (gpt-4o-mini vb.)", "openai")
        self.cmb_engine.addItem("Özel API (Groq / OpenRouter / DeepSeek)", "openai_compatible")
        self.cmb_engine.addItem("Yerel Yapay Zeka — Ollama / LM Studio (Çevrimdışı)", "ollama")
        self.cmb_engine.addItem("Ücretsiz İnternet Motoru (Anahtarsız)", "free")
        self.cmb_engine.currentIndexChanged.connect(self._on_engine_changed)

        self.btn_save_key = QPushButton("Kaydet")
        self.btn_save_key.setObjectName("AccentBtn")
        self.btn_save_key.clicked.connect(self._save_settings)

        self.btn_test_key = QPushButton("Bağlantıyı Test Et")
        self.btn_test_key.clicked.connect(self._test_active_engine)

        eng_row.addWidget(lbl_eng)
        eng_row.addWidget(self.cmb_engine, 1)
        eng_row.addWidget(self.btn_save_key)
        eng_row.addWidget(self.btn_test_key)
        api_layout.addLayout(eng_row)

        # Motorlara özel dinamik ayar alanları
        self.engine_stack = QStackedWidget()

        # 0: DeepL
        p_deepl = QWidget()
        dl_v = QVBoxLayout(p_deepl)
        dl_v.setContentsMargins(0, 2, 0, 2)
        dl_v.setSpacing(6)
        dl_row, self.txt_api_key = self._make_password_row(
            "DeepL API anahtarınızı yapıştırın (örn: xxxxx-xxxx:fx)"
        )
        dl_v.addLayout(dl_row)
        quota_row = QHBoxLayout()
        self.lbl_quota = QLabel("DeepL Kotası: Henüz sorgulanmadı")
        self.prg_quota = QProgressBar()
        self.prg_quota.setRange(0, 100)
        self.prg_quota.setValue(0)
        quota_row.addWidget(self.lbl_quota, 1)
        quota_row.addWidget(self.prg_quota, 1)
        dl_v.addLayout(quota_row)
        self.engine_stack.addWidget(p_deepl)

        # 1: Google Gemini
        p_gemini = QWidget()
        gm_v = QVBoxLayout(p_gemini)
        gm_v.setContentsMargins(0, 2, 0, 2)
        gm_v.setSpacing(6)
        gm_row, self.txt_gemini_key = self._make_password_row(
            "Google AI Studio Gemini API anahtarınızı yapıştırın (AIza...)"
        )
        gm_v.addLayout(gm_row)
        gm_m_row = QHBoxLayout()
        gm_m_row.addWidget(QLabel("Model:"))
        self.cmb_gemini_model = QComboBox()
        self.cmb_gemini_model.setEditable(True)
        for m in ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]:
            self.cmb_gemini_model.addItem(m)
        gm_m_row.addWidget(self.cmb_gemini_model, 1)
        gm_v.addLayout(gm_m_row)
        self.engine_stack.addWidget(p_gemini)

        # 2: OpenAI
        p_openai = QWidget()
        oa_v = QVBoxLayout(p_openai)
        oa_v.setContentsMargins(0, 2, 0, 2)
        oa_v.setSpacing(6)
        oa_row, self.txt_openai_key = self._make_password_row(
            "OpenAI API anahtarınızı yapıştırın (sk-...)"
        )
        oa_v.addLayout(oa_row)
        oa_m_row = QHBoxLayout()
        oa_m_row.addWidget(QLabel("Model:"))
        self.cmb_openai_model = QComboBox()
        self.cmb_openai_model.setEditable(True)
        for m in ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1-nano"]:
            self.cmb_openai_model.addItem(m)
        oa_m_row.addWidget(self.cmb_openai_model, 1)
        oa_v.addLayout(oa_m_row)
        self.engine_stack.addWidget(p_openai)

        # 3: Özel OpenAI-Uyumlu API (Groq / OpenRouter / DeepSeek)
        p_custom = QWidget()
        cu_v = QVBoxLayout(p_custom)
        cu_v.setContentsMargins(0, 2, 0, 2)
        cu_v.setSpacing(5)
        cu_presets = QHBoxLayout()
        cu_presets.addWidget(QLabel("Hızlı doldur:"))
        btn_groq = QPushButton("⚡ Groq")
        btn_groq.clicked.connect(
            lambda: self._apply_custom_api_preset(
                "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"
            )
        )
        btn_or = QPushButton("⚡ OpenRouter")
        btn_or.clicked.connect(
            lambda: self._apply_custom_api_preset(
                "https://openrouter.ai/api/v1", "google/gemini-2.0-flash-001"
            )
        )
        btn_ds = QPushButton("⚡ DeepSeek")
        btn_ds.clicked.connect(
            lambda: self._apply_custom_api_preset(
                "https://api.deepseek.com/v1", "deepseek-chat"
            )
        )
        cu_presets.addWidget(btn_groq)
        cu_presets.addWidget(btn_or)
        cu_presets.addWidget(btn_ds)
        cu_presets.addStretch(1)
        cu_v.addLayout(cu_presets)

        cu_url_row = QHBoxLayout()
        self.txt_custom_url = QLineEdit()
        self.txt_custom_url.setPlaceholderText("Base URL (örn: https://api.groq.com/openai/v1)")
        self.txt_custom_model = QLineEdit()
        self.txt_custom_model.setPlaceholderText("Model adı (örn: llama-3.3-70b-versatile)")
        cu_url_row.addWidget(self.txt_custom_url, 3)
        cu_url_row.addWidget(self.txt_custom_model, 2)
        cu_v.addLayout(cu_url_row)

        cu_key_row, self.txt_custom_key = self._make_password_row("API anahtarınızı yapıştırın")
        cu_v.addLayout(cu_key_row)
        self.engine_stack.addWidget(p_custom)

        # 4: Yerel Yapay Zeka (Ollama / LM Studio)
        p_local = QWidget()
        lo_v = QVBoxLayout(p_local)
        lo_v.setContentsMargins(0, 2, 0, 2)
        lo_v.setSpacing(5)
        lo_presets = QHBoxLayout()
        btn_ollama = QPushButton("Ollama (:11434)")
        btn_ollama.clicked.connect(
            lambda: self._apply_local_ai_preset("http://127.0.0.1:11434/v1")
        )
        btn_lms = QPushButton("LM Studio (:1234)")
        btn_lms.clicked.connect(
            lambda: self._apply_local_ai_preset("http://127.0.0.1:1234/v1")
        )
        btn_scan_models = QPushButton("🔄 Yüklü Modelleri Getir")
        btn_scan_models.setObjectName("AccentBtn")
        btn_scan_models.clicked.connect(self._scan_local_models)
        lo_presets.addWidget(btn_ollama)
        lo_presets.addWidget(btn_lms)
        lo_presets.addWidget(btn_scan_models)
        lo_presets.addStretch(1)
        lo_v.addLayout(lo_presets)

        lo_fields = QHBoxLayout()
        self.txt_local_url = QLineEdit()
        self.txt_local_url.setPlaceholderText("http://127.0.0.1:11434/v1")
        self.cmb_local_model = QComboBox()
        self.cmb_local_model.setEditable(True)
        for m in ["qwen2.5:3b", "qwen2.5:7b", "gemma3:4b", "llama3.2:3b"]:
            self.cmb_local_model.addItem(m)
        lo_fields.addWidget(self.txt_local_url, 2)
        lo_fields.addWidget(self.cmb_local_model, 2)
        lo_v.addLayout(lo_fields)

        lo_hint = QLabel(
            "%100 çevrimdışı ve sınırsızdır. Bilgisayarınızda Ollama veya LM Studio açık olmalı "
            "(hızlı Türkçe oyun çevirisi için qwen2.5:3b veya gemma3:4b önerilir)."
        )
        lo_hint.setStyleSheet("color: #93a6c5; font-size: 11px;")
        lo_hint.setWordWrap(True)
        lo_v.addWidget(lo_hint)
        self.engine_stack.addWidget(p_local)

        # 5: Ücretsiz Motor
        p_free = QWidget()
        fr_v = QVBoxLayout(p_free)
        fr_v.setContentsMargins(0, 4, 0, 4)
        fr_lbl = QLabel(
            "API anahtarı veya yerel kurulum gerektirmez. Doğrudan ücretsiz çeviri motoru (Google / MyMemory) kullanılır."
        )
        fr_lbl.setStyleSheet("color: #93c5fd; font-size: 12px;")
        fr_lbl.setWordWrap(True)
        fr_v.addWidget(fr_lbl)
        self.engine_stack.addWidget(p_free)

        api_layout.addWidget(self.engine_stack)

        self.chk_fallback = QCheckBox(
            "Seçili motor hata verirse veya kotası dolarsa ücretsiz yedeğe otomatik geç"
        )
        self.chk_fallback.toggled.connect(self._save_settings)
        api_layout.addWidget(self.chk_fallback)

        layout.addWidget(api_group)

        # Canlı Telemetri Grubu
        stats_group = QGroupBox("Canlı Gecikme ve Performans")
        grid = QGridLayout(stats_group)
        c1, self.val_total_ms = self._make_metric_card("Toplam Gecikme", "0 ms")
        c2, self.val_ocr_ms = self._make_metric_card("OCR Süresi", "0 ms")
        c3, self.val_trans_ms = self._make_metric_card("Çeviri Süresi", "0 ms")
        c4, self.val_cache_rate = self._make_metric_card("Önbellek İsabeti", "%0")
        c5, self.val_provider = self._make_metric_card("Aktif Motor", "Hazır")
        c6, self.val_blocks = self._make_metric_card("Ekrandaki Metin", "0 blok")

        grid.addWidget(c1, 0, 0)
        grid.addWidget(c2, 0, 1)
        grid.addWidget(c3, 0, 2)
        grid.addWidget(c4, 1, 0)
        grid.addWidget(c5, 1, 1)
        grid.addWidget(c6, 1, 2)

        self.lbl_engine_info = QLabel("Yakalama: - | OCR: - | Yakalama Dışlama: -")
        self.lbl_engine_info.setStyleSheet("color: #93a6c5; font-size: 12px; padding-top: 4px;")
        grid.addWidget(self.lbl_engine_info, 2, 0, 1, 3)

        self.lbl_error = QLabel("")
        self.lbl_error.setStyleSheet("color: #f87171; font-size: 12px;")
        self.lbl_error.setWordWrap(True)
        grid.addWidget(self.lbl_error, 3, 0, 1, 3)

        layout.addWidget(stats_group)

        # Hızlı mod ön ayarları
        preset_group = QGroupBox("Hızlı Performans Profilleri")
        p_row = QHBoxLayout(preset_group)
        btn_fast = QPushButton("⚡ En Düşük Gecikme (80ms)")
        btn_fast.clicked.connect(lambda: self._apply_preset(80, 0, 1120))
        btn_bal = QPushButton("⚖ Dengeli (120ms)")
        btn_bal.clicked.connect(lambda: self._apply_preset(120, 40, 1280))
        btn_eco = QPushButton("🛡 Kota Koruma (250ms)")
        btn_eco.clicked.connect(lambda: self._apply_preset(250, 120, 1280))
        p_row.addWidget(btn_fast)
        p_row.addWidget(btn_bal)
        p_row.addWidget(btn_eco)
        layout.addWidget(preset_group)

        layout.addStretch(1)
        return page

    def _build_perf_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)

        form_group = QGroupBox("Tarama, OCR ve Katman Ayarları")
        form = QFormLayout(form_group)
        form.setSpacing(9)

        self.cmb_monitor = QComboBox()
        for mon in self._monitors:
            self.cmb_monitor.addItem(mon.name, mon.index)
        form.addRow("Monitör:", self.cmb_monitor)

        self.cmb_ocr = QComboBox()
        self.cmb_ocr.addItem("Otomatik (Önerilen — AI OCR)", "auto")
        self.cmb_ocr.addItem("Windows OCR (En Hızlı ~25-45 ms)", "winrt")
        self.cmb_ocr.addItem("RapidOCR AI (Oyun Fontlarında En İsabetli)", "rapidocr")
        form.addRow("OCR Motoru:", self.cmb_ocr)

        self.spn_interval = QSpinBox()
        self.spn_interval.setRange(40, 1500)
        self.spn_interval.setSingleStep(20)
        self.spn_interval.setSuffix(" ms")
        form.addRow("Tarama Aralığı (Düşük = Daha Hızlı):", self.spn_interval)

        self.cmb_ocr_width = QComboBox()
        for w in [960, 1120, 1280, 1600, 1920]:
            self.cmb_ocr_width.addItem(f"{w} px", w)
        form.addRow("OCR Analiz Genişliği:", self.cmb_ocr_width)

        self.spn_debounce = QSpinBox()
        self.spn_debounce.setRange(0, 600)
        self.spn_debounce.setSingleStep(20)
        self.spn_debounce.setSuffix(" ms")
        form.addRow("Daktilo Bekleme (0 = Anlık):", self.spn_debounce)

        # Opaklık
        op_row = QHBoxLayout()
        self.sld_opacity = QSlider(Qt.Orientation.Horizontal)
        self.sld_opacity.setRange(35, 100)
        self.lbl_opacity = QLabel("90%")
        self.sld_opacity.valueChanged.connect(lambda v: self.lbl_opacity.setText(f"{v}%"))
        op_row.addWidget(self.sld_opacity, 1)
        op_row.addWidget(self.lbl_opacity)
        form.addRow("Kutu Opaklığı:", op_row)

        # Yazı tipi (oyun tarzına uygun serif / modern font seçimi)
        self.cmb_font_family = QComboBox()
        self.cmb_font_family.setEditable(True)
        for label, fam in [
            ("Segoe UI (Modern / Temiz — Varsayılan)", "Segoe UI"),
            ("Georgia (Diablo / RPG Serif)", "Georgia"),
            ("Palatino Linotype (Fantastik RPG / Orta Çağ)", "Palatino Linotype"),
            ("Cambria (Klasik RPG Serif)", "Cambria"),
            ("Bahnschrift (Dar / Sıkışık Menü & Statlar)", "Bahnschrift"),
            ("Trebuchet MS (MMORPG Arayüzleri)", "Trebuchet MS"),
            ("Consolas (Bilim Kurgu / Retro)", "Consolas"),
        ]:
            self.cmb_font_family.addItem(label, fam)
        form.addRow("Yazı Tipi (Font):", self.cmb_font_family)

        # Font çarpanı
        fs_row = QHBoxLayout()
        self.sld_font_scale = QSlider(Qt.Orientation.Horizontal)
        self.sld_font_scale.setRange(70, 150)
        self.lbl_font_scale = QLabel("100%")
        self.sld_font_scale.valueChanged.connect(lambda v: self.lbl_font_scale.setText(f"{v}%"))
        fs_row.addWidget(self.sld_font_scale, 1)
        fs_row.addWidget(self.lbl_font_scale)
        form.addRow("Yazı Boyutu Çarpanı:", fs_row)

        self.chk_adaptive_bg = QCheckBox("Orijinal oyun arka plan rengine otomatik uyum sağla")
        self.chk_match_text_color = QCheckBox(
            "Orijinal oyun metin rengini koru (Yeşil / Mavi / Altın / Gri / Beyaz)"
        )
        self.chk_seamless_overlay = QCheckBox(
            "Kenarlıksız doğal görünüm (Çerçevesiz, oyunun kendi yazısı gibi)"
        )
        self.chk_merge_para = QCheckBox("Çok satırlı alt yazı ve paragrafları tek cümle olarak birleştir")
        self.chk_filter_hud = QCheckBox("FPS, saat ve saf sayı sayaçlarını çevirme (Kota korur)")
        self.chk_cache = QCheckBox("Akıllı kalıcı önbellek kullan (Aynı metinler 0 ms'de çevrilir)")
        self.chk_glossary = QCheckBox("Oyun terimleri sözlüğünü ve özel isim korumasını kullan")

        form.addRow("", self.chk_adaptive_bg)
        form.addRow("", self.chk_match_text_color)
        form.addRow("", self.chk_seamless_overlay)
        form.addRow("", self.chk_merge_para)
        form.addRow("", self.chk_filter_hud)
        form.addRow("", self.chk_cache)
        form.addRow("", self.chk_glossary)

        layout.addWidget(form_group)

        # GitHub Otomatik Güncelleme bölümü
        upd_group = QGroupBox(f"Otomatik Güncelleme (GitHub) — Mevcut: v{APP_VERSION}")
        upd_v = QVBoxLayout(upd_group)
        upd_row = QHBoxLayout()
        self.txt_github_repo = QLineEdit()
        self.txt_github_repo.setPlaceholderText("kullaniciadi/GameTranslateTR (veya GitHub linki)")
        self.btn_check_update = QPushButton("🔄 Güncellemeleri Denetle")
        self.btn_check_update.setObjectName("AccentBtn")
        self.btn_check_update.clicked.connect(lambda: self._check_updates_async(manual=True))
        upd_row.addWidget(QLabel("GitHub Depo:"))
        upd_row.addWidget(self.txt_github_repo, 1)
        upd_row.addWidget(self.btn_check_update)
        upd_v.addLayout(upd_row)

        self.chk_auto_update = QCheckBox(
            "Uygulama açılışında yeni sürüm olup olmadığını otomatik kontrol et"
        )
        upd_v.addWidget(self.chk_auto_update)
        layout.addWidget(upd_group)

        btn_row = QHBoxLayout()
        self.btn_apply_perf = QPushButton("Ayarları Kaydet ve Uygula")
        self.btn_apply_perf.setObjectName("AccentBtn")
        self.btn_apply_perf.clicked.connect(self._save_settings)

        self.lbl_cache_count = QLabel("Önbellekte: 0 çeviri")
        self.btn_clear_cache = QPushButton("Önbelleği Temizle")
        self.btn_clear_cache.clicked.connect(self._clear_cache)

        btn_row.addWidget(self.btn_apply_perf)
        btn_row.addStretch(1)
        btn_row.addWidget(self.lbl_cache_count)
        btn_row.addWidget(self.btn_clear_cache)
        layout.addLayout(btn_row)

        layout.addStretch(1)
        scroll.setWidget(page)
        return scroll

    def _build_filters_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)

        # 0. Çeviri Alanı Modu Seçimi
        mode_group = QGroupBox("Çeviri Alanı Modu")
        mode_v = QVBoxLayout(mode_group)
        mode_v.setSpacing(6)

        self.cmb_trans_mode = QComboBox()
        self.cmb_trans_mode.addItem(
            "🎯 Sadece Seçili Alanları Çevir (En Hızlı & En Temiz — Önerilen)",
            "include",
        )
        self.cmb_trans_mode.addItem(
            "🖥 Tüm Ekranı Çevir (Hariç Alanlar Dışında)",
            "exclude",
        )
        self.cmb_trans_mode.currentIndexChanged.connect(self._save_settings)
        mode_v.addWidget(self.cmb_trans_mode)

        mode_hint = QLabel(
            "<b>Sadece Seçili Alanları Çevir</b> modunda program yalnızca aşağıda yeşil çizdiğiniz bölgeleri "
            "kırpıp okur — OCR 3-5 kat hızlanır, gezinen moblar ve sohbet kutusu hiç çevrilmez."
        )
        mode_hint.setStyleSheet("color: #93a6c5; font-size: 12px;")
        mode_hint.setWordWrap(True)
        mode_v.addWidget(mode_hint)
        layout.addWidget(mode_group)

        # 1. Çevrilecek Ekran Bölgeleri (YEŞİL — Sadece Buralar Çevrilir)
        inc_group = QGroupBox("Çevrilecek Alanlar (Yeşil — Görevler, Alt Yazı, Menü vb.)")
        inc_v = QVBoxLayout(inc_group)

        inc_btn_row = QHBoxLayout()
        btn_draw_inc = QPushButton("✚ Çevrilecek Alan Çiz (Fare ile Seç)")
        btn_draw_inc.setObjectName("PrimaryBtn")
        btn_draw_inc.clicked.connect(self._open_include_selector)

        btn_quick_sub = QPushButton("⚡ Alt Yazı Alanı")
        btn_quick_sub.clicked.connect(self._add_quick_subtitle_zone)

        btn_quick_quest = QPushButton("⚡ Sağ Görev Alanı")
        btn_quick_quest.clicked.connect(self._add_quick_quest_zone)

        btn_del_inc = QPushButton("Seçileni Sil")
        btn_del_inc.clicked.connect(self._remove_selected_include_zone)

        inc_btn_row.addWidget(btn_draw_inc, 2)
        inc_btn_row.addWidget(btn_quick_sub, 1)
        inc_btn_row.addWidget(btn_quick_quest, 1)
        inc_btn_row.addWidget(btn_del_inc, 1)
        inc_v.addLayout(inc_btn_row)

        self.lst_include_zones = QListWidget()
        self.lst_include_zones.setMinimumHeight(76)
        self.lst_include_zones.setMaximumHeight(110)
        inc_v.addWidget(self.lst_include_zones)
        layout.addWidget(inc_group)

        # 2. Gezinen Mob / Oyuncu İsimliği Filtresi
        mob_group = QGroupBox("Gezinen Mob / Oyuncu İsimlerini Engelle")
        mv = QVBoxLayout(mob_group)
        mv.setSpacing(6)

        self.chk_ignore_moving = QCheckBox(
            "Gezinen mob ve oyuncu isimlerini çevirme (Yalnızca ekranda sabit duran metinleri çevir)"
        )
        self.chk_ignore_moving.toggled.connect(self._save_settings)
        mv.addWidget(self.chk_ignore_moving)

        mob_row = QHBoxLayout()
        lbl_ms = QLabel("Sabit kalma süresi:")
        lbl_ms.setStyleSheet("color: #93a6c5; font-size: 12px;")
        self.spn_moving_ms = QSpinBox()
        self.spn_moving_ms.setRange(150, 1500)
        self.spn_moving_ms.setSingleStep(50)
        self.spn_moving_ms.setSuffix(" ms")
        self.spn_moving_ms.valueChanged.connect(self._save_settings)

        self.chk_ignore_guilds = QCheckBox("Lonca etiketlerini (<Lonca>) çevirme")
        self.chk_ignore_guilds.toggled.connect(self._save_settings)

        mob_row.addWidget(lbl_ms)
        mob_row.addWidget(self.spn_moving_ms)
        mob_row.addSpacing(12)
        mob_row.addWidget(self.chk_ignore_guilds)
        mob_row.addStretch(1)
        mv.addLayout(mob_row)
        layout.addWidget(mob_group)

        # 3. Çevrilmeyecek Ekran Bölgeleri (KIRMIZI — Tüm Ekran Modu İçin)
        zone_group = QGroupBox("Çevrilmeyecek / Hariç Alanlar (Kırmızı — Sohbet, Harita vb.)")
        zv = QVBoxLayout(zone_group)

        z_btn_row = QHBoxLayout()
        btn_draw_zone = QPushButton("✚ Hariç Alan Çiz (Kırmızı)")
        btn_draw_zone.setObjectName("AccentBtn")
        btn_draw_zone.clicked.connect(self._open_region_selector)

        btn_quick_chat = QPushButton("⚡ Sol Alt Sohbet")
        btn_quick_chat.clicked.connect(self._add_quick_bottom_left_zone)

        btn_del_zone = QPushButton("Seçileni Sil")
        btn_del_zone.clicked.connect(self._remove_selected_zone)

        z_btn_row.addWidget(btn_draw_zone, 2)
        z_btn_row.addWidget(btn_quick_chat, 1)
        z_btn_row.addWidget(btn_del_zone, 1)
        zv.addLayout(z_btn_row)

        self.lst_zones = QListWidget()
        self.lst_zones.setMinimumHeight(64)
        self.lst_zones.setMaximumHeight(90)
        zv.addWidget(self.lst_zones)
        layout.addWidget(zone_group)

        # 4. Yoksayılacak Kelimeler (Critical, Miss, Block vb.)
        ign_group = QGroupBox("Yoksayılan Kelimeler (Combat / Hasar Yazıları — Hiç Çevrilmez)")
        iv = QVBoxLayout(ign_group)

        ign_row = QHBoxLayout()
        self.txt_new_ignored = QLineEdit()
        self.txt_new_ignored.setPlaceholderText("Örn: Critical, Miss, Block, Evade, Back Attack...")
        btn_add_ign = QPushButton("Ekle")
        btn_add_ign.setObjectName("AccentBtn")
        btn_add_ign.clicked.connect(self._add_ignored_word)
        btn_del_ign = QPushButton("Seçileni Sil")
        btn_del_ign.clicked.connect(self._remove_ignored_word)
        ign_row.addWidget(self.txt_new_ignored, 1)
        ign_row.addWidget(btn_add_ign)
        ign_row.addWidget(btn_del_ign)
        iv.addLayout(ign_row)

        self.lst_ignored = QListWidget()
        self.lst_ignored.setMinimumHeight(80)
        self.lst_ignored.setMaximumHeight(120)
        iv.addWidget(self.lst_ignored)
        layout.addWidget(ign_group)

        layout.addStretch(1)
        scroll.setWidget(page)
        return scroll

    def _get_selected_monitor(self) -> MonitorInfo:
        selected_idx = int(self.cmb_monitor.currentData() or self.config.monitor_index or 1)
        for mon in self._monitors:
            if mon.index == selected_idx:
                return mon
        return self._monitors[0]

    def _refresh_filter_views(self) -> None:
        self.lst_include_zones.clear()
        for z in self.config.include_zones:
            name = z.get("name", "Alan")
            x, y, w, h = z.get("x", 0), z.get("y", 0), z.get("w", 0), z.get("h", 0)
            self.lst_include_zones.addItem(f"✓ {name}  ({x}, {y}  •  {w}x{h} px)")

        self.lst_zones.clear()
        for z in self.config.exclusion_zones:
            name = z.get("name", "Bölge")
            x, y, w, h = z.get("x", 0), z.get("y", 0), z.get("w", 0), z.get("h", 0)
            self.lst_zones.addItem(f"✕ {name}  ({x}, {y}  •  {w}x{h} px)")

        self.lst_ignored.clear()
        for word in self.config.ignored_texts:
            self.lst_ignored.addItem(word)

    def _apply_filter_changes(self) -> None:
        self.config.save(self.config_path)
        self._refresh_filter_views()
        self.pipeline.update_config(self.config)
        self.pipeline.trigger_force_scan()

    def _activate_include_mode(self) -> None:
        self.config.translation_mode = "include"
        self._loading_ui = True
        try:
            idx = self.cmb_trans_mode.findData("include")
            if idx >= 0:
                self.cmb_trans_mode.setCurrentIndex(idx)
        finally:
            self._loading_ui = False

    def _open_include_selector(self) -> None:
        mon = self._get_selected_monitor()
        self._region_selector = RegionSelectorWindow(
            monitor=mon,
            existing_zones=self.config.include_zones,
            mode="include",
        )
        self._region_selector.region_selected.connect(self._on_include_region_drawn)
        self._region_selector.show()

    def _on_include_region_drawn(self, x: int, y: int, w: int, h: int) -> None:
        idx = len(self.config.include_zones) + 1
        self.config.include_zones.append(
            {"name": f"Çeviri Alanı {idx}", "x": x, "y": y, "w": w, "h": h}
        )
        self._activate_include_mode()
        self._apply_filter_changes()
        self.lbl_footer.setText(
            f"Çevrilecek alan eklendi ({w}x{h} px) — 'Sadece Seçili Alanları Çevir' modu aktif!"
        )

    def _add_quick_subtitle_zone(self) -> None:
        mon = self._get_selected_monitor()
        w = int(round(mon.width * 0.60))
        h = int(round(mon.height * 0.22))
        x = (mon.width - w) // 2
        y = int(round(mon.height * 0.74))
        self.config.include_zones.append(
            {"name": "Alt Yazı / Diyalog Alanı", "x": x, "y": y, "w": w, "h": h}
        )
        self._activate_include_mode()
        self._apply_filter_changes()
        self.lbl_footer.setText("Alt yazı alanı eklendi ve 'Sadece Seçili Alanlar' modu açıldı.")

    def _add_quick_quest_zone(self) -> None:
        mon = self._get_selected_monitor()
        w = int(round(mon.width * 0.24))
        h = int(round(mon.height * 0.45))
        x = max(0, mon.width - w)
        y = int(round(mon.height * 0.20))
        self.config.include_zones.append(
            {"name": "Sağ Görev Alanı", "x": x, "y": y, "w": w, "h": h}
        )
        self._activate_include_mode()
        self._apply_filter_changes()
        self.lbl_footer.setText("Sağ görev alanı eklendi ve 'Sadece Seçili Alanlar' modu açıldı.")

    def _remove_selected_include_zone(self) -> None:
        row = self.lst_include_zones.currentRow()
        if 0 <= row < len(self.config.include_zones):
            self.config.include_zones.pop(row)
            self._apply_filter_changes()

    def _open_region_selector(self) -> None:
        mon = self._get_selected_monitor()
        self._region_selector = RegionSelectorWindow(
            monitor=mon,
            existing_zones=self.config.exclusion_zones,
            mode="exclude",
        )
        self._region_selector.region_selected.connect(self._on_region_drawn)
        self._region_selector.show()

    def _on_region_drawn(self, x: int, y: int, w: int, h: int) -> None:
        idx = len(self.config.exclusion_zones) + 1
        self.config.exclusion_zones.append(
            {"name": f"Hariç Bölge {idx}", "x": x, "y": y, "w": w, "h": h}
        )
        self._apply_filter_changes()
        self.lbl_footer.setText(f"Yeni hariç bölge eklendi ({w}x{h} px).")

    def _add_quick_bottom_left_zone(self) -> None:
        mon = self._get_selected_monitor()
        w = int(round(mon.width * 0.30))
        h = int(round(mon.height * 0.32))
        y = max(0, mon.height - h)
        self.config.exclusion_zones.append(
            {"name": "Sol Alt Sohbet", "x": 0, "y": y, "w": w, "h": h}
        )
        self._apply_filter_changes()
        self.lbl_footer.setText("Sol alt sohbet bölgesi hariç tutuldu.")

    def _remove_selected_zone(self) -> None:
        row = self.lst_zones.currentRow()
        if 0 <= row < len(self.config.exclusion_zones):
            self.config.exclusion_zones.pop(row)
            self._apply_filter_changes()

    def _add_ignored_word(self) -> None:
        raw = self.txt_new_ignored.text().strip()
        if not raw:
            return
        existing_lower = {w.lower() for w in self.config.ignored_texts}
        added = False
        for part in raw.split(","):
            term = part.strip()
            if term and term.lower() not in existing_lower:
                self.config.ignored_texts.append(term)
                existing_lower.add(term.lower())
                added = True
        self.txt_new_ignored.clear()
        if added:
            self._apply_filter_changes()

    def _remove_ignored_word(self) -> None:
        row = self.lst_ignored.currentRow()
        if 0 <= row < len(self.config.ignored_texts):
            self.config.ignored_texts.pop(row)
            self._apply_filter_changes()

    def _build_glossary_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        # Korunan Özel İsimler
        prot_group = QGroupBox("Korunan Özel İsimler (Çevrilmeden Aynen Kalır)")
        pv = QVBoxLayout(prot_group)
        add_prot_row = QHBoxLayout()
        self.txt_new_prot = QLineEdit()
        self.txt_new_prot.setPlaceholderText("Örn: Geralt, Novigrad, Elden Ring, Mana...")
        btn_add_prot = QPushButton("Ekle")
        btn_add_prot.setObjectName("AccentBtn")
        btn_add_prot.clicked.connect(self._add_protected_term)
        btn_del_prot = QPushButton("Seçileni Sil")
        btn_del_prot.clicked.connect(self._remove_protected_term)
        add_prot_row.addWidget(self.txt_new_prot, 1)
        add_prot_row.addWidget(btn_add_prot)
        add_prot_row.addWidget(btn_del_prot)
        pv.addLayout(add_prot_row)

        self.lst_protected = QListWidget()
        self.lst_protected.setMaximumHeight(130)
        pv.addWidget(self.lst_protected)
        layout.addWidget(prot_group)

        # Özel Oyun Terimi Çevirileri
        custom_group = QGroupBox("Özel Oyun Terimleri (İngilizce → Türkçe, 0 ms Eşleşme)")
        cv = QVBoxLayout(custom_group)
        add_c_row = QHBoxLayout()
        self.txt_new_src = QLineEdit()
        self.txt_new_src.setPlaceholderText("İngilizce terim (Örn: Crafting)")
        self.txt_new_dst = QLineEdit()
        self.txt_new_dst.setPlaceholderText("Türkçe karşılığı (Örn: Zanaat)")
        btn_add_c = QPushButton("Ekle")
        btn_add_c.setObjectName("AccentBtn")
        btn_add_c.clicked.connect(self._add_custom_translation)
        btn_del_c = QPushButton("Seçileni Sil")
        btn_del_c.clicked.connect(self._remove_custom_translation)
        add_c_row.addWidget(self.txt_new_src, 1)
        add_c_row.addWidget(self.txt_new_dst, 1)
        add_c_row.addWidget(btn_add_c)
        add_c_row.addWidget(btn_del_c)
        cv.addLayout(add_c_row)

        self.tbl_custom = QTableWidget(0, 2)
        self.tbl_custom.setHorizontalHeaderLabels(["İngilizce Terim", "Türkçe Çevirisi"])
        self.tbl_custom.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_custom.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_custom.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        cv.addWidget(self.tbl_custom)
        layout.addWidget(custom_group, 1)

        return page

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            return
        self.tray = QSystemTrayIcon(_create_app_icon(), self)
        menu = QMenu()
        act_show = QAction("Kontrol Panelini Aç", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_toggle = QAction("Başlat / Durdur (F8)", self)
        act_toggle.triggered.connect(self.toggle_running)
        act_quit = QAction("Çıkış", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_toggle)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._restore_from_tray()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick
            else None
        )
        self.tray.show()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()

    def _quit_app(self) -> None:
        self._force_quit = True
        self.close()

    def closeEvent(self, event) -> None:
        if not self._force_quit and self.tray is not None and self.pipeline.is_running:
            self.hide()
            self.tray.showMessage(
                "GameTranslateTR",
                "Çevirmen arka planda çalışmaya devam ediyor (F8 ile durdurabilirsiniz).",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            event.ignore()
            return
        if self.tray is not None:
            self.tray.hide()
        event.accept()
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _update_lang_hint(self, lang_code: str) -> None:
        code = (lang_code or "EN").upper()
        if code == "JA":
            if is_winrt_language_available("JA"):
                self.lbl_lang_hint.setStyleSheet("color: #34d399; font-size: 11px;")
                self.lbl_lang_hint.setText(
                    "✓ Windows Japonca OCR (ja-JP) hazır — Hiragana, Katakana ve Kanji anlık okunabilir."
                )
            else:
                self.lbl_lang_hint.setStyleSheet("color: #fbbf24; font-size: 11px;")
                self.lbl_lang_hint.setText(
                    "ℹ Japonca yazıları (Hiragana/Katakana/Kanji) en net okumak için: "
                    "Windows Ayarları → Zaman ve Dil → Dil → 'Japonca (日本語)' ekleyin."
                )
            self.lbl_lang_hint.setVisible(True)
        elif code == "KO":
            if is_winrt_language_available("KO"):
                self.lbl_lang_hint.setStyleSheet("color: #34d399; font-size: 11px;")
                self.lbl_lang_hint.setText("✓ Windows Korece OCR (ko-KR) hazır.")
            else:
                self.lbl_lang_hint.setStyleSheet("color: #fbbf24; font-size: 11px;")
                self.lbl_lang_hint.setText(
                    "ℹ Korece için: Windows Ayarları → Zaman ve Dil → Dil → 'Korece (한국어)' ekleyin."
                )
            self.lbl_lang_hint.setVisible(True)
        else:
            self.lbl_lang_hint.setVisible(False)

    def _on_source_lang_changed(self, _index: int) -> None:
        code = str(self.cmb_source_lang.currentData() or "EN")
        self._update_lang_hint(code)
        if not self._loading_ui:
            self._save_settings()

    def _on_engine_changed(self, index: int) -> None:
        if 0 <= index < self.engine_stack.count():
            self.engine_stack.setCurrentIndex(index)
        if not self._loading_ui:
            self._save_settings()

    def _apply_custom_api_preset(self, base_url: str, model: str) -> None:
        self.txt_custom_url.setText(base_url)
        self.txt_custom_model.setText(model)
        self._save_settings()

    def _apply_local_ai_preset(self, base_url: str) -> None:
        self.txt_local_url.setText(base_url)
        self._save_settings()

    def _scan_local_models(self) -> None:
        self._save_settings()
        models = self.translator.list_local_ai_models()
        if not models:
            QMessageBox.warning(
                self,
                "Yerel Modeller Bulunamadı",
                "Yerel sunucudan model listesi alınamadı.\n\n"
                "• Ollama kullanıyorsanız bilgisayarınızda Ollama'nın açık olduğundan emin olun (http://127.0.0.1:11434/v1).\n"
                "• LM Studio kullanıyorsanız 'Local Server' bölümünden sunucuyu başlatın (http://127.0.0.1:1234/v1).",
            )
            return
        current = self.cmb_local_model.currentText().strip()
        self.cmb_local_model.clear()
        for m in models:
            self.cmb_local_model.addItem(m)
        if current in models:
            self.cmb_local_model.setCurrentText(current)
        else:
            self.cmb_local_model.setCurrentIndex(0)
        self._save_settings()
        QMessageBox.information(
            self,
            "Yerel Modeller Bulundu",
            f"{len(models)} adet yerel model bulundu ve listeye eklendi:\n" + ", ".join(models[:10]),
        )

    def _load_config_to_ui(self) -> None:
        self._loading_ui = True
        try:
            lang_idx = self.cmb_source_lang.findData((self.config.source_lang or "EN").upper())
            if lang_idx >= 0:
                self.cmb_source_lang.setCurrentIndex(lang_idx)
            self._update_lang_hint(self.config.source_lang)

            eng = "free" if self.config.prefer_free_engine else self.config.translation_engine
            eng_idx = self.cmb_engine.findData(eng)
            if eng_idx >= 0:
                self.cmb_engine.setCurrentIndex(eng_idx)
                self.engine_stack.setCurrentIndex(eng_idx)

            self.txt_api_key.setText(self.config.deepl_api_key)
            self.txt_gemini_key.setText(self.config.gemini_api_key)
            self.cmb_gemini_model.setCurrentText(self.config.gemini_model)
            self.txt_openai_key.setText(self.config.openai_api_key)
            self.cmb_openai_model.setCurrentText(self.config.openai_model)
            self.txt_custom_url.setText(self.config.custom_api_base_url)
            self.txt_custom_key.setText(self.config.custom_api_key)
            self.txt_custom_model.setText(self.config.custom_api_model)
            self.txt_local_url.setText(self.config.local_ai_base_url)
            self.cmb_local_model.setCurrentText(self.config.local_ai_model)
            self.chk_fallback.setChecked(self.config.enable_free_fallback)

            mon_idx = self.cmb_monitor.findData(self.config.monitor_index)
            if mon_idx >= 0:
                self.cmb_monitor.setCurrentIndex(mon_idx)

            ocr_idx = self.cmb_ocr.findData(self.config.ocr_engine)
            if ocr_idx >= 0:
                self.cmb_ocr.setCurrentIndex(ocr_idx)

            self.spn_interval.setValue(self.config.scan_interval_ms)

            w_idx = self.cmb_ocr_width.findData(self.config.ocr_max_width)
            if w_idx >= 0:
                self.cmb_ocr_width.setCurrentIndex(w_idx)

            self.spn_debounce.setValue(self.config.stability_debounce_ms)
            self.sld_opacity.setValue(int(round(self.config.overlay_opacity * 100)))
            f_idx = self.cmb_font_family.findData(self.config.font_family)
            if f_idx >= 0:
                self.cmb_font_family.setCurrentIndex(f_idx)
            else:
                self.cmb_font_family.setCurrentText(self.config.font_family or "Segoe UI")
            self.sld_font_scale.setValue(int(round(self.config.font_scale * 100)))
            self.chk_adaptive_bg.setChecked(self.config.adaptive_background)
            self.chk_match_text_color.setChecked(self.config.match_text_color)
            self.chk_seamless_overlay.setChecked(self.config.seamless_overlay)
            self.chk_merge_para.setChecked(self.config.merge_paragraphs)
            self.chk_filter_hud.setChecked(self.config.filter_hud_numbers)
            self.chk_cache.setChecked(self.config.enable_cache)
            self.chk_glossary.setChecked(self.config.enable_glossary)
            self.chk_ignore_moving.setChecked(self.config.ignore_moving_texts)
            self.spn_moving_ms.setValue(self.config.moving_filter_ms)
            self.chk_ignore_guilds.setChecked(self.config.ignore_guild_tags)
            mode_idx = self.cmb_trans_mode.findData(self.config.translation_mode)
            if mode_idx >= 0:
                self.cmb_trans_mode.setCurrentIndex(mode_idx)
            self.txt_github_repo.setText(self.config.github_repo)
            self.chk_auto_update.setChecked(self.config.auto_check_updates)
        finally:
            self._loading_ui = False

    def _apply_preset(self, interval_ms: int, debounce_ms: int, ocr_width: int) -> None:
        self.spn_interval.setValue(interval_ms)
        self.spn_debounce.setValue(debounce_ms)
        idx = self.cmb_ocr_width.findData(ocr_width)
        if idx >= 0:
            self.cmb_ocr_width.setCurrentIndex(idx)
        self._save_settings()

    def _save_settings(self) -> None:
        if self._loading_ui:
            return
        self.config.source_lang = str(self.cmb_source_lang.currentData() or "EN").upper()
        self.config.translation_engine = str(self.cmb_engine.currentData() or "deepl")
        self.config.prefer_free_engine = self.config.translation_engine == "free"
        self.config.deepl_api_key = self.txt_api_key.text().strip()
        self.config.gemini_api_key = self.txt_gemini_key.text().strip()
        self.config.gemini_model = self.cmb_gemini_model.currentText().strip() or "gemini-2.5-flash"
        self.config.openai_api_key = self.txt_openai_key.text().strip()
        self.config.openai_model = self.cmb_openai_model.currentText().strip() or "gpt-4o-mini"
        self.config.custom_api_base_url = self.txt_custom_url.text().strip()
        self.config.custom_api_key = self.txt_custom_key.text().strip()
        self.config.custom_api_model = self.txt_custom_model.text().strip()
        self.config.local_ai_base_url = self.txt_local_url.text().strip() or "http://127.0.0.1:11434/v1"
        self.config.local_ai_model = self.cmb_local_model.currentText().strip() or "qwen2.5:3b"
        self.config.enable_free_fallback = self.chk_fallback.isChecked()

        self.config.monitor_index = int(self.cmb_monitor.currentData() or 1)
        self.config.ocr_engine = str(self.cmb_ocr.currentData() or "auto")
        self.config.scan_interval_ms = int(self.spn_interval.value())
        self.config.ocr_max_width = int(self.cmb_ocr_width.currentData() or 1280)
        self.config.stability_debounce_ms = int(self.spn_debounce.value())
        self.config.overlay_opacity = self.sld_opacity.value() / 100.0
        cur_f_idx = self.cmb_font_family.currentIndex()
        cur_f_txt = self.cmb_font_family.currentText().strip()
        if (
            cur_f_idx >= 0
            and self.cmb_font_family.itemText(cur_f_idx) == cur_f_txt
            and self.cmb_font_family.itemData(cur_f_idx)
        ):
            self.config.font_family = str(self.cmb_font_family.itemData(cur_f_idx))
        else:
            self.config.font_family = cur_f_txt or "Segoe UI"
        self.config.font_scale = self.sld_font_scale.value() / 100.0
        self.config.adaptive_background = self.chk_adaptive_bg.isChecked()
        self.config.match_text_color = self.chk_match_text_color.isChecked()
        self.config.seamless_overlay = self.chk_seamless_overlay.isChecked()
        self.config.merge_paragraphs = self.chk_merge_para.isChecked()
        self.config.filter_hud_numbers = self.chk_filter_hud.isChecked()
        self.config.enable_cache = self.chk_cache.isChecked()
        self.config.enable_glossary = self.chk_glossary.isChecked()
        self.config.ignore_moving_texts = self.chk_ignore_moving.isChecked()
        self.config.moving_filter_ms = int(self.spn_moving_ms.value())
        self.config.ignore_guild_tags = self.chk_ignore_guilds.isChecked()
        self.config.translation_mode = str(self.cmb_trans_mode.currentData() or "exclude")
        raw_repo = self.txt_github_repo.text().strip()
        slug = normalize_repo_slug(raw_repo)
        self.config.github_repo = slug if slug else raw_repo
        self.config.auto_check_updates = self.chk_auto_update.isChecked()
        self.config.save(self.config_path)

        # Monitör geometrisini overlay'e bildir
        for mon in self._monitors:
            if mon.index == self.config.monitor_index:
                self.on_monitor_changed(mon)
                break

        self.on_overlay_config_changed(self.config)
        self.pipeline.update_config(self.config)
        self.lbl_footer.setText("Ayarlar kaydedildi ve anlık uygulandı.")

    def _check_updates_async(self, manual: bool = True) -> None:
        if self._update_busy:
            return
        if manual:
            self._save_settings()
        repo = self.config.github_repo.strip()
        if not repo:
            if manual:
                QMessageBox.information(
                    self,
                    "GitHub Deposu Ayarlanmadı",
                    "Otomatik güncelleme için 'Hız & Görünüm' sekmesindeki GitHub Depo alanına\n"
                    "'kullaniciadi/GameTranslateTR' (veya GitHub linkinizi) girip kaydedin.",
                )
            return

        self._update_busy = True
        self.btn_check_update.setEnabled(False)
        if manual:
            self.lbl_footer.setText("GitHub üzerinden güncellemeler denetleniyor...")

        import threading

        def _worker() -> None:
            info = check_for_updates(repo, current_version=APP_VERSION)
            self.update_check_signal.emit(info, manual)

        threading.Thread(target=_worker, name="GitHubUpdateCheck", daemon=True).start()

    def _on_update_check_finished(self, info: UpdateInfo, manual: bool) -> None:
        self._update_busy = False
        self.btn_check_update.setEnabled(True)

        if info.error:
            if manual:
                QMessageBox.warning(self, "Güncelleme Denetimi", info.error)
                self.lbl_footer.setText(f"Güncelleme hatası: {info.error}")
            return

        if info.available:
            self._pending_update = info
            self.lbl_update_banner.setText(
                f"✨ Yeni sürüm hazır: v{info.latest_version} (Mevcut: v{info.current_version}) — "
                f"API anahtarlarınız ve ayarlarınız korunur."
            )
            self.update_banner.setVisible(True)
            self.lbl_footer.setText(f"Yeni sürüm bulundu: v{info.latest_version}")
            if manual:
                notes_preview = (info.release_notes[:420] + "...") if len(info.release_notes) > 420 else info.release_notes
                detail = f"\n\nDeğişiklikler:\n{notes_preview}" if notes_preview else ""
                ans = QMessageBox.question(
                    self,
                    "Yeni Güncelleme Bulundu",
                    f"Yeni sürüm hazır: v{info.latest_version} (Mevcut: v{info.current_version}){detail}\n\n"
                    "Şimdi indirip otomatik güncellemek ister misiniz?\n"
                    "(API anahtarlarınız, sözlüğünüz ve önbelleğiniz korunur.)",
                )
                if ans == QMessageBox.StandardButton.Yes:
                    self._apply_pending_update()
        else:
            self.update_banner.setVisible(False)
            if manual:
                QMessageBox.information(
                    self,
                    "Uygulama Güncel",
                    f"Zaten en güncel sürümü kullanıyorsunuz! (v{info.current_version})",
                )
                self.lbl_footer.setText(f"Uygulama güncel (v{info.current_version}).")

    def _apply_pending_update(self) -> None:
        if self._update_busy or self._pending_update is None or not self._pending_update.download_url:
            return
        self._update_busy = True
        self.btn_apply_update.setEnabled(False)
        self.btn_check_update.setEnabled(False)
        self.btn_apply_update.setText("⏳ İndiriliyor...")
        self.lbl_footer.setText("Güncelleme indiriliyor ve uygulanıyor (lütfen bekleyin)...")

        if self.pipeline.is_running:
            self.pipeline.stop(clear_overlay=True)

        url = self._pending_update.download_url
        target_ver = self._pending_update.latest_version
        install_dir = self.config_path.resolve().parent

        import threading

        def _worker() -> None:
            try:
                count, reqs_changed = download_and_apply_update(url, install_dir)
                extra = " (bağımlılıklar da güncellendi)" if reqs_changed else ""
                self.update_apply_signal.emit(
                    True,
                    f"v{target_ver} başarıyla yüklendi ({count} dosya güncellendi{extra}).",
                )
            except Exception as exc:
                self.update_apply_signal.emit(False, str(exc))

        threading.Thread(target=_worker, name="GitHubUpdateApply", daemon=True).start()

    def _on_update_apply_finished(self, ok: bool, msg: str) -> None:
        self._update_busy = False
        self.btn_apply_update.setEnabled(True)
        self.btn_check_update.setEnabled(True)
        self.btn_apply_update.setText("⬇ Şimdi Güncelle")

        if not ok:
            QMessageBox.warning(self, "Güncelleme Başarısız", f"Güncelleme uygulanamadı:\n{msg}")
            self.lbl_footer.setText(f"Güncelleme başarısız: {msg}")
            return

        self.update_banner.setVisible(False)
        self.lbl_footer.setText(msg)
        ans = QMessageBox.question(
            self,
            "Güncelleme Tamamlandı",
            f"{msg}\n\nYeni sürümü hemen başlatmak için uygulama yeniden açılsın mı?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._restart_application()

    def _restart_application(self) -> None:
        import subprocess
        import sys

        install_dir = self.config_path.resolve().parent
        main_py = install_dir / "main.py"
        try:
            subprocess.Popen([sys.executable, str(main_py)], cwd=str(install_dir))
        except Exception as exc:
            logger.warning("Otomatik yeniden başlatma başarısız: %s", exc)
        self._quit_app()

    def _test_active_engine(self) -> None:
        self._save_settings()
        ok, msg, used, limit = self.translator.test_active_engine()
        if ok and limit > 0:
            pct = min(100, int(round(used / limit * 100)))
            self.prg_quota.setValue(pct)
            self.lbl_quota.setText(f"DeepL Kotası: {used:,} / {limit:,} karakter (%{pct})")
        if ok:
            QMessageBox.information(self, "Bağlantı Testi", msg)
        else:
            QMessageBox.warning(self, "Bağlantı Testi", msg)

    def _clear_cache(self) -> None:
        self.cache.clear()
        self._refresh_cache_count()
        self.pipeline.trigger_force_scan()

    def _refresh_cache_count(self) -> None:
        self.lbl_cache_count.setText(f"Önbellekte: {self.cache.count():,} çeviri")

    def _refresh_glossary_views(self) -> None:
        self.lst_protected.clear()
        for term in self.glossary.protected_terms:
            self.lst_protected.addItem(term)

        items = list(self.glossary.custom_translations.items())
        self.tbl_custom.setRowCount(len(items))
        for row, (src, dst) in enumerate(items):
            self.tbl_custom.setItem(row, 0, QTableWidgetItem(src))
            self.tbl_custom.setItem(row, 1, QTableWidgetItem(dst))

    def _persist_glossary(self) -> None:
        self.glossary.save(self.glossary_path)
        self._refresh_glossary_views()
        self.pipeline.trigger_force_scan()

    def _add_protected_term(self) -> None:
        term = self.txt_new_prot.text().strip()
        if not term:
            return
        terms = list(self.glossary.protected_terms) + [term]
        self.glossary.update(terms, self.glossary.custom_translations)
        self.txt_new_prot.clear()
        self._persist_glossary()

    def _remove_protected_term(self) -> None:
        item = self.lst_protected.currentItem()
        if item is None:
            return
        val = item.text()
        terms = [t for t in self.glossary.protected_terms if t != val]
        self.glossary.update(terms, self.glossary.custom_translations)
        self._persist_glossary()

    def _add_custom_translation(self) -> None:
        src = self.txt_new_src.text().strip()
        dst = self.txt_new_dst.text().strip()
        if not src or not dst:
            return
        mapping = dict(self.glossary.custom_translations)
        mapping[src] = dst
        self.glossary.update(self.glossary.protected_terms, mapping)
        self.txt_new_src.clear()
        self.txt_new_dst.clear()
        self._persist_glossary()

    def _remove_custom_translation(self) -> None:
        row = self.tbl_custom.currentRow()
        if row < 0:
            return
        src_item = self.tbl_custom.item(row, 0)
        if src_item is None:
            return
        mapping = dict(self.glossary.custom_translations)
        mapping.pop(src_item.text(), None)
        self.glossary.update(self.glossary.protected_terms, mapping)
        self._persist_glossary()

    def toggle_running(self) -> None:
        if self.pipeline.is_running:
            self.pipeline.stop(clear_overlay=True)
            self.btn_toggle.setText("▶  Çeviriyi Başlat (F8)")
            self.btn_toggle.setObjectName("PrimaryBtn")
        else:
            self._save_settings()
            self.pipeline.start()
            self.btn_toggle.setText("⏹  Çeviriyi Durdur (F8)")
            self.btn_toggle.setObjectName("StopBtn")
        self.btn_toggle.style().unpolish(self.btn_toggle)
        self.btn_toggle.style().polish(self.btn_toggle)

    def force_scan(self) -> None:
        if not self.pipeline.is_running:
            self.toggle_running()
        else:
            self.pipeline.trigger_force_scan()

    def toggle_overlay_visibility(self) -> None:
        self._overlay_visible = not self._overlay_visible
        self.on_overlay_visibility_changed(self._overlay_visible)
        self.pipeline.set_overlay_visible(self._overlay_visible)
        self.btn_overlay.setText(
            "👁 Katman: Açık (F10)" if self._overlay_visible else "🚫 Katman: Gizli (F10)"
        )

    def update_stats_ui(self, stats: PipelineStats) -> None:
        self.val_total_ms.setText(f"{stats.total_ms:.0f} ms")
        self.val_ocr_ms.setText(f"{stats.ocr_ms:.0f} ms")
        self.val_trans_ms.setText(f"{stats.translate_ms:.0f} ms")
        self.val_cache_rate.setText(f"%{stats.cache_hit_rate:.0f}")
        self.val_provider.setText(stats.active_provider)
        self.val_blocks.setText(f"{stats.active_blocks} blok")

        excl_txt = "Aktif (Sıfır Titreme)" if stats.capture_excluded else "Standart"
        self.lbl_engine_info.setText(
            f"Yakalama: {stats.capture_backend} | OCR: {stats.ocr_backend} | "
            f"Koruma: {excl_txt} | Oturum DeepL: {stats.session_chars_sent:,} krk"
        )
        self.lbl_error.setText(stats.last_error if stats.last_error else "")
        self.lbl_footer.setText(
            f"Durum: {stats.provider_status} | Atlanan sabit kare: {stats.frames_skipped_unchanged}"
        )
        self._refresh_cache_count()
