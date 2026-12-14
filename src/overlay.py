"""Tıklama geçirgen, sıfır titremeli, tam ekran şeffaf çeviri katmanı (PyQt6).

Özellikler:
- Tamamen tıklama geçirgen (mouse/klavye oyuna doğrudan geçer)
- Windows 10/11'de WDA_EXCLUDEFROMCAPTURE ile ekran yakalamadan görünmez (sıfır self-OCR!)
- Orijinal İngilizce metnin arka plan rengine uyum sağlayarak yazıyı temizce kapatır
- Türkçe metin daha uzunsa fontu ve kutuyu akıllıca ölçekleyip taşmadan çizer
"""

from __future__ import annotations

import logging
from typing import Callable, List, Optional, Tuple

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QTextOption
from PyQt6.QtWidgets import QWidget

from .config import AppConfig
from .models import TranslatedBlock
from .win32_utils import (
    IS_WINDOWS,
    OVERLAY_COLORKEY_RGB,
    apply_colorkey_opacity,
    exclude_window_from_capture,
    make_window_click_through,
)

logger = logging.getLogger(__name__)


class TranslationOverlayWindow(QWidget):
    """Seçilen monitörün tamamını kaplayan şeffaf, tıklama geçirgen çeviri katmanı."""

    def __init__(
        self,
        config: AppConfig,
        on_capture_excluded_changed: Optional[Callable[[bool], None]] = None,
    ) -> None:
        super().__init__(None)
        self.config = config
        self._on_capture_excluded_changed = on_capture_excluded_changed
        self._blocks: List[TranslatedBlock] = []
        self._overlay_enabled: bool = True
        self._capture_excluded: bool = False
        self._monitor_rect: Tuple[int, int, int, int] = (0, 0, 1920, 1080)
        self._win32_applied_once: bool = False
        self._use_colorkey: bool = IS_WINDOWS

        self.setWindowTitle("GameTranslateTR Overlay")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        # Windows'ta WA_TranslucentBackground (UpdateLayeredWindow) yerine LWA_COLORKEY
        # kullanarak Windows 10'da WDA_EXCLUDEFROMCAPTURE=True (SIFIR TİTREME) sağlıyoruz!
        if self._use_colorkey:
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    @property
    def is_capture_excluded(self) -> bool:
        return self._capture_excluded

    def apply_monitor_geometry(self, left: int, top: int, width: int, height: int) -> None:
        self._monitor_rect = (left, top, width, height)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        self.setGeometry(
            int(round(left / dpr)),
            int(round(top / dpr)),
            int(round(width / dpr)),
            int(round(height / dpr)),
        )
        # Windows'ta çoklu monitörde fiziksel koordinatları birebir uygula
        if self.isVisible():
            self._sync_win32_rect()

    def _sync_win32_rect(self) -> None:
        import sys

        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            from ctypes import wintypes

            left, top, width, height = self._monitor_rect
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.SetWindowPos.restype = wintypes.BOOL
            user32.SetWindowPos(
                wintypes.HWND(int(self.winId())),
                wintypes.HWND(-1),  # HWND_TOPMOST
                int(left),
                int(top),
                int(width),
                int(height),
                0x0010,  # SWP_NOACTIVATE
            )
        except Exception:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._win32_applied_once:
            self._win32_applied_once = True
            # İlk açılışta hemen tıklama geçirgen + color-key uygula, ardından DWM hazır olunca dışlamayı doğrula
            hwnd = int(self.winId())
            make_window_click_through(hwnd, opacity=self.config.overlay_opacity)
            QTimer.singleShot(100, lambda: self._apply_win32_flags(attempt=1))

    def _apply_win32_flags(self, attempt: int = 1) -> None:
        hwnd = int(self.winId())
        self._sync_win32_rect()
        make_window_click_through(hwnd, opacity=self.config.overlay_opacity)
        ok, err_code = exclude_window_from_capture(hwnd)
        self._capture_excluded = ok
        if ok:
            logger.info(
                "Overlay penceresi aktif (HWND=%s, WDA_EXCLUDEFROMCAPTURE=True — Sıfır Titreme!)",
                hwnd,
            )
            if self._on_capture_excluded_changed is not None:
                self._on_capture_excluded_changed(True)
        elif attempt < 3:
            QTimer.singleShot(250, lambda: self._apply_win32_flags(attempt=attempt + 1))
        else:
            logger.warning(
                "WDA_EXCLUDEFROMCAPTURE etkinleştirilemedi (HWND=%s, Win32 hata=%s). "
                "Standart yedek koruma devrede.",
                hwnd,
                err_code,
            )
            if self._on_capture_excluded_changed is not None:
                self._on_capture_excluded_changed(False)

    def update_config(self, config: AppConfig) -> None:
        self.config = config
        if self._use_colorkey and self.isVisible():
            apply_colorkey_opacity(
                int(self.winId()), OVERLAY_COLORKEY_RGB, opacity=self.config.overlay_opacity
            )
        self.update()

    def set_overlay_enabled(self, enabled: bool) -> None:
        self._overlay_enabled = enabled
        self.repaint()

    def set_temp_hidden(self, hidden: bool) -> None:
        """WDA_EXCLUDEFROMCAPTURE desteklenmeyen çok eski Windows 10'da anlık gizleme/gösterme."""
        if self._use_colorkey:
            apply_colorkey_opacity(
                int(self.winId()),
                OVERLAY_COLORKEY_RGB,
                opacity=0.0 if hidden else self.config.overlay_opacity,
            )
        else:
            self.setWindowOpacity(0.0 if hidden else 1.0)
            self.repaint()

    def set_blocks(self, blocks: List[TranslatedBlock]) -> None:
        self._blocks = blocks
        if not blocks:
            self.repaint()
        else:
            self.update()

    def _fit_font_and_rect(
        self,
        text: str,
        x: int,
        y: int,
        w: int,
        h: int,
        line_h: int,
        canvas_w: int,
        canvas_h: int,
    ) -> Tuple[QFont, QRect]:
        """Türkçe metni oyunun doğal yazı boyutuna uygun ve komşu butonlara taşmadan sığdırır."""
        pad = 2 if self.config.seamless_overlay else max(2, min(6, self.config.box_padding))
        is_single_line_orig = h <= max(line_h * 1.55, 34)

        # OCR kutusu üst/alt boşluk ve ikon parlaklığı yüzünden gerçek harf boyutundan ~1.5x büyüktür.
        # Ayrıca tek satırlık menü butonlarında şişmiş OCR yüksekliğini doğal menü boyutuna sınırla.
        effective_lh = line_h
        if is_single_line_orig and len(text) >= 4:
            # Uzun bir kelimede kutu yüksekliği genişliğe göre anormal şişmişse kırp
            max_sane_lh = max(18, int(w / max(2.2, len(text) * 0.28)))
            effective_lh = min(effective_lh, max_sane_lh, 30)

        base_px = int(round(max(11, effective_lh * 0.62) * self.config.font_scale))
        max_px = min(self.config.max_font_size, 22 if is_single_line_orig else self.config.max_font_size)
        min_px = max(10, self.config.min_font_size)
        px_size = max(min_px, min(max_px, base_px))

        # Orijinal yazıyı örtecek sıkı ve temiz kutu
        box_w = max(w + pad * 2 + 2, 34)
        box_h = max(h + pad * 2, 18)

        # Komşu sütunlara ve alt satırdaki butonlara taşmayı önlemek için genişlemeyi kısıtla
        if is_single_line_orig:
            max_expand_w = min(canvas_w - 8, int(max(box_w * 1.28, box_w + 38)))
            max_expand_h = box_h + 2
        else:
            max_expand_w = min(canvas_w - 8, int(max(box_w * 1.18, box_w + 40)))
            max_expand_h = min(canvas_h - 8, int(box_h * 1.15) + 6)

        font = QFont(self.config.font_family)
        font.setWeight(QFont.Weight.Medium)

        final_w = box_w
        final_h = box_h
        fitted = False

        # 1. Önce orijinal yüksekliği bozmadan fontu küçülterek sığdırmayı dene
        cur_px = px_size
        while cur_px >= min_px:
            font.setPixelSize(cur_px)
            fm = QFontMetrics(font)

            if is_single_line_orig:
                # Tek satır buton metnini önce tek satırda sığdırmaya çalış
                single_w = fm.horizontalAdvance(text) + pad * 2 + 6
                single_h = fm.height() + pad * 2
                if single_w <= box_w and single_h <= max_expand_h:
                    final_w = box_w
                    final_h = max(box_h, single_h)
                    fitted = True
                    break
                if single_w <= max_expand_w and single_h <= max_expand_h:
                    final_w = single_w
                    final_h = max(box_h, single_h)
                    fitted = True
                    break
            else:
                test_rect = fm.boundingRect(
                    0,
                    0,
                    max(24, box_w - pad * 2),
                    10000,
                    int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                    text,
                )
                needed_h = test_rect.height() + pad * 2 + 2
                if needed_h <= max_expand_h:
                    final_w = box_w
                    final_h = max(box_h, needed_h)
                    fitted = True
                    break

            cur_px -= 1

        # 2. En küçük fontta bile hâlâ dar kalıyorsa hafif genişle + satır kaydır
        if not fitted:
            font.setPixelSize(min_px)
            fm = QFontMetrics(font)
            final_w = max_expand_w
            test_rect = fm.boundingRect(
                0,
                0,
                max(24, final_w - pad * 2),
                10000,
                int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                text,
            )
            final_h = max(box_h, min(test_rect.height() + pad * 2 + 2, box_h + 18))

        # Kutuyu ekran sınırları içinde tut
        draw_x = max(2, min(x - pad - 1, canvas_w - final_w - 2))
        draw_y = max(2, min(y - pad, canvas_h - final_h - 2))
        return font, QRect(draw_x, draw_y, final_w, final_h)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        if self._use_colorkey:
            # Boş alanları şeffaf anahtar renkle temizle (kutu yoksa ekran tamamen şeffaf kalır)
            painter.fillRect(self.rect(), QColor(*OVERLAY_COLORKEY_RGB))

        if not self._overlay_enabled or not self._blocks:
            painter.end()
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        dpr = max(1.0, float(self.devicePixelRatioF()))
        canvas_w = self.width()
        canvas_h = self.height()
        # Windows LWA_COLORKEY modunda pencere opaklığı donanımdan (LWA_ALPHA) uygulanır;
        # kutuların içi tam opak çizilir ki anahtar renk asla sızmasın.
        alpha = 255 if self._use_colorkey else max(80, min(255, int(round(self.config.overlay_opacity * 255))))

        single_opt = QTextOption()
        single_opt.setWrapMode(QTextOption.WrapMode.WordWrap)
        single_opt.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        multi_opt = QTextOption()
        multi_opt.setWrapMode(QTextOption.WrapMode.WordWrap)
        multi_opt.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        pad = 2 if self.config.seamless_overlay else max(2, min(6, self.config.box_padding))

        for blk in self._blocks:
            x = int(round(blk.bbox.x / dpr))
            y = int(round(blk.bbox.y / dpr))
            w = max(12, int(round(blk.bbox.w / dpr)))
            h = max(12, int(round(blk.bbox.h / dpr)))
            line_h = max(12, int(round(blk.line_height / dpr)))
            is_single_line = h <= max(line_h * 1.55, 34)

            font, rect = self._fit_font_and_rect(
                blk.translated_text, x, y, w, h, line_h, canvas_w, canvas_h
            )

            if self.config.adaptive_background:
                r, g, b = blk.bg_color
                if blk.is_light_bg:
                    bg_color = QColor(min(255, r + 8), min(255, g + 8), min(255, b + 8), alpha)
                    default_fg = QColor(14, 16, 22, 255)
                    border_color = QColor(40, 44, 52, 255 if self._use_colorkey else 45)
                else:
                    # RGB(1,2,3) anahtar rengiyle asla çakışmaması için alt sınır >= (8,10,14)
                    bg_color = QColor(max(8, r), max(10, g), max(14, b), alpha)
                    default_fg = QColor(246, 248, 252, 255)
                    border_color = QColor(42, 50, 64, 255 if self._use_colorkey else 35)
            else:
                bg_color = QColor(12, 15, 22, alpha)
                default_fg = QColor(246, 248, 252, 255)
                border_color = QColor(48, 62, 90, 255 if self._use_colorkey else 55)

            # Orijinal oyun metin rengini uygula (Diablo yeşil/mavi/altın/gri/beyaz vb.)
            if self.config.match_text_color and blk.fg_color is not None:
                fr, fg, fb = blk.fg_color
                # Color-key RGB(1,2,3) çakışmasına karşı güvenli alt sınır
                if (fr, fg, fb) == OVERLAY_COLORKEY_RGB:
                    fg_color = default_fg
                else:
                    fg_color = QColor(fr, fg, fb, 255)
            else:
                fg_color = default_fg

            path = QPainterPath()
            radius = 2.0 if self.config.seamless_overlay else 4.0
            path.addRoundedRect(QRectF(rect), radius, radius)
            painter.fillPath(path, bg_color)
            if not (self.config.seamless_overlay and self.config.adaptive_background):
                painter.setPen(QPen(border_color, 1.0))
                painter.drawPath(path)

            inner = QRectF(
                rect.x() + pad,
                rect.y() + max(1, pad - 1),
                max(8, rect.width() - pad * 2),
                max(8, rect.height() - max(2, (pad - 1) * 2)),
            )

            text_opt = single_opt if is_single_line else multi_opt
            painter.setFont(font)
            # Koyu temada ince metin gölgesi ile renkli oyun yazılarını cam gibi netleştir
            if not (self.config.adaptive_background and blk.is_light_bg):
                painter.setPen(QColor(0, 0, 0, 185))
                shadow_rect = QRectF(inner.x() + 1, inner.y() + 1, inner.width(), inner.height())
                painter.drawText(shadow_rect, blk.translated_text, text_opt)

            painter.setPen(fg_color)
            painter.drawText(inner, blk.translated_text, text_opt)

        painter.end()
