"""Per-entry discovery observations and reversible ignore metadata."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import logging
import math

from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .device_store import entry_storage_state
from .mhs1lib.controller import (
    DISCOVERY_ADDRESS, DISCOVERY_MAX_DEVICES, DiscoveredUnknownDevice,
)

_LOGGER = logging.getLogger(__name__)
_SAVE_DELAY = 5.0


def _entry_store(hass, entry_id):
    return Store(hass, 1, f"{DOMAIN}_discovery_{entry_id}")


async def async_remove_entry_discovery(hass, entry_id):
    """Remove the discovery store while the entry storage lock is held."""
    await _entry_store(hass, entry_id).async_remove()


def _decode(payload):
    if not isinstance(payload, dict) or set(payload) != {"candidates", "ignored"}:
        raise ValueError("Invalid discovery storage")
    rows, ignored_rows = payload["candidates"], payload["ignored"]
    if not isinstance(rows, list) or not isinstance(ignored_rows, list):
        raise ValueError("Invalid discovery lists")
    if len(rows) > DISCOVERY_MAX_DEVICES or len(ignored_rows) > DISCOVERY_MAX_DEVICES:
        raise ValueError("Too many discovery records")
    candidates = []
    keys = set()
    for row in rows:
        fields = {"where", "who", "last_state", "count", "first_seen_ts", "last_seen_ts"}
        if not isinstance(row, dict) or set(row) not in (fields, fields | {"source"}):
            raise ValueError("Invalid discovery record")
        where, who = row["where"], row["who"]
        times = row["first_seen_ts"], row["last_seen_ts"]
        if (
            not isinstance(where, str) or not DISCOVERY_ADDRESS.fullmatch(where)
            or who != "1" or row["last_state"] not in ("ON", "OFF")
            or row.get("source", "event") not in ("event", "scan")
            or type(row["count"]) is not int or not 1 <= row["count"] <= 2**63 - 1
            or any(type(t) not in (float, int) or not math.isfinite(t) or t < 0 for t in times)
            or times[0] > times[1] or (who, where) in keys
        ):
            raise ValueError("Invalid discovery values")
        keys.add((who, where))
        candidates.append(DiscoveredUnknownDevice(**row))
    ignored = set()
    for row in ignored_rows:
        if not isinstance(row, dict) or set(row) != {"who", "where"}:
            raise ValueError("Invalid ignored record")
        who, where = row["who"], row["where"]
        if not isinstance(who, str) or not isinstance(where, str):
            raise ValueError("Invalid ignored address")
        key = (who, where)
        if key not in keys or key in ignored:
            raise ValueError("Unknown or duplicate ignored record")
        ignored.add(key)
    return candidates, ignored


class DiscoveryStore:
    """All methods except the thread callback run on the HA event loop."""

    def __init__(self, hass, entry_id, controller):
        self._hass = hass
        self._controller = controller
        self._store = _entry_store(hass, entry_id)
        self._entry_id = entry_id
        self._ignored = set()
        self._storage_state = entry_storage_state(hass, entry_id)
        self._lock = self._storage_state.lock
        self._timer = None
        self._closed = False
        self._dirty = False
        self.available = True

    async def async_load(self):
        """Keep the integration usable and preserve a corrupt payload untouched."""
        try:
            async with self._lock:
                self._storage_state.ensure_present()
                payload = await self._store.async_load()
                if payload is not None:
                    rows, ignored = _decode(payload)
                    self._controller.restore_discovered_unknown(rows)
                    keys = {(d.who, d.where) for d in self._controller.get_discovered_unknown_devices()}
                    self._ignored = ignored & keys
        except Exception:
            self.available = False
            _LOGGER.exception("Discovery storage unavailable for entry %s. Writes disabled", self._entry_id)

    def is_ignored(self, who, where):
        return (who, where) in self._ignored

    def _payload(self, ignored=None):
        rows = self._controller.get_discovered_unknown_devices()
        keys = {(d.who, d.where) for d in rows}
        return {
            "candidates": [asdict(d) for d in rows],
            "ignored": [{"who": who, "where": where}
                        for who, where in sorted((self._ignored if ignored is None else ignored) & keys)],
        }

    def changed(self):
        """Called on the loop after the controller's thread-safe notification."""
        if self._closed or self._storage_state.removed or not self.available:
            return
        self._dirty = True
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(_SAVE_DELAY, self._schedule_flush)

    def _schedule_flush(self):
        self._timer = None
        if not self._closed and not self._storage_state.removed:
            self._hass.async_create_task(self.async_flush())

    async def async_flush(self):
        async with self._lock:
            if self._storage_state.removed or not self.available or not self._dirty:
                return
            self._dirty = False
            try:
                await self._store.async_save(self._payload())
            except Exception:
                self._dirty = True
                _LOGGER.exception("Could not persist discovery for entry %s", self._entry_id)
                if not self._closed and not self._storage_state.removed and self._timer is None:
                    self._timer = asyncio.get_running_loop().call_later(_SAVE_DELAY, self._schedule_flush)

    async def async_set_ignored(self, who, where, ignored):
        if type(ignored) is not bool or not isinstance(who, str) or not isinstance(where, str):
            raise ValueError("Invalid ignore request")
        async with self._lock:
            if self._closed or self._storage_state.removed or not self.available:
                raise ValueError("Discovery storage unavailable")
            keys = {(d.who, d.where) for d in self._controller.get_discovered_unknown_devices()}
            key = (who, where)
            if key not in keys:
                raise ValueError("Discovery candidate not found")
            updated = self._ignored & keys
            if ignored:
                updated.add(key)
            else:
                updated.discard(key)
            # Commit metadata in memory only after the durable write succeeds.
            await self._store.async_save(self._payload(updated))
            self._ignored = updated

    async def async_close(self):
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        # Sessions have stopped, so this also captures the final queued callback.
        self._dirty = True
        await self.async_flush()
