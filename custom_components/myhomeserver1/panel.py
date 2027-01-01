"""Administrative MyHome panel and its authenticated WebSocket commands."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re

import probatio as vol

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er

from .const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_SETUP_PENDING, DEFAULT_PORT, DOMAIN
from .device_store import async_load_entry_devices, async_save_entry_devices, entry_lock
from .export_files import read_export, write_export
from .mhs1lib.openwebnet import Mhs1ConnParams
from .mhs1lib.probe import probe_devices
from .mhs1lib.devices import devices_to_dicts, normalize_devices

_DATA = f"{DOMAIN}_panel"
_SCANS = f"{DOMAIN}_active_scans"
_ADDRESS = re.compile(r"[0-9]{1,8}(?:#[0-9]{1,8}){0,4}\Z")


class PanelError(ValueError):
    """An expected failure with a stable frontend error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _entry(hass: HomeAssistant, entry_id: str | None, *, allow_pending=False):
    entries = hass.config_entries.async_entries(DOMAIN)
    if entry_id is None:
        entry = next(
            (item for item in entries if item.entry_id in hass.data.get(DOMAIN, {})),
            entries[0] if entries else None,
        )
    else:
        entry = next((item for item in entries if item.entry_id == entry_id), None)
    if entry is None:
        raise PanelError("not_found", "Configurazione MyHome non trovata.")
    if entry.data.get(CONF_SETUP_PENDING) and not allow_pending:
        raise PanelError("setup_pending", "Configura prima il gateway.")
    return entry


def _entities(hass: HomeAssistant, entry_id: str) -> dict:
    registry = er.async_get(hass)
    return {
        entity.unique_id: entity
        for entity in er.async_entries_for_config_entry(registry, entry_id)
        if entity.platform == DOMAIN
    }


def _configured_rows(hass: HomeAssistant, entry_id: str, devices: list) -> list[dict]:
    entities = _entities(hass, entry_id)
    rows = devices_to_dicts(devices)
    for row in rows:
        entity = entities.get(f"{entry_id}_{_platform(row['domain'])}_{row['where']}")
        row["area_id"] = entity.area_id if entity else None
        row["entity_id"] = entity.entity_id if entity else None
    return rows


def _revision(rows: list[dict]) -> str:
    # State and entity IDs can change independently of the editable configuration.
    content = [
        {key: row.get(key) for key in ("where", "domain", "name", "area_id")}
        for row in rows
    ]
    content.sort(key=lambda row: row["where"])
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def async_get_data(hass: HomeAssistant, entry_id: str | None = None) -> dict:
    entry = _entry(hass, entry_id, allow_pending=True)
    pending = bool(entry.data.get(CONF_SETUP_PENDING))
    async with entry_lock(hass, entry.entry_id):
        devices = [] if pending else await async_load_entry_devices(hass, entry)
        rows = _configured_rows(hass, entry.entry_id, devices)
        revision = _revision(rows)
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    controller = runtime.controller if runtime else None
    connected = bool(controller and controller.connected)
    for row in rows:
        state = controller.state.get(row["where"]) if connected else None
        if row["domain"] == "cover_position":
            row["position"] = controller.positions.get(row["where"]) if connected else None
        row["available"] = state in ("ON", "OFF", "OPENING", "CLOSING", "STOPPED")
        row["state"] = state.lower() if row["available"] else "unavailable"
    discovered = []
    discovery = getattr(runtime, "discovery", None)
    if controller:
        configured = {row["where"] for row in rows}
        for item in controller.get_discovered_unknown_devices():
            if item.where not in configured:
                discovered.append({
                    "where": item.where, "who": item.who,
                    "source": item.source,
                    "ignored": bool(discovery and discovery.is_ignored(item.who, item.where)),
                    "last_state": item.last_state, "count": item.count,
                    "first_seen_ts": item.first_seen_ts, "last_seen_ts": item.last_seen_ts,
                })
    groups = runtime.groups.view() if getattr(runtime, "groups", None) else None
    if groups and groups["rows"]:
        entities = _entities(hass, entry.entry_id)
        for group in groups["rows"]:
            entity = entities.get(f"{entry.entry_id}_group_{group['where']}")
            group["entity_id"] = entity.entity_id if entity else None
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "revision": revision,
        "connected": connected,
        "setup_pending": pending,
        "gateway": {
            "host": entry.data.get(CONF_HOST), "port": entry.data.get(CONF_PORT, DEFAULT_PORT),
            "export_folder": entry.data.get("export_folder", DOMAIN),
            "password_configured": bool(entry.data.get(CONF_PASSWORD)),
        },
        "entries": [
            {"entry_id": item.entry_id, "title": item.title,
             "loaded": item.entry_id in hass.data.get(DOMAIN, {})}
            for item in hass.config_entries.async_entries(DOMAIN)
        ],
        "devices": rows,
        "groups": groups,
        "areas": [{"area_id": area.id, "name": area.name} for area in ar.async_get(hass).async_list_areas()],
        "discovered": discovered,
        "discovery_writable": bool(discovery and discovery.available),
        "logging": controller.diagnostics.status() if controller else None,
        "diagnostics": controller.diagnostics.report() if controller else None,
    }


async def async_save_devices(
    hass: HomeAssistant, entry_id: str, revision: str,
    devices: list[dict], confirm_empty: bool = False,
) -> dict:
    entry = _entry(hass, entry_id)
    if not isinstance(devices, list) or len(devices) > 2000:
        raise PanelError("invalid_devices", "Elenco dispositivi non valido.")
    try:
        normalized = normalize_devices(devices)
    except ValueError as err:
        raise PanelError("invalid_devices", str(err)) from err
    if not normalized and not confirm_empty:
        raise PanelError("confirm_empty", "Conferma la rimozione di tutti i dispositivi.")
    areas = {item.id for item in ar.async_get(hass).async_list_areas()}
    for raw, device in zip(devices, normalized, strict=True):
        if not _ADDRESS.fullmatch(device.where) or len(device.name) > 120:
            raise PanelError("invalid_devices", "Indirizzo o nome dispositivo non valido.")
        if "area_id" in raw and raw["area_id"] is not None and (
            not isinstance(raw["area_id"], str) or raw["area_id"] not in areas
        ):
            raise PanelError("invalid_devices", "Area non disponibile. Ricarica la pagina.")

    async with entry_lock(hass, entry.entry_id):
        previous = await async_load_entry_devices(hass, entry)
        if _revision(_configured_rows(hass, entry.entry_id, previous)) != revision:
            raise PanelError("conflict", "La configurazione è cambiata. Ricarica prima di salvare.")
        known = {(d.where, d.domain) for d in previous}
        added = [d.where for d in normalized if (d.where, d.domain) not in known]
        states = await _probe(hass, entry, added, normalized)
        for where in added:
            status = states.get(where, "not_checked")
            if status not in ("on", "off", "verified"):
                raise PanelError("unverified", f"WHERE {where} - {_REASONS.get(status, 'Verifica fallita')}")
        return await _persist(hass, entry, normalized, devices)


def _platform(domain):
    if domain == "cover_position":
        return "cover"
    return "light" if domain == "dimmer" else domain


_REASONS = {
    "verified": "Verificato",
    "on": "Verificato, acceso", "off": "Verificato, spento",
    "nack": "Richiesta rifiutata dal gateway", "timeout": "Tempo di risposta scaduto",
    "offline": "Connessione al gateway non riuscita", "no_state": "Stato non confermato",
    "not_checked": "Verifica interrotta. Riprova.", "invalid": "Indirizzo non valido",
}


async def _probe(hass, entry, addresses, devices):
    if not addresses:
        return {}
    params = Mhs1ConnParams(entry.data[CONF_HOST], entry.data[CONF_PORT], entry.data[CONF_PASSWORD])
    covers = {d.where for d in devices if d.domain in ("cover", "cover_position")}
    positioned = {d.where for d in devices if d.domain == "cover_position"}
    if positioned:
        return await hass.async_add_executor_job(probe_devices, params, addresses, covers, positioned)
    if covers:
        return await hass.async_add_executor_job(probe_devices, params, addresses, covers)
    return await hass.async_add_executor_job(probe_devices, params, addresses)


async def async_import_devices(hass, entry_id, revision, devices, *, commit=False, replace_where=None):
    """Preview or recheck and append only responding devices, under the write lock."""
    entry = _entry(hass, entry_id)
    if not isinstance(devices, list) or len(devices) > 2000:
        raise PanelError("invalid_devices", "Elenco non valido o superiore a 2000 dispositivi.")
    async with entry_lock(hass, entry_id):
        previous = await async_load_entry_devices(hass, entry)
        if _revision(_configured_rows(hass, entry_id, previous)) != revision:
            raise PanelError("conflict", "Configurazione cambiata. Ricarica e ripeti la verifica.")
        known = {d.where for d in previous}
        if not commit and len(devices) == 1:
            known.discard(replace_where)
        areas = {item.id for item in ar.async_get(hass).async_list_areas()}
        addresses = [str(d.get("where", "")).strip() if isinstance(d, dict) else "" for d in devices]
        counts = Counter(addresses)
        results = []
        pending = {}
        for index, (raw, where) in enumerate(zip(devices, addresses, strict=True)):
            row = {"index": index, "where": where[:48], "status": "error"}
            results.append(row)
            try:
                device = normalize_devices([raw])[0]
            except ValueError:
                row["reason"] = "Controlla indirizzo, tipo e nome."
                continue
            area = raw.get("area_id")
            if not _ADDRESS.fullmatch(where) or len(device.name) > 120:
                row["reason"] = "Indirizzo o nome non valido."
            elif where in known:
                row.update(status="skipped", reason="Già configurato. Dati conservati.")
            elif counts[where] > 1:
                row["reason"] = "Indirizzo duplicato nella selezione."
            elif area is not None and (not isinstance(area, str) or area not in areas):
                row["reason"] = "Area assente in Home Assistant."
            else:
                pending[where] = (device, row)
        states = await _probe(hass, entry, list(pending), [pair[0] for pair in pending.values()])
        additions = []
        assignments = []
        for where, (device, row) in pending.items():
            status = states.get(where, "not_checked")
            row.update(status=status, reason=_REASONS.get(status, "Verifica fallita"))
            if status in ("on", "off", "verified"):
                additions.append(device)
                assignments.append(devices[row["index"]])
        if len(previous) + len(additions) > 2000 and replace_where is None:
            raise PanelError("invalid_devices", "Limite di 2000 dispositivi superato.")
        result = {"results": results, "can_save": bool(additions), "saved": False, "reloaded": False}
        if commit and additions:
            result.update(await _persist(hass, entry, previous + additions, assignments))
        return result


async def _persist(hass, entry, normalized, devices):
    try:
        await async_save_entry_devices(hass, entry.entry_id, normalized)
    except Exception as err:
        raise PanelError("save_failed", "Salvataggio non riuscito.") from err
    # HA persists entity areas separately. Apply existing entity assignments
    # before reloading so they survive even if the gateway cannot reconnect.
    pending_areas = _apply_areas(hass, entry.entry_id, devices)
    try:
        reloaded = await hass.config_entries.async_reload(entry.entry_id)
    except Exception:
        reloaded = False
    if reloaded and pending_areas:
        _apply_areas(hass, entry.entry_id, pending_areas)
    rows = _configured_rows(hass, entry.entry_id, normalized)
    return {"saved": True, "reloaded": bool(reloaded), "revision": _revision(rows)}


def _apply_areas(hass: HomeAssistant, entry_id: str, devices: list[dict]) -> list[dict]:
    """Return assignments awaiting entity registration during reload."""
    pending = []
    entities = _entities(hass, entry_id)
    registry = er.async_get(hass)
    for raw in devices:
        if "area_id" not in raw:
            continue
        entity = entities.get(f"{entry_id}_{_platform(str(raw['domain']).strip().lower())}_{str(raw['where']).strip()}")
        if entity is None:
            pending.append(raw)
        elif entity.area_id != raw["area_id"]:
            registry.async_update_entity(entity.entity_id, area_id=raw["area_id"])
    return pending


async def async_set_logging(
    hass: HomeAssistant, entry_id: str, level: str, minutes: int, where: str | None = None,
) -> dict:
    entry = _entry(hass, entry_id)
    async with entry_lock(hass, entry.entry_id):
        runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
        if runtime is None:
            raise PanelError("not_loaded", "Avvia l'integrazione prima di acquisire i log.")
        controller = runtime.controller
        if where is not None and where not in controller.where_to_domain:
            raise PanelError("invalid_devices", "Dispositivo non configurato.")
        try:
            controller.diagnostics.configure(level, minutes, where)
        except ValueError as err:
            raise PanelError("invalid_logging", "Impostazioni diagnostiche non valide.") from err
        return controller.diagnostics.status()


@websocket_api.websocket_command({"type": "myhomeserver1/get", vol.Optional("entry_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get(hass, connection, msg) -> None:
    try:
        result = await async_get_data(hass, msg.get("entry_id"))
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except Exception:
        connection.send_error(msg["id"], "load_failed", "Lettura della configurazione non riuscita.")
    else:
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    "type": "myhomeserver1/diagnostics_live", vol.Required("entry_id"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_diagnostics_live(hass, connection, msg) -> None:
    """Read the current diagnostic snapshot without starting a monitor."""
    try:
        entry = _entry(hass, msg["entry_id"])
        runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
        controller = runtime.controller if runtime else None
        result = {
            "diagnostics": controller.diagnostics.report() if controller else None,
            "connected": bool(controller and controller.connected),
        }
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except Exception:
        connection.send_error(msg["id"], "load_failed", "Lettura della diagnostica non riuscita.")
    else:
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    "type": "myhomeserver1/save", vol.Required("entry_id"): str,
    vol.Required("revision"): str, vol.Required("devices"): list,
    vol.Optional("confirm_empty", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save(hass, connection, msg) -> None:
    try:
        result = await async_save_devices(hass, msg["entry_id"], msg["revision"], msg["devices"], msg.get("confirm_empty", False))
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except Exception:
        connection.send_error(msg["id"], "save_failed", "Salvataggio incompleto. Ricarica per verificare la configurazione.")
    else:
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    "type": "myhomeserver1/log", vol.Required("entry_id"): str,
    vol.Required("level"): vol.In(("normal", "detailed", "protocol")),
    vol.Required("minutes"): vol.In((15, 30, 60)), vol.Optional("where"): vol.Any(str, None),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_log(hass, connection, msg) -> None:
    try:
        result = await async_set_logging(hass, msg["entry_id"], msg["level"], msg["minutes"], msg.get("where"))
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    else:
        connection.send_result(msg["id"], result)


async def _transfer(hass, connection, msg):
    try:
        entry = _entry(hass, msg["entry_id"])
        folder = entry.data.get("export_folder", DOMAIN)
        action = msg["type"].split("/")[-1]
        if action == "read_export":
            devices = await hass.async_add_executor_job(
                read_export, hass.config.config_dir, folder, msg["filename"]
            )
            result = {"devices": devices}
        elif action == "export":
            data = await async_get_data(hass, entry.entry_id)
            if data["revision"] != msg["revision"]:
                raise PanelError("conflict", "Configurazione cambiata. Ricarica prima di esportare.")
            rows = [{k: d[k] for k in ("where", "domain", "name", "area_id")} for d in data["devices"]]
            path = await hass.async_add_executor_job(write_export, hass.config.config_dir, folder, rows)
            result = {"path": path}
        else:
            result = await async_import_devices(
                hass, entry.entry_id, msg["revision"], msg["devices"],
                commit=action == "import", replace_where=msg.get("replace_where"),
            )
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except Exception:
        connection.send_error(msg["id"], "transfer_failed", "Operazione fallita. Controlla file, cartella e connessione.")
    else:
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    "type": "myhomeserver1/preview", vol.Required("entry_id"): str,
    vol.Required("revision"): str, vol.Required("devices"): list, vol.Optional("replace_where"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_preview(hass, connection, msg):
    await _transfer(hass, connection, msg)


@websocket_api.websocket_command({
    "type": "myhomeserver1/import", vol.Required("entry_id"): str,
    vol.Required("revision"): str, vol.Required("devices"): list,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_import(hass, connection, msg):
    await _transfer(hass, connection, msg)


@websocket_api.websocket_command({
    "type": "myhomeserver1/export", vol.Required("entry_id"): str,
    vol.Required("revision"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_export(hass, connection, msg):
    await _transfer(hass, connection, msg)


@websocket_api.websocket_command({
    "type": "myhomeserver1/read_export", vol.Required("entry_id"): str,
    vol.Required("filename"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_read_export(hass, connection, msg):
    await _transfer(hass, connection, msg)


@websocket_api.websocket_command({
    "type": "myhomeserver1/discovery_ignore", vol.Required("entry_id"): str,
    vol.Required("who"): str, vol.Required("where"): str, vol.Required("ignored"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_discovery_ignore(hass, connection, msg):
    """Change only the visibility of an observed, unconfigured device."""
    try:
        entry = _entry(hass, msg["entry_id"])
        who, where = msg["who"], msg["where"]
        async with entry_lock(hass, entry.entry_id):
            runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
            if runtime is None:
                raise PanelError("not_loaded", "Integrazione non attiva.")
            if not any(item.who == who and item.where == where
                       for item in runtime.controller.get_discovered_unknown_devices()):
                raise PanelError("unknown_candidate", "Indirizzo non presente tra gli scoperti. Aggiorna.")
            devices = await async_load_entry_devices(hass, entry)
            if any(device.where == where for device in devices):
                raise PanelError("conflict", "Dispositivo già configurato. Aggiorna.")
            await runtime.discovery.async_set_ignored(who, where, msg["ignored"])
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except Exception:
        connection.send_error(msg["id"], "discovery_failed", "Impossibile salvare la scelta. Riprova.")
    else:
        connection.send_result(msg["id"], {"ignored": msg["ignored"]})


def _loaded_runtime(hass, entry_id):
    entry = _entry(hass, entry_id)
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if runtime is None:
        raise PanelError("not_loaded", "Integrazione non attiva.")
    return runtime


@websocket_api.websocket_command({"type": "myhomeserver1/scan", vol.Required("entry_id"): str, vol.Required("scan_id"): int})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_scan(hass, connection, msg):
    from homeassistant.exceptions import HomeAssistantError

    try:
        runtime = _loaded_runtime(hass, msg["entry_id"])
        # Keep the slot even across a reload while the old socket is closing.
        scans = hass.data.setdefault(_SCANS, {})
        key = msg["entry_id"]
        if key in scans:
            raise PanelError("scan_busy", "Ricerca già in corso su questo gateway.")
        slot = (runtime, connection, msg["scan_id"])
        scans[key] = slot

        def release(_job=None):
            if scans.get(key) is slot:
                scans.pop(key)

        try:
            result = await runtime.async_scan(hass)
        finally:
            job = runtime.scan_job
            if job is not None and not job.done():
                job.add_done_callback(release)
            else:
                release()
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "scan_unavailable", str(err))
    except Exception:
        connection.send_error(msg["id"], "scan_failed", "Ricerca interrotta. Aggiorna e riprova.")
    else:
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({"type": "myhomeserver1/scan_cancel", vol.Required("entry_id"): str, vol.Required("scan_id"): int})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_scan_cancel(hass, connection, msg):
    try:
        runtime = _loaded_runtime(hass, msg["entry_id"])
        slot = hass.data.get(_SCANS, {}).get(msg["entry_id"])
        cancel = None
        if slot and slot[0] is runtime and slot[1] is connection and slot[2] == msg["scan_id"]:
            cancel = runtime.scan_cancel
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    if cancel is not None:
        cancel.set()
    connection.send_result(msg["id"], {"requested": cancel is not None})


@websocket_api.websocket_command({
    "type": "myhomeserver1/monitor",
    vol.Required("entry_id"): str,
    vol.Required("action"): vol.In(("start", "poll", "stop", "clear")),
    vol.Optional("session_id", default=""): str,
    vol.Optional("minutes", default=15): vol.In((15, 30, 60)),
    vol.Optional("after", default=0): int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_monitor(hass, connection, msg):
    """Serve only this admin connection's temporary passive capture."""
    try:
        runtime = _loaded_runtime(hass, msg["entry_id"])
        diagnostics = runtime.controller.diagnostics
        action = msg["action"]
        owner = id(connection)
        session_id = msg.get("session_id", "")
        after = msg.get("after", 0)
        if type(after) is not int or after < 0 or len(session_id) > 64:
            raise PanelError("invalid_monitor", "Parametri del monitor non validi.")
        if action == "start":
            result = diagnostics.monitor_start(msg.get("minutes", 15), owner=owner)
        elif action == "clear":
            diagnostics.monitor_clear(session_id, owner=owner)
            result = {"cleared": True}
        else:
            result = diagnostics.monitor_poll(
                session_id, after=after, stop=action == "stop", owner=owner
            )
        result["diagnostics"] = diagnostics.report()
    except PanelError as err:
        connection.send_error(msg["id"], err.code, str(err))
    except (ValueError, KeyError):
        message = ("Impossibile avviare il monitor. Controlla la durata o chiudi altre sessioni."
                   if msg["action"] == "start" else "Sessione non disponibile. Riavvia il monitor.")
        connection.send_error(msg["id"], "monitor_unavailable", message)
    else:
        connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    "type": "myhomeserver1/groups", vol.Required("entry_id"): str,
    vol.Required("action"): str, vol.Required("revision"): str,
    vol.Optional("payload"): vol.Any(str, dict),
    vol.Optional("include_areas"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_groups(hass, connection, msg):
    key = msg["entry_id"]
    try:
        async with entry_lock(hass, key):
            runtime = _loaded_runtime(hass, key)
            manager = runtime.groups
            areas = {a.id for a in ar.async_get(hass).async_list_areas()}
            action, payload = msg["action"], msg.get("payload")
            include_areas = msg.get("include_areas", False)
            if action in ("export", "read"):
                from functools import partial
                from .export_files import write_groups
                from .groups import FORMAT
                folder = _entry(hass, key).data.get("export_folder", DOMAIN)
                if not manager.available or manager.revision != msg["revision"]:
                    raise ValueError("conflict")
                if action == "export":
                    doc = dict(format=FORMAT, version=1, groups=[r for w,r in manager.configured.items()
                               if include_areas or w.startswith("#")])
                    path = await hass.async_add_executor_job(write_groups, hass.config.config_dir, folder, doc)
                    connection.send_result(msg["id"], {"path": path})
                    return
                payload = await hass.async_add_executor_job(
                    partial(read_export, hass.config.config_dir, folder, payload, groups=True)
                )
                action = "import"
            if action == "import" and len(json.dumps(payload, ensure_ascii=False).encode()) > 2097152:
                raise ValueError("invalid_groups")
            if not include_areas:
                if action == "import" and isinstance(payload, dict) and isinstance(payload.get("groups"), list):
                    payload = {**payload, "groups": [r for r in payload["groups"]
                               if not isinstance(r, dict) or not isinstance(r.get("where"), str)
                               or r["where"].startswith("#") or r["where"] not in ("0", "00", "100", *map(str, range(1,10)))]}
                if action in ("ignore", "restore", "delete", "edit", "add", "refresh"):
                    w = payload.get("where") if isinstance(payload, dict) else payload
                    if not isinstance(w, str) or not w.startswith("#"):
                        raise ValueError("invalid_scope")
            result = await manager.handle(action, payload, msg["revision"], areas, runtime.scan_cancel is not None,
                                          include_areas=include_areas)
            if result.get("reload"):
                if not await hass.config_entries.async_reload(key):
                    raise ValueError("reload_failed")
                _apply_areas(hass, key, [dict(domain="group", where=w, area_id=row["area_id"])
                                        for w, row in manager.configured.items() if w in result["assign"]])
    except ValueError as err:
        connection.send_error(msg["id"], "group_error", str(err))
    except Exception:
        connection.send_error(msg["id"], "group_error", "failed")
    else:
        connection.send_result(msg["id"], result)


async def async_register_panel(hass: HomeAssistant) -> None:
    """Register the admin sidebar panel once per HA process."""
    if hass.data.get(_DATA):
        return
    await hass.http.async_register_static_paths([
        StaticPathConfig("/myhomeserver1_panel", str(Path(__file__).parent / "frontend"), False)
    ])
    await panel_custom.async_register_panel(
        hass, frontend_url_path="myhomeserver1", webcomponent_name="myhomeserver1-panel",
        sidebar_title="MyHome", sidebar_icon="mdi:home-automation",
        module_url="/myhomeserver1_panel/entry.js?v=1.0.0", require_admin=True,
        config_panel_domain=DOMAIN,
    )
    for handler in (ws_get, ws_save, ws_log, ws_preview, ws_import, ws_export, ws_read_export,
                    ws_discovery_ignore, ws_scan, ws_scan_cancel, ws_monitor, ws_diagnostics_live, ws_groups):
        websocket_api.async_register_command(hass, handler)
    from .gateway_discovery import register_discovery_command
    register_discovery_command(hass)
    hass.data[_DATA] = True
