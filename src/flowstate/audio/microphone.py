"""The app's microphone. Everything outside this package goes through here,
and no call can wait on the audio system for longer than its timeout.

ProcessMicrophone (macOS) keeps the audio system in a small process of its
own, mic_worker.py, which is killed and replaced if it stops answering.
ThreadMicrophone (Windows and anything else) runs the same capture code on
a thread of FlowState, and abandons that thread if it stops answering.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from .. import platform
from .capture import Capture, InputDevice
from .mic_worker import HEADER, STREAM

logger = logging.getLogger("flowstate.audio")

# Bluetooth headsets take a second or two to switch their microphone on.
START_TIMEOUT_SECONDS = 6.0
STOP_TIMEOUT_SECONDS = 1.5
LIST_TIMEOUT_SECONDS = 1.5
NOT_RESPONDING = "Your microphone isn't responding. Unplug and reconnect it, or pick another one in Settings."


class MicrophoneError(RuntimeError):
    """The microphone could not be used; the message is meant for the user."""


class MicrophoneTimeout(MicrophoneError):
    pass


class _WorkerGone(MicrophoneError):
    pass


class _Worker:
    """One microphone process and the thread that reads what it sends."""

    def __init__(self, command: list[str], env: dict[str, str]):
        self._proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, env=env, close_fds=True)
        self._replies: queue.Queue = queue.Queue()
        self._next_id = 0
        self._sink: tuple[int, Callable[[bytes], None]] | None = None
        threading.Thread(target=self._read, name="FlowStateMicReader", daemon=True).start()

    @property
    def alive(self) -> bool:
        return self._proc.poll() is None

    def _read(self) -> None:
        source = self._proc.stdout
        try:
            while True:
                header = source.read(HEADER.size)
                if len(header) < HEADER.size:
                    break
                kind, length = HEADER.unpack(header)
                payload = source.read(length)
                if kind == b"A":
                    sink = self._sink
                    if sink is not None and STREAM.unpack_from(payload)[0] == sink[0]:
                        sink[1](payload[STREAM.size:])
                elif kind == b"J":
                    self._replies.put(json.loads(payload))
        except (OSError, ValueError):
            pass
        self._replies.put(None)

    def listen(self, stream: int, on_audio: Callable[[bytes], None]) -> None:
        self._sink = (stream, on_audio)

    def request(self, command: str, timeout: float, **fields) -> dict:
        self._next_id += 1
        try:
            self._proc.stdin.write(json.dumps({"id": self._next_id, "cmd": command, **fields}).encode() + b"\n")
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise _WorkerGone("The microphone process ended") from exc
        deadline = time.monotonic() + timeout
        while True:
            try:
                reply = self._replies.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise MicrophoneTimeout(NOT_RESPONDING) from None
            if reply is None:
                self._replies.put(None)
                raise _WorkerGone("The microphone process ended")
            if reply.get("id") != self._next_id:
                continue  # a late answer to a request that timed out
            if "error" in reply:
                raise MicrophoneError(reply["error"])
            return reply

    def kill(self) -> None:
        self._sink = None
        try:
            self._proc.kill()
            self._proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            # Stuck inside macOS, where even kill can't reach it. Closing its
            # pipes would wait for it; it can't do any harm, so leave it.
            logger.warning("The microphone process did not end")
            return
        for pipe in (self._proc.stdin, self._proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass


def worker_command() -> tuple[list[str], dict[str, str]]:
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        return [sys.executable, "--microphone"], env  # handled first thing in packaging/entry_point.py
    src = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    return [sys.executable, "-m", "flowstate.audio.mic_worker"], env


class ProcessMicrophone:
    def __init__(self, command: list[str] | None = None):
        self._command = command
        self._lock = threading.RLock()  # one request at a time
        self._worker: _Worker | None = None
        self._streams = 0
        self._devices: list[InputDevice] = []
        self._recording = False
        self._listener: Callable[[bytes], None] | None = None  # whoever opened it last
        self._closed = False

    def _ensure_worker(self) -> _Worker:
        if self._closed:
            raise MicrophoneError("FlowState is quitting")
        if self._worker is None or not self._worker.alive:
            self._discard()
            command, env = worker_command()
            self._worker = _Worker(self._command or command, env)
        return self._worker

    def _discard(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.kill()

    def prepare(self) -> None:
        """Start the process ahead of the first recording."""
        with self._lock:
            try:
                self._ensure_worker()
            except (OSError, MicrophoneError):
                logger.warning("Could not start the microphone process", exc_info=True)

    def open(self, device_name: str | None, on_audio: Callable[[bytes], None]) -> int:
        with self._lock:
            self._listener = on_audio
            for attempt in (1, 2):
                self._streams += 1
                try:
                    worker = self._ensure_worker()
                    worker.listen(self._streams, on_audio)
                    rate = int(worker.request("start", START_TIMEOUT_SECONDS, device=device_name,
                                              stream=self._streams)["rate"])
                    self._recording = True
                    return rate
                except (MicrophoneTimeout, _WorkerGone) as exc:
                    self._discard()
                    if attempt == 2:
                        logger.error("The microphone did not start: %s", exc)
                        raise MicrophoneError(NOT_RESPONDING) from exc
                    logger.warning("The microphone did not start (%s); restarting its process", exc)
            raise RuntimeError("unreachable")

    def close(self, on_audio: Callable[[bytes], None]) -> None:
        """Stop what open() started with this callback; if something else has
        opened the microphone since, that is left running. Never raises: by
        now the audio is already here."""
        with self._lock:
            if on_audio != self._listener:
                return
            self._listener = None
            self._recording = False
            if self._worker is None:
                return
            try:
                self._worker.request("stop", STOP_TIMEOUT_SECONDS)
                return
            except (MicrophoneTimeout, _WorkerGone) as exc:
                logger.error("The microphone did not stop (%s); restarting its process. "
                             "Nothing recorded is lost.", type(exc).__name__.strip("_"))
                self._discard()
            except MicrophoneError as exc:
                logger.warning("The microphone reported a problem while stopping: %s", exc)
                return
        self._restart_soon()

    def _restart_soon(self) -> None:
        threading.Thread(target=self.prepare, name="FlowStateMicRestart", daemon=True).start()

    def list_devices(self) -> list[InputDevice]:
        """Connected microphones. Called by windows while they are drawn, so
        when the microphone is busy starting it answers from memory."""
        if not self._lock.acquire(timeout=0.3):
            return list(self._devices)
        try:
            reply = self._ensure_worker().request("devices", LIST_TIMEOUT_SECONDS)
            self._devices = [InputDevice(*fields) for fields in reply["devices"]]
        except (MicrophoneTimeout, _WorkerGone) as exc:
            logger.warning("Could not list microphones: %s", exc)
            if not self._recording:  # never at the cost of a recording in progress
                self._discard()
                self._restart_soon()
        except (MicrophoneError, OSError) as exc:
            logger.warning("Could not list microphones: %s", exc)
        finally:
            self._lock.release()
        return list(self._devices)

    def shutdown(self) -> None:
        # Doesn't wait for a request in progress: FlowState is quitting.
        self._closed = True
        self._discard()


class ThreadMicrophone:
    def __init__(self, capture_factory: Callable[[], object] | None = None):
        self._factory = capture_factory or Capture
        self._lock = threading.RLock()
        self._capture = self._factory()
        self._tasks: queue.Queue | None = None
        self._devices: list[InputDevice] = []
        self._listener: Callable[[bytes], None] | None = None
        self._left_behind = False  # a stuck stream still exists in PortAudio

    @staticmethod
    def _work(tasks: queue.Queue) -> None:
        while True:
            task = tasks.get()
            if task is None:
                return
            fn, done, result = task
            try:
                result.append((True, fn()))
            except BaseException as exc:  # reported on the caller's thread
                result.append((False, exc))
            done.set()

    def _call(self, fn: Callable[[], object], timeout: float, abandon: bool = True):
        """Run fn on the microphone thread. If it takes too long, that thread
        and its stream are left behind and the next call gets new ones;
        abandon=False only stops waiting."""
        if self._tasks is None:
            self._tasks = queue.Queue()
            threading.Thread(target=self._work, args=(self._tasks,), name="FlowStateMicrophone", daemon=True).start()
        done, result = threading.Event(), []
        self._tasks.put((fn, done, result))
        if not done.wait(timeout):
            if not abandon:
                raise MicrophoneTimeout(NOT_RESPONDING)
            self._tasks.put(None)
            self._tasks = None
            self._capture = self._factory()
            self._left_behind = True
            raise MicrophoneTimeout(NOT_RESPONDING)
        ok, value = result[0]
        if not ok:
            raise value
        return value

    def prepare(self) -> None:
        pass

    def open(self, device_name: str | None, on_audio: Callable[[bytes], None]) -> int:
        with self._lock:
            self._listener = on_audio
            capture = self._capture
            abandoned = threading.Event()

            def start() -> int:
                rate = capture.start(device_name, lambda pcm: None if abandoned.is_set() else on_audio(pcm))
                if abandoned.is_set():
                    capture.stop()  # opened after everyone stopped waiting
                return rate

            try:
                return self._call(start, START_TIMEOUT_SECONDS)
            except MicrophoneTimeout:
                abandoned.set()
                logger.error("The microphone did not start within %.0fs", START_TIMEOUT_SECONDS)
                raise
            except MicrophoneError:
                raise
            except Exception as exc:
                raise MicrophoneError(f"Your microphone couldn't be opened: {exc}") from exc

    def close(self, on_audio: Callable[[bytes], None]) -> None:
        with self._lock:
            if on_audio != self._listener:
                return
            self._listener = None
            capture = self._capture
            try:
                self._call(capture.stop, STOP_TIMEOUT_SECONDS)
            except MicrophoneTimeout:
                logger.error("The microphone did not stop within %.1fs; continuing with the audio recorded so far",
                             STOP_TIMEOUT_SECONDS)
            except Exception:
                logger.warning("The microphone reported a problem while stopping", exc_info=True)

    def list_devices(self) -> list[InputDevice]:
        capture = self._capture

        def enumerate_devices() -> None:
            # Imported here because loading PortAudio ties Windows' audio
            # interfaces to the thread that does it: the microphone thread.
            from . import devices

            # Refreshing closes every open stream first, so it would hang on one
            # that is stuck. Better an old list than a second hang.
            if not self._left_behind:
                capture.refresh()  # left alone while recording
            self._devices = devices.list_input_devices()

        if not self._lock.acquire(timeout=0.3):
            return list(self._devices)
        try:
            self._call(enumerate_devices, LIST_TIMEOUT_SECONDS, abandon=False)
        except Exception as exc:
            logger.warning("Could not list microphones: %s", exc)
        finally:
            self._lock.release()
        return list(self._devices)

    def shutdown(self) -> None:
        if self._lock.acquire(timeout=0.3):
            try:
                if self._listener is not None:
                    self.close(self._listener)
            finally:
                self._lock.release()


_shared: ProcessMicrophone | ThreadMicrophone | None = None
_shared_lock = threading.Lock()


def microphone() -> ProcessMicrophone | ThreadMicrophone:
    """The app's one microphone; it can only be used for one thing at a time."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = ProcessMicrophone() if platform.supports("microphone_process") else ThreadMicrophone()
        return _shared


def list_input_devices() -> list[InputDevice]:
    return microphone().list_devices()
