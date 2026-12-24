"""Home Assistant diagnostic download with aggregate metrics only."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if runtime is None:
        return {"running": False}
    controller = runtime.controller
    return {
        "running": True,
        "connected": controller.connected,
        "devices": len(controller.where_to_domain),
        "diagnostics": controller.diagnostics.report(),
    }
