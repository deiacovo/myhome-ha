from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from threading import Event
import time
from typing import TYPE_CHECKING, Callable

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN
if TYPE_CHECKING:
    from .discovery_store import DiscoveryStore
    from .groups import Groups
from .mhs1lib.devices import DeviceDef
from .mhs1lib.controller import CommandError, Mhs1Controller, ControllerConfig
from .mhs1lib.openwebnet import Mhs1ConnParams

_LOGGER = logging.getLogger(__name__)


def state_signal(entry_id: str) -> str:
    return f"{DOMAIN}_state_{entry_id}"


COMMAND_ERRORS = {
    "nack": "Il gateway ha rifiutato il comando.",
    "timeout": "Tempo di risposta scaduto. Verifica lo stato del dispositivo.",
    "uncertain": "Comando senza conferma. Verifica lo stato del dispositivo prima di riprovare.",
    "disconnected": "Connessione interrotta. Verifica lo stato del dispositivo.",
    "offline": "Gateway non disponibile. Comando non inviato.",
    "expired": "Comando scaduto prima dell'invio.",
    "queue_full": "Coda piena. Comando non inviato.",
}


@dataclass
class Mhs1Runtime:
    controller: Mhs1Controller
    discovery: DiscoveryStore | None = None
    groups: Groups | None = None
    stop_unsub: Callable[[], None] | None = None
    stopped: bool = False
    stop_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    scan_cancel: Event | None = field(default=None, repr=False)
    scan_job: asyncio.Future | None = field(default=None, repr=False)

    async def async_scan(self, hass: HomeAssistant) -> dict:
        """One read-only search per entry. No writes to the configured device list."""
        from .mhs1lib.scan import scan_lighting

        if self.stopped or self.stop_lock.locked() or not self.controller.connected:
            raise HomeAssistantError("Gateway non connesso.")
        if self.scan_cancel is not None or (self.groups and (self.groups.job or self.groups.lock.locked())):
            raise HomeAssistantError("Ricerca già in corso su questo gateway.")
        cancel = Event()
        # A general status request can also produce EVT frames before CMD
        # completes. Count new addresses relative to the start of the search.
        before = {item.where for item in self.controller.get_discovered_unknown_devices()}
        started = time.time()
        self.scan_cancel = cancel
        try:
            job = hass.async_add_executor_job(scan_lighting, self.controller.params, cancel)
            self.scan_job = job
            try:
                status, states = await asyncio.shield(job)
            except asyncio.CancelledError:
                cancel.set()
                raise
            if self.stopped or self.stop_lock.locked():
                raise HomeAssistantError("Gateway in fase di riavvio.")
            if cancel.is_set():
                status = "cancelled"
            configured = self.controller.configured_where
            unknown = {w: state for w, state in states.items() if w not in configured}
            ignored = sum(self.discovery.is_ignored("1", w) for w in unknown) if self.discovery else 0
            self.controller.record_scan(unknown, started)
            observed = {item.where for item in self.controller.get_discovered_unknown_devices()}
            added = len((unknown.keys() & observed) - before)
            if status == "complete" and unknown.keys() - observed:
                status = "incomplete"
            _LOGGER.info("MHS1 discovery status=%s responses=%d added=%d", status, len(states), added)
            return {
                "status": status, "responded": len(states), "added": added,
                "configured": len(states) - len(unknown), "ignored": ignored,
            }
        finally:
            # A cancelled WebSocket task must not allow a second simultaneous socket.
            if self.scan_job is not None and not self.scan_job.done():
                self.scan_job.add_done_callback(self._scan_finished)
            else:
                self._scan_finished(self.scan_job)

    def _scan_finished(self, job):
        if self.scan_job is job:
            self.scan_job = None
            self.scan_cancel = None

    async def async_set_output(
        self, hass: HomeAssistant, where: str, on: bool | int | str, domain: str
    ) -> None:
        if domain == "group":
            if not self.groups or where not in self.groups.configured:
                raise HomeAssistantError("Unknown group")
            command = self.controller.set_group_confirmed
        elif domain == "light":
            command = self.controller.set_light_confirmed
        elif domain == "cover_position":
            command = self.controller.set_positioned_cover_confirmed
        elif domain == "cover":
            command = self.controller.set_cover_confirmed
        elif domain == "dimmer":
            command = self.controller.set_dimmer_confirmed
        elif domain == "switch":
            command = self.controller.set_switch_confirmed
        else:
            raise ValueError(f"Unsupported output domain: {domain}")

        try:
            await hass.async_add_executor_job(command, where, on)
        except CommandError as err:
            message = COMMAND_ERRORS.get(err.status, "Esito del comando sconosciuto.")
            raise HomeAssistantError(f"MHS1 ({where}) — {message}") from err


def _create_controller_sync(
    host: str,
    port: int,
    password: str,
    devices: list[DeviceDef],
) -> Mhs1Controller:
    """
    Runs in executor thread.
    We keep controller startup in executor to isolate any potential blocking setup.
    """
    params = Mhs1ConnParams(host=host, port=port, password=password)
    cfg = ControllerConfig(
        devices=devices,

        # conservativo
        keepalive_interval_sec=20,
        keepalive_on_evt=False,

        initial_sync_enable=True,
        initial_sync_delay_sec=1.0,
        initial_sync_only_on_connect=True,

        ow_watchdog_enable=False,
    )
    return Mhs1Controller(params, cfg)


async def async_create_runtime(
    hass: HomeAssistant,
    *,
    entry_id: str,
    host: str,
    port: int,
    password: str,
    devices: list[DeviceDef],
) -> Mhs1Runtime:
    # 1) crea controller in executor (evita "blocking call to open")
    ctl: Mhs1Controller = await hass.async_add_executor_job(
        _create_controller_sync, host, port, password, devices
    )

    # 2) callback thread -> HA loop
    loop = asyncio.get_running_loop()

    def on_state(where: str, state: str) -> None:
        loop.call_soon_threadsafe(async_dispatcher_send, hass, state_signal(entry_id), where, state)

    def on_connection(connected: bool) -> None:
        if not connected:
            loop.call_soon_threadsafe(async_dispatcher_send, hass, state_signal(entry_id), None, None)

    ctl.add_connection_callback(on_connection)
    ctl.add_state_callback(on_state)

    from .discovery_store import DiscoveryStore

    discovery = DiscoveryStore(hass, entry_id, ctl)
    await discovery.async_load()

    from homeassistant.helpers.storage import Store
    from .groups import Groups

    groups = Groups(hass, ctl, Store(hass, 1, f"{DOMAIN}_groups_{entry_id}"))
    await groups.load()
    ctl.scope_callback = lambda w: loop.call_soon_threadsafe(groups.observe, w)

    def on_discovery() -> None:
        loop.call_soon_threadsafe(discovery.changed)

    ctl.add_discovery_callback(on_discovery)

    # 3) start in executor (sockets/threads)
    await hass.async_add_executor_job(ctl.start)

    _LOGGER.info("MHS1 runtime started (host=%s port=%s devices=%d)", host, port, len(devices))
    runtime = Mhs1Runtime(controller=ctl, discovery=discovery, groups=groups)

    async def on_shutdown(event) -> None:
        runtime.stop_unsub = None
        await async_stop_runtime(hass, runtime)

    from homeassistant.const import EVENT_HOMEASSISTANT_STOP

    runtime.stop_unsub = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_shutdown)
    return runtime


async def async_stop_runtime(hass: HomeAssistant, rt: Mhs1Runtime) -> None:
    async with rt.stop_lock:
        if rt.stopped:
            return
        if rt.scan_cancel is not None:
            rt.scan_cancel.set()
            if rt.scan_job is not None:
                await asyncio.wait({rt.scan_job}, timeout=2)
        if rt.stop_unsub is not None:
            rt.stop_unsub()
            rt.stop_unsub = None
        await hass.async_add_executor_job(rt.controller.stop)
        if rt.groups is not None:
            try:
                await rt.groups.close()
            except Exception:
                _LOGGER.exception("Failed to persist group observations on shutdown")
        if rt.discovery is not None:
            await rt.discovery.async_close()
        rt.stopped = True
        _LOGGER.info("MHS1 runtime stopped")
