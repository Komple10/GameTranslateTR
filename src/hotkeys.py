"""Oyun içindeyken çalışan global kısayol yöneticisi (F8 / F9 / F10)."""

from __future__ import annotations

import logging
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)


class GlobalHotkeyManager:
    """pynput üzerinden oyun odağını çalmadan global kısayolları dinler."""

    def __init__(self) -> None:
        self._listener = None
        self._callbacks: Dict[str, Callable[[], None]] = {}

    def register(
        self,
        toggle_running_key: str,
        on_toggle_running: Callable[[], None],
        force_scan_key: str,
        on_force_scan: Callable[[], None],
        toggle_overlay_key: str,
        on_toggle_overlay: Callable[[], None],
    ) -> bool:
        self.stop()
        self._callbacks = {
            toggle_running_key.strip().lower(): on_toggle_running,
            force_scan_key.strip().lower(): on_force_scan,
            toggle_overlay_key.strip().lower(): on_toggle_overlay,
        }

        try:
            from pynput import keyboard
        except ImportError:
            logger.info("pynput kurulu değil; global kısayollar devre dışı.")
            return False

        def _normalize_key(key) -> Optional[str]:
            try:
                if hasattr(key, "name") and key.name:
                    return str(key.name).lower()
                if hasattr(key, "char") and key.char:
                    return str(key.char).lower()
            except Exception:
                return None
            return None

        def _on_press(key) -> None:
            name = _normalize_key(key)
            if name and name in self._callbacks:
                try:
                    self._callbacks[name]()
                except Exception as exc:
                    logger.debug("Kısayol geri çağrı hatası (%s): %s", name, exc)

        try:
            self._listener = keyboard.Listener(on_press=_on_press)
            self._listener.daemon = True
            self._listener.start()
            return True
        except Exception as exc:
            logger.warning("Global kısayol dinleyicisi başlatılamadı: %s", exc)
            self._listener = None
            return False

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
