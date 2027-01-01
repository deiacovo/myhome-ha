from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple


@dataclass(frozen=True)
class DeviceDef:
    domain: str
    name: str
    where: str


def normalize_devices(data: Any) -> List[DeviceDef]:
    """Normalize a generic devices payload into DeviceDef entries."""
    if not isinstance(data, list):
        raise ValueError("devices payload must be a list")

    out: List[DeviceDef] = []
    seen: set[str] = set()
    for index, d in enumerate(data, start=1):
        if not isinstance(d, dict):
            raise ValueError(f"Device {index} must be an object")

        address = d.get("where")
        if type(address) not in (str, int) or not str(address).strip():
            raise ValueError(f"Invalid WHERE at device {index}")
        where = str(address).strip()
        if where in seen:
            raise ValueError(f"Duplicate WHERE at device {index}")
        seen.add(where)

        domain = str(d.get("domain", "")).strip().lower()
        if domain not in ("light", "switch", "dimmer", "cover", "cover_position"):
            raise ValueError(f"Unsupported domain at device {index}")
        if domain in ("cover", "cover_position") and not re.fullmatch(r"(?:[1-9][1-9]|[0-9]{2}(?:0[1-9]|1[0-5]))", where):
            raise ValueError("Cover requires an individual point address")
        name = d.get("name", "")
        if not isinstance(name, str):
            raise ValueError(f"Invalid name at device {index}")
        out.append(DeviceDef(domain=domain, name=name.strip(), where=where))

    return out


def devices_to_dicts(devs: List[DeviceDef]) -> List[Dict[str, str]]:
    """Convert DeviceDef entries to plain dicts for storage."""
    out: List[Dict[str, str]] = []
    for d in devs:
        out.append(
            {
                "domain": d.domain,
                "name": d.name,
                "where": d.where,
            }
        )
    return out


def load_devices(devices_path: str | Path) -> List[DeviceDef]:
    """
    Load devices from devices.json.

    NOTE: This is a blocking filesystem read.
    In Home Assistant we ensure this is called from an executor thread
    by instantiating Mhs1Controller in async_add_executor_job (see coordinator.py).
    """
    p = Path(devices_path)
    raw = p.read_text(encoding="utf-8")
    data = json.loads(raw)
    return normalize_devices(data)


def build_index(devs: List[DeviceDef]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Build lookup tables: where -> domain / name."""
    where_to_domain: Dict[str, str] = {}
    where_to_name: Dict[str, str] = {}

    for d in devs:
        if d.where in where_to_domain:
            continue
        where_to_domain[d.where] = d.domain
        where_to_name[d.where] = d.name

    return where_to_domain, where_to_name


def slugify(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^a-z0-9_]+", "", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "entity"
