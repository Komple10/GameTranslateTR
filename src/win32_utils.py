"""Windows API yardımcıları:
- Yüksek DPI (Per-Monitor V2) farkındalığı
- Color-Key + Opaklık katmanlı pencere (LWA_COLORKEY | LWA_ALPHA) — Windows 10'da
  WA_TranslucentBackground'ın (UpdateLayeredWindow) yol açtığı Win32 Hata=8 sorununu çözer!
- Tıklama geçirgenliği (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
- Ekran yakalamadan donanım gizleme (WDA_EXCLUDEFROMCAPTURE) — SIFIR TİTREME!
"""

from __future__ import annotations

import logging
import sys
from typing import Tuple

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

# Win32 sabitleri
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

# Anti-aliased koyu köşelerde pembe hale bırakmamak için koyu anahtar renk (RGB 1, 2, 3)
OVERLAY_COLORKEY_RGB: Tuple[int, int, int] = (1, 2, 3)


def rgb_to_colorref(r: int, g: int, b: int) -> int:
    """Windows COLORREF (0x00BBGGRR) değerini üretir."""
    return ((b & 0xFF) << 16) | ((g & 0xFF) << 8) | (r & 0xFF)


def enable_high_dpi_awareness() -> bool:
    """Windows ölçeklendirmesi (%125, %150 vb.) altında birebir piksel koordinatları sağlar."""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
            if user32.SetProcessDpiAwarenessContext(
                ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            ):
                return True
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return True
    except Exception as exc:
        logger.debug("DPI awareness ayarlanamadı: %s", exc)
        return False


def apply_colorkey_opacity(
    hwnd: int,
    colorkey_rgb: Tuple[int, int, int] = OVERLAY_COLORKEY_RGB,
    opacity: float = 0.98,
) -> bool:
    """Pencereye LWA_COLORKEY | LWA_ALPHA uygular (UpdateLayeredWindow olmadan tam şeffaflık)."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.COLORREF,
            wintypes.BYTE,
            wintypes.DWORD,
        ]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL

        alpha_byte = max(0, min(255, int(round(opacity * 255))))
        cref = rgb_to_colorref(*colorkey_rgb)
        return bool(
            user32.SetLayeredWindowAttributes(
                wintypes.HWND(hwnd),
                wintypes.COLORREF(cref),
                wintypes.BYTE(alpha_byte),
                wintypes.DWORD(LWA_COLORKEY | LWA_ALPHA),
            )
        )
    except Exception as exc:
        logger.warning("SetLayeredWindowAttributes başarısız: %s", exc)
        return False


def make_window_click_through(hwnd: int, opacity: float = 0.98) -> bool:
    """Pencereyi tamamen tıklama geçirgen, odak çalmaz ve color-key şeffaf hale getirir."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        ptr_type = ctypes.c_ssize_t

        if hasattr(user32, "GetWindowLongPtrW"):
            get_style = user32.GetWindowLongPtrW
            set_style = user32.SetWindowLongPtrW
        else:
            get_style = user32.GetWindowLongW
            set_style = user32.SetWindowLongW

        get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        get_style.restype = ptr_type
        set_style.argtypes = [wintypes.HWND, ctypes.c_int, ptr_type]
        set_style.restype = ptr_type

        ex_style = get_style(wintypes.HWND(hwnd), GWL_EXSTYLE)
        new_style = (
            ex_style
            | WS_EX_LAYERED
            | WS_EX_TRANSPARENT
            | WS_EX_NOACTIVATE
            | WS_EX_TOOLWINDOW
            | WS_EX_TOPMOST
        )
        set_style(wintypes.HWND(hwnd), GWL_EXSTYLE, new_style)

        apply_colorkey_opacity(hwnd, OVERLAY_COLORKEY_RGB, opacity=opacity)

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
            wintypes.HWND(hwnd),
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return True
    except Exception as exc:
        logger.warning("Tıklama geçirgenliği ayarlanamadı: %s", exc)
        return False


def exclude_window_from_capture(hwnd: int) -> Tuple[bool, int]:
    """Windows 10 (2004+) / Windows 11'de overlay penceresini DXGI ve BitBlt yakalamasından gizler.

    LWA_COLORKEY tabanlı pencerede UpdateLayeredWindow kullanılmadığı için Windows 10'da
    Hata=8 vermeden doğrudan WDA_EXCLUDEFROMCAPTURE=True çalışır (SIFIR TİTREME!).
    """
    if not IS_WINDOWS or not hwnd:
        return False, 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

        ctypes.set_last_error(0)
        ok = bool(
            user32.SetWindowDisplayAffinity(
                wintypes.HWND(hwnd), wintypes.DWORD(WDA_EXCLUDEFROMCAPTURE)
            )
        )
        err_code = 0 if ok else ctypes.get_last_error()
        return ok, err_code
    except Exception as exc:
        logger.warning("Ekran yakalama dışlaması ayarlanamadı: %s", exc)
        return False, -1
