from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from flowstate.app import RecordingController
from flowstate.asr import engine as engine_mod
from flowstate.asr.engine import TranscriptionEngine, _clean_corrupt_model_dir, _is_valid_model_dir
from flowstate.config import ConfigStore
from flowstate.cuda_support import ensure_cuda_dll_search_paths
from flowstate.inject.paste import _restore_clipboard
from flowstate.text.formatter import SmartFormatter
from flowstate.ui.autostart import _build_command
from flowstate.ui.tray import TrayController


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_tray_controller_click_opens_settings(qapp):
    opened = []
    toggled = []
    quitted = []

    tray = TrayController(
        on_toggle_recording=lambda: toggled.append(1),
        on_open_settings=lambda: opened.append(1),
        on_quit=lambda: quitted.append(1),
    )

    # Trigger click should invoke on_open_settings without raising AttributeError
    tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert len(opened) == 1

    # DoubleClick should also invoke on_open_settings
    tray._on_activated(QSystemTrayIcon.ActivationReason.DoubleClick)
    assert len(opened) == 2


def test_tray_refresh_recent_sessions_handles_corrupt_files(qapp, tmp_path, monkeypatch):
    session_dir = tmp_path / "session_1"
    session_dir.mkdir()
    transcript_file = session_dir / "transcript.txt"
    # Write invalid bytes that cannot be decoded as utf-8
    transcript_file.write_bytes(b"\xff\xfe\x00\x00invalid")

    monkeypatch.setattr("flowstate.ui.tray.list_sessions", lambda: [session_dir])

    tray = TrayController(
        on_toggle_recording=lambda: None,
        on_open_settings=lambda: None,
        on_quit=lambda: None,
    )
    # Must not raise UnicodeDecodeError or any exception
    tray.refresh_recent_sessions()
    actions = tray.recent_menu.actions()
    assert len(actions) == 1


def test_autostart_build_command():
    cmd = _build_command()
    assert "--autostart" in cmd


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Win32 clipboard adapter")
def test_paste_restore_clipboard_none_is_noop():
    with patch("win32clipboard.OpenClipboard") as mock_open:
        _restore_clipboard(None)
        mock_open.assert_not_called()


def test_formatter_correct_skips_when_model_not_cached():
    formatter = SmartFormatter()
    assert not formatter.is_ready

    # Force is_model_cached to return False
    with patch.object(SmartFormatter, "is_model_cached", return_value=False):
        with patch.object(formatter, "preload") as mock_preload:
            result = formatter.correct("this is raw transcript")
            assert result == "this is raw transcript"
            mock_preload.assert_not_called()


def test_formatter_is_ready_reflects_llm_state():
    formatter = SmartFormatter()
    assert not formatter.is_ready
    formatter._backend = MagicMock()
    assert formatter.is_ready


def test_cuda_support_ensure_paths_runs_without_error():
    # Calling this multiple times or on any machine should be completely safe
    ensure_cuda_dll_search_paths()


def test_engine_is_valid_model_dir(tmp_path):
    assert not _is_valid_model_dir(tmp_path)

    # Empty model.bin is invalid
    (tmp_path / "model.bin").write_bytes(b"")
    assert not _is_valid_model_dir(tmp_path)

    # Non-empty model.bin is valid
    (tmp_path / "model.bin").write_bytes(b"dummy model weights")
    assert _is_valid_model_dir(tmp_path)


def test_engine_clean_corrupt_model_dir(tmp_path):
    corrupt_dir = tmp_path / "corrupt_model"
    corrupt_dir.mkdir()
    (corrupt_dir / "model.bin").write_bytes(b"")  # 0 bytes

    _clean_corrupt_model_dir(corrupt_dir)
    assert not corrupt_dir.exists()


def test_engine_load_cooldown_allows_retry(monkeypatch):
    engine = TranscriptionEngine(model_id="base.en", device_preference="cpu")
    engine._failure_cooldown_seconds = 0.1  # Short cooldown for test

    calls = []

    def fake_load_locked():
        calls.append(1)
        raise RuntimeError("Network offline")

    monkeypatch.setattr(engine, "_load_locked", fake_load_locked)

    with pytest.raises(RuntimeError):
        engine._load()
    assert len(calls) == 1

    # Immediate second call within cooldown must not re-call _load_locked
    with pytest.raises(RuntimeError):
        engine._load()
    assert len(calls) == 1

    # After cooldown expires, next call must retry
    import time
    time.sleep(0.15)
    with pytest.raises(RuntimeError):
        engine._load()
    assert len(calls) == 2


def test_a_microphone_chosen_in_settings_is_used_from_the_next_recording(tmp_path, fake_microphone):
    store = ConfigStore(path=tmp_path / "config.json")
    controller = RecordingController(config_store=store)

    store.config.general.microphone_device = "USB Mic Pro"
    controller.apply_config_change()
    assert fake_microphone.calls == []  # nothing audio-related on the settings window's thread

    controller._recorder.start()
    assert fake_microphone.calls == [("open", "USB Mic Pro")]


def test_changing_the_microphone_keeps_a_recording_in_progress(tmp_path, fake_microphone):
    controller = RecordingController(config_store=ConfigStore(path=tmp_path / "config.json"))
    controller._recorder.start()
    controller._recording = True
    controller.switch_microphone("Studio Condenser Mic")
    assert controller.is_recording
    assert fake_microphone.calls == [("open", None)]
    assert controller._recorder.device_name == "Studio Condenser Mic"


def test_hud_processing_state_timer(qapp):
    from flowstate.ui.hud import RecordingHUD
    hud = RecordingHUD()
    hud.show_processing()
    assert hud._state == "processing"
    assert hud._timer.isActive()
    hud.hide_recording()
    assert not hud._timer.isActive()


def test_hud_shows_what_is_still_going_on_when_a_dictation_ends(qapp):
    from flowstate.ui.hud import RecordingHUD
    hud = RecordingHUD()
    hud.show_recording()
    hud.settle(recording=True, processing=False)  # the one before it was just pasted
    assert hud._state == "recording" and hud.isVisible()
    hud.settle(recording=False, processing=True)
    assert hud._state == "processing"
    hud.show_notice("No speech detected")
    hud.settle(recording=False, processing=False)
    assert hud._state == "notice" and hud.isVisible()  # used to vanish at once
    hud.show_processing()
    hud.settle(recording=False, processing=False)
    assert not hud.isVisible()


def test_long_notices_fit_in_the_recording_bar(qapp):
    from flowstate.ui.hud import RecordingHUD
    hud = RecordingHUD()
    hud.show_notice("short")
    short = hud.height()
    hud.show_notice("FlowState isn't allowed to use the microphone. Turn it on in System Settings > "
                    "Privacy & Security > Microphone, then dictate again." * 2)
    assert hud.height() > short
    hud.hide_recording()


def test_old_notice_does_not_hide_a_new_recording(qapp):
    from PySide6.QtTest import QTest
    from flowstate.ui.hud import RecordingHUD
    hud = RecordingHUD()
    hud.show_notice("Check microphone", duration_ms=20)
    hud.show_recording()
    QTest.qWait(60)
    assert hud.isVisible()
    assert hud._state == "recording"
    hud.hide_recording()


def test_custom_checkbox_works_from_keyboard(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from flowstate.ui.widgets import BrutalistCheckBox
    checkbox = BrutalistCheckBox("Play sound", checked=False)
    checkbox.show()
    checkbox.setFocus()
    QTest.keyClick(checkbox, Qt.Key_Space)
    assert checkbox.isChecked()
    checkbox.close()
