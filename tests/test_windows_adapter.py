"""Windows adapter logic that runs anywhere, with the Windows calls faked."""

import importlib
import sys
import types

import pytest


def test_mouse_reports_moves_and_a_complete_drag(monkeypatch):
    from flowstate.platform.windows.mouse import MouseHook

    seen = []
    hook = MouseHook(on_click=lambda *event: seen.append(event), on_move=lambda *at: seen.append(at))
    states = iter([
        ((5, 5), {"left": True, "right": False}),  # already held when recording started
        ((5, 5), {"left": False, "right": False}),
        ((9, 9), {"left": True, "right": False}),
        ((40, 30), {"left": True, "right": False}),
        ((40, 30), {"left": False, "right": False}),
    ])
    monkeypatch.setattr(MouseHook, "_read", staticmethod(lambda: next(states)))
    for _ in range(5):
        hook._poll()
    assert seen == [(5, 5, "left", False), (9, 9), (9, 9, "left", True), (40, 30), (40, 30, "left", False)]


def test_mouse_thread_ends_with_the_recording(monkeypatch):
    from flowstate.platform.windows.mouse import MouseHook

    monkeypatch.setattr(MouseHook, "_read", staticmethod(lambda: ((0, 0), {"left": False, "right": False})))
    hook = MouseHook()
    hook.start()
    thread = hook._thread
    hook.stop()
    assert not thread.is_alive()


@pytest.fixture
def clipboard(monkeypatch):
    calls = []
    busy = {"times": 0}

    def open_clipboard():
        if busy["times"]:
            busy["times"] -= 1
            raise OSError(5, "OpenClipboard", "Access is denied.")
        calls.append("open")

    board = types.ModuleType("win32clipboard")
    board.OpenClipboard = open_clipboard
    board.CloseClipboard = lambda: calls.append("close")
    board.EmptyClipboard = lambda: calls.append("empty")
    board.SetClipboardData = lambda fmt, data: calls.append(data)
    board.CF_UNICODETEXT = 13
    for name, module in (("win32clipboard", board), ("win32api", types.ModuleType("win32api")),
                         ("win32con", types.ModuleType("win32con"))):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "flowstate.platform.windows.clipboard", raising=False)
    module = importlib.import_module("flowstate.platform.windows.clipboard")
    monkeypatch.setattr(module, "_OPEN_RETRY_SECONDS", 0)
    module.calls, module.busy = calls, busy
    yield module
    sys.modules.pop("flowstate.platform.windows.clipboard", None)


def test_a_busy_clipboard_is_tried_again(clipboard):
    clipboard.busy["times"] = 3
    clipboard.set_clipboard_text("hello")
    assert clipboard.calls == ["open", "empty", "hello", "close"]


def test_a_clipboard_that_stays_busy_is_reported_and_left_alone(clipboard):
    clipboard.busy["times"] = 10_000
    with pytest.raises(OSError):
        clipboard.set_clipboard_text("hello")
    assert clipboard.calls == []


def test_the_clipboard_is_closed_even_when_writing_fails(clipboard):
    def fail():
        raise OSError("EmptyClipboard")

    clipboard.win32clipboard.EmptyClipboard = fail
    with pytest.raises(OSError):
        clipboard.set_clipboard_text("hello")
    assert clipboard.calls == ["open", "close"]
