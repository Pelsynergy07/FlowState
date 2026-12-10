"""The stop -> transcribe path must never wait forever: a microphone that
will not stop or a speech helper that stops answering used to leave
FlowState "processing" until it was force-quit."""

import json
import logging
import sys
import threading
import time
import wave

import numpy as np
import pytest

from flowstate.audio import recorder as recorder_module
from flowstate.audio.recorder import Recorder
from flowstate.diagnostics import stall_watch


class _StuckStream:
    def __init__(self):
        self.release = threading.Event()

    def stop(self):
        self.release.wait(10)

    def close(self):
        pass


def test_microphone_that_will_not_stop_does_not_block_saving(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder_module, "STREAM_STOP_TIMEOUT_SECONDS", 0.2)
    rec = Recorder()
    rec._samplerate = 16000
    stuck = _StuckStream()
    rec._stream = stuck
    rec._queue.put(np.ones((1600, 1), dtype=np.int16))

    started = time.monotonic()
    path = rec.stop_and_save(tmp_path / "audio.wav")
    stuck.release.set()

    assert time.monotonic() - started < 2
    with wave.open(str(path), "rb") as audio:
        assert audio.getnframes() == 1600  # the audio recorded so far is kept


def test_abort_with_a_stuck_microphone_returns(monkeypatch):
    monkeypatch.setattr(recorder_module, "STREAM_STOP_TIMEOUT_SECONDS", 0.2)
    rec = Recorder()
    stuck = _StuckStream()
    rec._stream = stuck

    started = time.monotonic()
    rec.abort_and_close()
    stuck.release.set()

    assert time.monotonic() - started < 2
    assert rec._stream is None


def test_stream_errors_still_reach_the_caller(tmp_path):
    class _Broken:
        def stop(self):
            raise OSError("device gone")

        def close(self):
            pass

    rec = Recorder()
    rec._samplerate = 16000
    rec._stream = _Broken()
    with pytest.raises(OSError):
        rec.stop_and_save(tmp_path / "audio.wav")


def test_an_abandoned_stream_keeps_writing_to_its_own_queue():
    rec = Recorder()
    old_queue = rec._queue
    callback = rec._callback_for(old_queue)
    rec._queue = recorder_module.queue.Queue()  # what start() does for the next recording

    callback(np.zeros((4, 1), dtype=np.int16), 4, None, None)

    assert old_queue.qsize() == 1 and rec._queue.empty()


def test_stall_watch_logs_every_thread_when_a_step_hangs(caplog):
    with caplog.at_level(logging.ERROR, logger="flowstate.diagnostics"):
        with stall_watch("Stopping the recording", 0.05):
            time.sleep(0.3)
    assert "Stopping the recording has taken over" in caplog.text
    assert "--- thread MainThread ---" in caplog.text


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
