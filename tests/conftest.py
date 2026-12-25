import os
import sys

import pytest

# Tests never show windows or touch the real Windows clipboard: the offscreen
# platform has its own in-process clipboard. Must be set before any
# QApplication is created.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakeBackend:
    """Stands in for the GPU/CPU formatter runtimes: streams a scripted reply."""

    runtime = "test"

    def __init__(self, reply=None):
        self.reply = reply or (lambda source: source)
        self.calls = []

    def count_tokens(self, text):
        return len(text.split())

    def stream(self, messages, max_tokens):
        source = messages[-1]["content"]
        self.calls.append(source)
        reply = self.reply(source)
        if isinstance(reply, Exception):
            raise reply
        yield from (reply if isinstance(reply, list) else [reply])


class FakeMicrophone:
    """Stands in for the app's microphone; tests never open a real one."""

    def __init__(self):
        self.calls = []
        self.devices = []
        self.listener = None

    def prepare(self):
        pass

    def open(self, device_name, on_audio):
        self.calls.append(("open", device_name))
        self.listener = on_audio
        return 16000

    def close(self, on_audio):
        self.calls.append(("close",))
        self.listener = None

    def list_devices(self):
        return list(self.devices)

    def shutdown(self):
        self.calls.append(("shutdown",))


@pytest.fixture(autouse=True)
def fake_microphone(monkeypatch):
    from flowstate.audio import microphone

    fake = FakeMicrophone()
    monkeypatch.setattr(microphone, "_shared", fake)
    return fake


@pytest.fixture(autouse=True)
def isolated_app_data(monkeypatch, tmp_path):
    """Tests never read or write the real %LOCALAPPDATA%\\FlowState (config,
    first-run flag, sessions, models)."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))


@pytest.fixture(autouse=True)
def no_real_formatter_models(monkeypatch):
    """Tests never load or download a real formatter model, even on a
    machine that has one cached."""
    from flowstate.text import llm

    monkeypatch.setattr(llm, "is_cached", lambda model: False)
    monkeypatch.setattr(llm, "ensure_downloaded", lambda model: False)
    monkeypatch.setattr(llm, "cuda_device_available", lambda: False)


@pytest.fixture(scope="session", autouse=True)
def close_leftover_windows():
    """Delete the tests' windows while Qt is still whole. Left to Python's
    own shutdown, which frees things in no particular order, a run that had
    passed often ended in a crash. FlowState itself ends with os._exit()."""
    yield
    if "PySide6.QtWidgets" not in sys.modules:
        return
    import gc

    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    for widget in app.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    app.processEvents()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
