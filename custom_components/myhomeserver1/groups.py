"""Local WHO 1 scopes. Only explicit confirmation creates configured groups."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import logging
import re
from threading import Event
import time
from uuid import uuid4

from .mhs1lib.openwebnet import ACK, NACK, CONN_TYPE_CMD, open_authenticated_socket, send_frame

_LOGGER = logging.getLogger(__name__)
AREAS = ("00", *map(str, range(1, 10)), "100")
SCOPES = frozenset(("0", *AREAS, *(f"#{i}" for i in range(1, 256))))
FORMAT = "myhomeserver1.groups"
STATUS = re.compile(r"\*1\*(?:[0-9]|10)\*([0-9]{2,4})##")
MAX_MEMBERS = 2000


def json_bytes(rows):
    return json.dumps(dict(format=FORMAT, version=1, groups=list(rows.values())),
                      ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


def area_of(point):
    if re.fullmatch(r"[1-9][1-9]", point):
        return point[0]
    if re.fullmatch(r"[0-9]{2}(?:0[1-9]|1[0-5])", point):
        return "00" if point[:2] == "00" else str(int(point[:2]))
    return None


def members(values):
    if (not isinstance(values, list) or len(values) > MAX_MEMBERS
            or any(not isinstance(w, str) or not area_of(w) for w in values)
            or len(set(values)) != len(values)):
        raise ValueError("invalid_members")
    return sorted(values)


def normalize(rows, areas=None, *, require_members=False):
    if not isinstance(rows, list) or len(rows) > len(SCOPES):
        raise ValueError("invalid_groups")
    result = {}
    for raw in rows:
        if not isinstance(raw, dict) or set(raw) - {"where", "name", "area_id", "icon", "members"}:
            raise ValueError("invalid_groups")
        w, name = raw.get("where"), raw.get("name")
        icon, area = raw.get("icon", "mdi:lightbulb-group"), raw.get("area_id")
        if not isinstance(w, str) or w not in SCOPES or w in result:
            raise ValueError("invalid_scope")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise ValueError("invalid_groups")
        if not isinstance(icon, str) or not re.fullmatch(r"mdi:[a-z0-9-]{1,70}", icon):
            raise ValueError("invalid_icon")
        if area is not None and (not isinstance(area, str) or not area or (areas is not None and area not in areas)):
            raise ValueError("invalid_area")
        points = members(raw.get("members", []))
        if require_members and not points:
            raise ValueError("invalid_members")
        result[w] = dict(where=w, name=name.strip(), icon=icon, area_id=area, members=points)
    return result


def aggregate(controller, points):
    states = [controller.state.get(w) if controller.connected and
              controller.where_to_domain.get(w) in ("light", "dimmer", "switch") else None for w in points]
    on, off = states.count("ON"), states.count("OFF")
    unknown = len(points) - on - off
    return dict(lights_on=on, lights_off=off, unavailable=unknown,
                all_on=bool(points) and on == len(points),
                state="on" if on else "unavailable" if unknown or not points else "off")


def read_scope(sock, w, cancel):
    if w not in SCOPES:
        raise ValueError("invalid_scope")
    send_frame(sock, f"*#1*{w}##")
    deadline = time.monotonic() + 6
    data = b""
    found = set()
    total = 0
    while not cancel.is_set():
        if time.monotonic() >= deadline:
            raise TimeoutError
        sock.settimeout(0.35)
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            continue
        total += len(chunk)
        if not chunk or total > 131072:
            raise ConnectionError
        data += chunk
        while b"##" in data:
            raw, data = data.split(b"##", 1)
            frame = (raw + b"##").decode("ascii")
            if frame in (ACK, NACK):
                if data:
                    raise ConnectionError
                return sorted(found) if frame == ACK else None
            match = STATUS.fullmatch(frame)
            if match and area_of(match[1]):
                found.add(match[1])
                if len(found) > MAX_MEMBERS:
                    raise ConnectionError
        if len(data) > 256:
            raise ConnectionError
    return []


def read_scopes(params, addresses, cancel, progress, *, quick_floor=None):
    """Keep only points returned by two completed, independent status queries."""
    results = {}
    empty = 0
    with open_authenticated_socket(params, CONN_TYPE_CMD, timeout_sec=6) as sock:
        for index, w in enumerate(addresses):
            if cancel.is_set() or (index and cancel.wait(0.25)):
                break
            first = read_scope(sock, w, cancel)
            if cancel.is_set():
                break
            points = first
            if first:
                if cancel.wait(0.4):
                    break
                second = read_scope(sock, w, cancel)
                if cancel.is_set():
                    break
                points = sorted(set(first).intersection(second)) if second is not None else None
            # A NACK or an inconsistent pair is not an empty ACK.
            empty = empty + 1 if first == [] else 0
            results[w] = points or []
            progress(index + 1, w, points)
            if quick_floor is not None and index + 1 >= quick_floor and empty >= 5:
                break
    return results


class Groups:
    def __init__(self, hass, controller, store):
        self.hass, self.ctl, self.store = hass, controller, store
        self.configured = {}
        self.observed = {}
        self.confirmed = set()
        self.passive = set()
        self.full = False
        self.ignored = set()
        self.revision = uuid4().hex
        self.lock = asyncio.Lock()
        self.cancel = Event()
        self.job = None
        self.status = "idle"
        self.done = 0
        self.pending = {}
        self.closed = False
        self.available = True
        self.dirty = False

    async def load(self):
        try:
            data = await self.store.async_load()
            if data is not None:
                rows = normalize(data["groups"], require_members=True)
                observed = {w: members(v) for w, v in data["observed"].items()}
                ignored = set(data["ignored"])
                if not (set(observed) | ignored) <= SCOPES:
                    raise ValueError
                # Old scans had no second reading. Keep their history but do not
                # publish unverified addresses or use them to extend quick scans.
                confirmed = set(data.get("confirmed", []))
                passive = set(data.get("passive", []))
                if not (confirmed | passive) <= observed.keys():
                    raise ValueError
                # Legacy single-read observations need a second reading.
                # Preserve ignores and configured data independently.
                if "confirmed" not in data:
                    observed = {w: [] for w in ignored}
                self.confirmed, self.passive = confirmed, passive
                self.configured, self.observed, self.ignored = rows, observed, ignored
        except Exception:
            self.available = False
            _LOGGER.exception("Group storage unavailable, preserving registry and storage")

    def snapshot(self, rows=None, ignored=None):
        return dict(groups=list((self.configured if rows is None else rows).values()),
                    confirmed=sorted(self.confirmed), passive=sorted(self.passive),
                    observed=deepcopy(self.observed), ignored=sorted(self.ignored if ignored is None else ignored))

    def observe(self, w):
        if not self.closed and self.available and w in SCOPES and w not in self.passive:
            self.passive.add(w)
            self.observed.setdefault(w, [])
            self.changed()

    def changed(self):
        self.dirty = True
        self.store.async_delay_save(self.snapshot, 5)

    def candidates(self):
        candidates = {w: list(v) if w in self.confirmed else []
                      for w, v in self.observed.items()
                      if w in self.confirmed or w in self.passive or w in self.ignored}
        for w, domain in self.ctl.where_to_domain.items():
            area = area_of(w)
            if area and domain in ("light", "switch", "dimmer"):
                for key in ("0", area):
                    candidates.setdefault(key, [])
                    if w not in candidates[key]:
                        candidates[key].append(w)
        return [dict(where=w, members=sorted(points), ignored=w in self.ignored, confirmed=w in self.confirmed)
                for w, points in candidates.items() if w not in self.configured]

    def view(self):
        return dict(revision=self.revision, available=self.available, status=self.status, done=self.done, full=self.full,
                    rows=[{**r, **aggregate(self.ctl, r["members"])} for r in self.configured.values()],
                    candidates=self.candidates() if self.available else [])

    def progress(self, index, w, points):
        if self.closed:
            return
        self.done = index
        if points and w not in self.configured:
            self.observed[w] = points
            self.confirmed.add(w)
            self.changed()

    async def scan(self):
        loop = asyncio.get_running_loop()
        def notify(*args):
            loop.call_soon_threadsafe(self.progress, *args)
        try:
            from functools import partial
            known = self.confirmed | self.configured.keys()
            last = max((int(w[1:]) for w in known if w.startswith("#")), default=0)
            reader = read_scopes if self.full else partial(read_scopes, quick_floor=last)
            await self.hass.async_add_executor_job(
                reader, self.ctl.params, [f"#{n}" for n in range(1, 256)], self.cancel, notify
            )
            await asyncio.sleep(0)  # Drain the final thread-safe progress callback.
            if self.dirty and not self.closed:
                await self.store.async_save(self.snapshot())
            self.status = "cancelled" if self.cancel.is_set() else "complete"
        except Exception:
            self.status = "failed"
            _LOGGER.warning("Group scan interrupted after %s addresses", self.done)
        finally:
            self.job = None

    async def close(self):
        self.closed = True
        self.cancel.set()
        if self.job:
            await asyncio.wait({self.job}, timeout=7)
        async with self.lock:
            if self.available and self.dirty:
                await self.store.async_save(self.snapshot())

    async def preview(self, action, data, areas):
        if action == "import":
            if (not isinstance(data, dict) or set(data) != {"format", "version", "groups"}
                    or data["format"] != FORMAT or type(data["version"]) is not int or data["version"] != 1):
                raise ValueError("invalid_groups")
            rows = normalize(data["groups"], areas, require_members=True)
        else:
            rows = normalize([data], areas)
        if not rows:
            raise ValueError("invalid_groups")
        todo = []
        for w in rows:
            exists = w in self.configured
            if (action in ("edit", "refresh") and not exists) or (action == "add" and exists):
                raise ValueError("conflict")
            if not exists or action == "refresh":
                todo.append(w)
        if todo and not self.ctl.connected:
            raise ValueError("offline")
        results = {}
        if todo:
            results = await self.hass.async_add_executor_job(
                read_scopes, self.ctl.params, todo, self.cancel, lambda *_: None
            )
        report, changes = [], {}
        for w, row in rows.items():
            old = self.configured.get(w)
            expected = old["members"] if old else row["members"] or (self.observed.get(w, []) if w in self.confirmed else [])
            actual = old["members"] if old and action != "refresh" else results.get(w, [])
            if action == "refresh" and old:
                row = old
            if action == "refresh" and actual:
                # A missing response does not prove that a member was removed.
                actual = sorted(set(expected) | set(actual))
            status = "existing" if old and action == "import" else "verified" if actual else "empty"
            if status == "verified":
                changes[w] = {**row, "members": actual}
            report.append(dict(where=w, name=row["name"], status=status,
                               before=expected, after=actual))
        if self.closed:
            raise ValueError("conflict")
        token = uuid4().hex
        self.pending = {token: (time.monotonic() + 600, changes)}
        return dict(report=report, token=token if changes else None)

    async def handle(self, action, payload, revision, areas, device_scan=False, *, include_areas=False):
        if self.closed or not self.available or revision != self.revision:
            raise ValueError("conflict")
        if action == "cancel":
            if self.job:
                self.cancel.set()
            return {}
        if self.lock.locked() or self.job or device_scan:
            raise ValueError("busy")
        async with self.lock:
            self.cancel.clear()
            if action in ("scan", "scan_full"):
                self.full = action == "scan_full"
                if not self.ctl.connected:
                    raise ValueError("offline")
                self.done, self.status = 0, "running"
                self.job = self.hass.async_create_task(self.scan())
                return {}
            if action in ("add", "edit", "import", "refresh"):
                return await self.preview(action, payload, areas)
            if action in ("ignore", "restore"):
                if not isinstance(payload, str) or payload not in {c["where"] for c in self.candidates()}:
                    raise ValueError("invalid_scope")
                ignored = self.ignored | {payload} if action == "ignore" else self.ignored - {payload}
                await self.store.async_save(self.snapshot(ignored=ignored))
                self.ignored = ignored
            else:
                rows = self.configured.copy()
                if action == "delete" and isinstance(payload, str) and payload in rows:
                    del rows[payload]
                elif action == "commit" and isinstance(payload, str) and payload in self.pending:
                    expiry, changes = self.pending.pop(payload)
                    if not include_areas and any(not w.startswith("#") for w in changes):
                        raise ValueError("invalid_scope")
                    if time.monotonic() > expiry or not changes:
                        raise ValueError("conflict")
                    rows.update(normalize(list(changes.values()), areas, require_members=True))
                else:
                    raise ValueError("conflict")
                if len(json_bytes(rows)) > 2097152:
                    raise ValueError("invalid_groups")
                await self.store.async_save(self.snapshot(rows=rows))
                self.configured = rows
            self.revision = uuid4().hex
            self.pending.clear()
            return {"reload": action in ("commit", "delete"),
                    "assign": list(changes) if action == "commit" else []}
