from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, CONF_HOST, CONF_PORT, CONF_PASSWORD, CONF_SETUP_PENDING
from .device_store import async_load_entry_devices, async_remove_entry_devices, entry_storage_state
from .mhs1lib.devices import DeviceDef

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = ["light", "switch", "cover"]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    from .bus import register_bus_command, register_group_scan
    from .gateway import register_gateway_command
    from .panel import async_register_panel

    hass.data.setdefault(DOMAIN, {})
    await async_register_panel(hass)
    register_gateway_command(hass)
    register_bus_command(hass)
    register_group_scan(hass)
    return True


def _expected_unique_ids(entry_id: str, devices: list[DeviceDef]) -> set[str]:
    expected: set[str] = set()
    for d in devices:
        if d.domain in ("light", "dimmer"):
            expected.add(f"{entry_id}_light_{d.where}")
        elif d.domain in ("cover", "cover_position"):
            expected.add(f"{entry_id}_cover_{d.where}")
        elif d.domain == "switch":
            expected.add(f"{entry_id}_switch_{d.where}")
    return expected


async def _async_cleanup_orphan_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    devices: list[DeviceDef],
) -> None:
    """Remove stale light/switch entities no longer configured for this entry."""
    ent_reg = er.async_get(hass)
    expected_unique_ids = _expected_unique_ids(entry.entry_id, devices)
    groups = getattr(hass.data.get(DOMAIN, {}).get(entry.entry_id), "groups", None)
    if groups:
        expected_unique_ids.update(f"{entry.entry_id}_group_{w}" for w in groups.configured)
    removed = 0

    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if ent.platform != DOMAIN:
            continue
        if ent.domain not in PLATFORMS:
            continue
        if groups and not groups.available and ent.unique_id.startswith(f"{entry.entry_id}_group_"):
            continue
        if ent.unique_id in expected_unique_ids:
            continue
        ent_reg.async_remove(ent.entity_id)
        removed += 1

    if removed:
        _LOGGER.info("MHS1 cleanup removed %d stale entities for entry %s", removed, entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    if entry.data.get(CONF_SETUP_PENDING):
        return True

    # IMPORT LAZY: così il config flow non si rompe se coordinator ha problemi
    from .coordinator import async_create_runtime

    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    password = entry.data[CONF_PASSWORD]
    try:
        devices = await async_load_entry_devices(hass, entry)
    except Exception as err:
        raise ConfigEntryNotReady(f"Cannot load MHS1 devices: {err}") from err

    rt = await async_create_runtime(
        hass,
        entry_id=entry.entry_id,
        host=host,
        port=port,
        password=password,
        devices=devices,
    )

    hass.data[DOMAIN][entry.entry_id] = rt

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        from .coordinator import async_stop_runtime

        hass.data[DOMAIN].pop(entry.entry_id, None)
        await async_stop_runtime(hass, rt)
        raise

    await _async_cleanup_orphan_entities(hass, entry, devices)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.entry_id not in hass.data.get(DOMAIN, {}) and entry.data.get(CONF_SETUP_PENDING):
        return True
    # During initial configuration the pending flag is already cleared before reload.
    if entry.entry_id not in hass.data.get(DOMAIN, {}):
        return True
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        # IMPORT LAZY anche qui
        from .coordinator import async_stop_runtime

        rt = hass.data[DOMAIN].pop(entry.entry_id)
        await async_stop_runtime(hass, rt)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove storage for an explicitly deleted Home Assistant config entry."""
    from .discovery_store import async_remove_entry_discovery

    state = entry_storage_state(hass, entry.entry_id)
    state.removed = True
    # HA holds its setup lock here, while panel/options transactions can hold
    # entry_lock during async_reload. Only wait for storage I/O to finish.
    async with state.lock:
        try:
            await async_remove_entry_devices(hass, entry.entry_id)
        finally:
            await async_remove_entry_discovery(hass, entry.entry_id)
            from homeassistant.helpers.storage import Store
            await Store(hass, 1, f"{DOMAIN}_groups_{entry.entry_id}").async_remove()
