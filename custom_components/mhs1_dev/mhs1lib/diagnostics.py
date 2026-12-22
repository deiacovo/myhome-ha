"""Bounded, temporary application diagnostics without gateway credentials."""
from __future__ import annotations

from collections import Counter, deque
import logging
import re
import threading
import time
import uuid


_ADDRESS = re.compile(r"[0-9]{1,8}(?:#[0-9]{1,8}){0,4}\Z")
_FRAME = re.compile(r"\*(?:#1\*|1\*[01]\*)([0-9#]+)##\Z")
_LEVELS = {"normal": 0, "detailed": 1, "protocol": 2}
_OUTCOMES = {"ack", "nack", "timeout", "uncertain", "offline", "disconnected", "expired", "queue_full"}

_MONITOR_MAX_EVENTS = 500
_MONITOR_MAX_SESSIONS = 8
_MONITOR_ORPHAN_SECONDS = 90
_DETAIL = {
    "ack": "Richiesta accettata dal gateway",
    "nack": "Richiesta rifiutata dal gateway",
    "timeout": "Tempo di risposta scaduto",
    "uncertain": "Esito della richiesta non confermato",
    "offline": "Gateway non connesso",
    "disconnected": "Connessione interrotta",
    "expired": "Richiesta scaduta prima dell'invio",
    "queue_full": "Coda delle richieste piena",
}


class Diagnostics:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._logger = logging.getLogger(__name__)
        self._logger.setLevel(logging.INFO)
        self._started = time.monotonic()
        self._level = "normal"
        self._deadline = 0.0
        self._where: str | None = None
        self._sequence = 0
        self._counters: Counter[str] = Counter()
        self._online = {"cmd": False, "evt": False}
        self._cmd_status = "offline"
        self._seen = {"cmd": False, "evt": False}
        self._latency_total = 0.0
        self._latency_count = 0
        self._monitors: dict[str, dict] = {}

    def _monitor_cleanup(self, now: float) -> None:
        """Called under the shared lock. Acquisition never prolongs a session."""
        for session_id, session in list(self._monitors.items()):
            if session["active"] and now >= session["deadline"]:
                session["active"] = False
                session["ended_at"] = session["started_at"] + session["duration"]
            if now - session["last_poll"] > _MONITOR_ORPHAN_SECONDS:
                del self._monitors[session_id]

    def _monitor_snapshot(self, session: dict, now: float, after: int = 0) -> dict:
        return {
            "session_id": session["session_id"],
            "started_at": session["started_at"],
            "ended_at": session["ended_at"],
            "remaining_seconds": max(0, round(session["deadline"] - now)) if session["active"] else 0,
            "active": session["active"],
            "dropped": session["dropped"],
            "events": [dict(event) for event in session["events"] if event["seq"] > after],
        }

    def monitor_start(self, minutes: int, *, owner=None) -> dict:
        """Start an isolated capture. Logging settings and report are unaffected."""
        if type(minutes) is not int or minutes not in (15, 30, 60):
            raise ValueError("Duration must be 15, 30 or 60 minutes")
        with self._lock:
            now = time.monotonic()
            self._monitor_cleanup(now)
            if len(self._monitors) >= _MONITOR_MAX_SESSIONS:
                inactive = next((key for key, value in self._monitors.items() if not value["active"]), None)
                if inactive is None:
                    raise ValueError("Monitor session limit reached")
                del self._monitors[inactive]
            session_id = str(uuid.uuid4())
            session = {
                "session_id": session_id, "owner": owner, "sequence": 0,
                "started_at": time.time(), "ended_at": None,
                "duration": minutes * 60, "deadline": now + minutes * 60,
                "last_poll": now, "active": True, "dropped": 0,
                "events": deque(maxlen=_MONITOR_MAX_EVENTS),
            }
            self._monitors[session_id] = session
            return self._monitor_snapshot(session, now)

    def monitor_poll(self, session_id: str, after: int = 0, stop: bool = False, *, owner=None) -> dict:
        if not isinstance(session_id, str) or type(after) is not int or after < 0 or type(stop) is not bool:
            raise ValueError("Invalid monitor request")
        with self._lock:
            now = time.monotonic()
            self._monitor_cleanup(now)
            session = self._monitors.get(session_id)
            if session is None or session["owner"] != owner:
                raise ValueError("Monitor session not found")
            session["last_poll"] = now
            if stop and session["active"]:
                session["active"] = False
                session["ended_at"] = time.time()
            return self._monitor_snapshot(session, now, after)

    def monitor_clear(self, session_id: str, *, owner=None) -> None:
        if not isinstance(session_id, str):
            raise ValueError("Invalid monitor request")
        with self._lock:
            session = self._monitors.get(session_id)
            if session is not None and session["owner"] != owner:
                raise ValueError("Monitor session not found")
            self._monitors.pop(session_id, None)

    def _monitor_event(self, channel, direction, kind, where, frame, detail) -> None:
        """Record only sanitized fields from the diagnostic entry points."""
        now = time.monotonic()
        self._monitor_cleanup(now)
        active = [session for session in self._monitors.values() if session["active"]]
        if not active:
            return
        event = {
            "ts": time.time(),
            "channel": channel, "direction": direction, "kind": kind,
            "where": where, "frame": frame, "detail": detail,
        }
        for session in active:
            if len(session["events"]) == _MONITOR_MAX_EVENTS:
                session["dropped"] += 1
            session["sequence"] += 1
            session["events"].append({**event, "seq": session["sequence"]})

    def configure(self, level: str, minutes: int = 15, where: str | None = None) -> None:
        if not isinstance(level, str) or level not in _LEVELS:
            raise ValueError("Invalid diagnostic level")
        if type(minutes) is not int or minutes not in (15, 30, 60):
            raise ValueError("Duration must be 15, 30 or 60 minutes")
        if where is not None and (not isinstance(where, str) or not _ADDRESS.fullmatch(where)):
            raise ValueError("Invalid WHERE filter")
        with self._lock:
            self._level = level
            self._where = where if level != "normal" else None
            self._deadline = time.monotonic() + minutes * 60 if level != "normal" else 0.0
            self._logger.info("MHS1 diagnostics level=%s duration_minutes=%d", level, minutes if level != "normal" else 0)

    def expire(self) -> None:
        with self._lock:
            self._monitor_cleanup(time.monotonic())
            if self._deadline and time.monotonic() >= self._deadline:
                self._level = "normal"
                self._where = None
                self._deadline = 0.0
                self._logger.info("MHS1 diagnostics expired; level=normal")

    def _enabled(self, level: int, where: str | None) -> bool:
        self.expire()
        return _LEVELS[self._level] >= level and (self._where is None or self._where == where)

    def begin(self, frame: str) -> tuple[int, float, str | None]:
        match = _FRAME.fullmatch(frame)
        where = match[1] if match and _ADDRESS.fullmatch(match[1]) else None
        with self._lock:
            self._sequence += 1
            self._counters["requests"] += 1
            if where:
                self._counters["state_queries" if frame.startswith("*#") else "commands"] += 1
            token = (self._sequence, time.monotonic(), where)
            return token

    def transmit(self, token: tuple[int, float, str | None], frame: str) -> None:
        match = _FRAME.fullmatch(frame)
        where = token[2]
        if not where or not match or match[1] != where:
            return
        action = "QUERY" if frame.startswith("*#") else ("ON" if frame.startswith("*1*1*") else "OFF")
        with self._lock:
            detail = "Richiesta di stato" if action == "QUERY" else ("Comando di accensione" if action == "ON" else "Comando di spegnimento")
            self._monitor_event("cmd", "tx", "command", where, frame, detail)
            if self._enabled(1, where):
                self._logger.info("MHS1 CMD request=%d TX WHERE=%s action=%s", token[0], where, action)
            if self._enabled(2, where):
                self._logger.info("MHS1 CMD request=%d TX frame=%s", token[0], frame)

    def finish(self, token: tuple[int, float, str | None], status: str) -> None:
        if status not in _OUTCOMES:
            raise ValueError("Invalid command outcome")
        with self._lock:
            self._counters[status] += 1
            elapsed = max(0.0, time.monotonic() - token[1]) * 1000
            if status in ("ack", "nack"):
                self._latency_total += elapsed
                self._latency_count += 1
            where = token[2]
            safe_where = where if isinstance(where, str) and _ADDRESS.fullmatch(where) else None
            if status in ("ack", "nack"):
                if safe_where:
                    self._monitor_event("cmd", "rx", "response" if status == "ack" else "error", safe_where, "*#*1##" if status == "ack" else "*#*0##", _DETAIL[status])
            else:
                self._monitor_event("cmd", "rx", "error", safe_where, None, _DETAIL[status])
            if where and self._enabled(1, where):
                self._logger.info("MHS1 CMD request=%d WHERE=%s outcome=%s elapsed_ms=%.1f", token[0], where, status, elapsed)
                if status in ("ack", "nack") and self._enabled(2, where):
                    self._logger.info("MHS1 CMD request=%d RX frame=%s", token[0], "*#*1##" if status == "ack" else "*#*0##")
            elif status not in ("ack",) and (self._where is None or self._where == where):
                self._logger.warning("MHS1 CMD outcome=%s", status)

    def rejected(self, status: str) -> None:
        if status not in _OUTCOMES:
            raise ValueError("Invalid command outcome")
        with self._lock:
            self._counters["rejected_" + status] += 1
            self._monitor_event("cmd", "tx", "error", None, None, "Richiesta non inviata. " + _DETAIL[status])
            self._logger.warning("MHS1 command rejected outcome=%s", status)

    def receive(self, session: str, frame: str) -> None:
        match = _FRAME.fullmatch(frame)
        if session not in self._online or not match or not _ADDRESS.fullmatch(match[1]):
            return
        with self._lock:
            self._counters[session + "_frames"] += 1
            detail = "Stato osservato, acceso" if frame.startswith("*1*1*") else ("Stato osservato, spento" if frame.startswith("*1*0*") else "Richiesta di stato ricevuta")
            self._monitor_event(session, "rx", "event" if session == "evt" else "response", match[1], frame, detail)
            if self._enabled(2, match[1]):
                self._logger.info("MHS1 %s RX frame=%s", session.upper(), frame)

    def state(self, session: str, where: str, previous: str | None, state: str) -> None:
        if session not in ("cmd", "evt", "unknown") or not _ADDRESS.fullmatch(where) or state not in ("ON", "OFF"):
            return
        with self._lock:
            self._counters["state_changes"] += 1
            if self._enabled(1, where):
                self._logger.info("MHS1 %s STATE WHERE=%s %s -> %s", session.upper(), where, previous if previous in ("ON", "OFF") else "UNKNOWN", state)

    def cmd_idle_close(self) -> None:
        """A clean peer EOF with no outstanding request, not a diagnosis of its cause."""
        with self._lock:
            if self._online["cmd"]:
                self._counters["cmd_idle_closes"] += 1
                self._cmd_status = "idle"
                self.connection("cmd", False)

    def connection(self, session: str, online: bool) -> None:
        if session not in self._online:
            return
        with self._lock:
            if self._online[session] == online:
                return
            self._online[session] = online
            if session == "cmd":
                if online:
                    self._cmd_status = "online"
                elif self._cmd_status == "online":
                    self._cmd_status = "offline"
            if online:
                self._counters[session + "_connections"] += 1
                if self._seen[session]:
                    self._counters[session + "_reconnections"] += 1
                self._seen[session] = True
            else:
                self._counters[session + "_disconnects"] += 1
            detail = "Connessione attiva" if online else "Connessione interrotta"
            if session == "cmd" and self._cmd_status == "idle":
                detail = "Canale comandi chiuso senza richieste in attesa"
            self._monitor_event(session, "rx", "connection", None, None, detail)
            self._logger.info("MHS1 %s connection=%s", session.upper(), "online" if online else "offline")

    def connection_error(self, session: str) -> None:
        if session in self._online:
            with self._lock:
                if session == "cmd":
                    self._cmd_status = "error"
                self._counters[session + "_errors"] += 1
                self._monitor_event(session, "rx", "error", None, None, "Errore di connessione al gateway")

    def report(self) -> dict:
        """Export only aggregate technical data, without names, addresses or frames."""
        with self._lock:
            self.expire()
            return {
                "level": self._level,
                "remaining_seconds": max(0, round(self._deadline - time.monotonic())) if self._deadline else 0,
                "filtered": self._where is not None,
                "uptime_seconds": max(0, round(time.monotonic() - self._started)),
                "connections": dict(self._online),
                "cmd_status": self._cmd_status,
                "counters": dict(self._counters),
                "response_mean_ms": round(self._latency_total / self._latency_count, 1) if self._latency_count else None,
            }

    def status(self) -> dict:
        """Return local configuration for the authenticated administrator UI."""
        with self._lock:
            self.expire()
            return {
                "level": self._level,
                "remaining_seconds": max(0, round(self._deadline - time.monotonic())) if self._deadline else 0,
                "where": self._where,
            }
