"""The formatting model takes over 1 GB, so it is put away between
dictations and brought back while the user is speaking."""

import time

import pytest

from flowstate.text import formatter as module
from flowstate.text.formatter import SmartFormatter
from tests.conftest import FakeBackend


class Backend(FakeBackend):
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def smart(monkeypatch):
    monkeypatch.setattr(module, "IDLE_UNLOAD_SECONDS", 0.2)
    smart = SmartFormatter()
    smart.loads = []

    def preload(allow_download=True):
        smart.loads.append(allow_download)
        smart._backend, smart._resting, smart._last_used = Backend(), False, time.monotonic()
        smart._watch_idle(module.IDLE_UNLOAD_SECONDS)
        return True

    monkeypatch.setattr(smart, "preload", preload)
    yield smart
    smart.close()


def wait_for(condition, seconds=3):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_put_away_when_idle_and_back_for_the_next_recording(smart):
    smart.preload()
    backend = smart._backend
    assert wait_for(lambda: smart._backend is None)
    assert backend.closed
    smart.wake()
    assert wait_for(lambda: smart._backend is not None)
    assert smart.loads[-1] is False  # never downloads by surprise


def test_a_recording_keeps_it_loaded(smart):
    smart.preload()
    for _ in range(8):
        time.sleep(0.05)
        smart.wake()
    assert smart._backend is not None and len(smart.loads) == 1


def test_text_that_arrives_while_it_is_away_is_still_formatted(smart):
    smart.preload()
    assert wait_for(lambda: smart._backend is None)
    text = "so we need to ship the build today and tell the team that it is ready for testing"
    assert smart.correct(text, budget_seconds=4, allow_load=False)
    assert smart._backend is not None and smart._backend.calls


def test_a_model_that_was_never_loaded_is_not_loaded_by_recording(smart):
    smart.wake()
    time.sleep(0.05)
    assert smart.loads == []


def test_nothing_is_loaded_again_after_quitting(smart):
    smart.preload()
    assert wait_for(lambda: smart._backend is None)
    smart.close()
    smart.wake()
    time.sleep(0.05)
    assert len(smart.loads) == 1
