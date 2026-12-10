"""One Quartz event tap on its own run-loop thread, torn down completely.

Both global hooks (keyboard.py, mouse.py) use this. Stopping a tap is
more than stopping its run loop: an event tap is a Mach port registered
with the WindowServer, and it stays registered -- and keeps being sent
every matching event -- until the port is invalidated. pynput only stops
the run loop, so each recording's mouse listener used to leave one dead
tap behind (one per recording, hundreds over a few days of uptime).

Here stop() disables the tap, removes its run-loop source and invalidates
the port, from the tap's own thread, and waits briefly for that thread.
The run loop runs in short slices, so a stop() that lands before the loop
has started still ends it.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

logger = logging.getLogger("flowstate.platform")

# How long one run-loop slice lasts before the stop flag is checked again.
_SLICE_SECONDS = 0.25
_JOIN_SECONDS = 1.0


class EventTap:
    """Calls handler(event_type, event) for each event in `mask` and passes
    its return value on: the event (or a replacement) to deliver it, None
    to swallow it. A listen-only tap can't swallow; its return is ignored
    and the WindowServer never waits for it."""

    def __init__(self, mask: int, handler: Callable, *, listen_only: bool, name: str):
        self._mask = mask
        self._handler = handler
        self._listen_only = listen_only
        self._name = name
        self._thread: threading.Thread | None = None
        self._tap = None
        self._run_loop = None
        self._stopping = threading.Event()
        self._ready = threading.Event()
        self.failed = False

    def start(self, wait: float = 2.0) -> None:
        self.failed = False
        self._stopping.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        # Report a missing permission synchronously, so callers can show it.
        self._ready.wait(timeout=wait)

    def stop(self) -> None:
        import Quartz

        self._stopping.set()
        self._ready.wait(timeout=_JOIN_SECONDS)
        tap = self._tap
        if tap is not None:
            # Stop deliveries at once; the thread invalidates the port.
            Quartz.CGEventTapEnable(tap, False)
        run_loop = self._run_loop
        if run_loop is not None:
            Quartz.CFRunLoopStop(run_loop)
            Quartz.CFRunLoopWakeUp(run_loop)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_JOIN_SECONDS)
            if thread.is_alive():
                logger.warning("%s did not stop within %.1fs", self._name, _JOIN_SECONDS)
        self._thread = None

    def _callback(self, proxy, event_type, event, refcon):
        import Quartz

        if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            # macOS switches off a tap that answered too slowly. Switch it
            # back on unless it is being stopped.
            if self._tap is not None and not self._stopping.is_set():
                Quartz.CGEventTapEnable(self._tap, True)
            return event
        if self._stopping.is_set():
            return event
        try:
            result = self._handler(event_type, event)
        except Exception:
            logger.error("%s callback raised", self._name, exc_info=True)
            return event
        return event if self._listen_only else result

    def _run(self) -> None:
        import Quartz

        try:
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionListenOnly if self._listen_only else Quartz.kCGEventTapOptionDefault,
                self._mask,
                self._callback,
                None,
            )
        except Exception:
            logger.error("Could not create %s", self._name, exc_info=True)
            tap = None
        if tap is None:
            self.failed = True
            self._ready.set()
            return
        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        run_loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(run_loop, source, Quartz.kCFRunLoopCommonModes)
        self._tap = tap
        self._run_loop = run_loop
        try:
            if not self._stopping.is_set():
                Quartz.CGEventTapEnable(tap, True)
            self._ready.set()
            while not self._stopping.is_set():
                Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, _SLICE_SECONDS, False)
        finally:
            Quartz.CGEventTapEnable(tap, False)
            Quartz.CFRunLoopRemoveSource(run_loop, source, Quartz.kCFRunLoopCommonModes)
            Quartz.CFMachPortInvalidate(tap)
            self._tap = None
            self._run_loop = None
            self._ready.set()
