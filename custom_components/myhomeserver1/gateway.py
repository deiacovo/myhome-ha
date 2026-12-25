"""Connection checks shared by the native configuration flow and MyHome panel."""

from ipaddress import IPv4Address
import re

from .const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_SETUP_PENDING, DOMAIN
from .device_store import entry_lock
from .export_files import DEFAULT_FOLDER, validate_folder
from .mhs1lib.openwebnet import CONN_TYPE_CMD, Mhs1ConnParams, open_authenticated_socket


def _test_gateway(host: str, port: int, password: str) -> None:
    params = Mhs1ConnParams(host, port, password)
    with open_authenticated_socket(params, CONN_TYPE_CMD, timeout_sec=6):
        pass


def _valid_host(host: str) -> bool:
    if re.fullmatch(r"[0-9.]+", host):
        try:
            IPv4Address(host)
        except ValueError:
            return False
        return True
    return len(host) <= 253 and all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in host.rstrip(".").split(".")
    )


async def validate_gateway(hass, entry, values):
    previous = entry.data if entry is not None else {}
    host = values[CONF_HOST].strip()
    port = values[CONF_PORT]
    password = values.get(CONF_PASSWORD)
    if not password and (host, port) == (previous.get(CONF_HOST), previous.get(CONF_PORT)):
        password = previous.get(CONF_PASSWORD)
    if not _valid_host(host):
        return {}, "invalid_host"
    if type(port) is not int or not 1 <= port <= 65535:
        return {}, "invalid_port"
    try:
        folder = validate_folder(values.get("export_folder", previous.get("export_folder", DEFAULT_FOLDER)))
    except ValueError:
        return {}, "invalid_export_folder"
    if not password:
        return {}, "auth_failed"
    try:
        await hass.async_add_executor_job(_test_gateway, host, port, password)
    except PermissionError:
        return {}, "auth_failed"
    except (OSError, RuntimeError, ValueError, IndexError):
        return {}, "cannot_connect"
    return {
        CONF_HOST: host,
        CONF_PORT: port,
        CONF_PASSWORD: password,
        "export_folder": folder,
        **({CONF_SETUP_PENDING: False} if previous.get(CONF_SETUP_PENDING) else {}),
    }, None


def register_gateway_command(hass):
    from homeassistant.components import websocket_api

    @websocket_api.require_admin
    @websocket_api.websocket_command({
        "type": f"{DOMAIN}/gateway",
        "entry_id": str,
        "host": str,
        "port": int,
        "password": str,
        "export_folder": str,
        "save": bool,
    })
    @websocket_api.async_response
    async def gateway_command(hass, connection, msg):
        manager = hass.config_entries
        entry_id = msg["entry_id"]
        entry = manager.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN or entry.disabled_by is not None:
            connection.send_error(msg["id"], "not_found", "Configurazione non disponibile.")
            return

        async with entry_lock(hass, entry_id):
            previous = entry.data
            updates, error = await validate_gateway(hass, entry, msg)
            if error:
                connection.send_error(msg["id"], error, "Verifica i parametri del gateway.")
                return
            if msg["save"]:
                if manager.async_get_entry(entry_id) is not entry or entry.data is not previous:
                    connection.send_error(msg["id"], "conflict", "Configurazione cambiata. Ricarica.")
                    return
                changed = manager.async_update_entry(
                    entry,
                    data={**previous, **updates},
                    title=f"MHS1 {updates[CONF_HOST]}",
                )
                if changed and not await manager.async_reload(entry_id):
                    connection.send_error(msg["id"], "reload_failed", "Dati salvati. Ricaricamento fallito.")
                    return
            connection.send_result(msg["id"], {"saved": msg["save"]})

    websocket_api.async_register_command(hass, gateway_command)
