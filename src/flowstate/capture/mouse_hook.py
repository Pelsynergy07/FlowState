"""Feeds live mouse movement into a CircleGestureDetector through the
platform mouse hook.

Only active while a recording session is in progress -- it is started at
the top of the recording flow and stopped the instant recording ends, so
the hook can never fire during ordinary mouse use.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from .. import platform
from .gesture import CircleGestureDetector, Sensitivity

logger = logging.getLogger("flowstate.capture")


class GestureMouseHook:
    def __init__(self, on_circle: Callable[[float, float], None], sensitivity: Sensitivity | None = None):
        self._on_circle = on_circle
        self._detector = CircleGestureDetector(sensitivity=sensitivity or Sensitivity())
        self._hook = None

    def _on_move(self, x: int, y: int) -> None:
        try:
            result = self._detector.add_point(float(x), float(y), time.monotonic())
        except Exception:
            logger.warning("Gesture detector raised on a move event; ignoring", exc_info=True)
            return
        if result is not None:
            cx, cy = result
            self._on_circle(cx, cy)

    def start(self) -> None:
        self._detector.reset()
        # Listen-only: never blocks or consumes real mouse events.
        self._hook = platform.adapter("mouse").MouseHook(on_move=self._on_move)
        self._hook.start()

    def stop(self) -> None:
        if self._hook is not None:
            self._hook.stop()
            self._hook = None
