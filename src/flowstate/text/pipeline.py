"""Orchestrates the cleanup pipeline: vocabulary pass -> rules -> smart formatting."""

from __future__ import annotations

from .formatter import SmartFormatter, needs_polish
from .vocabulary import apply_vocabulary
from .structure import structure_text
from .disfluency import clean_disfluencies
from .dates import format_dates


def apply_rules(text: str) -> str:
    """Instant, content-preserving cleanup: fillers, dates, explicit layout cues."""
    return structure_text(format_dates(clean_disfluencies(text)))


class CleanupPipeline:
    def __init__(
        self,
        formatter: SmartFormatter | None = None,
        vocabulary_enabled: bool = True,
        grammar_enabled: bool = True,
        device_preference: str = "auto",
    ):
        self._formatter = formatter or SmartFormatter(device_preference=device_preference)
        self.vocabulary_enabled = vocabulary_enabled
        self.grammar_enabled = grammar_enabled

    def preload(self) -> bool:
        return self._formatter.preload()

    def wake(self) -> None:
        """A recording started: have the formatting model ready by its end."""
        wake = getattr(self._formatter, "wake", None)
        if wake is not None and self.grammar_enabled:
            wake()

    def close(self) -> None:
        close = getattr(self._formatter, "close", None)
        if close is not None:
            close()

    def run(self, text: str, *, budget_seconds: float | None = None, allow_load: bool = True, cancel_event=None,
            polish: bool | None = None) -> str:
        result = text
        if self.vocabulary_enabled:
            result = apply_vocabulary(result)
        if self.grammar_enabled:
            # Explicit email/list/paragraph cues must work even if inference
            # is unavailable, cancelled or out of time.
            result = apply_rules(result)
            # The model only helps where Whisper's punctuation is missing; on
            # punctuated speech it copies the text and just costs time.
            if needs_polish(result) if polish is None else polish:
                result = self._formatter.correct(result, budget_seconds=budget_seconds, allow_load=allow_load,
                                                 cancel_event=cancel_event)
                result = apply_rules(result)
        return result
