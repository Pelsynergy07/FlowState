"""Microphone recording into a mono WAV file via a ring-buffer queue.

Requests 16 kHz directly from the device (Windows' shared-mode audio
engine and macOS Core Audio transparently resample in the vast majority
of cases). If a
device refuses that rate, we fall back to its native rate -- correctness
is preserved either way, because the ASR engine decodes WAV files through
PyAV, which resamples to whatever it needs regardless of the file's rate.
"""

from __future__ import annotations

import logging
import math
import queue
import threading
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

logger = logging.getLogger("flowstate.audio")

TARGET_SAMPLERATE = 16000
# Stopping a Core Audio / WASAPI stream normally takes milliseconds, but it
# can block indefinitely (e.g. while the audio device is changing). The
# recorded audio is already queued by then, so never wait longer than this.
STREAM_STOP_TIMEOUT_SECONDS = 2.0
CHANNELS = 1
DTYPE = "int16"


class Recorder:
    def __init__(self, device_index: int | None = None):
        self._device_index = device_index
        self._queue: queue.Queue[np.ndarray] = queue.Queue()
        self._stream: sd.InputStream | None = None
        # Probed on first use, not here: on macOS asking Core Audio about the
        # microphone can wait on the permission prompt, which must never
        # block app startup.
        self._samplerate_value: int | None = None

    @property
    def _samplerate(self) -> int:
        if self._samplerate_value is None:
            self._samplerate_value = self._detect_samplerate()
        return self._samplerate_value

    @_samplerate.setter
    def _samplerate(self, value: int) -> None:
        self._samplerate_value = value

    def _detect_samplerate(self) -> int:
        try:
            sd.check_input_settings(
                device=self._device_index,
                samplerate=TARGET_SAMPLERATE,
                channels=CHANNELS,
                dtype=DTYPE,
            )
            return TARGET_SAMPLERATE
        except Exception:
            pass

        try:
            idx = self._device_index if self._device_index is not None else sd.default.device[0]
            if idx is not None and idx >= 0:
                device_info = sd.query_devices(idx)
                if isinstance(device_info, dict):
                    return int(device_info.get("default_samplerate", TARGET_SAMPLERATE))
        except Exception:
            pass
        return TARGET_SAMPLERATE

    def _callback_for(self, target: queue.Queue):
        """Each stream writes into its own queue: a stream that could not be
        stopped in time keeps writing into that one, never the next one's."""
        def callback(indata, frames, time_info, status) -> None:
            if status:
                logger.debug("Audio input status: %s", status)
            target.put(indata.copy())
        return callback

    def start(self) -> None:
        self._queue = queue.Queue()
        callback = self._callback_for(self._queue)
        try:
            self._stream = sd.InputStream(
                device=self._device_index,
                samplerate=self._samplerate,
                channels=CHANNELS,
                dtype=DTYPE,
                callback=callback,
            )
            self._stream.start()
        except Exception:
            logger.warning("Primary samplerate %d failed; falling back to device query rate", self._samplerate, exc_info=True)
            device_index = self._device_index if self._device_index is not None else sd.default.device[0]
            device_info = sd.query_devices(device_index)
            fallback_rate = int(device_info["default_samplerate"])
            self._stream = sd.InputStream(
                device=self._device_index,
                samplerate=fallback_rate,
                channels=CHANNELS,
                dtype=DTYPE,
                callback=callback,
            )
            self._samplerate = fallback_rate
            self._stream.start()

    def _close_stream(self) -> None:
        """Stop and release the stream, waiting at most
        STREAM_STOP_TIMEOUT_SECONDS. A stream that will not stop is left
        behind rather than freezing the recording flow (and with it every
        hotkey) until FlowState is force-quit."""
        stream, self._stream = self._stream, None
        if stream is None:
            return
        errors: list[BaseException] = []

        def close() -> None:
            try:
                stream.stop()
                stream.close()
            except BaseException as exc:  # reported on the caller's thread
                errors.append(exc)

        closer = threading.Thread(target=close, name="FlowStateMicStop", daemon=True)
        closer.start()
        closer.join(STREAM_STOP_TIMEOUT_SECONDS)
        if closer.is_alive():
            logger.error("The microphone did not stop within %.0fs; continuing with the audio recorded so far",
                         STREAM_STOP_TIMEOUT_SECONDS)
            return
        if errors:
            raise errors[0]

    def abort_and_close(self) -> None:
        """Safely stops and releases stream without saving audio."""
        try:
            self._close_stream()
        except Exception:
            pass
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except Exception:
                break


    def stop_and_save(self, wav_path: Path) -> Path:
        self._close_stream()

        chunks = []
        while not self._queue.empty():
            chunks.append(self._queue.get_nowait())

        audio = np.concatenate(chunks, axis=0) if chunks else np.zeros((0, CHANNELS), dtype=np.int16)

        wav_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(2)  # int16
            wf.setframerate(self._samplerate)
            wf.writeframes(audio.tobytes())

        return wav_path

    def snapshot_audio(self, start_seconds: float = 0.0, end_seconds: float | None = None) -> tuple[np.ndarray, int]:
        """Read a window without consuming the full recording's audio.

        Only copy queue references under its lock; slicing/concatenation happen
        outside it so microphone callbacks remain fast.
        """
        with self._queue.mutex:
            chunks = list(self._queue.queue)
        start = int(start_seconds * self._samplerate)
        end = int(end_seconds * self._samplerate) if end_seconds is not None else sum(len(c) for c in chunks)
        pieces = []
        position = 0
        for chunk in chunks:
            stop = position + len(chunk)
            if stop > start and position < end:
                pieces.append(chunk[max(0, start - position):min(len(chunk), end - position)])
            position = stop
            if position >= end:
                break
        audio = np.concatenate(pieces, axis=0) if pieces else np.zeros((0, CHANNELS), dtype=np.int16)
        return audio, self._samplerate

    def level(self) -> float:
        """Approximate current input level (0..1), for the HUD meter.
        Best-effort peek at the tail of the queue without draining it.

        Uses perceptual (dB) scaling, not linear: normal speaking volume
        sits nowhere near full-scale amplitude, so a linear 0..32768 map
        made the meter look almost static during real speech (bars barely
        cleared their minimum-height floor) while looking lively during
        the fake processing animation. -45dBFS..-3dBFS covers quiet to
        fairly loud speech and maps it across the full 0..1 range.
        """
        try:
            latest = list(self._queue.queue)[-1]
        except IndexError:
            return 0.0
        if latest.size == 0:
            return 0.0
        peak = float(np.abs(latest).max())
        if peak <= 1.0:
            return 0.0
        db = 20 * math.log10(peak / 32768.0)
        floor_db, ceiling_db = -45.0, -3.0
        return max(0.0, min(1.0, (db - floor_db) / (ceiling_db - floor_db)))
