"""Bounded, opt-in gateway discovery; never sends BUS commands or passwords."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv4Address, IPv4Network, ip_interface
import logging
import re
import socket
import time
from urllib.parse import urlparse

from .const import CONF_HOST, DEFAULT_PORT, DOMAIN

_PRIVATE = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_MAX_HOSTS = 254
_SERVICE = "_netcom._tcp.local."
_LOGGER = logging.getLogger(__name__)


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


def mdns_candidates(info):
    """The advertised NetCom port is independent of the OpenWebNet port."""
    from zeroconf import IPVersion

    if not _is_gateway(info.name):
        return []
    results = []
    for address in info.parsed_addresses(IPVersion.V4Only):
        try:
            host = IPv4Address(address)
        except ValueError:
            continue
        if _local(host):
            results.append({"host": str(host), "port": DEFAULT_PORT,
                            "name": "BTicino MyHomeServer1", "source": "mdns"})
    return results[:_MAX_HOSTS]


def _is_gateway(name):
    name = name.casefold()
    return name.endswith("." + _SERVICE) and re.search(
        r"(?<![^\W_])myhomeserver1(?![^\W_])", name
    ) is not None


async def discover_mdns(hass):
    """Browse for a bounded interval using HA's shared Zeroconf instance."""
    from homeassistant.components import zeroconf
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

    zc = (await zeroconf.async_get_async_instance(hass)).zeroconf
    names = set()

    def on_change(zeroconf, service_type, name, state_change):
        if state_change == ServiceStateChange.Removed:
            names.discard(name)
        elif _is_gateway(name) and len(names) < _MAX_HOSTS:
            names.add(name)

    browser = AsyncServiceBrowser(zc, _SERVICE, handlers=[on_change])
    try:
        await asyncio.sleep(1.5)
    finally:
        await browser.async_cancel()

    async def resolve(name):
        info = AsyncServiceInfo(_SERVICE, name)
        if await info.async_request(zc, 1000):
            return mdns_candidates(info)
        return []

    groups = await asyncio.gather(*(resolve(name) for name in sorted(names)), return_exceptions=True)
    return [candidate for group in groups if isinstance(group, list) for candidate in group]


async def discover(hass, active, full=False):
    from homeassistant.components import network, ssdp

    candidates = {}
    probed = []
    try:
        for item in await discover_mdns(hass):
            candidates[item["host"]] = item
            if len(candidates) == _MAX_HOSTS:
                break
    except Exception:
        _LOGGER.debug("mDNS discovery unavailable", exc_info=True)
    if active and candidates:
        probed = list(candidates)
        verified = await hass.async_add_executor_job(scan_openwebnet, probed)
        candidates = {host: candidates[host] for host in verified}
    found_mdns = bool(candidates)
    try:
        for info in await ssdp.async_get_discovery_info_by_st(hass, "upnp:rootdevice"):
            candidate = ssdp_candidate(info)
            if candidate:
                candidates.setdefault(candidate["host"], candidate)
    except (OSError, RuntimeError):
        pass
    scanned = 0
    if active and (full or not found_mdns):
        targets = scan_targets(await network.async_get_adapters(hass))
        targets = [host for host in targets if host not in candidates and host not in probed]
        scanned = len(targets)
        for host in await hass.async_add_executor_job(scan_openwebnet, targets):
            candidates[host] = {"host": host, "port": DEFAULT_PORT, "name": "Possibile gateway OpenWebNet", "source": "openwebnet"}
    return {"candidates": list(candidates.values()), "scanned": scanned}


def register_discovery_command(hass):
    import voluptuous as vol
    from homeassistant.components import websocket_api

    lock = asyncio.Lock()

    @websocket_api.websocket_command({"type": f"{DOMAIN}/gateway_discovery", "entry_id": str,
                                      "active": bool, vol.Optional("full"): bool})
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
                result = await discover(hass, msg["active"], msg.get("full", False))
            except Exception:
                connection.send_error(msg["id"], "discovery_failed", "Ricerca gateway non riuscita.")
                return
        connection.send_result(msg["id"], result)

    websocket_api.async_register_command(hass, gateway_discovery)
