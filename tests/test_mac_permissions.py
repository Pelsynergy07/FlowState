"""FlowState puts itself on the macOS permission lists, so nobody has to add
it with "+". No test here asks macOS for anything."""

import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS adapter")


@pytest.fixture
def mac(monkeypatch, tmp_path):
    from flowstate.platform.macos import keyboard, permissions, system

    events = []
    monkeypatch.setattr(permissions, "_cleared", set())
    monkeypatch.setattr(permissions, "_microphone_allowed", False)
    monkeypatch.setattr(keyboard, "tap_refused", False)
    monkeypatch.setattr(system, "app_bundle", lambda: tmp_path / "FlowState.app")

    def run(command, **_options):
        events.append(" ".join(command[1:]))
        return subprocess.CompletedProcess(command, 0, "Successfully reset", "")

    monkeypatch.setattr(permissions.subprocess, "run", run)
    permissions.allowed = set()
    monkeypatch.setattr(permissions, "accessibility_granted",
                        lambda prompt=False: events.append("check accessibility") or "accessibility" in permissions.allowed)
    monkeypatch.setattr(permissions, "screen_recording_granted", lambda: "screen_recording" in permissions.allowed)
    monkeypatch.setattr(permissions, "request_screen_recording", lambda: events.append("request screen"))
    monkeypatch.setattr(permissions, "request_microphone", lambda: events.append("request microphone"))
    permissions.events = events
    yield permissions
    del permissions.events, permissions.allowed


def permission(id):
    from flowstate.platform.macos.permissions import all_permissions

    return next(p for p in all_permissions() if p.id == id)


def test_accessibility_clears_the_old_builds_entry_then_lists_this_one(mac):
    page = permission("accessibility").ask()
    assert "Privacy_Accessibility" in page
    cleared = mac.events.index("reset Accessibility com.pelsynergy.flowstate")
    assert "check accessibility" in mac.events[cleared:]  # the check is what lists it


def test_an_entry_is_cleared_once_so_a_new_switch_is_never_undone(mac):
    screen = permission("screen_recording")
    assert screen.ask() == ""  # macOS shows its own message; don't cover it
    # Switched on now, but macOS only reports that after a restart.
    assert "Privacy_ScreenCapture" in screen.ask()
    assert mac.events.count("reset ScreenCapture com.pelsynergy.flowstate") == 1


def test_a_permission_that_is_on_is_left_alone(mac):
    mac.allowed.add("screen_recording")
    assert permission("screen_recording").ask() == ""
    assert not any(event.startswith("reset") for event in mac.events)


def test_development_runs_never_touch_the_installed_apps_entries(mac, monkeypatch):
    from flowstate.platform.macos import system

    monkeypatch.setattr(system, "app_bundle", lambda: None)
    for id in ("accessibility", "screen_recording"):
        permission(id).ask()
    assert not any(event.startswith("reset") for event in mac.events)


def test_a_blocked_microphone_is_asked_for_again(mac, monkeypatch):
    monkeypatch.setattr(mac, "microphone_status", lambda: "denied")
    microphone = permission("microphone")
    assert microphone.ask() == ""
    assert mac.events == ["reset Microphone com.pelsynergy.flowstate", "request microphone"]
    assert "Privacy_Microphone" in microphone.ask()  # still off: show the list


def test_input_monitoring_is_only_for_macs_that_insist_on_it(mac, monkeypatch):
    from flowstate.platform.macos import keyboard

    assert not mac.input_monitoring_needed()
    mac.allowed.add("accessibility")
    assert not mac.input_monitoring_needed()
    monkeypatch.setattr(keyboard, "tap_refused", True)
    assert mac.input_monitoring_needed()


def test_shortcuts_wait_for_accessibility_without_a_macos_message(mac):
    from flowstate.platform.macos.keyboard import KeyboardHook

    hook = KeyboardHook(lambda tokens, down: False)
    hook.start()
    assert hook.failed and hook._tap is None


@pytest.mark.parametrize("status, expected", [("granted", None), ("denied", "isn't allowed"),
                                              ("undetermined", "Choose Allow")])
def test_recording_explains_missing_microphone_access(mac, monkeypatch, status, expected):
    from flowstate.platform.macos.system import microphone_problem

    monkeypatch.setattr(mac, "microphone_status", lambda: status)
    problem = microphone_problem()
    assert problem is None if expected is None else expected in problem
    assert ("request microphone" in mac.events) == (status == "undetermined")


def test_a_huge_clipboard_does_not_hold_up_the_paste(monkeypatch):
    from flowstate.platform.macos import clipboard

    class Item:
        def types(self):
            return ["public.text", "public.tiff", "com.example.raw"]

        def dataForType_(self, kind):
            return b"x" * 600

    monkeypatch.setattr(clipboard, "SNAPSHOT_MAX_BYTES", 1000)
    monkeypatch.setattr(clipboard, "_pasteboard",
                        lambda: type("Board", (), {"pasteboardItems": lambda self: [Item()]})())
    assert list(clipboard.save_clipboard().items[0]) == ["public.text", "public.tiff"]
