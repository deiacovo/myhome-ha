from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import Mhs1Runtime, state_signal


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up MHS1 switch entities from a config entry."""
    rt: Mhs1Runtime = hass.data[DOMAIN][entry.entry_id]
    ctl = rt.controller

    entities: list[Mhs1Switch] = []

    for where, domain in ctl.where_to_domain.items():
        if domain != "switch":
            continue

        name = (ctl.where_to_name.get(where) or "").strip()
        if not name:
            name = f"Switch {where}"

        entities.append(
            Mhs1Switch(
                entry_id=entry.entry_id,
                where=where,
                name=name,
            )
        )

    async_add_entities(entities, update_before_add=False)


class Mhs1Switch(SwitchEntity):
    """Representation of a MyHomeServer1 on/off switch."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry_id: str, where: str, name: str) -> None:
        self._entry_id = entry_id
        self._where = where
        self._attr_name = f"DEV {name}"

        self._state: str | None = None
        self._unsub = None

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_switch_{self._where}"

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
            if current != self._state:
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
        """Turn the switch on."""
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        await rt.async_set_output(self.hass, self._where, True, "switch")

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the switch off."""
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        await rt.async_set_output(self.hass, self._where, False, "switch")
