"""Records the microphone into memory, then into a mono WAV file."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .buffer import PcmBuffer
from .microphone import microphone


class Recorder:
    """One recording at a time. Each gets its own buffer, so whatever still
    reads an earlier recording never sees the next one's audio."""

    def __init__(self, device_name: str | None = None, source=None):
        self.device_name = device_name  # None = system default, looked up at every start
        self._source = source
        self.buffer = PcmBuffer()

    @property
    def _microphone(self):
        return self._source or microphone()

    def start(self) -> None:
        self.buffer = buffer = PcmBuffer()
        buffer.samplerate = self._microphone.open(self.device_name, buffer.append)

    def stop_and_save(self, wav_path: Path) -> Path:
        self._microphone.close(self.buffer.append)
        buffer, self.buffer = self.buffer, PcmBuffer()
        return buffer.save(wav_path)

    def abort_and_close(self) -> None:
        """Stop without saving."""
        self._microphone.close(self.buffer.append)
        self.buffer = PcmBuffer()

    def snapshot_audio(self, start_seconds: float = 0.0, end_seconds: float | None = None) -> tuple[np.ndarray, int]:
        return self.buffer.snapshot_audio(start_seconds, end_seconds)

    def level(self) -> float:
        return self.buffer.level()
