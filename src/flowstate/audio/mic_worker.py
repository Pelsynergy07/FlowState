"""FlowState's microphone process: opens the microphone when asked and
streams the audio back. Started by microphone.ProcessMicrophone.

macOS's audio system can block a call to it forever. In FlowState's own
process that froze every later recording, and only force-quitting helped.
Here it can be killed and started again in well under a second, and the
audio recorded so far is already safe in FlowState.

Requests are JSON lines on stdin:
    {"id": 1, "cmd": "start", "device": "MacBook Pro Microphone", "stream": 7}
    {"id": 2, "cmd": "stop"}
    {"id": 3, "cmd": "devices"}
Replies are framed on stdout: one kind byte, a 4-byte length, the payload.
    "J"  a JSON reply carrying the request's id
    "A"  a 4-byte stream number, then 16-bit mono PCM
Closing stdin ends the process, so it never outlives FlowState.
"""

from __future__ import annotations

import json
import os
import queue
import struct
import sys
import threading

HEADER = struct.Struct("<cI")
STREAM = struct.Struct("<I")


def _write_frames(fd: int, frames: queue.Queue) -> None:
    with os.fdopen(fd, "wb", buffering=0) as out:
        try:
            while True:
                kind, payload = frames.get()
                data = HEADER.pack(kind, len(payload)) + payload
                while data:
                    data = data[out.write(data):]
        except OSError:
            os._exit(0)  # FlowState is gone


def _read_requests(requests: queue.Queue) -> None:
    # On its own thread: FlowState closing must end this process even while
    # the audio system is blocking the main thread.
    with os.fdopen(0, "rb") as source:
        for line in source:
            try:
                requests.put(json.loads(line))
            except ValueError:
                continue
    os._exit(0)


def main() -> int:
    # Replies get a private copy of stdout, so nothing a library prints can
    # end up in the middle of one.
    reply_fd = os.dup(1)
    os.dup2(2, 1)
    frames: queue.Queue = queue.Queue()
    requests: queue.Queue = queue.Queue()
    threading.Thread(target=_write_frames, args=(reply_fd, frames), daemon=True).start()
    threading.Thread(target=_read_requests, args=(requests,), daemon=True).start()

    from .capture import Capture
    from .devices import list_input_devices

    capture = Capture()

    def handle(request: dict) -> dict:
        command = request.get("cmd")
        if command == "start":
            capture.stop()
            capture.refresh()
            tag = STREAM.pack(int(request["stream"]))
            rate = capture.start(request.get("device"), lambda pcm: frames.put((b"A", tag + pcm)))
            return {"rate": rate}
        if command == "stop":
            capture.stop()
            return {}
        if command == "devices":
            capture.refresh()  # left alone while recording
            return {"devices": [[d.index, d.name, d.default_samplerate] for d in list_input_devices()]}
        raise ValueError(f"Unknown request {command!r}")

    while True:
        request = requests.get()
        try:
            reply = handle(request)
        except Exception as exc:
            reply = {"error": str(exc) or type(exc).__name__}
        frames.put((b"J", json.dumps({"id": request.get("id"), **reply}).encode()))


if __name__ == "__main__":
    sys.exit(main())
