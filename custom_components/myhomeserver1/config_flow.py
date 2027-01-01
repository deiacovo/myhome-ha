from __future__ import annotations

import json
import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SETUP_PENDING,
    DEFAULT_PORT,
    DOMAIN,
)
from .device_store import (
    entry_lock,
    async_load_entry_devices,
    async_save_entry_devices,
)
from .gateway import validate_gateway
from .export_files import DEFAULT_FOLDER
from .mhs1lib.openwebnet import Mhs1ConnParams
from .mhs1lib.probe import probe_devices
from .mhs1lib.devices import DeviceDef, normalize_devices

_LOGGER = logging.getLogger(__name__)

CONF_ACTION = "action"
CONF_WHERE = "where"
CONF_DOMAIN = "domain"
CONF_NAME = "name"
CONF_DISCOVERED = "discovered"
CONF_JSON_PAYLOAD = "json_payload"

ACTION_DIAGNOSTICS = "diagnostics"
LOG_LEVELS = {"normal": "Normale", "detailed": "Dettagliato", "protocol": "Protocollo"}
ACTION_ADD = "add"
ACTION_ADD_DISCOVERED = "add_discovered"
ACTION_EDIT = "edit"
ACTION_DELETE = "delete"
ACTION_REIMPORT = "reimport"
ACTION_IMPORT_JSON = "import_json"
ACTION_EXPORT = "export"
ACTION_SAVE = "save"
ACTION_CLOSE = "close"

SUPPORTED_DEVICE_DOMAINS = ("light", "switch", "dimmer", "cover", "cover_position")

DOMAIN_OPTIONS = {
    "light": "Luce (light)",
    "cover": "Tapparella (cover)",
    "cover_position": "Tapparella evoluta (%)",
    "dimmer": "Dimmer (20–100%)",
    "switch": "Interruttore (switch)",
}

ACTION_OPTIONS = {
    ACTION_ADD: "Aggiungi manualmente",
    ACTION_ADD_DISCOVERED: "Aggiungi da scoperti",
    ACTION_EDIT: "Modifica dispositivo",
    ACTION_DELETE: "Elimina dispositivo",
    ACTION_DIAGNOSTICS: "Diagnostica e log temporanei",
    ACTION_SAVE: "Salva e ricarica integrazione",
    ACTION_CLOSE: "Chiudi senza salvare",
}


class Mhs1ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return Mhs1OptionsFlow(config_entry)

    async def async_step_user(self, user_input=None) -> FlowResult:
        errors = {}

        if user_input == {}:
            return self.async_create_entry(title="MyHome - Da configurare", data={CONF_SETUP_PENDING: True})
        if user_input is not None:
            # Keep the explicit connection path available for existing API clients.
            updates, error = await validate_gateway(self.hass, None, user_input)
            if error is None:
                return self.async_create_entry(
                    title=f"MHS1 {updates[CONF_HOST]}", data=updates
                )
            errors["base"] = error

        schema = vol.Schema({})

        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


    async def async_step_reconfigure(self, user_input=None) -> FlowResult:
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            async with entry_lock(self.hass, entry.entry_id):
                updates, error = await validate_gateway(self.hass, entry, user_input)
                if error is None:
                    return self.async_update_reload_and_abort(
                        entry,
                        title=f"MHS1 {updates[CONF_HOST]}",
                        data_updates=updates,
                    )
                errors["base"] = error

        data = entry.data
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({
                vol.Required(CONF_HOST, default=data.get(CONF_HOST, "")): str,
                vol.Required(CONF_PORT, default=data.get(CONF_PORT, DEFAULT_PORT)): int,
                vol.Optional(CONF_PASSWORD): str,
                vol.Optional("export_folder", default=data.get("export_folder", DEFAULT_FOLDER)): str,
            }),
            errors=errors,
        )


class Mhs1OptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry
        self._devices: list[DeviceDef] | None = None
        self._original_devices: list[DeviceDef] | None = None
        self._dirty = False
        self._editing_where: str | None = None
        self._selected_discovered_where: str | None = None
        self._selected_discovered_who: str | None = None
        self._status: str = "-"
        self._recovering = False

    async def _async_ensure_loaded(self) -> None:
        if self._devices is None:
            self._devices = await async_load_entry_devices(self.hass, self._entry)
            self._original_devices = self._devices.copy()
            self._dirty = False

    @property
    def _sorted_devices(self) -> list[DeviceDef]:
        if self._devices is None:
            return []
        return sorted(self._devices, key=lambda d: d.where)

    def _find_device(self, where: str) -> DeviceDef | None:
        for d in self._devices or []:
            if d.where == where:
                return d
        return None

    def _replace_device(self, old_where: str, new_device: DeviceDef) -> None:
        if self._devices is None:
            return
        for idx, d in enumerate(self._devices):
            if d.where == old_where:
                self._devices[idx] = new_device
                return

    def _render_devices_preview(self) -> str:
        devices = self._sorted_devices
        if not devices:
            return "Nessun dispositivo configurato."

        max_rows = 12
        rows = [f"- {d.where} | {d.domain} | {d.name or '(senza nome)'}" for d in devices[:max_rows]]
        if len(devices) > max_rows:
            rows.append(f"- ... +{len(devices) - max_rows} altri")
        return "\n".join(rows)

    def _get_discovered_unknowns(self) -> list[dict[str, str]]:
        runtime = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)
        controller = getattr(runtime, "controller", None)
        if controller is None:
            return []

        try:
            discovered = controller.get_discovered_unknown_devices()
        except Exception:
            return []

        out: list[dict[str, str]] = []
        for item in discovered:
            discovery = getattr(runtime, "discovery", None)
            if discovery and discovery.is_ignored(item.who, item.where):
                continue
            if self._find_device(item.where) is not None:
                continue
            out.append(
                {
                    "key": f"{item.who}|{item.where}",
                    "where": item.where,
                    "who": item.who,
                    "label": (
                        f"{item.where} | who={item.who} | "
                        f"ultimo={item.last_state} | eventi={item.count}"
                    ),
                }
            )
        return out

    def _render_discovered_preview(self) -> str:
        discovered = self._get_discovered_unknowns()
        if not discovered:
            return "Nessun dispositivo scoperto in memoria."

        max_rows = 8
        rows = [f"- {item['label']}" for item in discovered[:max_rows]]
        if len(discovered) > max_rows:
            rows.append(f"- ... +{len(discovered) - max_rows} altri")
        return "\n".join(rows)

    def _find_discovered(self, key: str) -> dict[str, str] | None:
        for item in self._get_discovered_unknowns():
            if item["key"] == key:
                return item
        return None

    def _forget_discovered(self, where: str, who: str | None = None) -> None:
        runtime = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)
        controller = getattr(runtime, "controller", None)
        if controller is None:
            return
        try:
            controller.forget_discovered_unknown(where, who)
        except Exception:
            pass

    async def async_step_init(self, user_input=None) -> FlowResult:
        if self._entry.data.get(CONF_SETUP_PENDING):
            return self.async_abort(reason="setup_pending")
        try:
            await self._async_ensure_loaded()
        except Exception:
            self._recovering = True
            return await self.async_step_import_json()
        errors = {}

        if user_input is not None:
            action = user_input[CONF_ACTION]
            if action == ACTION_ADD:
                return await self.async_step_add()
            if action == ACTION_ADD_DISCOVERED:
                if not self._get_discovered_unknowns():
                    errors["base"] = "no_discovered"
                else:
                    return await self.async_step_add_discovered_select()
            if action == ACTION_EDIT:
                if not self._devices:
                    errors["base"] = "no_devices"
                else:
                    return await self.async_step_edit_select()
            if action == ACTION_DELETE:
                if not self._devices:
                    errors["base"] = "no_devices"
                else:
                    return await self.async_step_delete()
            if action == ACTION_REIMPORT:
                return await self.async_step_reimport()
            if action == ACTION_IMPORT_JSON:
                return await self.async_step_import_json()
            if action == ACTION_EXPORT:
                return await self.async_step_export()
            if action == ACTION_DIAGNOSTICS:
                return await self.async_step_diagnostics()
            if action == ACTION_SAVE:
                return await self.async_step_save()
            if action == ACTION_CLOSE:
                return self.async_create_entry(title="", data={})

        schema = vol.Schema(
            {
                vol.Required(CONF_ACTION, default=ACTION_ADD): vol.In(ACTION_OPTIONS),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "configured_count": str(len(self._devices or [])),
                "discovered_count": str(len(self._get_discovered_unknowns())),
                "pending_changes": "SI" if self._dirty else "NO",
                "devices_preview": self._render_devices_preview(),
                "discovered_preview": self._render_discovered_preview(),
                "status": self._status,
            },
        )

    async def async_step_diagnostics(self, user_input=None) -> FlowResult:
        """Change live logging without reloading or saving the device draft."""
        runtime = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)
        if runtime is None:
            return self.async_abort(reason="runtime_unavailable")

        controller = runtime.controller
        logger = controller.diagnostics
        errors = {}
        if user_input is not None:
            level = user_input["level"]
            minutes = int(user_input["minutes"])
            where = user_input.get("where") or None
            if level == "normal":
                where = None
            if where and where not in controller.where_to_domain:
                errors["where"] = "device_not_found"
            else:
                try:
                    logger.configure(level, minutes, where)
                except ValueError:
                    errors["where"] = "invalid_log_filter"
                else:
                    self._status = f"Log: {LOG_LEVELS[level]}"
                    if level != "normal":
                        self._status += f" per {minutes} min · WHERE {where or 'tutti'}"
                    return await self.async_step_init()

        status = logger.status()
        targets = {"": "Tutti i dispositivi"}
        for address in controller.where_to_domain:
            name = controller.where_to_name.get(address) or "Dispositivo"
            targets[address] = f"{name} · {address}"
        schema = vol.Schema(
            {
                vol.Required("level", default=status["level"]): vol.In(LOG_LEVELS),
                vol.Required("minutes", default="15"): vol.In(
                    {"15": "15 minuti", "30": "30 minuti", "60": "60 minuti"}
                ),
                vol.Optional("where", default=status["where"] or ""): vol.In(targets),
            }
        )
        return self.async_show_form(
            step_id="diagnostics",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "level": LOG_LEVELS[status["level"]],
                "remaining": str((int(status["remaining_seconds"]) + 59) // 60),
            },
        )

    async def async_step_add(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        errors = {}

        defaults = {
            CONF_WHERE: "",
            CONF_DOMAIN: "light",
            CONF_NAME: "",
        }
        if user_input is not None:
            defaults.update(user_input)

            where = str(user_input[CONF_WHERE]).strip()
            domain = str(user_input[CONF_DOMAIN]).strip().lower()
            name = str(user_input[CONF_NAME]).strip()

            if not where:
                errors["base"] = "where_required"
            elif self._find_device(where) is not None:
                errors["base"] = "duplicate_where"
            elif domain not in SUPPORTED_DEVICE_DOMAINS:
                errors["base"] = "unsupported_domain"
            else:
                self._devices = list(self._devices or [])
                self._devices.append(DeviceDef(domain=domain, name=name, where=where))
                self._dirty = True
                self._forget_discovered(where, None)
                self._status = f"Aggiunto: {where} ({domain}) - modifiche non salvate"
                return await self.async_step_init()

        schema = vol.Schema(
            {
                vol.Required(CONF_WHERE, default=defaults[CONF_WHERE]): str,
                vol.Required(CONF_DOMAIN, default=defaults[CONF_DOMAIN]): vol.In(DOMAIN_OPTIONS),
                vol.Required(CONF_NAME, default=defaults[CONF_NAME]): str,
            }
        )
        return self.async_show_form(step_id="add", data_schema=schema, errors=errors)

    async def async_step_add_discovered_select(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        errors = {}

        discovered = self._get_discovered_unknowns()
        options = {item["key"]: item["label"] for item in discovered}

        if not options:
            errors["base"] = "no_discovered"
            return await self.async_step_init()

        if user_input is not None:
            selected_key = str(user_input[CONF_DISCOVERED]).strip()
            selected = self._find_discovered(selected_key)
            if selected is None:
                errors["base"] = "device_not_found"
            else:
                self._selected_discovered_where = selected["where"]
                self._selected_discovered_who = selected["who"]
                return await self.async_step_add_discovered()

        schema = vol.Schema(
            {
                vol.Required(CONF_DISCOVERED): vol.In(options),
            }
        )
        return self.async_show_form(
            step_id="add_discovered_select",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_add_discovered(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        errors = {}

        if self._selected_discovered_where is None:
            return await self.async_step_init()

        defaults = {
            CONF_WHERE: self._selected_discovered_where,
            CONF_DOMAIN: "light",
            CONF_NAME: f"Device {self._selected_discovered_where}",
        }

        if user_input is not None:
            where = str(user_input[CONF_WHERE]).strip()
            domain = str(user_input[CONF_DOMAIN]).strip().lower()
            name = str(user_input[CONF_NAME]).strip()

            if not where:
                errors["base"] = "where_required"
            elif self._find_device(where) is not None:
                errors["base"] = "duplicate_where"
            elif domain not in SUPPORTED_DEVICE_DOMAINS:
                errors["base"] = "unsupported_domain"
            else:
                self._devices = list(self._devices or [])
                self._devices.append(DeviceDef(domain=domain, name=name, where=where))
                self._dirty = True
                if self._selected_discovered_who is not None:
                    self._forget_discovered(self._selected_discovered_where, self._selected_discovered_who)
                self._selected_discovered_where = None
                self._selected_discovered_who = None
                self._status = f"Aggiunto da scoperti: {where} ({domain}) - modifiche non salvate"
                return await self.async_step_init()
        else:
            selected = self._find_discovered(
                f"{self._selected_discovered_who}|{self._selected_discovered_where}"
            )
            if selected is None:
                errors["base"] = "device_not_found"

        schema = vol.Schema(
            {
                vol.Required(CONF_WHERE, default=defaults[CONF_WHERE]): str,
                vol.Required(CONF_DOMAIN, default=defaults[CONF_DOMAIN]): vol.In(DOMAIN_OPTIONS),
                vol.Required(CONF_NAME, default=defaults[CONF_NAME]): str,
            }
        )
        return self.async_show_form(
            step_id="add_discovered",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "where": self._selected_discovered_where,
                "who": self._selected_discovered_who or "-",
            },
        )

    async def async_step_edit_select(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        errors = {}

        options = {
            d.where: f"{d.where} | {d.domain} | {d.name or '(senza nome)'}"
            for d in self._sorted_devices
        }

        if user_input is not None:
            where = str(user_input[CONF_WHERE]).strip()
            if where not in options:
                errors["base"] = "device_not_found"
            else:
                self._editing_where = where
                return await self.async_step_edit()

        schema = vol.Schema(
            {
                vol.Required(CONF_WHERE): vol.In(options),
            }
        )
        return self.async_show_form(step_id="edit_select", data_schema=schema, errors=errors)

    async def async_step_edit(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        errors = {}

        if self._editing_where is None:
            return await self.async_step_init()

        current = self._find_device(self._editing_where)
        if current is None:
            self._editing_where = None
            errors["base"] = "device_not_found"
            return await self.async_step_init()

        defaults = {
            CONF_WHERE: current.where,
            CONF_DOMAIN: current.domain,
            CONF_NAME: current.name,
        }
        if user_input is not None:
            defaults.update(user_input)

            new_where = str(user_input[CONF_WHERE]).strip()
            new_domain = str(user_input[CONF_DOMAIN]).strip().lower()
            new_name = str(user_input[CONF_NAME]).strip()

            if not new_where:
                errors["base"] = "where_required"
            elif new_domain not in SUPPORTED_DEVICE_DOMAINS:
                errors["base"] = "unsupported_domain"
            elif new_where != self._editing_where and self._find_device(new_where) is not None:
                errors["base"] = "duplicate_where"
            else:
                self._replace_device(
                    self._editing_where,
                    DeviceDef(domain=new_domain, name=new_name, where=new_where),
                )
                self._dirty = True
                self._forget_discovered(new_where, None)
                self._status = f"Modificato: {self._editing_where} -> {new_where} - modifiche non salvate"
                self._editing_where = None
                return await self.async_step_init()

        schema = vol.Schema(
            {
                vol.Required(CONF_WHERE, default=defaults[CONF_WHERE]): str,
                vol.Required(CONF_DOMAIN, default=defaults[CONF_DOMAIN]): vol.In(DOMAIN_OPTIONS),
                vol.Required(CONF_NAME, default=defaults[CONF_NAME]): str,
            }
        )
        return self.async_show_form(step_id="edit", data_schema=schema, errors=errors)

    async def async_step_delete(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        errors = {}

        options = {
            d.where: f"{d.where} | {d.domain} | {d.name or '(senza nome)'}"
            for d in self._sorted_devices
        }

        if user_input is not None:
            where = str(user_input[CONF_WHERE]).strip()
            if where not in options:
                errors["base"] = "device_not_found"
            else:
                self._devices = [d for d in (self._devices or []) if d.where != where]
                self._dirty = True
                self._status = f"Eliminato: {where} - modifiche non salvate"
                return await self.async_step_init()

        schema = vol.Schema(
            {
                vol.Required(CONF_WHERE): vol.In(options),
            }
        )
        return self.async_show_form(step_id="delete", data_schema=schema, errors=errors)

    async def _devices_changed(self) -> bool:
        try:
            current = await async_load_entry_devices(self.hass, self._entry)
        except (ValueError, OSError):
            if self._original_devices is None:
                # The user explicitly supplied a validated recovery backup.
                return False
            raise
        return current != self._original_devices

    async def async_step_save(self, user_input=None) -> FlowResult:
        await self._async_ensure_loaded()
        try:
            async with entry_lock(self.hass, self._entry.entry_id):
                if await self._devices_changed():
                    return self.async_abort(reason="devices_changed")
                previous = {(device.where, device.domain) for device in self._original_devices or []}
                pending = [device.where for device in self._devices or []
                           if (device.where, device.domain) not in previous]
                if pending:
                    data = self._entry.data
                    params = Mhs1ConnParams(data[CONF_HOST], data[CONF_PORT], data[CONF_PASSWORD])
                    covers = {d.where for d in self._devices if d.domain in ("cover", "cover_position")}
                    if covers:
                        try:
                            normalize_devices([{"domain": "cover", "where": w} for w in covers])
                        except ValueError:
                            return self.async_show_form(
                                step_id="save", data_schema=vol.Schema({}),
                                errors={"base": "invalid_devices_payload"},
                            )
                        positioned = {d.where for d in self._devices if d.domain == "cover_position"}
                        checked = await self.hass.async_add_executor_job(
                            probe_devices, params, pending, covers, positioned
                        )
                    else:
                        checked = await self.hass.async_add_executor_job(probe_devices, params, pending)
                    failed = [f"{address}: {checked.get(address, 'not_checked')}"
                              for address in pending if checked.get(address) not in ("on", "off", "verified")]
                    if failed:
                        return self.async_show_form(
                            step_id="save", data_schema=vol.Schema({}),
                            errors={"base": "verification_failed"},
                            description_placeholders={"failures": "; ".join(failed)},
                        )
                await async_save_entry_devices(self.hass, self._entry.entry_id, self._devices or [])
                if not await self.hass.config_entries.async_reload(self._entry.entry_id):
                    return self.async_abort(reason="reload_failed")
        except Exception as err:
            _LOGGER.exception("Could not save options for entry %s: %s", self._entry.entry_id, err)
            return self.async_abort(reason="save_failed")

        self._dirty = False
        return self.async_create_entry(title="", data={})

    async def async_step_reimport(self, user_input=None) -> FlowResult:
        return self.async_abort(reason="use_panel")

    async def async_step_export(self, user_input=None) -> FlowResult:
        return self.async_abort(reason="use_panel")

    async def async_step_import_json(self, user_input=None) -> FlowResult:
        if not self._recovering:
            return self.async_abort(reason="use_panel")
        errors = {}
        default_payload = ""
        if user_input is None:
            errors["base"] = "restore_required"

        if user_input is not None:
            payload = str(user_input[CONF_JSON_PAYLOAD]).strip()
            if not payload:
                errors["base"] = "json_required"
            else:
                try:
                    raw = json.loads(payload)
                except Exception:
                    errors["base"] = "invalid_json"
                else:
                    try:
                        devices = normalize_devices(raw)
                        if not devices:
                            raise ValueError("Empty recovery list")
                    except ValueError:
                        errors["base"] = "invalid_devices_payload"
                    else:
                        self._recovering = False
                        self._devices = devices
                        self._dirty = True
                        self._status = (
                            f"Import JSON OK: {len(devices)} dispositivi - modifiche non salvate"
                        )
                        return await self.async_step_init()

        schema = vol.Schema(
            {
                vol.Required(CONF_JSON_PAYLOAD, default=default_payload): str,
            }
        )
        return self.async_show_form(step_id="import_json", data_schema=schema, errors=errors)
