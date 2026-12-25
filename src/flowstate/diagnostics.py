"""Leave evidence in the log when part of the recording flow stalls.

A hang inside the stop/transcribe/paste flow used to leave nothing in the
log: the last line was the hotkey release, and the user had to force-quit.
stall_watch() writes every thread's stack to the log if the guarded block
is still running after `seconds`, so the next report says exactly where.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import traceback
from contextlib import contextmanager

logger = logging.getLogger("flowstate.diagnostics")

_exit_deadline: threading.Timer | None = None


def exit_within(seconds: float) -> None:
    """Quitting must end in the process being gone. Something that will not
    let go (an audio driver, a model unloading) used to leave FlowState
    running without a window, which also blocked it from being reopened."""
    global _exit_deadline
    if _exit_deadline is not None:
        return

    def force() -> None:
        logger.error("FlowState did not finish quitting within %.0fs; ending it. Thread stacks follow\n%s",
                     seconds, thread_stacks())
        logging.shutdown()
        os._exit(0)

    _exit_deadline = threading.Timer(seconds, force)
    _exit_deadline.daemon = True
    _exit_deadline.start()


def thread_stacks() -> str:
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        parts.append(f"--- thread {names.get(ident, ident)} ---\n" + "".join(traceback.format_stack(frame)))
    return "\n".join(parts)


@contextmanager
def stall_watch(label: str, seconds: float):
    def report() -> None:
        logger.error("%s has taken over %.0fs; thread stacks follow\n%s", label, seconds, thread_stacks())

    timer = threading.Timer(seconds, report)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
