"""One recording's audio in memory: 16-bit mono PCM that only grows.

A flat byte array rather than a queue of small numpy chunks. Reading the
newest level or a live window costs the same however long the recording
is, and a minute of speech takes 2 MB instead of roughly ten times that
in per-chunk overhead.
"""

from __future__ import annotations

import math
import threading
import wave
from pathlib import Path

import numpy as np

SAMPLE_BYTES = 2
_LEVEL_SECONDS = 0.05


class PcmBuffer:
    def __init__(self, samplerate: int = 16000):
        self.samplerate = samplerate
        self._data = bytearray()
        self._lock = threading.Lock()

    def append(self, pcm: bytes) -> None:
        with self._lock:
            self._data += pcm

    def __len__(self) -> int:
        """Samples recorded so far."""
        return len(self._data) // SAMPLE_BYTES

    def _samples(self, start: int, end: int | None) -> np.ndarray:
        with self._lock:
            total = len(self._data) // SAMPLE_BYTES
            end = total if end is None else min(end, total)
            start = max(0, min(start, end))
            # Copied out: a view would stop the byte array from growing.
            pcm = bytes(memoryview(self._data)[start * SAMPLE_BYTES:end * SAMPLE_BYTES])
        return np.frombuffer(pcm, dtype=np.int16)

    def snapshot_audio(self, start_seconds: float = 0.0,
                       end_seconds: float | None = None) -> tuple[np.ndarray, int]:
        """A window of the recording as (samples, rate), leaving it intact."""
        rate = self.samplerate
        end = None if end_seconds is None else int(end_seconds * rate)
        return self._samples(int(start_seconds * rate), end).reshape(-1, 1), rate

    def level(self) -> float:
        """The newest input level (0..1), for the recording bar's meter.

        Uses perceptual (dB) scaling, not linear: normal speaking volume
        sits nowhere near full-scale amplitude, so a linear 0..32768 map
        made the meter look almost static during real speech. -45dBFS..
        -3dBFS covers quiet to fairly loud speech.
        """
        total = len(self)
        latest = self._samples(total - int(self.samplerate * _LEVEL_SECONDS), total)
        if not latest.size:
            return 0.0
        peak = float(np.abs(latest.astype(np.int32)).max())
        if peak <= 1.0:
            return 0.0
        db = 20 * math.log10(peak / 32768.0)
        floor_db, ceiling_db = -45.0, -3.0
        return max(0.0, min(1.0, (db - floor_db) / (ceiling_db - floor_db)))

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            pcm = bytes(self._data)
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(SAMPLE_BYTES)
            out.setframerate(self.samplerate)
            out.writeframes(pcm)
        return path
