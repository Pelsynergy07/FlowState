"""Global mouse hook for screenshot capture, via a Quartz event tap.

Only runs while a recording is in progress (see capture/drag_hook.py and
capture/mouse_hook.py). Two things pynput could not do here:

- Tear down cleanly. See _tap.py: pynput left one live tap behind per
  recording.
- Keep a Shift+drag away from the app underneath. Shift+drag over text
  extends a text selection, so the screenshot came out with text
  highlighted. When swallow_press says the press starts a capture, the
  press, its drag and its release go to FlowState only.

The tap is listen-only (the WindowServer never waits for it) unless
swallowing was asked for. Then it is an active tap that sees only
left-button down/drag/up, never plain mouse movement, and only for the
seconds a recording lasts.
"""

from __future__ import annotations

import logging
from typing import Callable

from ._tap import EventTap
from .keyboard import INJECTED_EVENT_MARKER

logger = logging.getLogger("flowstate.capture")

# A swallowed press released closer than this (in points) to where it went
# down was a click, not a drag: it is handed back to the app underneath.
CLICK_SLOP = 5


class MouseHook:
    """on_click(x, y, button, pressed) with button "left"/"right"/"other";
    on_move(x, y) for movement ("all") or only left-button drags ("drag").
    swallow_press() is asked right after on_click for a left press."""

    def __init__(
        self,
        on_click: Callable[[float, float, str, bool], None] | None = None,
        on_move: Callable[[float, float], None] | None = None,
        swallow_press: Callable[[], bool] | None = None,
        moves: str = "all",
    ):
        self._on_click = on_click
        self._on_move = on_move
        self._swallow_press = swallow_press
        self._moves = moves
        self._tap: EventTap | None = None
        self._swallowing = False
        self._press_event = None
        self._press_at: tuple[float, float] | None = None

    def start(self) -> None:
        import Quartz

        types = [Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp]
        if self._on_click is not None:
            types += [Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
                      Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp]
        if self._on_move is not None or self._swallow_press is not None:
            types.append(Quartz.kCGEventLeftMouseDragged)
        if self._on_move is not None and self._moves == "all":
            types += [Quartz.kCGEventMouseMoved, Quartz.kCGEventRightMouseDragged, Quartz.kCGEventOtherMouseDragged]
        mask = 0
        for event_type in types:
            mask |= Quartz.CGEventMaskBit(event_type)
        self._swallowing = False
        self._press_event = None
        self._tap = EventTap(mask, self._handle, listen_only=self._swallow_press is None, name="FlowStateMouseTap")
        self._tap.start()
        if self._tap.failed:
            logger.warning("Mouse capture needs Accessibility access (System Settings > Privacy & Security)")

    def stop(self) -> None:
        if self._tap is not None:
            self._tap.stop()
            self._tap = None
        self._swallowing = False
        self._press_event = None

    def _handle(self, event_type, event):
        import Quartz

        if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUserData) == INJECTED_EVENT_MARKER:
            return event  # a click this hook handed back to the app
        location = Quartz.CGEventGetLocation(event)
        x, y = location.x, location.y

        if event_type in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown,
                          Quartz.kCGEventOtherMouseDown):
            button = _button_name(event_type)
            if self._on_click is not None:
                self._on_click(x, y, button, True)
            if button == "left" and self._swallow_press is not None and self._swallow_press():
                self._swallowing = True
                self._press_event = Quartz.CGEventCreateCopy(event)
                self._press_at = (x, y)
                return None
            return event

        if event_type in (Quartz.kCGEventLeftMouseUp, Quartz.kCGEventRightMouseUp, Quartz.kCGEventOtherMouseUp):
            if self._on_click is not None:
                self._on_click(x, y, _button_name(event_type), False)
            if event_type == Quartz.kCGEventLeftMouseUp and self._swallowing:
                self._swallowing = False
                press, self._press_event = self._press_event, None
                if press is not None and self._press_at is not None and _is_click(self._press_at, (x, y)):
                    _replay(press, event)
                return None
            return event

        # Movement: mouse moved or a drag.
        if self._on_move is not None:
            self._on_move(x, y)
        if event_type == Quartz.kCGEventLeftMouseDragged and self._swallowing:
            return None
        return event


def _button_name(event_type) -> str:
    import Quartz

    if event_type in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        return "left"
    if event_type in (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp):
        return "right"
    return "other"


def _is_click(start: tuple[float, float], end: tuple[float, float]) -> bool:
    return abs(end[0] - start[0]) < CLICK_SLOP and abs(end[1] - start[1]) < CLICK_SLOP


def _replay(press, release) -> None:
    """Deliver a held-back click after all, e.g. a Shift+click that extends
    a selection on purpose."""
    import Quartz

    try:
        for original in (press, release):
            copy = Quartz.CGEventCreateCopy(original)
            Quartz.CGEventSetIntegerValueField(copy, Quartz.kCGEventSourceUserData, INJECTED_EVENT_MARKER)
            Quartz.CGEventPost(Quartz.kCGSessionEventTap, copy)
    except Exception:
        logger.warning("Could not hand a click back to the app", exc_info=True)
