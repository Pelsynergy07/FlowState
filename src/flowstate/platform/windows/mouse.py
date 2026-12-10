"""Global mouse hook for screenshot capture, via pynput.

Passive on Windows: a suppressing low-level mouse hook made the cursor
stall, because Windows waits for the hook on every mouse event and Python
latency shows up as stutter. So swallow_press is accepted for the shared
interface (see platform/macos/mouse.py) but never swallows here; a
Ctrl+drag is also seen by the app under the cursor.
"""

from __future__ import annotations

from typing import Callable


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
        self._listener = None

    def _click(self, x, y, button, pressed) -> None:
        from pynput import mouse

        name = {mouse.Button.left: "left", mouse.Button.right: "right"}.get(button, "other")
        self._on_click(x, y, name, pressed)

    def start(self) -> None:
        from pynput import mouse

        kwargs = {}
        if self._on_click is not None:
            kwargs["on_click"] = self._click
        if self._on_move is not None:
            kwargs["on_move"] = self._on_move
        self._listener = mouse.Listener(**kwargs)
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
