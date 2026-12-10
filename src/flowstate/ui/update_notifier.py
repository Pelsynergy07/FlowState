"""Runs the update check off the Qt thread and hands the result back via a
signal -- same cross-thread pattern as ControllerSignals in app.py, since
touching widgets from a plain background thread isn't safe."""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Signal

from ..update_check import UpdateCheckError, UpdateInfo, check_for_update

logger = logging.getLogger("flowstate.update_check")


class UpdateNotifierSignals(QObject):
    checked = Signal(object)  # UpdateInfo | None
    failed = Signal(str)


def _emit(signal, value) -> None:
    try:
        signal.emit(value)
    except RuntimeError:
        pass  # the window that asked was closed (and deleted) meanwhile


def check_for_update_async(signals: UpdateNotifierSignals, force: bool = False) -> None:
    def _run() -> None:
        try:
            result = check_for_update(force=force, raise_on_error=True)
        except UpdateCheckError as exc:
            # Offline or GitHub unreachable: expected, and retried later.
            logger.info("Update check skipped: %s", exc)
            _emit(signals.failed, str(exc))
            return
        except Exception as exc:
            logger.warning("Update check failed unexpectedly", exc_info=True)
            _emit(signals.failed, str(exc))
            return
        _emit(signals.checked, result)

    threading.Thread(target=_run, daemon=True).start()
