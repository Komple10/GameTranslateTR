"""GameTranslateTR giriş noktası."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from src.win32_utils import enable_high_dpi_awareness

# Windows DPI ölçeklendirmesi QApplication oluşturulmadan önce etkinleştirilmelidir
enable_high_dpi_awareness()

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.cache import TranslationCache  # noqa: E402
from src.capture import list_monitors  # noqa: E402
from src.config import AppConfig  # noqa: E402
from src.control_panel import ControlPanelWindow  # noqa: E402
from src.glossary import GameGlossary  # noqa: E402
from src.hotkeys import GlobalHotkeyManager  # noqa: E402
from src.models import MonitorInfo  # noqa: E402
from src.overlay import TranslationOverlayWindow  # noqa: E402
from src.pipeline import RealTimeTranslationPipeline  # noqa: E402
from src.translator import TranslationService  # noqa: E402


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main() -> int:
    setup_logging()
    base_dir = Path(__file__).resolve().parent

    config_path = base_dir / "config.json"
    config = AppConfig.load(config_path)

    glossary_path = base_dir / config.glossary_path
    default_glossary_path = base_dir / "default_glossary.json"
    glossary = GameGlossary.load(glossary_path, fallback_default_path=default_glossary_path)

    cache_path = base_dir / config.cache_db_path
    cache = TranslationCache(db_path=cache_path)

    translator = TranslationService(config=config, cache=cache, glossary=glossary)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)

    pipeline_holder: list[RealTimeTranslationPipeline] = []

    def _on_capture_excluded_changed(excluded: bool) -> None:
        if pipeline_holder:
            pipeline_holder[0].set_capture_excluded(excluded)

    overlay = TranslationOverlayWindow(
        config=config,
        on_capture_excluded_changed=_on_capture_excluded_changed,
    )
    monitors = list_monitors()
    selected_mon = next(
        (m for m in monitors if m.index == config.monitor_index), monitors[0]
    )
    overlay.apply_monitor_geometry(
        selected_mon.left, selected_mon.top, selected_mon.width, selected_mon.height
    )
    overlay.show()

    # Pipeline ile GUI arasında thread-safe köprü
    import threading

    panel_holder: list[ControlPanelWindow] = []

    def _on_blocks(blocks) -> None:
        if panel_holder:
            panel_holder[0].blocks_signal.emit(blocks)

    def _on_stats(stats) -> None:
        if panel_holder:
            panel_holder[0].stats_signal.emit(stats)

    def _set_overlay_temp_hidden(hidden: bool) -> None:
        if not panel_holder:
            return
        done = threading.Event()
        panel_holder[0].temp_hide_signal.emit(hidden, done)
        done.wait(timeout=0.08)

    pipeline = RealTimeTranslationPipeline(
        config=config,
        translator=translator,
        on_blocks_updated=_on_blocks,
        on_stats_updated=_on_stats,
        set_overlay_temp_hidden=_set_overlay_temp_hidden,
    )
    pipeline_holder.append(pipeline)
    pipeline.set_capture_excluded(overlay.is_capture_excluded)

    def _on_monitor_changed(mon: MonitorInfo) -> None:
        overlay.apply_monitor_geometry(mon.left, mon.top, mon.width, mon.height)

    panel = ControlPanelWindow(
        config=config,
        config_path=config_path,
        glossary=glossary,
        glossary_path=glossary_path,
        cache=cache,
        translator=translator,
        pipeline=pipeline,
        on_monitor_changed=_on_monitor_changed,
        on_overlay_config_changed=overlay.update_config,
        on_overlay_visibility_changed=overlay.set_overlay_enabled,
    )
    panel_holder.append(panel)

    def _handle_temp_hide(hidden: bool, done_evt) -> None:
        overlay.set_temp_hidden(hidden)
        if done_evt is not None:
            done_evt.set()

    panel.blocks_signal.connect(overlay.set_blocks)
    panel.stats_signal.connect(panel.update_stats_ui)
    panel.temp_hide_signal.connect(_handle_temp_hide)

    hotkeys = GlobalHotkeyManager()
    hotkeys.register(
        toggle_running_key=config.hotkey_toggle_running,
        on_toggle_running=panel.hotkey_toggle_running_signal.emit,
        force_scan_key=config.hotkey_force_scan,
        on_force_scan=panel.hotkey_force_scan_signal.emit,
        toggle_overlay_key=config.hotkey_toggle_overlay,
        on_toggle_overlay=panel.hotkey_toggle_overlay_signal.emit,
    )

    panel.show()
    exit_code = app.exec()

    hotkeys.stop()
    pipeline.shutdown()
    cache.close()
    overlay.close()
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback

        err_text = traceback.format_exc()
        log_path = Path(__file__).resolve().parent / "crash_log.txt"
        try:
            log_path.write_text(err_text, encoding="utf-8")
        except Exception:
            pass
        if sys.platform.startswith("win"):
            try:
                import ctypes

                ctypes.windll.user32.MessageBoxW(
                    0,
                    f"GameTranslateTR başlatılamadı:\n\n{err_text[-900:]}\n\nDetay: {log_path}",
                    "GameTranslateTR Hata",
                    0x10,
                )
            except Exception:
                pass
        raise
