"""Detects modifier+drag during a recording session: hold Ctrl (Windows) or
Shift (macOS), drag with the left mouse button, release to capture that
rectangle. The deterministic
alternative to the circle gesture -- no shape recognition, no false
positives, just "did you hold Ctrl and drag."

Only active while a recording session is in progress -- started at the
top of the recording flow and stopped the instant recording ends, same
as the circle-gesture hook, so it can never fire during ordinary use.

On macOS the drag is kept from the app underneath (Shift+drag over text
would otherwise select it and spoil the screenshot): the platform's mouse
hook swallows a press that starts a capture, its drag and its release.
On Windows the hook stays passive -- a suppressing WH_MOUSE_LL hook made
the cursor stall -- so the app under the cursor sees the drag too.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .. import platform

logger = logging.getLogger("flowstate.capture")

# Caps how often on_drag_move fires -- the mouse hook reports moves on
# essentially every pixel of mouse motion, far more often than any UI needs
# to repaint a selection rectangle.
_MOVE_THROTTLE_SECONDS = 1 / 60


def _ctrl_held() -> bool:
    """Whether the drag modifier (Ctrl on Windows, Shift on macOS) is held."""
    return platform.adapter("keyboard").modifier_held(platform.drag_modifier_token())


def _is_left(button) -> bool:
    """The platform hooks name buttons "left"/"right"/"other"."""
    return button == "left" or getattr(button, "name", None) == "left"


class DragCaptureHook:
    def __init__(
        self,
        on_region: Callable[[int, int, int, int], None],
        on_drag_start: Callable[[int, int], None] | None = None,
        on_drag_move: Callable[[int, int], None] | None = None,
        on_drag_end: Callable[[], None] | None = None,
    ):
        """on_region receives (left, top, right, bottom) in virtual-screen
        coordinates once a Ctrl+drag completes. on_drag_start/move/end are
        optional, purely for live visual feedback (e.g. drawing the
        selection box on screen while it's being dragged) -- they fire
        for every Ctrl+drag, even ones too small for on_region to report."""
        self._on_region = on_region
        self._on_drag_start = on_drag_start
        self._on_drag_move = on_drag_move
        self._on_drag_end = on_drag_end
        self._hook = None
        self._drag_start: tuple[int, int] | None = None
        self._last_move_emit = 0.0
        self._capture_thread: threading.Thread | None = None

    def _on_click(self, x, y, button, pressed) -> None:
        if not _is_left(button):
            return
        if pressed:
            self._drag_start = (x, y) if _ctrl_held() else None
            if self._drag_start is not None and self._on_drag_start is not None:
                try:
                    self._on_drag_start(x, y)
                except Exception:
                    logger.warning("Drag-start callback raised", exc_info=True)
            return

        if self._drag_start is None:
            return
        start_x, start_y = self._drag_start
        self._drag_start = None
        if self._on_drag_end is not None:
            try:
                self._on_drag_end()
            except Exception:
                logger.warning("Drag-end callback raised", exc_info=True)
        left, right = sorted((start_x, x))
        top, bottom = sorted((start_y, y))
        if right - left < 5 or bottom - top < 5:
            return
        # Taking and annotating the screenshot takes a moment; on macOS this
        # runs inside a mouse tap the WindowServer waits on, so hand it off.
        self._capture_thread = threading.Thread(target=self._report_region, args=(left, top, right, bottom),
                                                name="FlowStateDragCapture", daemon=True)
        self._capture_thread.start()

    def _report_region(self, left: int, top: int, right: int, bottom: int) -> None:
        try:
            self._on_region(left, top, right, bottom)
        except Exception:
            logger.warning("Drag-capture callback raised", exc_info=True)

    def _on_move(self, x, y) -> None:
        if self._drag_start is None or self._on_drag_move is None:
            return
        now = time.monotonic()
        if now - self._last_move_emit < _MOVE_THROTTLE_SECONDS:
            return
        self._last_move_emit = now
        try:
            self._on_drag_move(x, y)
        except Exception:
            logger.warning("Drag-move callback raised", exc_info=True)

    def _capturing(self) -> bool:
        """Whether the press just seen starts a capture (and so should not
        reach the app under the cursor)."""
        return self._drag_start is not None

    def start(self) -> None:
        self._drag_start = None
        mouse = platform.adapter("mouse")
        self._hook = mouse.MouseHook(on_click=self._on_click, on_move=self._on_move,
                                     swallow_press=self._capturing, moves="drag")
        self._hook.start()

    def stop(self) -> None:
        if self._hook is not None:
            self._hook.stop()
            self._hook = None
        self._drag_start = None
        # A box drawn just before the user stopped talking still counts.
        if self._capture_thread is not None:
            self._capture_thread.join(timeout=2)
