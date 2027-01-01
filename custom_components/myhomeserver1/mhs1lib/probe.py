"""Read-only verification of lighting addresses on a dedicated CMD session."""
from __future__ import annotations

import re
import socket
import time

from .openwebnet import (
    ACK,
    CONN_TYPE_CMD,
    NACK,
    Mhs1ConnParams,
    open_authenticated_socket,
    send_frame,
    shutter_report,
)


DEVICE_TIMEOUT_SEC = 3.0
BATCH_TIMEOUT_SEC = 60.0
CONNECT_TIMEOUT_SEC = 6.0
MAX_DEVICES = 2000
MAX_FRAME_BYTES = 128
MAX_FRAMES_PER_DEVICE = 64
_ADDRESS = re.compile(r"[0-9]{1,8}(?:#[0-9]{1,8}){0,4}\Z")


def _read_status(sock: socket.socket, address: str, deadline: float, cover: bool = False, advanced: bool = False) -> tuple[str, bool]:
    """Return the result and whether the session remains safe to reuse."""
    buffer = b""
    state = None
    frames = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout", False
        sock.settimeout(remaining)
        chunk = sock.recv(4096)
        if not chunk:
            return "offline", False
        buffer += chunk
        while b"##" in buffer:
            frame, buffer = buffer.split(b"##", 1)
            frames += 1
            if len(frame) > MAX_FRAME_BYTES or frames > MAX_FRAMES_PER_DEVICE:
                return "no_state", False
            try:
                text = (frame + b"##").decode("ascii")
            except UnicodeDecodeError:
                return "no_state", False
            if text == NACK:
                return "nack", not buffer
            if text == ACK:
                return state or "no_state", not buffer
            if advanced:
                report = shutter_report(text)
                if report and report[0] == address:
                    state = "verified"
            elif cover:
                if any(text == f"*2*{what}*{address}##" for what in ("0", "1", "2")):
                    state = "verified"
            elif any(text == f"*1*{what}*{address}##" for what in range(1, 11)):
                state = "on"
            elif text == f"*1*0*{address}##":
                state = "off"
            elif not text.startswith("*"):
                return "no_state", False
        if len(buffer) > MAX_FRAME_BYTES:
            return "no_state", False


def probe_devices(params: Mhs1ConnParams, addresses: list[str], covers: set[str] | None = None, positioned: set[str] | None = None) -> dict[str, str]:
    """Verify addresses using status queries, without changing an output.

    Success requires a matching binary state followed by ACK. An ACK alone
    proves only that the gateway accepted a query. After an interrupted reply
    the session is discarded and subsequent addresses remain not_checked.
    The batch deadline includes connection setup, whose existing authentication
    helper applies its own socket timeout.
    """
    if not isinstance(addresses, list) or not all(isinstance(item, str) for item in addresses):
        raise ValueError("addresses must be a list of strings")
    if len(addresses) > MAX_DEVICES:
        raise ValueError("Too many addresses")
    results = {
        address: "not_checked" if _ADDRESS.fullmatch(address) else "invalid"
        for address in addresses
    }
    pending = [address for address, result in results.items() if result == "not_checked"]
    if not pending:
        return results

    deadline = time.monotonic() + BATCH_TIMEOUT_SEC
    sock = None
    try:
        try:
            sock = open_authenticated_socket(
                params, CONN_TYPE_CMD,
                timeout_sec=min(CONNECT_TIMEOUT_SEC, BATCH_TIMEOUT_SEC),
            )
        except (OSError, RuntimeError, ValueError, IndexError, StopIteration):
            for address in pending:
                results[address] = "offline"
            return results

        for address in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            device_deadline = time.monotonic() + min(DEVICE_TIMEOUT_SEC, remaining)
            try:
                sock.settimeout(min(DEVICE_TIMEOUT_SEC, remaining))
                cover = bool(covers and address in covers)
                advanced = bool(positioned and address in positioned)
                query = f"*#2*{address}*10##" if advanced else f"*#{2 if cover else 1}*{address}##"
                send_frame(sock, query)
                result, reusable = _read_status(sock, address, device_deadline, cover, advanced)
            except (TimeoutError, socket.timeout):
                result, reusable = "timeout", False
            except OSError:
                result, reusable = "offline", False
            results[address] = result
            if not reusable:
                break
    finally:
        if sock is not None:
            sock.close()
    return results
