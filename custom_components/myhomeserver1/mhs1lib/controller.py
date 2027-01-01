from __future__ import annotations

import logging
import math
import re
import random
import socket
import struct
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Callable, Deque, Dict, Set

from .devices import DeviceDef, build_index
from .diagnostics import Diagnostics
from .openwebnet import (
    ACK,
    NACK,
    CONN_TYPE_CMD,
    CONN_TYPE_EVT,
    Mhs1ConnParams,
    PeerClosed,
    open_authenticated_socket,
    ow_cmd_frame,
    recv_frames,
    send_frame,
    shutter_report,
)

log = logging.getLogger(__name__)

DISCOVERY_MAX_DEVICES = 2000
DISCOVERY_ADDRESS = re.compile(r"[0-9]{1,8}(?:#[0-9]{1,8}){0,4}\Z")

StateCallback = Callable[[str, str], None]  # (where, state)

DIMMER_LEVELS = {str(n): (255 * n + 5) // 10 for n in range(2, 11)}

BUS_COMMANDS = {
    "lights_on": ("1", "1"),
    "lights_off": ("1", "0"),
    "shutters_open": ("2", "1"),
    "shutters_close": ("2", "2"),
    "shutters_stop": ("2", "0"),
}


def bus_address(scope: str, number: int | None) -> str:
    """Only native local scopes. Never fall back to general on bad input."""
    if scope == "general" and number is None:
        return "0"
    if type(number) is int:
        if scope == "group" and 1 <= number <= 255:
            return f"#{number}"
        if scope == "area" and 1 <= number <= 9:
            return str(number)
    raise ValueError("Invalid MyHome scope or number")


DOMAIN_TO_WHO = {
    "light": "1",
    "dimmer": "1",
    "cover": "2",
    "cover_position": "2",
    # In this integration, switch entities are exported as HA switches
    # but use the same OpenWebNet lighting WHO as lights.
    "switch": "1",
}


@dataclass
class ControllerConfig:
    devices: list[DeviceDef]

    # keepalive
    keepalive_interval_sec: int = 20
    keepalive_on_evt: bool = False


    # CMD keepalive (extend command session after a real command)
    cmd_keepalive_enable: bool = True
    cmd_keepalive_interval_sec: int = 25
    cmd_keepalive_count: int = 2

    # initial sync (CMD only)
    initial_sync_enable: bool = True
    initial_sync_delay_sec: float = 1.0
    initial_sync_only_on_connect: bool = True
    sync_retry_interval_sec: float = 10.0
    sync_retry_max_sec: float = 300.0

    command_timeout_sec: float = 5.0
    command_ttl_sec: float = 10.0
    command_queue_max: int = 32

    # OW reconnect backoff
    ow_reconnect_base_sec: float = 1.0
    ow_reconnect_max_sec: float = 60.0
    ow_reconnect_factor: float = 2.0
    ow_reconnect_jitter: float = 0.30

    # circuit breaker
    ow_cb_fail_threshold: int = 10
    ow_cb_cooldown_sec: float = 120.0

    # watchdog
    ow_watchdog_enable: bool = False
    ow_watchdog_stale_sec: float = 3600.0
    ow_watchdog_poll_sec: float = 5.0


class CommandError(RuntimeError):
    def __init__(self, status: str):
        self.status = status
        super().__init__(f"OpenWebNet command {status}")


@dataclass
class PendingCommand:
    where: str
    payload: str
    deadline: float
    generation: int
    result: Future[str]
    who: str = "1"
    position: int | None = None


@dataclass(frozen=True)
class DiscoveredUnknownDevice:
    where: str
    who: str
    last_state: str
    count: int
    first_seen_ts: float
    last_seen_ts: float
    source: str = "event"


class OwSession(threading.Thread):
    def __init__(
        self,
        label: str,
        conn_type: int,
        params: Mhs1ConnParams,
        cfg: ControllerConfig,
        stop_event: threading.Event,
        on_frame: Callable[[str], None],
        cmd_queue: Deque[PendingCommand],
        cmd_queue_lock: threading.Lock,
        keepalive_where: str | None = None,
        keepalive_who: str = "1",
        should_connect: Callable[[], bool] | None = None,
        on_connection: Callable[[bool], None] | None = None,
        frame_lock: threading.RLock | None = None,
        command_generation: Callable[[], int] | None = None,
        diagnostics: Diagnostics | None = None,
    ):
        super().__init__(daemon=True, name=f"ow-{label}")
        self.label = label
        self.conn_type = conn_type
        self.params = params
        self.cfg = cfg
        self.stop_event = stop_event
        self.on_frame = on_frame
        self.cmd_queue = cmd_queue
        self.cmd_queue_lock = cmd_queue_lock

        self.keepalive_where = keepalive_where
        self.keepalive_who = keepalive_who
        self.should_connect = should_connect
        self.on_connection = on_connection
        self.frame_lock = frame_lock or threading.RLock()
        self.command_generation = command_generation or (lambda: -1)
        self.diagnostics = diagnostics or Diagnostics()

        # CMD keepalive budget: number of keepalives to send after the last real command.
        self._cmd_keepalive_budget = 0
        self._cmd_keepalive_lock = threading.Lock()

        self.sock = None
        self.sock_lock = threading.Lock()
        self.send_lock = threading.Lock()
        self.request_lock = threading.Lock()
        self._reply_lock = threading.Lock()
        self._reply_event = threading.Event()
        self._awaiting_reply = False
        self._reply: str | None = None


        self._last_send_ts = 0.0
        self._last_rx_ts = 0.0
        self._ts_lock = threading.Lock()

        self._reconnect_delay = cfg.ow_reconnect_base_sec
        self._consecutive_failures = 0
        self._cb_open_until = 0.0

    def _set_sock(self, s) -> None:
        if s is not None and self.conn_type == CONN_TYPE_CMD and hasattr(s, "setsockopt"):
            timeout = max(0.001, self.cfg.command_timeout_sec)
            if sys.platform == "win32":
                value = max(1, int(timeout * 1000))
            else:
                seconds = int(timeout)
                value = struct.pack("@ll", seconds, int((timeout - seconds) * 1_000_000))
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, value)
            except OSError:
                s.close()
                raise
        with self.sock_lock:
            self.sock = s

    def _get_sock(self):
        with self.sock_lock:
            return self.sock

    def close_sock(self, reason: str = "close_sock", expected=None) -> None:
        """
        Close the underlying socket.
        In DEBUG we log the close operation.
        """
        with self.sock_lock:
            s = self.sock
            if expected is not None and s is not expected:
                return
            self.sock = None
        with self._reply_lock:
            if self._awaiting_reply and self._reply is None:
                self._reply = "disconnected"
                self._reply_event.set()
        if s is None:
            return
        try:
            s.shutdown(2)
        except Exception:
            pass
        try:
            s.close()
        except Exception as err:
            log.debug("OW %s close error (%s)", self.label, type(err).__name__)

    def _handle_response(self, frame: str) -> bool:
        if self.conn_type != CONN_TYPE_CMD or frame not in (ACK, NACK):
            return False
        with self._reply_lock:
            if self._awaiting_reply and self._reply is None:
                self._reply = frame
                self._reply_event.set()
        return True

    def request(
        self, frame: str, valid: Callable[[], bool] | None = None,
        skip_if: Callable[[], bool] | None = None,
    ) -> str | None:
        """Serialize CMD transactions. Skipped state queries return None."""
        with self.request_lock:
            return self._request(frame, valid, skip_if)

    def _request(
        self, frame: str, valid: Callable[[], bool] | None,
        skip_if: Callable[[], bool] | None = None,
    ) -> str | None:
        token = None
        try:
            # Keep validation, optional state check and send in one critical
            # section. Release it before waiting so the reader can process ACK.
            with self.frame_lock:
                if skip_if is not None and skip_if():
                    return None
                token = self.diagnostics.begin(frame)
                s = self._get_sock()
                if valid is not None and not valid():
                    raise CommandError("expired")
                if s is None or self.stop_event.is_set():
                    raise CommandError("disconnected")
                with self._reply_lock:
                    self._reply_event.clear()
                    self._reply = None
                    self._awaiting_reply = True

                try:
                    with self.send_lock:
                        if self._get_sock() is not s:
                            raise CommandError("disconnected")
                        self.diagnostics.transmit(token, frame)
                        send_frame(s, frame)
                    self._mark_sent()
                except Exception as err:
                    self.close_sock(reason="request_send_failed", expected=s)
                    with self._reply_lock:
                        self._awaiting_reply = False
                    raise CommandError("uncertain") from err
            received = self._reply_event.wait(self.cfg.command_timeout_sec)
            with self._reply_lock:
                reply = self._reply
                self._awaiting_reply = False
            if not received or reply not in (ACK, NACK):
                self.close_sock(reason="request_unconfirmed", expected=s)
                raise CommandError("timeout" if not received else "uncertain")
            if reply == NACK:
                raise CommandError("nack")
        except CommandError as err:
            if token is not None:
                self.diagnostics.finish(token, err.status)
            raise
        else:
            self.diagnostics.finish(token, "ack")
            return ACK

    def _mark_sent(self) -> None:
        with self._ts_lock:
            self._last_send_ts = time.time()


    def _reset_cmd_keepalive_budget(self) -> None:
        """Reset the post-command keepalive budget (CMD session only)."""
        if self.conn_type != CONN_TYPE_CMD or not self.cfg.cmd_keepalive_enable:
            return
        if self.cfg.cmd_keepalive_count <= 0:
            return
        if not self.keepalive_where:
            return
        with self._cmd_keepalive_lock:
            self._cmd_keepalive_budget = self.cfg.cmd_keepalive_count

    def _take_cmd_keepalive_slot(self) -> bool:
        """Return True if a CMD keepalive should be sent now (and consume one slot)."""
        if self.conn_type != CONN_TYPE_CMD or not self.cfg.cmd_keepalive_enable:
            return False
        if self.cfg.cmd_keepalive_count <= 0:
            return False
        if not self.keepalive_where:
            return False
        with self._cmd_keepalive_lock:
            if self._cmd_keepalive_budget <= 0:
                return False
            self._cmd_keepalive_budget -= 1
            return True

    def _mark_rx(self) -> None:
        with self._ts_lock:
            self._last_rx_ts = time.time()

    def _seconds_since_send(self) -> float:
        with self._ts_lock:
            return time.time() - self._last_send_ts if self._last_send_ts else 1e9

    def _seconds_since_rx(self) -> float:
        with self._ts_lock:
            return time.time() - self._last_rx_ts if self._last_rx_ts else 1e9

    def _reset_backoff(self) -> None:
        self._reconnect_delay = self.cfg.ow_reconnect_base_sec

    def _next_backoff_sleep(self) -> float:
        base = min(self._reconnect_delay, self.cfg.ow_reconnect_max_sec)
        jitter = 1.0 + random.uniform(-self.cfg.ow_reconnect_jitter, self.cfg.ow_reconnect_jitter)
        sleep_s = max(0.2, base * jitter)
        self._reconnect_delay = min(
            self.cfg.ow_reconnect_max_sec,
            max(self.cfg.ow_reconnect_base_sec, base * self.cfg.ow_reconnect_factor),
        )
        return sleep_s

    def _cb_maybe_open(self) -> None:
        if self._consecutive_failures >= self.cfg.ow_cb_fail_threshold:
            self._cb_open_until = time.time() + self.cfg.ow_cb_cooldown_sec
            self._consecutive_failures = 0
            log.error("OW %s circuit breaker OPEN for %.0fs", self.label, self.cfg.ow_cb_cooldown_sec)

    def _cb_wait_if_open(self) -> None:
        now = time.time()
        if now < self._cb_open_until:
            sleep_s = self._cb_open_until - now
            log.warning("OW %s circuit breaker cooling down (%.1fs remaining)", self.label, sleep_s)
            self.stop_event.wait(sleep_s)

    def _keepalive_loop(self, connection_stop: threading.Event | None = None) -> None:
        connection_stop = connection_stop or threading.Event()
        s = self._get_sock()
        while not self.stop_event.is_set() and not connection_stop.is_set():
            if s is None or self._get_sock() is not s:
                return

            try:
                # CMD keepalive: only after a real command, for a limited budget.
                if self.conn_type == CONN_TYPE_CMD and self.cfg.cmd_keepalive_enable:
                    if self._seconds_since_send() >= self.cfg.cmd_keepalive_interval_sec:
                        # Do not send keepalive if there are pending commands; the real command will refresh the session.
                        with self.cmd_queue_lock:
                            pending = bool(self.cmd_queue)
                        if not pending and self._take_cmd_keepalive_slot():
                            # STATUS REQUEST (lights WHO=1) for a stable WHERE.
                            frame = f"*#{self.keepalive_who}*{self.keepalive_where}##"
                            self.request(frame)
                            log.debug("CMD keepalive confirmed (%s)", self.label)

                # EVT keepalive: optional client ACKs (some gateways tolerate/expect it).
                if self.conn_type == CONN_TYPE_EVT and self.cfg.keepalive_on_evt:
                    if self._seconds_since_send() >= self.cfg.keepalive_interval_sec:
                        with self.send_lock:
                            send_frame(s, ACK)
                        self._mark_sent()
                        log.debug("EVT keepalive sent (%s)", self.label)

            except Exception as e:
                log.debug("Keepalive failed (%s): %s", self.label, type(e).__name__)
                self.close_sock(reason="keepalive_failed")
                return

            connection_stop.wait(1)

    def _watchdog_loop(self, connection_stop: threading.Event | None = None) -> None:
        if not self.cfg.ow_watchdog_enable:
            return
        connection_stop = connection_stop or threading.Event()
        s = self._get_sock()
        while not self.stop_event.is_set() and not connection_stop.is_set():
            if s is None or self._get_sock() is not s:
                return
            stale = self._seconds_since_rx()
            if stale >= self.cfg.ow_watchdog_stale_sec:
                log.warning("OW %s watchdog: no frames for %.1fs -> forcing reconnect", self.label, stale)
                self.close_sock(reason="watchdog_stale")
                return
            connection_stop.wait(self.cfg.ow_watchdog_poll_sec)

    def _cmd_sender_loop(self, connection_stop: threading.Event | None = None) -> None:
        connection_stop = connection_stop or threading.Event()
        s = self._get_sock()
        while not self.stop_event.is_set() and not connection_stop.is_set():
            if s is None or self._get_sock() is not s:
                return

            item = None
            with self.cmd_queue_lock:
                if self.cmd_queue:
                    item = self.cmd_queue.popleft()

            if item is None:
                connection_stop.wait(0.05)
                continue

            if not item.result.set_running_or_notify_cancel():
                continue
            if item.position is not None:
                frame = f"*#2*{item.where}*#11#001*{item.position}##"
            else:
                what = {"ON": "1", "OFF": "0"}.get(item.payload, item.payload)
                frame = ow_cmd_frame(item.who, what, item.where)
            try:
                response = self.request(
                    frame,
                    valid=lambda: time.monotonic() < item.deadline
                    and item.generation == self.command_generation(),
                )
                item.result.set_result(response)
                self._reset_cmd_keepalive_budget()
            except Exception as err:
                item.result.set_exception(err)
                if self._get_sock() is not s:
                    return

    def run(self) -> None:
        while not self.stop_event.is_set():
            self._cb_wait_if_open()
            if self.stop_event.is_set():
                break

            if self.conn_type == CONN_TYPE_CMD and self.should_connect is not None:
                if not self.should_connect():
                    self.stop_event.wait(0.2)
                    continue

            workers: list[threading.Thread] = []
            connection_stop = threading.Event()
            online = False
            s = None
            try:
                s = open_authenticated_socket(self.params, self.conn_type)
                self._set_sock(s)
                if self.stop_event.is_set():
                    break
                self._mark_sent()
                self._mark_rx()
                self._reset_backoff()
                self._consecutive_failures = 0
                self._cb_open_until = 0.0
                online = True
                if self.on_connection is not None:
                    self.on_connection(True)
                self.diagnostics.connection(self.label, True)

                targets = [self._watchdog_loop]
                if self.conn_type == CONN_TYPE_CMD:
                    targets += [self._cmd_sender_loop, self._keepalive_loop]
                elif self.cfg.keepalive_on_evt:
                    targets.append(self._keepalive_loop)
                for target in targets:
                    worker = threading.Thread(
                        target=target, args=(connection_stop,), daemon=True,
                        name=f"ow-{self.label}-worker",
                    )
                    workers.append(worker)
                    worker.start()

                for frame in recv_frames(s):
                    with self.frame_lock:
                        if self.stop_event.is_set() or self._get_sock() is not s:
                            break
                        self._mark_rx()
                        self.diagnostics.receive(self.label, frame)
                        if not self._handle_response(frame):
                            self.on_frame(frame)
                if not self.stop_event.is_set():
                    raise ConnectionError("session reader ended")
            except Exception as err:
                # Serialize classification and socket detachment with send setup.
                # A queued or in-flight request makes this a real failure.
                with self.frame_lock:
                    with self._reply_lock:
                        pending_reply = self._awaiting_reply and self._reply not in (ACK, NACK)
                    idle_close = (
                        isinstance(err, PeerClosed) and online
                        and self.conn_type == CONN_TYPE_CMD
                        and s is not None and self._get_sock() is s
                        and not self.stop_event.is_set()
                        and not pending_reply and not self.request_lock.locked()
                        and (self.should_connect is None or not self.should_connect())
                    )
                    if s is not None:
                        self.close_sock(reason="peer_closed" if idle_close else "connection_failed", expected=s)
                if idle_close:
                    self.diagnostics.cmd_idle_close()
                    log.info("OW %s peer closed the connection with no pending request", self.label)
                elif not self.stop_event.is_set():
                    self._consecutive_failures += 1
                    self.diagnostics.connection_error(self.label)
                    log.warning("OW %s connection failed (%s)", self.label, type(err).__name__)
                    self._cb_maybe_open()
            finally:
                connection_stop.set()
                self.close_sock(reason="connection_end")
                if online:
                    self.diagnostics.connection(self.label, False)
                    if self.on_connection is not None:
                        self.on_connection(False)
                # No worker from the old connection may consume new commands.
                for worker in workers:
                    worker.join()

            if not self.stop_event.is_set():
                delay = 0.2 if self.conn_type == CONN_TYPE_CMD else self._next_backoff_sleep()
                self.stop_event.wait(delay)



class Mhs1Controller:
    """
    Controller:
      - receives configured devices
      - maintains state for configured devices
      - exposes set_light(where,on/off) and set_switch(where,on/off)
      - emits state changes via callback(s)
    """

    def __init__(self, params: Mhs1ConnParams, cfg: ControllerConfig):
        self.params = params
        self.cfg = cfg
        self.diagnostics = Diagnostics()

        self.stop_event = threading.Event()

        devs = list(cfg.devices)
        self.where_to_domain, self.where_to_name = build_index(devs)

        self.configured_where: Set[str] = set(self.where_to_domain.keys())

        # Pick a stable WHERE for CMD keepalive status requests.
        self._cmd_keepalive_where, self._cmd_keepalive_who = self._select_keepalive_target()
        self.positions: dict[str, int] = {}
        self.brightness: dict[str, int] = {}
        self.state: Dict[str, str] = {}  # where -> "ON"/"OFF"
        self._discovered_unknown: Dict[tuple[str, str], DiscoveredUnknownDevice] = {}
        self._discovered_unknown_lock = threading.Lock()
        self._discovery_callbacks: list[Callable[[], None]] = []
        self._discovery_limit_warned = False

        self.scope_callback: Callable[[str], None] | None = None
        self._callbacks: list[StateCallback] = []
        self._connection_callbacks: list[Callable[[bool], None]] = []
        self._state_lock = threading.RLock()
        self._connected = False
        self._connection_generation = 0
        self._sync_thread: threading.Thread | None = None
        self._sync_retry_delay = max(0.2, cfg.sync_retry_interval_sec)
        self._next_sync_attempt = 0.0

        self._cmd_queue: Deque[PendingCommand] = deque()
        self._cmd_queue_lock = threading.Lock()

        def _cmd_should_connect() -> bool:
            # Connect the CMD session only when there are pending commands to send
            # or when the initial sync still needs an active CMD socket.
            with self._cmd_queue_lock:
                has_cmds = bool(self._cmd_queue)
            if has_cmds:
                return True
            if self.cfg.initial_sync_enable:
                with self._state_lock:
                    with self._initial_sync_lock:
                        sync_needed = (
                            not self._initial_sync_done
                            or not self.cfg.initial_sync_only_on_connect
                        )
                    return (
                        self._connected and sync_needed
                        and time.monotonic() >= self._next_sync_attempt
                    )
            return False

        self._cmd_session = OwSession(
            label="cmd",
            conn_type=CONN_TYPE_CMD,
            params=params,
            cfg=cfg,
            stop_event=self.stop_event,
            on_frame=lambda frame: self._handle_session_frame(frame, "cmd"),
            frame_lock=self._state_lock,
            diagnostics=self.diagnostics,
            command_generation=lambda: self._connection_generation if self._connected else -1,
            cmd_queue=self._cmd_queue,
            cmd_queue_lock=self._cmd_queue_lock,
            keepalive_where=self._cmd_keepalive_where,
            keepalive_who=self._cmd_keepalive_who,
            should_connect=_cmd_should_connect,
        )
        self._evt_session = OwSession(
            label="evt",
            conn_type=CONN_TYPE_EVT,
            on_connection=self._on_evt_connection,
            params=params,
            cfg=cfg,
            stop_event=self.stop_event,
            on_frame=lambda frame: self._handle_session_frame(frame, "evt"),
            frame_lock=self._state_lock,
            diagnostics=self.diagnostics,
            command_generation=lambda: self._connection_generation if self._connected else -1,
            cmd_queue=self._cmd_queue,
            cmd_queue_lock=self._cmd_queue_lock,
        )

        self._initial_sync_done = False
        self._initial_sync_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        with self._state_lock:
            return self._connected

    def add_connection_callback(self, cb: Callable[[bool], None]) -> None:
        self._connection_callbacks.append(cb)

    def _on_evt_connection(self, connected: bool) -> None:
        with self._state_lock:
            if self._connected == connected:
                return
            self._connected = connected
            self._connection_generation += 1
            self.state.clear()
            self.brightness.clear()
            self.positions.clear()
            self._sync_retry_delay = max(0.2, self.cfg.sync_retry_interval_sec)
            self._next_sync_attempt = time.monotonic() + self.cfg.initial_sync_delay_sec
            with self._initial_sync_lock:
                self._initial_sync_done = False
            # Close CMD before the next event connection. Buffered replies from the
            # previous connection must not refill the freshly invalidated cache.
            if not connected:
                self._cmd_session.close_sock(reason="event_connection_lost")
                self._discard_commands("disconnected")
            for cb in list(self._connection_callbacks):
                try:
                    cb(connected)
                except Exception:
                    log.exception("Connection callback failed")

    def _handle_session_frame(self, frame: str, source: str = "unknown") -> None:
        with self._state_lock:
            if self._connected and not self.stop_event.is_set():
                self._handle_frame(frame, source)

    def add_state_callback(self, cb: StateCallback) -> None:
        self._callbacks.append(cb)

    def start(self) -> None:
        if not self.params.host:
            raise ValueError("params.host is empty")
        if not self.params.password:
            raise ValueError("params.password is empty")

        self._cmd_session.start()
        self._evt_session.start()

        self._sync_thread = threading.Thread(
            target=self._initial_sync_loop, daemon=True, name="ow-state-sync"
        )
        self._sync_thread.start()

    def stop(self) -> None:
        """
        Clean shutdown:
          - signal stop
          - close sockets (unblock recv)
          - join threads briefly (avoid post-stop logs)
        """
        self.stop_event.set()
        self._on_evt_connection(False)
        self._discard_commands("disconnected")

        # Close sockets to unblock recv()
        try:
            self._cmd_session.close_sock(reason="controller_stop")
        except Exception:
            pass
        try:
            self._evt_session.close_sock(reason="controller_stop")
        except Exception:
            pass

        # Wait for threads to actually terminate
        try:
            self._cmd_session.join(timeout=3.0)
        except Exception:
            pass
        try:
            self._evt_session.join(timeout=3.0)
        except Exception:
            pass

        if self._sync_thread is not None:
            self._sync_thread.join(timeout=3.0)

    def _discard_commands(self, status: str) -> None:
        with self._cmd_queue_lock:
            queued = list(self._cmd_queue)
            self._cmd_queue.clear()
        for item in queued:
            if item.result.set_running_or_notify_cancel():
                self.diagnostics.rejected(status)
                item.result.set_exception(CommandError(status))

    def set_light(self, where: str, on: bool) -> Future[str]:
        return self.set_output(where, on, expected_domain="light")

    def set_switch(self, where: str, on: bool) -> Future[str]:
        return self.set_output(where, on, expected_domain="switch")

    def set_positioned_cover_confirmed(self, where: str, action: str | int) -> str:
        return self._wait_command(self.set_output(where, action, expected_domain="cover_position"))

    def set_cover_confirmed(self, where: str, action: str) -> str:
        return self._wait_command(self.set_output(where, action, expected_domain="cover"))

    def set_dimmer_confirmed(self, where: str, value: bool | int) -> str:
        return self._wait_command(self.set_output(where, value, expected_domain="dimmer"))

    def set_light_confirmed(self, where: str, on: bool) -> str:
        return self._wait_command(self.set_light(where, on))

    def set_switch_confirmed(self, where: str, on: bool) -> str:
        return self._wait_command(self.set_switch(where, on))

    def _wait_command(self, future: Future[str]) -> str:
        try:
            return future.result(timeout=self.cfg.command_ttl_sec + self.cfg.command_timeout_sec)
        except TimeoutError as err:
            # Queued work can be cancelled. A running request owns its timeout.
            future.cancel()
            raise CommandError("timeout") from err

    def set_output(self, where: str, on: bool | int | str, expected_domain: str | None = None) -> Future[str]:
        where = str(where).strip()
        domain = self.where_to_domain.get(where)
        if domain is None:
            raise ValueError(f"where={where} not configured")
        if expected_domain is not None and domain != expected_domain:
            raise ValueError(f"where={where} configured as {domain}, expected {expected_domain}")
        position = None
        if domain == "cover_position" and type(on) is int and 0 <= on <= 100:
            position = on
            payload = "POSITION"
        elif domain in ("cover", "cover_position"):
            if on not in ("open", "close", "stop"):
                raise ValueError("Invalid shutter command")
            payload = {"open": "1", "close": "2", "stop": "0"}[on]
        elif type(on) is bool:
            payload = "ON" if on else "OFF"
        elif domain == "dimmer" and type(on) is int and 0 <= on <= 255:
            # WHO 1 classic dimmers reserve WHAT 1 for plain ON.
            payload = str(max(2, (on * 10 + 127) // 255)) if on else "OFF"
        else:
            raise ValueError("Invalid output value")
        if domain not in DOMAIN_TO_WHO:
            raise ValueError(f"where={where} has unsupported domain={domain}")
        return self._enqueue(where, DOMAIN_TO_WHO[domain], payload, position)

    def send_bus_command(self, scope: str, number: int | None, command: str) -> Future[str]:
        where = bus_address(scope, number)
        if command not in BUS_COMMANDS:
            raise ValueError("Unsupported MyHome bus command")
        who, what = BUS_COMMANDS[command]
        return self._enqueue(where, who, what)

    def set_group_confirmed(self, where: str, on: bool) -> str:
        from ..groups import SCOPES
        if where not in SCOPES or type(on) is not bool:
            raise ValueError("Invalid group command")
        return self._wait_command(self._enqueue(where, "1", "1" if on else "0"))

    def send_bus_command_confirmed(self, scope: str, number: int | None, command: str) -> str:
        return self._wait_command(self.send_bus_command(scope, number, command))

    def _enqueue(self, where: str, who: str, payload: str, position: int | None = None) -> Future[str]:
        self._expire_commands()
        with self._state_lock:
            if not self._connected or self.stop_event.is_set():
                self.diagnostics.rejected("offline")
                raise CommandError("offline")
            result: Future[str] = Future()
            with self._cmd_queue_lock:
                if len(self._cmd_queue) >= self.cfg.command_queue_max:
                    self.diagnostics.rejected("queue_full")
                    raise CommandError("queue_full")
                self._cmd_queue.append(PendingCommand(
                    where, payload,
                    time.monotonic() + self.cfg.command_ttl_sec,
                    self._connection_generation, result, who, position,
                ))
        return result

    def add_discovery_callback(self, cb: Callable[[], None]) -> None:
        """Register before start. Callbacks run outside the discovery lock."""
        self._discovery_callbacks.append(cb)

    def restore_discovered_unknown(self, devices: list[DiscoveredUnknownDevice]) -> None:
        """Restore validated observations before starting the sessions."""
        if len(devices) > DISCOVERY_MAX_DEVICES:
            raise ValueError("Too many discovery candidates")
        restored = {}
        for item in devices:
            if (
                not isinstance(item, DiscoveredUnknownDevice)
                or item.who != "1"
                or not DISCOVERY_ADDRESS.fullmatch(item.where)
                or item.last_state not in ("ON", "OFF")
                or item.source not in ("event", "scan")
                or type(item.count) is not int or item.count < 1
                or any(type(t) not in (float, int) or not math.isfinite(t) or t < 0
                       for t in (item.first_seen_ts, item.last_seen_ts))
                or item.first_seen_ts > item.last_seen_ts
            ):
                raise ValueError("Invalid discovery candidate")
            if item.where not in self.configured_where:
                key = (item.who, item.where)
                if key in restored:
                    raise ValueError("Duplicate discovery candidate")
                restored[key] = item
        with self._discovered_unknown_lock:
            self._discovered_unknown = restored

    def record_scan(self, states: dict[str, str], started_at: float) -> int:
        """Merge status observations without overwriting events received during a scan.

        ``started_at`` is a wall-clock timestamp. The return value counts new
        candidates. This method only updates observations and sends no frames.
        """
        if (
            not isinstance(states, dict) or len(states) > DISCOVERY_MAX_DEVICES
            or type(started_at) not in (int, float)
            or not math.isfinite(started_at) or started_at < 0
        ):
            raise ValueError("Invalid scan observations")
        for where, state in states.items():
            if (
                not isinstance(where, str) or not DISCOVERY_ADDRESS.fullmatch(where)
                or state not in ("ON", "OFF")
            ):
                raise ValueError("Invalid scan observation")
        added = 0
        changed = False
        with self._discovered_unknown_lock:
            for where, state in states.items():
                if where in self.configured_where:
                    continue
                key = ("1", where)
                previous = self._discovered_unknown.get(key)
                if previous is not None and previous.last_seen_ts > started_at:
                    continue
                if previous is None and len(self._discovered_unknown) >= DISCOVERY_MAX_DEVICES:
                    if not self._discovery_limit_warned:
                        log.warning("Discovery candidate limit reached (%d). New addresses are skipped", DISCOVERY_MAX_DEVICES)
                        self._discovery_limit_warned = True
                    continue
                self._discovered_unknown[key] = DiscoveredUnknownDevice(
                    where=where, who="1", last_state=state,
                    count=min(previous.count + 1, 2**63 - 1) if previous else 1,
                    first_seen_ts=min(previous.first_seen_ts, started_at) if previous else started_at,
                    last_seen_ts=started_at, source="scan",
                )
                added += previous is None
                changed = True
        if changed:
            self._emit_discovery()
        return added

    def get_discovered_unknown_devices(self) -> list[DiscoveredUnknownDevice]:
        """Return observations from events and scans, including ignored ones."""
        with self._discovered_unknown_lock:
            values = list(self._discovered_unknown.values())
        return sorted(values, key=lambda d: (d.last_seen_ts, d.where), reverse=True)

    def forget_discovered_unknown(self, where: str, who: str | None = None) -> None:
        """Remove one (or all matching) discovered unknown device entries."""
        where = str(where).strip()
        who = str(who).strip() if who is not None else None
        with self._discovered_unknown_lock:
            if who is None:
                keys = [k for k in self._discovered_unknown if k[1] == where]
            else:
                keys = [(who, where)]
            for key in keys:
                self._discovered_unknown.pop(key, None)

    def _expire_commands(self) -> None:
        expired: list[PendingCommand] = []
        now = time.monotonic()
        with self._cmd_queue_lock:
            remaining: Deque[PendingCommand] = deque()
            for item in self._cmd_queue:
                if item.deadline <= now:
                    expired.append(item)
                else:
                    remaining.append(item)
            self._cmd_queue.clear()
            self._cmd_queue.extend(remaining)
        for item in expired:
            if item.result.set_running_or_notify_cancel():
                self.diagnostics.rejected("expired")
                item.result.set_exception(CommandError("expired"))

    def _initial_sync_loop(self) -> None:
        while not self.stop_event.is_set():
            self._expire_commands()
            self.diagnostics.expire()
            with self._state_lock:
                connected = self._connected
                due = time.monotonic() >= self._next_sync_attempt
            with self._initial_sync_lock:
                done = self._initial_sync_done
            if (
                self.cfg.initial_sync_enable and connected and due
                and not (done and self.cfg.initial_sync_only_on_connect)
                and self._cmd_session._get_sock() is not None
            ):
                self._sync_missing_states()
            self.stop_event.wait(0.2)

    def _sync_missing_states(self) -> None:
        with self._state_lock:
            if not self._connected:
                return
            generation = self._connection_generation
            missing = [
                where for where in self.where_to_domain
                if not self.cfg.initial_sync_only_on_connect or where not in self.state
            ]
        s = self._cmd_session._get_sock()
        if s is None:
            return
        with self._state_lock:
            if generation != self._connection_generation or not self._connected:
                return
            self._next_sync_attempt = time.monotonic() + self._sync_retry_delay
            if self.cfg.initial_sync_only_on_connect:
                self._sync_retry_delay = min(
                    max(0.2, self.cfg.sync_retry_max_sec),
                    self._sync_retry_delay * 2.0,
                )
        for where in missing:
            if self.stop_event.is_set():
                return
            with self._state_lock:
                if generation != self._connection_generation or not self._connected:
                    return
                if self.cfg.initial_sync_only_on_connect and where in self.state:
                    continue
            try:
                self._cmd_session.request(
                    (f"*#2*{where}*10##" if self.where_to_domain[where] == "cover_position"
                     else f"*#{DOMAIN_TO_WHO[self.where_to_domain[where]]}*{where}##"),
                    valid=lambda: generation == self._connection_generation and self._connected,
                    skip_if=lambda: self.cfg.initial_sync_only_on_connect
                    and generation == self._connection_generation and self._connected
                    and where in self.state,
                )
            except CommandError as err:
                if err.status != "nack":
                    log.warning("State request failed: %s", err)
                    return
            if self.stop_event.wait(0.05):
                return
        # Sending a query is insufficient. Every configured device must answer.
        with self._state_lock:
            if generation == self._connection_generation:
                with self._initial_sync_lock:
                    self._initial_sync_done = all(
                        where in self.state for where in self.where_to_domain
                    )

    def _emit_state(self, where: str, state: str) -> None:
        for cb in list(self._callbacks):
            try:
                cb(where, state)
            except Exception:
                pass

    def _handle_frame(self, frame: str, source: str = "unknown") -> None:
        if frame == ACK:
            return
        if not frame.startswith("*"):
            return

        if frame.startswith("*#2*"):
            report = shutter_report(frame)
            if report:
                address, motion, position = report
                if self.where_to_domain.get(address) == "cover_position":
                    self._record_state(address, motion, position, "cover_position", source)
            return
        fr = frame.strip()
        if fr.endswith("##"):
            fr = fr[:-2]
        fr = fr.strip("*")
        parts = fr.split("*")
        if len(parts) < 3:
            return

        who, what, where = parts[0], parts[1], parts[2]
        if (who == "1" and self.scope_callback and frame == f"*1*{what}*{where}##"
                and re.fullmatch(r"(?:[0-9]|10)(?:#[0-9]+)*", what)
                and re.fullmatch(r"#[1-9][0-9]{0,2}|[0-9]|00|100", where)):
            self.scope_callback(where)
            if where not in self.where_to_domain:
                return

        domain = self.where_to_domain.get(where)
        level = None
        if who == "1" and what in DIMMER_LEVELS:
            if domain not in (None, "dimmer") or frame != f"*1*{what}*{where}##":
                return
            level = DIMMER_LEVELS[what]
            what = "1"
        if domain is None:
            self._track_unknown_device(who, what, where)
            return

        expected_who = DOMAIN_TO_WHO.get(domain or "")
        if who != expected_who:
            return
        if domain == "cover_position":
            # Ignore command echoes. Only an actuator report confirms motion and level.
            return
        if domain == "cover":
            if frame != f"*2*{what}*{where}##" or what not in ("0", "1", "2"):
                return
            state = {"0": "STOPPED", "1": "OPENING", "2": "CLOSING"}[what]
        elif what in ("0", "1"):
            state = "ON" if what == "1" else "OFF"
        else:
            return
        self._record_state(where, state, level, domain, source)

    def _record_state(self, where, state, level, domain, source):
        with self._state_lock:
            prev = self.state.get(where)
            self.state[where] = state
            levels = self.positions if domain == "cover_position" else self.brightness
            old_level = levels.get(where)
            if domain in ("dimmer", "cover_position"):
                if level is None:
                    levels.pop(where, None)
                else:
                    levels[where] = level
            if prev != state or old_level != level:
                self.diagnostics.state(source, where, prev, state)
                self._emit_state(where, state)

    def _track_unknown_device(self, who: str, what: str, where: str) -> None:
        if who != "1" or not DISCOVERY_ADDRESS.fullmatch(where):
            return
        if what not in ("0", "1") or where in self.configured_where:
            return
        state = "ON" if what == "1" else "OFF"
        now = time.time()
        key = (who, where)
        with self._discovered_unknown_lock:
            prev = self._discovered_unknown.get(key)
            if prev is None and len(self._discovered_unknown) >= DISCOVERY_MAX_DEVICES:
                if not self._discovery_limit_warned:
                    log.warning("Discovery candidate limit reached (%d). New addresses are skipped", DISCOVERY_MAX_DEVICES)
                    self._discovery_limit_warned = True
                return
            self._discovered_unknown[key] = DiscoveredUnknownDevice(
                where=where, who=who, last_state=state,
                count=min(prev.count + 1, 2**63 - 1) if prev else 1,
                first_seen_ts=min(prev.first_seen_ts, now) if prev else now,
                last_seen_ts=now, source="event",
            )
        if prev is None:
            log.info("DISCOVERED unknown device")
        self._emit_discovery()

    def _emit_discovery(self) -> None:
        for cb in tuple(self._discovery_callbacks):
            try:
                cb()
            except Exception:
                log.exception("Discovery callback failed")

    def _select_keepalive_target(self) -> tuple[str | None, str]:
        for where, domain in self.where_to_domain.items():
            who = DOMAIN_TO_WHO.get(domain)
            if who is not None:
                return where, who
        return None, "1"
