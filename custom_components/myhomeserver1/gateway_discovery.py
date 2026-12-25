"""Bounded, opt-in gateway discovery; never sends BUS commands or passwords."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv4Address, IPv4Network, ip_interface
import socket
import time
from urllib.parse import urlparse

from .const import CONF_HOST, DEFAULT_PORT, DOMAIN

_PRIVATE = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_MAX_HOSTS = 254


def _local(address):
    return any(address in network for network in _PRIVATE)


def scan_targets(adapters):
    """Use enabled HA interfaces only; refuse broad scans, exclude HA itself."""
    targets, own = set(), set()
    for adapter in adapters:
        if not adapter.get("enabled"):
            continue
        for info in adapter.get("ipv4", []):
            try:
                interface = ip_interface(f"{info['address']}/{info['network_prefix']}")
                if not isinstance(interface.ip, IPv4Address) or not _local(interface.ip):
                    continue
                own.add(interface.ip)
                # Large subnets are deliberately left to SSDP/manual configuration.
                if interface.network.num_addresses <= 256:
                    targets.update(host for host in interface.network.hosts() if _local(host))
            except (KeyError, ValueError):
                continue
    return [str(ip) for ip in sorted(targets - own)[:_MAX_HOSTS]]


def probe_gateway(host):
    """Check the OpenWebNet greeting only; no session request or authentication."""
    try:
        with socket.create_connection((host, DEFAULT_PORT), timeout=0.8) as sock:
            deadline = time.monotonic() + 0.8
            buffer = b""
            while len(buffer) < 6:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                sock.settimeout(remaining)
                fragment = sock.recv(6 - len(buffer))
                if not fragment:
                    return False
                buffer += fragment
            return buffer == b"*#*1##"
    except OSError:
        return False


def scan_openwebnet(targets):
    with ThreadPoolExecutor(max_workers=16, thread_name_prefix="myhome-discovery") as executor:
        return [host for host, found in zip(targets, executor.map(probe_gateway, targets)) if found]


def ssdp_candidate(info):
    upnp = info.upnp or {}
    # Match the vendor and UDN model field used by openHAB BusGatewayUpnpDiscovery.
    vendor = str(upnp.get("manufacturer", "")).strip().lower()
    fields = str(upnp.get("UDN", "")).lower().split("-")
    if "bticino" not in vendor or len(fields) < 4 or fields[1] != "myhomeserver1":
        return None
    try:
        host = IPv4Address(urlparse(info.ssdp_location or "").hostname or "")
    except ValueError:
        return None
    if not _local(host):
        return None
    return {"host": str(host), "port": DEFAULT_PORT, "name": "BTicino MyHomeServer1", "source": "ssdp"}


async def discover(hass, active):
    from homeassistant.components import network, ssdp

    candidates = {}
    try:
        for info in await ssdp.async_get_discovery_info_by_st(hass, "upnp:rootdevice"):
            candidate = ssdp_candidate(info)
            if candidate:
                candidates[candidate["host"]] = candidate
    except (OSError, RuntimeError):
        pass
    scanned = 0
    if active:
        targets = scan_targets(await network.async_get_adapters(hass))
        targets = [host for host in targets if host not in candidates]
        scanned = len(targets)
        for host in await hass.async_add_executor_job(scan_openwebnet, targets):
            candidates[host] = {"host": host, "port": DEFAULT_PORT, "name": "Possibile gateway OpenWebNet", "source": "openwebnet"}
    return {"candidates": list(candidates.values()), "scanned": scanned}


def register_discovery_command(hass):
    from homeassistant.components import websocket_api

    lock = asyncio.Lock()

    @websocket_api.websocket_command({"type": f"{DOMAIN}/gateway_discovery", "entry_id": str, "active": bool})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def gateway_discovery(hass, connection, msg):
        entry = hass.config_entries.async_get_entry(msg["entry_id"])
        if entry is None or entry.domain != DOMAIN or entry.disabled_by is not None:
            connection.send_error(msg["id"], "not_found", "Configurazione non disponibile.")
            return
        if lock.locked():
            connection.send_error(msg["id"], "busy", "Ricerca gateway già in corso.")
            return
        async with lock:
            try:
                result = await discover(hass, msg["active"])
            except Exception:
                connection.send_error(msg["id"], "discovery_failed", "Ricerca gateway non riuscita.")
                return
        connection.send_result(msg["id"], result)

    websocket_api.async_register_command(hass, gateway_discovery)
