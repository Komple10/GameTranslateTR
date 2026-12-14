"""Ekrandan fare ile sürükleyerek çevrilecek (yeşil) veya hariç tutulacak (kırmızı) alan seçme penceresi.

Windows Ekran Alıntısı Aracı (Snipping Tool) gibi çalışır:
- Seçili monitörün anlık görüntüsünü dondurup opak tam ekran pencerede gösterir.
- Böylece fare tıklaması/sürükleme asla oyuna kaçmaz, oyun kamerası dönmez ve
  Windows DPI ölçeklendirmesi (%100/%125/%150) ne olursa olsun birebir piksel koordinatı üretir.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QWidget

from .models import MonitorInfo

logger = logging.getLogger(__name__)


def _grab_monitor_pixmap(monitor: MonitorInfo) -> Optional[QPixmap]:
    """Seçili monitörün anlık görüntüsünü QPixmap olarak yakalar."""
    try:
        import mss

        with mss.mss() as sct:
            rect = {
                "left": int(monitor.left),
                "top": int(monitor.top),
                "width": int(monitor.width),
                "height": int(monitor.height),
            }
            raw = sct.grab(rect)
            qimg = QImage(
                raw.bgra,
                raw.width,
                raw.height,
                raw.width * 4,
                QImage.Format.Format_ARGB32,
            ).copy()
            return QPixmap.fromImage(qimg)
    except Exception as exc:
        logger.debug("Alan seçici ekran görüntüsü alınamadı: %s", exc)
        return None


def _find_matching_qscreen(monitor: MonitorInfo):
    """Fiziksel monitör koordinatlarına en yakın Qt QScreen nesnesini bulur."""
    screens = QApplication.screens()
    if not screens:
        return None

    mon_cx = monitor.left + monitor.width * 0.5
    mon_cy = monitor.top + monitor.height * 0.5
    best_screen = screens[0]
    best_dist = float("inf")

    for scr in screens:
        g = scr.geometry()
        dpr = max(1.0, float(scr.devicePixelRatio()))
        # Hem mantıksal hem fiziksel merkezle karşılaştır
        for sx, sy, sw, sh in (
            (g.x(), g.y(), g.width(), g.height()),
            (g.x() * dpr, g.y() * dpr, g.width() * dpr, g.height() * dpr),
        ):
            cx = sx + sw * 0.5
            cy = sy + sh * 0.5
            dist = abs(cx - mon_cx) + abs(cy - mon_cy)
            if dist < best_dist:
                best_dist = dist
                best_screen = scr
    return best_screen


class RegionSelectorWindow(QWidget):
    """Seçilen monitör üzerinde dondurulmuş ekran görüntüsüyle kesin alan seçici."""

    region_selected = pyqtSignal(int, int, int, int)  # fiziksel piksel: x, y, w, h

    def __init__(
        self,
        monitor: MonitorInfo,
        existing_zones: Optional[List[Dict[str, Any]]] = None,
        mode: str = "include",
    ) -> None:
        super().__init__(None)
        self.monitor = monitor
        self.existing_zones = existing_zones or []
        self.mode = "include" if mode == "include" else "exclude"
        self._dragging = False
        self._start_pt = QPoint()
        self._cur_pt = QPoint()
        self._bg_pixmap: Optional[QPixmap] = _grab_monitor_pixmap(monitor)

        self.setWindowTitle(
            "Çevrilecek Alanı Seçin" if self.mode == "include" else "Hariç Tutulacak Alanı Seçin"
        )
        # Opak, çerçevesiz, en üstte normal pencere — tıklama asla oyuna kaçmaz!
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        if self._bg_pixmap is None:
            self.setWindowOpacity(0.55)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        # Önce Qt'nin kendi ekran geometrisini kullanarak doğru monitöre yerleştir
        target_screen = _find_matching_qscreen(monitor)
        if target_screen is not None:
            self.setGeometry(target_screen.geometry())
        else:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            self.setGeometry(
                int(round(monitor.left / dpr)),
                int(round(monitor.top / dpr)),
                int(round(monitor.width / dpr)),
                int(round(monitor.height / dpr)),
            )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if sys.platform.startswith("win"):
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.WinDLL("user32", use_last_error=True)
                hwnd = wintypes.HWND(int(self.winId()))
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
                    hwnd,
                    wintypes.HWND(-1),  # HWND_TOPMOST
                    int(self.monitor.left),
                    int(self.monitor.top),
                    int(self.monitor.width),
                    int(self.monitor.height),
                    0x0040,  # SWP_SHOWWINDOW
                )
                user32.SetForegroundWindow.argtypes = [wintypes.HWND]
                user32.SetForegroundWindow.restype = wintypes.BOOL
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.close()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_pt = event.position().toPoint()
            self._cur_pt = self._start_pt
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._cur_pt = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._cur_pt = event.position().toPoint()
            rect = QRect(self._start_pt, self._cur_pt).normalized()
            if rect.width() >= 15 and rect.height() >= 15:
                cw = max(1, self.width())
                ch = max(1, self.height())
                # Oransal dönüşüm: Windows DPI (%100/%125/%150) ne olursa olsun birebir fiziksel piksel verir!
                px_x = max(0, int(round(rect.x() * self.monitor.width / float(cw))))
                px_y = max(0, int(round(rect.y() * self.monitor.height / float(ch))))
                px_w = max(
                    1,
                    min(
                        self.monitor.width - px_x,
                        int(round(rect.width() * self.monitor.width / float(cw))),
                    ),
                )
                px_h = max(
                    1,
                    min(
                        self.monitor.height - px_y,
                        int(round(rect.height() * self.monitor.height / float(ch))),
                    ),
                )
                self.region_selected.emit(px_x, px_y, px_w, px_h)
            self.close()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Dondurulmuş oyun ekran görüntüsünü çiz + hafif karartma
        if self._bg_pixmap is not None:
            painter.drawPixmap(self.rect(), self._bg_pixmap)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 105))
        else:
            painter.fillRect(self.rect(), QColor(12, 16, 24, 210))

        cw = max(1, self.width())
        ch = max(1, self.height())
        sx = cw / float(max(1, self.monitor.width))
        sy = ch / float(max(1, self.monitor.height))
        is_inc = self.mode == "include"

        fill_existing = QColor(34, 197, 94, 70) if is_inc else QColor(220, 38, 38, 70)
        border_existing = QColor(74, 222, 128, 235) if is_inc else QColor(248, 113, 113, 225)
        border_active = QColor(134, 239, 172, 255) if is_inc else QColor(250, 204, 21, 255)

        # 2. Mevcut seçili bölgeleri göster
        for z in self.existing_zones:
            zr = QRect(
                int(round(int(z.get("x", 0)) * sx)),
                int(round(int(z.get("y", 0)) * sy)),
                int(round(int(z.get("w", 0)) * sx)),
                int(round(int(z.get("h", 0)) * sy)),
            )
            painter.fillRect(zr, fill_existing)
            painter.setPen(QPen(border_existing, 2, Qt.PenStyle.DashLine))
            painter.drawRect(zr)
            painter.setPen(QColor(255, 255, 255, 240))
            painter.drawText(
                zr.adjusted(6, 4, -6, -4),
                Qt.AlignmentFlag.AlignTop,
                str(z.get("name", "Alan")),
            )

        # 3. Kullanıcının çizdiği aktif seçim kutusu (içini aydınlık/orijinal göster — Snipping Tool gibi!)
        if self._dragging:
            sel = QRect(self._start_pt, self._cur_pt).normalized()
            if self._bg_pixmap is not None and sel.width() > 2 and sel.height() > 2:
                src_rect = QRect(
                    int(round(sel.x() * self._bg_pixmap.width() / float(cw))),
                    int(round(sel.y() * self._bg_pixmap.height() / float(ch))),
                    max(1, int(round(sel.width() * self._bg_pixmap.width() / float(cw)))),
                    max(1, int(round(sel.height() * self._bg_pixmap.height() / float(ch)))),
                )
                painter.drawPixmap(sel, self._bg_pixmap, src_rect)
            painter.fillRect(sel, QColor(34, 197, 94, 35) if is_inc else QColor(239, 68, 68, 45))
            painter.setPen(QPen(border_active, 2.5))
            painter.drawRect(sel)
            px_w = int(round(sel.width() / max(0.0001, sx)))
            px_h = int(round(sel.height() / max(0.0001, sy)))
            painter.setPen(QColor(254, 240, 138))
            painter.drawText(sel.x() + 6, max(20, sel.y() - 6), f"{px_w} x {px_h} px")

        # 4. Üst yönlendirme bandı
        banner_w = min(760, self.width() - 40)
        banner_rect = QRect((self.width() - banner_w) // 2, 22, banner_w, 44)
        painter.fillRect(banner_rect, QColor(15, 23, 42, 238))
        painter.setPen(QPen(border_existing, 1.8))
        painter.drawRect(banner_rect)
        f = QFont("Segoe UI", 11)
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor(248, 250, 252))
        banner_text = (
            "Çevrilmesini İSTEDİĞİNİZ alanı fare ile sürükleyip seçin  •  İptal: ESC veya Sağ Tık"
            if is_inc
            else "Çevrilmemesini istediğiniz alanı fare ile sürükleyip seçin  •  İptal: ESC veya Sağ Tık"
        )
        painter.drawText(banner_rect, Qt.AlignmentFlag.AlignCenter, banner_text)

        painter.end()
