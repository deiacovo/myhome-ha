"""Administrator action for native MyHome group, area and general commands."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN
from .coordinator import COMMAND_ERRORS
from .mhs1lib.controller import BUS_COMMANDS, CommandError, bus_address


def _number(value):
    if type(value) not in (int, float) or not 1 <= value <= 255 or int(value) != value:
        raise vol.Invalid("Expected a whole number from 1 to 255")
    return int(value)


SCHEMA = vol.Schema({
    vol.Required("config_entry_id"): str,
    vol.Required("scope"): vol.In(("group", "area", "general")),
    vol.Optional("number"): _number,
    vol.Required("command"): vol.In(tuple(BUS_COMMANDS)),
})


def register_bus_command(hass: HomeAssistant) -> None:
    async def handle(call: ServiceCall) -> None:
        data = call.data
        scope, number = data["scope"], data.get("number")
        try:
            bus_address(scope, number)
        except ValueError as err:
            raise ServiceValidationError(
                "MyHome: group 1–255, area 1–9, general without a number"
            ) from err
        runtime = hass.data[DOMAIN].get(data["config_entry_id"])
        if runtime is None:
            raise ServiceValidationError("MyHome gateway unavailable")
        try:
            await hass.async_add_executor_job(
                runtime.controller.send_bus_command_confirmed, scope, number, data["command"]
            )
        except CommandError as err:
            raise HomeAssistantError(COMMAND_ERRORS.get(err.status, str(err))) from err

    async_register_admin_service(hass, DOMAIN, "bus_command", handle, schema=SCHEMA)


def register_group_scan(hass: HomeAssistant) -> None:
    """Expose the same read-only search as the admin panel, without auto-enrolment."""
    async def scan(call: ServiceCall) -> None:
        runtime = hass.data[DOMAIN].get(call.data["config_entry_id"])
        if runtime is None:
            raise ServiceValidationError("MyHome gateway unavailable")
        manager = runtime.groups
        action = "scan_full" if call.data.get("full", False) else "scan"
        try:
            await manager.handle(action, None, manager.revision, set(), runtime.scan_cancel is not None)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    async_register_admin_service(hass, DOMAIN, "scan_groups", scan, schema=vol.Schema({
        vol.Required("config_entry_id"): str,
        vol.Optional("full"): bool,
    }))
