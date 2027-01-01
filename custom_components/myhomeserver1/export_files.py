"""Bounded JSON exports confined to the Home Assistant export directory."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4


MAX_EXPORT_BYTES = 2 * 1024 * 1024
DEFAULT_FOLDER = "myhomeserver1"
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}\.json\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}


def validate_folder(folder: str = DEFAULT_FOLDER) -> str:
    """Return a relative export folder, accepting an empty value as default."""
    if not isinstance(folder, str):
        raise ValueError("Invalid export folder")
    folder = folder.strip() or DEFAULT_FOLDER
    components = folder.split("/")
    if len(folder) > 255 or len(components) > 8:
        raise ValueError("Export folder is too long")
    for component in components:
        if not _COMPONENT.fullmatch(component) or component.upper() in _RESERVED:
            raise ValueError("Use relative folder names containing letters, digits, _ or -")
    return folder


def _reject_link(path: Path) -> None:
    details = path.lstat()
    if stat.S_ISLNK(details.st_mode) or getattr(details, "st_file_attributes", 0) & 0x400:
        raise ValueError("Links are not permitted in the export path")


@contextmanager
def _directory(config_dir: str, folder: str, *, create: bool):
    """Keep a directory handle on POSIX to prevent ancestor replacement races."""
    config = Path(config_dir).resolve(strict=True)
    if not config.is_dir():
        raise ValueError("Invalid Home Assistant configuration directory")
    parts = ("myhome_exports", *validate_folder(folder).split("/"))
    path = config.joinpath(*parts)
    descriptor = None
    if os.name == "posix":
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptor = os.open(config, flags)
        try:
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                next_descriptor = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = next_descriptor
            yield path, descriptor
        finally:
            os.close(descriptor)
    else:
        # Windows development hosts require explicit junction/reparse checks.
        current = config
        for part in parts:
            current = current / part
            if create:
                current.mkdir(exist_ok=True)
            _reject_link(current)
            if not current.is_dir() or not current.resolve().is_relative_to(config):
                raise ValueError("Invalid export directory")
        yield path, None


def write_export(config_dir: str, folder: str, devices: list[dict]) -> str:
    """Create an exclusive timestamped JSON file and return its absolute path."""
    if not isinstance(devices, list) or not all(isinstance(item, dict) for item in devices):
        raise ValueError("The export must contain a list of device objects")
    return _write(config_dir, folder, devices, "devices")


def write_groups(config_dir, folder, document):
    return _write(config_dir, folder, document, "groups")


def _write(config_dir, folder, devices, prefix):
    payload = (json.dumps(devices, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(payload) > MAX_EXPORT_BYTES:
        raise ValueError("Export exceeds 2 MiB")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    filename = f"{prefix}-{timestamp}-{uuid4().hex[:12]}.json"
    with _directory(config_dir, folder, create=True) as (directory, descriptor):
        target = filename if descriptor is not None else directory / filename
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600, dir_fd=descriptor)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            os.unlink(target, dir_fd=descriptor)
            raise
        return str(directory / filename)


def read_export(config_dir: str, folder: str, filename: str, *, groups=False) -> list | dict:
    """Read one JSON file from the selected export folder, up to 2 MiB."""
    if not isinstance(filename, str) or not _FILENAME.fullmatch(filename) or ".." in filename:
        raise ValueError("Choose a JSON filename from the export directory")
    if filename.split(".", 1)[0].upper() in _RESERVED:
        raise ValueError("Invalid JSON filename")
    with _directory(config_dir, folder, create=False) as (directory, descriptor):
        target = filename if descriptor is not None else directory / filename
        if descriptor is None:
            _reject_link(target)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(target, flags, dir_fd=descriptor)
        with os.fdopen(fd, "rb") as stream:
            details = os.fstat(stream.fileno())
            if not stat.S_ISREG(details.st_mode) or details.st_size > MAX_EXPORT_BYTES:
                raise ValueError("Choose a regular JSON file up to 2 MiB")
            payload = stream.read(MAX_EXPORT_BYTES + 1)
    if len(payload) > MAX_EXPORT_BYTES:
        raise ValueError("Import exceeds 2 MiB")
    devices = json.loads(payload.decode("utf-8-sig"))
    if groups and isinstance(devices, dict):
        return devices
    if not isinstance(devices, list) or groups:
        raise ValueError("The JSON file must contain a list of devices")
    return devices
