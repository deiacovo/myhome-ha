"""Collect lighting status replies to a single read-only general request."""
from __future__ import annotations

import re
import socket
import threading
import time

from .openwebnet import (
    ACK,
    CONN_TYPE_CMD,
    NACK,
    Mhs1ConnParams,
    open_authenticated_socket,
    send_frame,
)


SCAN_TIMEOUT_SEC = 30.0
CONNECT_TIMEOUT_SEC = 2.0
CANCEL_POLL_SEC = 0.25
MAX_FRAME_BYTES = 128
MAX_TOTAL_BYTES = 1024 * 1024
MAX_FRAMES = 8192
MAX_DEVICES = 2000
_STATUS = re.compile(r"\*1\*([0-9]|10)\*([0-9]{1,8}(?:#[0-9]{1,8}){0,4})##\Z")


def scan_lighting(
    params: Mhs1ConnParams, cancel: threading.Event,
) -> tuple[str, dict[str, str]]:
    """Return a terminal outcome and the observed binary states by WHERE.

    Only ``*#1*0##`` is sent after the existing CMD authentication. Replies
    are observations, requiring a separate point query before configuration.
    ``complete`` requires the terminating ACK. NACK, broken connections,
    limits, malformed framing and cancellation retain earlier observations.

    The collection has a 30-second budget measured from function entry and
    checks cancellation at most every 250 ms while receiving. The existing
    connection/authentication helper applies a two-second socket timeout,
    but does not support cancellation or an absolute authentication deadline.
    Its elapsed time consumes the collection budget. DNS resolution also
    follows the system resolver's timeouts.
    """
    results: dict[str, str] = {}
    sock = None
    deadline = time.monotonic() + SCAN_TIMEOUT_SEC
    if cancel.is_set():
        return "cancelled", results
    try:
        try:
            sock = open_authenticated_socket(
                params, CONN_TYPE_CMD, timeout_sec=CONNECT_TIMEOUT_SEC,
            )
        except (TimeoutError, socket.timeout):
            return ("cancelled" if cancel.is_set() else "timeout"), results
        except (OSError, RuntimeError, ValueError, IndexError, StopIteration):
            return ("cancelled" if cancel.is_set() else "offline"), results

        if cancel.is_set():
            return "cancelled", results
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout", results
        sock.settimeout(min(CANCEL_POLL_SEC, remaining))
        send_frame(sock, "*#1*0##")

        buffer = b""
        total_bytes = 0
        frames = 0
        while True:
            if cancel.is_set():
                return "cancelled", results
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout", results
            sock.settimeout(min(CANCEL_POLL_SEC, remaining))
            try:
                chunk = sock.recv(4096)
            except (TimeoutError, socket.timeout):
                continue
            if not chunk:
                return "offline", results
            total_bytes += len(chunk)
            if total_bytes > MAX_TOTAL_BYTES:
                return "incomplete", results
            buffer += chunk
            while b"##" in buffer:
                if cancel.is_set():
                    return "cancelled", results
                raw, buffer = buffer.split(b"##", 1)
                frames += 1
                if len(raw) + 2 > MAX_FRAME_BYTES or frames > MAX_FRAMES:
                    return "incomplete", results
                try:
                    frame = (raw + b"##").decode("ascii")
                except UnicodeDecodeError:
                    return "incomplete", results
                if frame == NACK:
                    return "nack", results
                if frame == ACK:
                    return ("incomplete" if buffer else "complete"), results
                if not frame.startswith("*"):
                    return "incomplete", results
                match = _STATUS.fullmatch(frame)
                if match is None:
                    continue
                state, where = match.groups()
                # General/area zero and group addresses cannot identify a load.
                if int(where.split("#", 1)[0]) == 0:
                    continue
                if where not in results and len(results) >= MAX_DEVICES:
                    return "incomplete", results
                results[where] = "ON" if state != "0" else "OFF"
            if len(buffer) > MAX_FRAME_BYTES:
                return "incomplete", results
    except (TimeoutError, socket.timeout):
        return ("cancelled" if cancel.is_set() else "timeout"), results
    except OSError:
        return ("cancelled" if cancel.is_set() else "offline"), results
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
