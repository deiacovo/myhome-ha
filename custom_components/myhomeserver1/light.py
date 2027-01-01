from __future__ import annotations

import logging

from homeassistant.components.light import LightEntity, ColorMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import Mhs1Runtime, state_signal

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up MHS1 light entities from a config entry."""
    rt: Mhs1Runtime = hass.data[DOMAIN][entry.entry_id]
    ctl = rt.controller

    entities: list[Mhs1Light] = []

    for where, domain in ctl.where_to_domain.items():
        if domain not in ("light", "dimmer"):
            continue

        name = (ctl.where_to_name.get(where) or "").strip()
        if not name:
            name = f"Light {where}"

        entities.append(
            Mhs1Light(
                entry_id=entry.entry_id,
                where=where,
                name=name,
                dimmer=domain == "dimmer",
            )
        )

    if groups := getattr(rt, "groups", None):
        entities.extend(Mhs1Group(entry.entry_id, row) for row in groups.configured.values())
    async_add_entities(entities, update_before_add=False)


class Mhs1Light(LightEntity):
    """Representation of a MyHomeServer1 light or classic dimmer."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    # REQUIRED from HA 2025.3+
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def __init__(self, entry_id: str, where: str, name: str, dimmer: bool = False) -> None:
        self._dimmer = dimmer
        if dimmer:
            self._attr_color_mode = ColorMode.BRIGHTNESS
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_brightness = None
        self._entry_id = entry_id
        self._where = where
        self._attr_name = name

        self._state: str | None = None
        self._unsub = None

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_light_{self._where}"

    @property
    def available(self) -> bool:
        return self._state is not None

    @property
    def is_on(self) -> bool | None:
        if self._state is None:
            return None
        return self._state == "ON"

    async def async_added_to_hass(self) -> None:
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        controller = rt.controller

        @callback
        def _on_state(where: str | None, state: str | None) -> None:
            if where is not None and where != self._where:
                return

            # The dispatcher may still have updates queued from a closed session.
            current = controller.state.get(self._where) if controller.connected else None
            level = controller.brightness.get(self._where) if self._dimmer and current else None
            if current != self._state or (self._dimmer and level != self._attr_brightness):
                if self._dimmer:
                    self._attr_brightness = level
                self._state = current
                self.async_write_ha_state()

        self._unsub = async_dispatcher_connect(
            self.hass,
            state_signal(self._entry_id),
            _on_state,
        )
        _on_state(None, None)

    async def async_will_remove_from_hass(self) -> None:
        """Cleanup dispatcher subscription."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def async_turn_on(self, **kwargs) -> None:
        """Turn the light on."""
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        if self._dimmer:
            await rt.async_set_output(self.hass, self._where, kwargs.get("brightness", True), "dimmer")
        else:
            await rt.async_set_output(self.hass, self._where, True, "light")

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the light off."""
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        await rt.async_set_output(self.hass, self._where, False, "dimmer" if self._dimmer else "light")


class Mhs1Group(Mhs1Light):
    """WHO 1 aggregate. A group never masquerades as a physical point."""

    def __init__(self, entry_id, row):
        super().__init__(entry_id, row["where"], row["name"])
        self._attr_icon = row["icon"]
        self._members = tuple(row["members"])
        self._attr_extra_state_attributes = {}

    @property
    def unique_id(self):
        return f"{self._entry_id}_group_{self._where}"

    async def async_added_to_hass(self):
        from .groups import aggregate
        ctl = self.hass.data[DOMAIN][self._entry_id].controller

        @callback
        def update(where, state):
            if where is not None and where not in self._members:
                return
            summary = aggregate(ctl, self._members)
            current = summary.pop("state")
            self._state = None if current == "unavailable" else current.upper()
            self._attr_extra_state_attributes = dict(
                group_id=self._where, members=self._members, members_count=len(self._members), **summary
            )
            self.async_write_ha_state()

        self._unsub = async_dispatcher_connect(self.hass, state_signal(self._entry_id), update)
        update(None, None)

    async def async_turn_on(self, **kwargs):
        rt = self.hass.data[DOMAIN][self._entry_id]
        await rt.async_set_output(self.hass, self._where, True, "group")

    async def async_turn_off(self, **kwargs):
        rt = self.hass.data[DOMAIN][self._entry_id]
        await rt.async_set_output(self.hass, self._where, False, "group")
