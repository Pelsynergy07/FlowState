"""macOS mouse hook: a Shift+drag that captures a screenshot must not reach
the app underneath (it would select text there), and stopping the hook must
leave no event tap behind."""

import os
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Quartz event taps are macOS-only")


def _event(kind, x, y):
    import Quartz

    button = Quartz.kCGMouseButtonLeft
    return Quartz.CGEventCreateMouseEvent(None, kind, (x, y), button)


def _drive(hook, *events):
    return [hook._handle(kind, event) for kind, event in events]


def _left(kind_name, x, y):
    import Quartz

    kind = getattr(Quartz, kind_name)
    return kind, _event(kind, x, y)


def test_capture_drag_is_swallowed_and_still_reported(monkeypatch):
    from flowstate.platform.macos import mouse

    replayed = []
    monkeypatch.setattr(mouse, "_replay", lambda press, release: replayed.append(True))
    clicks, moves = [], []
    hook = mouse.MouseHook(on_click=lambda *a: clicks.append(a), on_move=lambda x, y: moves.append((x, y)),
                           swallow_press=lambda: True, moves="drag")

    results = _drive(hook,
                     _left("kCGEventLeftMouseDown", 100, 100),
                     _left("kCGEventLeftMouseDragged", 150, 140),
                     _left("kCGEventLeftMouseUp", 200, 180))

    assert results == [None, None, None]  # the app under the cursor saw nothing
    assert [(c[2], c[3]) for c in clicks] == [("left", True), ("left", False)]
    assert moves == [(150.0, 140.0)]
    assert replayed == []  # a real drag is not handed back


def test_plain_click_passes_through():
    from flowstate.platform.macos import mouse

    hook = mouse.MouseHook(on_click=lambda *a: None, swallow_press=lambda: False, moves="drag")
    down, up = _left("kCGEventLeftMouseDown", 10, 10), _left("kCGEventLeftMouseUp", 10, 10)

    results = _drive(hook, down, _left("kCGEventLeftMouseDragged", 40, 40), up)

    assert results[0] is down[1] and results[2] is up[1]
    assert results[1] is not None


def test_swallowed_press_without_a_drag_is_handed_back_as_a_click(monkeypatch):
    from flowstate.platform.macos import mouse

    replayed = []
    monkeypatch.setattr(mouse, "_replay", lambda press, release: replayed.append(True))
    hook = mouse.MouseHook(on_click=lambda *a: None, swallow_press=lambda: True, moves="drag")

    _drive(hook, _left("kCGEventLeftMouseDown", 100, 100), _left("kCGEventLeftMouseUp", 102, 101))

    assert replayed == [True]  # e.g. a deliberate Shift+click still extends a selection


def test_events_flowstate_posted_itself_are_ignored():
    import Quartz

    from flowstate.platform.macos import mouse
    from flowstate.platform.macos.keyboard import INJECTED_EVENT_MARKER

    clicks = []
    hook = mouse.MouseHook(on_click=lambda *a: clicks.append(a), swallow_press=lambda: True, moves="drag")
    kind, event = _left("kCGEventLeftMouseDown", 5, 5)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGEventSourceUserData, INJECTED_EVENT_MARKER)

    assert hook._handle(kind, event) is event
    assert clicks == []


def _own_taps():
    import Quartz

    _err, taps, count = Quartz.CGGetEventTapList(500, None, None)
    return [tap for tap in taps[:count] if tap.tappingProcess == os.getpid()]


def test_stopping_leaves_no_event_tap_behind():
    from HIServices import AXIsProcessTrusted

    from flowstate.platform.macos.mouse import MouseHook

    if not AXIsProcessTrusted():
        pytest.skip("creating an event tap needs Accessibility access for this terminal")
    before = len(_own_taps())
    for swallow in (None, lambda: False):
        for _ in range(3):
            hook = MouseHook(on_move=lambda x, y: None, swallow_press=swallow)
            hook.start()
            assert len(_own_taps()) == before + 1
            hook.stop()
    assert len(_own_taps()) == before
