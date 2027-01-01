from __future__ import annotations

from homeassistant.components.cover import CoverEntity, CoverEntityFeature, CoverDeviceClass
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
    """Set up MHS1 cover entities from a config entry."""
    rt: Mhs1Runtime = hass.data[DOMAIN][entry.entry_id]
    ctl = rt.controller

    entities: list[Mhs1Cover] = []

    for where, domain in ctl.where_to_domain.items():
        if domain not in ("cover", "cover_position"):
            continue

        name = (ctl.where_to_name.get(where) or "").strip()
        if not name:
            name = f"Cover {where}"

        entities.append(
            Mhs1Cover(
                entry_id=entry.entry_id,
                where=where,
                name=name,
                positioned=domain == "cover_position",
            )
        )

    async_add_entities(entities, update_before_add=False)


class Mhs1Cover(CoverEntity):
    """Representation of a MyHomeServer1 shutter."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = CoverDeviceClass.SHUTTER
    _attr_supported_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )

    def __init__(self, entry_id: str, where: str, name: str, positioned: bool = False) -> None:
        self._positioned = positioned
        self._position: int | None = None
        if positioned:
            self._attr_supported_features |= CoverEntityFeature.SET_POSITION
        self._entry_id = entry_id
        self._where = where
        self._attr_name = name

        self._state: str | None = None
        self._unsub = None

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_cover_{self._where}"

    @property
    def available(self) -> bool:
        return self._state is not None

    @property
    def current_cover_position(self) -> int | None:
        return self._position

    @property
    def is_closed(self) -> bool | None:
        return None if self._position is None else self._position == 0

    @property
    def is_opening(self) -> bool:
        return self._state == "OPENING"

    @property
    def is_closing(self) -> bool:
        return self._state == "CLOSING"

    @property
    def extra_state_attributes(self):
        return {"motion": self._state.lower() if self._state else None}

    async def async_added_to_hass(self) -> None:
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        controller = rt.controller

        @callback
        def _on_state(where: str | None, state: str | None) -> None:
            if where is not None and where != self._where:
                return

            # The dispatcher may still have updates queued from a closed session.
            current = controller.state.get(self._where) if controller.connected else None
            position = controller.positions.get(self._where) if current and self._positioned else None
            if current != self._state or position != self._position:
                self._position = position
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

    async def _command(self, action: str | int) -> None:
        rt: Mhs1Runtime = self.hass.data[DOMAIN][self._entry_id]
        domain = "cover_position" if self._positioned else "cover"
        await rt.async_set_output(self.hass, self._where, action, domain)

    async def async_set_cover_position(self, **kwargs) -> None:
        position = kwargs.get("position")
        if not self._positioned or type(position) is not int or not 0 <= position <= 100:
            raise ValueError("Invalid shutter position")
        await self._command(position)

    async def async_open_cover(self, **kwargs) -> None:
        await self._command("open")

    async def async_close_cover(self, **kwargs) -> None:
        await self._command("close")

    async def async_stop_cover(self, **kwargs) -> None:
        await self._command("stop")
