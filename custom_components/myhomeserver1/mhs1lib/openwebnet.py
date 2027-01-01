# standalone_mhs1/openwebnet.py
from __future__ import annotations

import hashlib
import hmac
import logging
import random
import re
import socket
import string
from dataclasses import dataclass
from typing import Generator, Optional

# WHO 2 dimension 10, short and full reports. Dimension 11 is a target only.
_SHUTTER_STATUS = re.compile(
    r"\*#2\*([0-9]{2,4})\*10\*(1[0-4])\*([0-9]{1,3})(?:\*[0-9]{1,3}\*[0-9]{1,3})?##"
)


def shutter_report(frame: str) -> tuple[str, str, int | None] | None:
    match = _SHUTTER_STATUS.fullmatch(frame)
    if not match:
        return None
    address, code, raw = match.groups()
    position = int(raw)
    if position > 100 and position != 255:
        return None
    motion = {"10": "STOPPED", "11": "OPENING", "13": "OPENING",
              "12": "CLOSING", "14": "CLOSING"}[code]
    return address, motion, None if position == 255 else position


log = logging.getLogger(__name__)


# OpenWebNet constants
CONN_TYPE_CMD = 0
CONN_TYPE_EVT = 1

ACK = "*#*1##"
NACK = "*#*0##"

# constants per handshake (as in connection.py in your bridge)
A_HEX = "736F70653E"  # sope>
B_HEX = "636F70653E"  # cope>


@dataclass(frozen=True)
class Mhs1ConnParams:
    host: str
    port: int = 20000
    password: str = ""


def ow_cmd_frame(who: str, what: str, where: str) -> str:
    return f"*{who}*{what}*{where}##"


def send_frame(sock: socket.socket, frame: str) -> None:
    sock.sendall(frame.encode("ascii", errors="ignore"))


class PeerClosed(ConnectionError):
    """The peer closed the connection at a complete frame boundary."""


def recv_frames(sock: socket.socket) -> Generator[str, None, None]:
    buf = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            if buf:
                raise ConnectionError("socket closed during frame")
            raise PeerClosed("socket closed")
        buf += chunk
        while b"##" in buf:
            raw, buf = buf.split(b"##", 1)
            yield (raw + b"##").decode(errors="ignore")


def _int_string_to_hex_string(int_string: str) -> str:
    hex_string = ""
    for i in range(0, len(int_string), 2):
        hex_string += f"{int(int_string[i:i+2]):x}"
    return hex_string


def _hex_string_to_int_string(hex_string: str) -> str:
    int_string = ""
    for i in range(0, len(hex_string), 1):
        int_string += f"{int(hex_string[i:i+1], 16):0>2d}"
    return int_string


def _encode_hmac_password(method: str, password: str, nonce_a: str, nonce_b: str) -> str:
    if method == "sha1":
        msg = (
            _int_string_to_hex_string(nonce_a)
            + _int_string_to_hex_string(nonce_b)
            + A_HEX
            + B_HEX
            + hashlib.sha1(password.encode()).hexdigest()
        )
        return _hex_string_to_int_string(hashlib.sha1(msg.encode()).hexdigest())

    if method == "sha256":
        msg = (
            _int_string_to_hex_string(nonce_a)
            + _int_string_to_hex_string(nonce_b)
            + A_HEX
            + B_HEX
            + hashlib.sha256(password.encode()).hexdigest()
        )
        return _hex_string_to_int_string(hashlib.sha256(msg.encode()).hexdigest())

    raise RuntimeError(f"Unsupported method: {method}")


def _decode_hmac_response(method: str, password: str, nonce_a: str, nonce_b: str) -> str:
    if method == "sha1":
        msg = (
            _int_string_to_hex_string(nonce_a)
            + _int_string_to_hex_string(nonce_b)
            + hashlib.sha1(password.encode()).hexdigest()
        )
        return _hex_string_to_int_string(hashlib.sha1(msg.encode()).hexdigest())

    if method == "sha256":
        msg = (
            _int_string_to_hex_string(nonce_a)
            + _int_string_to_hex_string(nonce_b)
            + hashlib.sha256(password.encode()).hexdigest()
        )
        return _hex_string_to_int_string(hashlib.sha256(msg.encode()).hexdigest())

    raise RuntimeError(f"Unsupported method: {method}")


def _handshake(sock: socket.socket, conn_type: int, password: str) -> None:
    it = recv_frames(sock)

    send_frame(sock, f"*99*{conn_type}##")

    f1 = next(it)
    if f1 == NACK:
        raise PermissionError("connection_refused (NACK after *99*)")

    while f1 not in (ACK, NACK) and not f1.startswith("*98*"):
        f1 = next(it)
        if f1 == NACK:
            raise PermissionError("connection_refused (NACK)")

    f2 = f1 if f1.startswith("*98*") else next(it)
    while not f2.startswith("*98*"):
        f2 = next(it)

    if f2 == "*98*1##":
        method = "sha1"
    elif f2 == "*98*2##":
        method = "sha256"
    else:
        raise RuntimeError(f"Unexpected algo frame: {f2}")

    send_frame(sock, ACK)

    ra_frame = next(it)
    while ra_frame in (ACK, NACK):
        ra_frame = next(it)
    if not (ra_frame.startswith("*#") and ra_frame.endswith("##")):
        raise RuntimeError(f"Unexpected nonce frame: {ra_frame}")
    nonce_a = ra_frame[2:-2]

    if not password:
        raise PermissionError("password_required (empty password)")

    key = "".join(random.choices(string.digits, k=56))
    rb = _hex_string_to_int_string(hmac.new(key=key.encode(), digestmod=method).hexdigest())
    encoded = _encode_hmac_password(method=method, password=password, nonce_a=nonce_a, nonce_b=rb)

    send_frame(sock, f"*#{rb}*{encoded}##")

    resp = next(it)
    while resp in (ACK, NACK):
        resp = next(it)

    if resp == NACK:
        raise PermissionError("password_error (NACK after auth)")

    if not (resp.startswith("*#") and resp.endswith("##")):
        raise RuntimeError(f"Unexpected server proof frame: {resp}")
    server_nonce = resp[2:-2]

    expected = _decode_hmac_response(method=method, password=password, nonce_a=nonce_a, nonce_b=rb)
    if server_nonce != expected:
        try:
            send_frame(sock, NACK)
        except Exception:
            pass
        raise PermissionError("negotiation_error (server identity mismatch)")

    send_frame(sock, ACK)


def open_authenticated_socket(params: Mhs1ConnParams, conn_type: int, timeout_sec: float = 12.0) -> socket.socket:
    if not params.host:
        raise RuntimeError("host is empty")
    s = socket.socket()
    try:
        s.settimeout(timeout_sec)
        s.connect((params.host, params.port))
        if conn_type == CONN_TYPE_EVT:
            _enable_event_keepalive(s)
        _handshake(s, conn_type=conn_type, password=params.password)
        s.settimeout(None)
        return s
    except BaseException:
        s.close()
        raise


def _enable_event_keepalive(sock: socket.socket) -> None:
    """Detect broken TCP paths even when the BUS is idle."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for option, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
            if hasattr(socket, option):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
    except OSError as err:
        log.warning("Cannot apply all TCP keepalive settings: %s", err)
