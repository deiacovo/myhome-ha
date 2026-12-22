from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .const import CONF_DEVICES_PATH, DOMAIN
from .mhs1lib.devices import DeviceDef, devices_to_dicts, load_devices, normalize_devices

_LOGGER = logging.getLogger(__name__)

_STORAGE_VERSION = 1


@dataclass
class EntryStorageState:
    """Protect storage I/O and reject requests for a removed config entry."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    removed: bool = False

    def ensure_present(self) -> None:
        if self.removed:
            raise ValueError("MHS1 DEV config entry has been removed")


def entry_storage_state(hass: HomeAssistant, entry_id: str) -> EntryStorageState:
    states = hass.data.setdefault(f"{DOMAIN}_storage_states", {})
    return states.setdefault(entry_id, EntryStorageState())


def entry_lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    """Serialize writes across the native options and the MyHome panel."""
    locks = hass.data.setdefault(f"{DOMAIN}_write_locks", {})
    return locks.setdefault(entry_id, asyncio.Lock())


def _storage_key(entry_id: str) -> str:
    return f"{DOMAIN}_devices_{entry_id}"


def _entry_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, _STORAGE_VERSION, _storage_key(entry_id))


async def async_load_entry_devices(hass: HomeAssistant, entry: ConfigEntry) -> list[DeviceDef]:
    """
    Load devices for a config entry.

    Priority:
      1) .storage payload written by options flow
      2) one-time import from legacy devices.json path in entry data
    """
    state = entry_storage_state(hass, entry.entry_id)
    async with state.lock:
        state.ensure_present()
        store = _entry_store(hass, entry.entry_id)
        stored = await store.async_load()
        if stored is not None:
            if not isinstance(stored, dict):
                raise ValueError("Invalid MHS1 DEV storage")
            return normalize_devices(stored.get("devices"))

        # HA can return None on first use or after quarantining corrupt storage.
        registry = er.async_get(hass)
        entries = er.async_entries_for_config_entry(registry, entry.entry_id)
        if any(entity.platform == DOMAIN for entity in entries):
            raise ValueError("Missing MHS1 DEV storage for registered entities. Restore the device list.")

        path = entry.data.get(CONF_DEVICES_PATH)
        if path is None or path == "":
            await store.async_save({"devices": []})
            return []
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Invalid initial devices path")
        return await _async_import_devices(hass, entry, store, path.strip())


async def async_save_entry_devices(
    hass: HomeAssistant, entry_id: str, devices: list[DeviceDef]
) -> None:
    """Persist devices in HA storage for a config entry."""
    state = entry_storage_state(hass, entry_id)
    async with state.lock:
        state.ensure_present()
        store = _entry_store(hass, entry_id)
        await store.async_save({"devices": devices_to_dicts(devices)})


async def async_import_entry_devices_from_path(
    hass: HomeAssistant,
    entry: ConfigEntry,
    devices_path: str,
) -> list[DeviceDef]:
    """Force import devices from a JSON file path and persist to storage."""
    path = str(devices_path).strip()
    if not path:
        raise ValueError("devices_path is empty")
    state = entry_storage_state(hass, entry.entry_id)
    async with state.lock:
        state.ensure_present()
        return await _async_import_devices(hass, entry, _entry_store(hass, entry.entry_id), path)


async def _async_import_devices(
    hass: HomeAssistant, entry: ConfigEntry, store: Store[dict[str, Any]], path: str
) -> list[DeviceDef]:
    devices = await hass.async_add_executor_job(load_devices, path)
    await store.async_save({"devices": devices_to_dicts(devices)})
    _LOGGER.info(
        "Imported %d devices from %s into storage (entry=%s)",
        len(devices),
        path,
        entry.entry_id,
    )
    return devices


async def async_remove_entry_devices(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the devices store while the entry storage lock is held."""
    await _entry_store(hass, entry_id).async_remove()


def _write_devices_json_sync(path: str, devices: list[DeviceDef]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(devices_to_dicts(devices), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


async def async_export_entry_devices_to_path(
    hass: HomeAssistant,
    entry: ConfigEntry,
    devices: list[DeviceDef],
    output_path: str,
) -> str:
    """Export current devices list to a JSON file path."""
    path = str(output_path).strip()
    if not path:
        raise ValueError("output_path is empty")

    await hass.async_add_executor_job(_write_devices_json_sync, path, devices)
    _LOGGER.info(
        "Exported %d devices to %s (entry=%s)",
        len(devices),
        path,
        entry.entry_id,
    )
    return path
