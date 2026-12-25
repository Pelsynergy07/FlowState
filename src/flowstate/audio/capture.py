"""The only code that opens a microphone stream (PortAudio, via sounddevice).

Used two ways, see microphone.py: inside FlowState's microphone process on
macOS, and on a thread of the app itself elsewhere. Kept free of numpy and
of the rest of FlowState so the microphone process stays small and starts
fast.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

logger = logging.getLogger("flowstate.audio")

TARGET_SAMPLERATE = 16000
# Audio is handed over in 20 ms pieces. The size must be explicit: left to
# choose, macOS picks 15 samples at 16 kHz and calls Python over 1,000 times
# a second. Python can't answer that fast, so Core Audio reported hundreds of
# "overload" errors per recording, slowed the whole Mac down, and now and
# then never came back from stopping the microphone.
CHUNK_SECONDS = 0.02


@dataclass(frozen=True)
class InputDevice:
    index: int
    name: str
    default_samplerate: float


class Capture:
    def __init__(self):
        self._stream = None

    @property
    def active(self) -> bool:
        return self._stream is not None

    def refresh(self) -> None:
        """Forget PortAudio's device list, which it only reads once, so
        microphones plugged in since (and a new system default) are seen."""
        import sounddevice as sd

        if self._stream is None:
            sd._terminate()
            sd._initialize()

    def start(self, device_name: str | None, on_audio: Callable[[bytes], None]) -> int:
        """Opens the named microphone (None = system default) and returns the
        sample rate its audio arrives at."""
        import sounddevice as sd

        from .devices import find_input_device

        self.stop()
        device = find_input_device(device_name)
        if device is None:
            raise RuntimeError("No microphone was found. Connect one and try again.")

        def callback(indata, frames, time_info, status) -> None:
            on_audio(bytes(indata))

        # 16 kHz is what the speech models want, and macOS and Windows
        # resample to it almost always. A device that refuses records at its
        # own rate instead; the speech engine resamples.
        rates = [TARGET_SAMPLERATE]
        native = int(device.default_samplerate or 0)
        if native and native != TARGET_SAMPLERATE:
            rates.append(native)
        for rate in rates:
            stream = None
            try:
                stream = sd.RawInputStream(device=device.index, samplerate=rate, channels=1, dtype="int16",
                                           blocksize=int(rate * CHUNK_SECONDS), callback=callback)
                stream.start()
            except Exception as exc:
                if stream is not None:
                    stream.close(ignore_errors=True)
                if rate == rates[-1]:
                    raise
                logger.info("%s refused %d Hz (%s); using its own rate", device.name, rate, exc)
                continue
            self._stream = stream
            return rate
        raise RuntimeError("unreachable")

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
