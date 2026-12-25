"""Mouse watching for screenshot capture, by polling while recording.

Not a WH_MOUSE_LL hook: with one installed, Windows waits for Python on
every mouse event in every app, so the cursor stuttered whenever Python was
busy, which while recording is most of the time. Asking where the pointer is
120 times a second costs next to nothing and holds nobody up.

It cannot swallow anything, so swallow_press is accepted for the shared
interface (see platform/macos/mouse.py) but ignored: a Ctrl+drag is also
seen by the app under the cursor.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

logger = logging.getLogger("flowstate.platform")

_INTERVAL_SECONDS = 1 / 120
_VK_LBUTTON, _VK_RBUTTON = 0x01, 0x02
_SM_SWAPBUTTON = 23


class MouseHook:
    def __init__(
        self,
        on_click: Callable[[float, float, str, bool], None] | None = None,
        on_move: Callable[[float, float], None] | None = None,
        swallow_press: Callable[[], bool] | None = None,
        moves: str = "all",
    ):
        self._on_click = on_click
        self._on_move = on_move
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._position: tuple[int, int] | None = None
        self._down = {"left": False, "right": False}

    @staticmethod
    def _read() -> tuple[tuple[int, int], dict[str, bool]]:
        """The pointer's position and which buttons are down right now."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        first, second = (bool(user32.GetAsyncKeyState(vk) & 0x8000) for vk in (_VK_LBUTTON, _VK_RBUTTON))
        if user32.GetSystemMetrics(_SM_SWAPBUTTON):  # left-handed: reported by position, not by role
            first, second = second, first
        return (point.x, point.y), {"left": first, "right": second}

    def _poll(self) -> None:
        position, down = self._read()
        if self._position is None:  # just started: a button held already is not a press
            self._position, self._down = position, down
            return
        if position != self._position:
            self._position = position
            if self._on_move is not None:
                self._on_move(*position)
        changed = [name for name in down if down[name] != self._down[name]]
        self._down = down
        for name in changed:
            if self._on_click is not None:
                self._on_click(*position, name, down[name])

    def _run(self) -> None:
        while not self._stopping.wait(_INTERVAL_SECONDS):
            try:
                self._poll()
            except Exception:
                logger.error("Watching the mouse failed", exc_info=True)
                return

    def start(self) -> None:
        self._stopping.clear()
        self._thread = threading.Thread(target=self._run, name="FlowStateMouse", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1)
        self._thread = None
