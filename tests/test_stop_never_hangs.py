"""The stop -> transcribe path must never wait forever: a speech helper that
stops answering used to leave FlowState "processing" until it was force-quit.
The microphone's side of this is in test_microphone.py."""

import logging
import os
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from flowstate.diagnostics import stall_watch


def test_stall_watch_logs_every_thread_when_a_step_hangs(caplog):
    with caplog.at_level(logging.ERROR, logger="flowstate.diagnostics"):
        with stall_watch("Stopping the recording", 0.05):
            time.sleep(0.3)
    assert "Stopping the recording has taken over" in caplog.text
    assert "--- thread MainThread ---" in caplog.text


def test_a_live_section_that_never_ends_gives_way_to_the_full_recording(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from flowstate import streaming

    monkeypatch.setattr(streaming, "LIVE_SECTION_TIMEOUT_SECONDS", 0.2)
    release = threading.Event()
    engine, pipeline, recording = MagicMock(), MagicMock(), MagicMock()
    recording.snapshot_audio.return_value = (np.zeros((16000 * 14, 1), dtype=np.int16), 16000)
    engine.transcribe_words.side_effect = lambda *_a, **_k: release.wait(10) and []
    engine.transcribe_segments.return_value = [(0, 14, "everything that was said")]
    pipeline.run.side_effect = lambda text, **_k: text
    live = streaming.StreamingDictation(recording, engine, pipeline, tmp_path)
    live.start()
    time.sleep(0.4)

    started = time.monotonic()
    segments, text = live.finish(tmp_path / "audio.wav")
    release.set()

    assert time.monotonic() - started < 2
    assert text == "Everything that was said"


def test_quitting_ends_the_process_even_when_something_hangs():
    code = ("import time\nfrom flowstate.diagnostics import exit_within\n"
            "exit_within(0.3)\nexit_within(60)\ntime.sleep(30)\n")
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=20,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")})
    assert done.returncode == 0 and time.monotonic() - started < 10


def test_stall_watch_is_silent_when_the_step_is_quick(caplog):
    with caplog.at_level(logging.ERROR, logger="flowstate.diagnostics"):
        with stall_watch("Stopping the recording", 0.2):
            pass
        time.sleep(0.3)
    assert caplog.text == ""


# -- Parakeet helper ---------------------------------------------------------

_FAKE_HELPER = r'''
import json, sys, time
mode = sys.argv[2]
print(json.dumps({"ready": True, "load_seconds": 0.0}), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if mode == "hang":
        time.sleep(60)
    print(json.dumps({"id": request["id"], "text": "hello there.", "duration": 1.0,
                      "tokens": [[" hello", 0.0, 0.4], [" there.", 0.4, 0.9]]}), flush=True)
'''


def _helper(tmp_path, mode):
    script = tmp_path / "helper.py"
    script.write_text(_FAKE_HELPER)
    launcher = tmp_path / "helper.sh"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$1" {mode}\n')
    launcher.chmod(0o755)
    return launcher


def _wav(path, seconds=1.5):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(np.zeros(int(16000 * seconds), dtype=np.int16).tobytes())
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="shell launcher")
def test_a_helper_that_stops_answering_is_timed_out(tmp_path, monkeypatch):
    from flowstate.asr import parakeet_backend

    monkeypatch.setenv("FLOWSTATE_PARAKEET_HELPER", str(_helper(tmp_path, "hang")))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(parakeet_backend, "REQUEST_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(parakeet_backend, "REQUEST_TIMEOUT_PER_AUDIO_SECOND", 0.0)
    model = parakeet_backend.ParakeetModel(tmp_path)

    started = time.monotonic()
    with pytest.raises(parakeet_backend.HelperTimeout):
        model.transcribe(_wav(tmp_path / "a.wav"))

    assert time.monotonic() - started < 5  # two attempts, then give up
    assert model._proc is None  # the wedged helper was killed
    model.close()


@pytest.mark.skipif(sys.platform == "win32", reason="shell launcher")
def test_a_working_helper_still_transcribes(tmp_path, monkeypatch):
    from flowstate.asr import parakeet_backend

    monkeypatch.setenv("FLOWSTATE_PARAKEET_HELPER", str(_helper(tmp_path, "ok")))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    model = parakeet_backend.ParakeetModel(tmp_path)

    segments, info = model.transcribe(_wav(tmp_path / "a.wav"))

    assert [s.text for s in segments] == ["hello there."]
    model.close()


@pytest.mark.skipif(sys.platform == "win32", reason="shell launcher")
def test_recordings_shorter_than_a_second_are_transcribed(tmp_path, monkeypatch):
    # Used to fail with "open() got an unexpected keyword argument
    # 'metadata_errors'" from the PyAV decoder.
    from flowstate.asr import parakeet_backend

    monkeypatch.setenv("FLOWSTATE_PARAKEET_HELPER", str(_helper(tmp_path, "ok")))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    model = parakeet_backend.ParakeetModel(tmp_path)

    segments, info = model.transcribe(_wav(tmp_path / "short.wav", seconds=0.6))

    assert [s.text for s in segments] == ["hello there."]
    assert info.duration == pytest.approx(0.6)
    model.close()


def test_short_wav_at_the_device_rate_is_resampled(tmp_path):
    from flowstate.asr.parakeet_backend import _read_wav

    path = tmp_path / "48k.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(np.full(24000, 16384, dtype=np.int16).tobytes())

    samples = _read_wav(path)

    assert len(samples) == 8000
    assert samples.dtype == np.float32
    assert samples[100] == pytest.approx(0.5)
