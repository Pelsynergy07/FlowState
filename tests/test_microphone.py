"""A microphone that stops answering must cost a second, not the app: macOS's
audio system can block a call forever, and every recording after that used to
fail until FlowState was force-quit."""

import os
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from flowstate.audio import microphone as mic
from flowstate.audio.buffer import PcmBuffer
from flowstate.audio.recorder import Recorder

# Speaks mic_worker's protocol. Each start sends 0.1 s of audio. The mode file
# lists what this process does wrong; it is emptied so a new process works.
_FAKE_WORKER = r'''
import json, struct, sys, time
mode_file = sys.argv[1]
mode = open(mode_file).read()
open(mode_file, "w").close()
out = sys.stdout.buffer
def frame(kind, payload):
    out.write(struct.pack("<cI", kind, len(payload)) + payload); out.flush()
for line in sys.stdin:
    request = json.loads(line)
    command = request["cmd"]
    if "hang-" + command in mode:
        time.sleep(60)
    reply = {"id": request["id"]}
    if command == "start":
        if "refuse" in mode:
            reply["error"] = "No microphone was found."
        else:
            reply["rate"] = 16000
    if command == "devices":
        reply["devices"] = [[3, "Desk Mic", 48000.0]]
    frame(b"J", json.dumps(reply).encode())
    if command == "start":
        frame(b"A", struct.pack("<I", request["stream"] - 1) + b"\x09\x09" * 50)  # an older stream's
        frame(b"A", struct.pack("<I", request["stream"]) + b"\x01\x00" * 1600)
        if "crash" in mode:
            sys.exit(1)
'''


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(mic, "START_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(mic, "STOP_TIMEOUT_SECONDS", 0.4)
    monkeypatch.setattr(mic, "LIST_TIMEOUT_SECONDS", 1.0)
    script, mode = tmp_path / "worker.py", tmp_path / "mode"
    script.write_text(_FAKE_WORKER)
    mode.write_text("")
    source = mic.ProcessMicrophone(command=[sys.executable, str(script), str(mode)])
    source.mode = mode
    yield source
    source.shutdown()


def record(source, path):
    recorder = Recorder(source=source)
    recorder.start()
    deadline = time.monotonic() + 3
    while len(recorder.buffer) < 1600 and time.monotonic() < deadline:
        time.sleep(0.01)
    saved = recorder.stop_and_save(path)
    with wave.open(str(saved)) as audio:
        return audio.getnframes()


def test_recordings_contain_exactly_their_own_audio(source, tmp_path):
    assert record(source, tmp_path / "a.wav") == 1600
    first = source._worker
    assert record(source, tmp_path / "b.wav") == 1600
    assert source._worker is first  # one process serves them all


def test_a_microphone_that_will_not_stop_loses_nothing_and_the_next_one_works(source, tmp_path):
    source.mode.write_text("hang-stop")
    started = time.monotonic()
    assert record(source, tmp_path / "a.wav") == 1600
    assert time.monotonic() - started < 3
    assert record(source, tmp_path / "b.wav") == 1600


def test_a_microphone_that_will_not_start_is_restarted_within_the_same_press(source, tmp_path):
    source.mode.write_text("hang-start")
    assert record(source, tmp_path / "a.wav") == 1600


def test_a_microphone_that_never_answers_ends_in_a_clear_message(source, monkeypatch):
    real = mic._Worker

    def always_broken(command, env):
        source.mode.write_text("hang-start")
        return real(command, env)

    monkeypatch.setattr(mic, "_Worker", always_broken)
    started = time.monotonic()
    with pytest.raises(mic.MicrophoneError, match="isn't responding"):
        source.open(None, lambda pcm: None)
    assert time.monotonic() - started < 4


def test_a_process_that_dies_while_recording_keeps_what_was_recorded(source, tmp_path):
    source.mode.write_text("crash")
    assert record(source, tmp_path / "a.wav") == 1600
    assert record(source, tmp_path / "b.wav") == 1600


def test_a_refused_microphone_says_why_without_a_pointless_retry(source):
    source.mode.write_text("refuse")
    with pytest.raises(mic.MicrophoneError, match="No microphone was found"):
        source.open(None, lambda pcm: None)


def test_microphones_are_listed_and_remembered_while_the_audio_system_hangs(source):
    assert [d.name for d in source.list_devices()] == ["Desk Mic"]
    source._discard()
    source.mode.write_text("hang-devices")
    started = time.monotonic()
    assert [d.name for d in source.list_devices()] == ["Desk Mic"]
    assert time.monotonic() - started < 2.5


def test_listing_microphones_does_not_wait_for_one_that_is_opening(source):
    source.list_devices()
    with source._lock:
        result = []
        thread = threading.Thread(target=lambda: result.append(source.list_devices()))
        started = time.monotonic()
        thread.start()
        thread.join(5)
    assert time.monotonic() - started < 1 and result[0][0].name == "Desk Mic"


def test_closing_the_level_meter_does_not_end_a_recording_that_took_over(source):
    meter, recording = PcmBuffer(), PcmBuffer()
    source.open(None, meter.append)
    source.open(None, recording.append)
    source.close(meter.append)
    assert source._recording
    source.close(recording.append)
    assert not source._recording


def test_nothing_restarts_the_microphone_while_flowstate_quits(source):
    source.list_devices()
    worker = source._worker
    source.shutdown()
    assert not worker.alive
    with pytest.raises(mic.MicrophoneError):
        source.open(None, lambda pcm: None)


def test_a_process_that_cannot_be_killed_holds_nobody_up(source, monkeypatch):
    source.list_devices()
    worker = source._worker
    with monkeypatch.context() as patched:
        patched.setattr(worker._proc, "kill", lambda: None)
        started = time.monotonic()
        source._discard()
        assert time.monotonic() - started < 4
    assert [d.name for d in source.list_devices()] == ["Desk Mic"]  # a new one took over
    worker._proc.kill()


def test_the_real_microphone_process_ends_with_flowstate():
    command, env = mic.worker_command()
    process = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    process.stdin.close()
    assert process.wait(timeout=10) == 0


# -- On a thread (Windows) -----------------------------------------------------

class _Capture:
    """Stands in for capture.Capture; `stuck` names the call that never returns."""

    made = []
    stuck = ""

    def __init__(self):
        self.release = threading.Event()
        self.stopped = False
        _Capture.made.append(self)

    def _maybe_hang(self, name):
        if _Capture.stuck == name:
            _Capture.stuck = ""
            self.release.wait(10)

    def refresh(self):
        pass

    def start(self, device_name, on_audio):
        self._maybe_hang("start")
        self.on_audio = on_audio
        on_audio(b"\x01\x00" * 1600)
        return 16000

    def stop(self):
        self._maybe_hang("stop")
        self.stopped = True


@pytest.fixture
def threaded(monkeypatch):
    monkeypatch.setattr(mic, "START_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(mic, "STOP_TIMEOUT_SECONDS", 0.3)
    _Capture.made, _Capture.stuck = [], ""
    yield mic.ThreadMicrophone(_Capture)
    for capture in _Capture.made:
        capture.release.set()


@pytest.mark.parametrize("stuck", ["stop", ""])
def test_threaded_microphone_keeps_the_audio_and_records_again(threaded, tmp_path, stuck):
    _Capture.stuck = stuck
    started = time.monotonic()
    assert record(threaded, tmp_path / "a.wav") == 1600
    assert time.monotonic() - started < 2
    assert record(threaded, tmp_path / "b.wav") == 1600


def test_a_stuck_stream_is_never_touched_again(threaded, tmp_path, monkeypatch):
    from flowstate.audio import devices

    refreshed = []
    monkeypatch.setattr(_Capture, "refresh", lambda self: refreshed.append(self))
    monkeypatch.setattr(devices, "list_input_devices", lambda: [])
    threaded.list_devices()
    assert len(refreshed) == 1
    _Capture.stuck = "stop"
    record(threaded, tmp_path / "a.wav")
    threaded.list_devices()  # refreshing would wait for the stuck stream
    assert len(refreshed) == 1


def test_threaded_microphone_that_opens_too_late_is_closed_again(threaded, tmp_path):
    _Capture.stuck = "start"
    late = PcmBuffer()
    with pytest.raises(mic.MicrophoneError, match="isn't responding"):
        threaded.open(None, late.append)
    first = _Capture.made[0]
    assert record(threaded, tmp_path / "a.wav") == 1600  # a fresh one works
    first.release.set()
    deadline = time.monotonic() + 2
    while not first.stopped and time.monotonic() < deadline:
        time.sleep(0.01)
    assert first.stopped and len(late) == 0


# -- What is opened ------------------------------------------------------------

class _FakeSoundDevice:
    def __init__(self, refuse=()):
        self.refuse, self.opened = refuse, []
        self.RawInputStream = self._open

    def _open(self, **options):
        if options["samplerate"] in self.refuse:
            raise ValueError("Invalid sample rate")
        self.opened.append(options)
        return type("Stream", (), {"start": lambda s: None, "stop": lambda s: None, "close": lambda s, **k: None})()


@pytest.mark.parametrize("refuse, rate", [((), 16000), ((16000,), 48000)])
def test_buffer_size_is_always_explicit(monkeypatch, refuse, rate):
    # Left to choose, macOS calls back over 1,000 times a second, which
    # overloaded the audio system until it hung.
    from flowstate.audio import capture, devices

    fake = _FakeSoundDevice(refuse)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(devices, "find_input_device", lambda name: capture.InputDevice(2, "Mic", 48000.0))
    assert capture.Capture().start(None, lambda pcm: None) == rate
    assert fake.opened[0]["samplerate"] == rate
    assert fake.opened[0]["blocksize"] == rate // 50


def test_an_unplugged_microphone_falls_back_to_the_default(monkeypatch):
    from flowstate.audio import capture, devices

    default = capture.InputDevice(0, "Built-in", 48000.0)
    monkeypatch.setattr(devices, "list_input_devices", lambda: [default])
    monkeypatch.setattr(devices, "default_input_device", lambda: default)
    assert devices.find_input_device("AirPods") is default
    assert devices.find_input_device(None) is default


@pytest.mark.skipif(sys.platform != "darwin", reason="Windows uses the audio system in-process")
def test_the_app_never_loads_the_audio_system_itself():
    code = ("import sys, flowstate.app, flowstate.ui.settings_window, flowstate.ui.onboarding;"
            "sys.exit('sounddevice' in sys.modules)")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    assert subprocess.run([sys.executable, "-c", code], env=env, timeout=60).returncode == 0


def test_level_reads_only_the_newest_audio():
    buffer = PcmBuffer()
    buffer.append(np.full(16000, 20000, dtype=np.int16).tobytes())
    assert buffer.level() > 0.8
    buffer.append(np.zeros(1600, dtype=np.int16).tobytes())
    assert buffer.level() == 0.0
