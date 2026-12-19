"""Config flow for GoodWe Modbus."""

from __future__ import annotations

import logging
from typing import Any

import goodwe
from goodwe.exceptions import InverterError
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import selector

from .legacy import LEGACY_DOMAIN

from .const import (
    CONF_COMM_ADDR,
    CONF_CONTROLS_ENABLED,
    CONF_EMS_LEASE,
    CONF_DETECTED_FAMILY,
    CONF_FAMILY,
    CONF_FILTER_ENABLED,
    CONF_GRACE_PERIOD,
    CONF_GRID_MAX_POWER,
    CONF_LEGACY_COMPAT,
    CONF_LEGACY_ENTRY_ID,
    CONF_MIDNIGHT_WINDOW,
    CONF_PROTOCOL,
    CONF_RATED_POWER,
    CONF_RETRIES,
    CONF_SCAN_INTERVAL,
    CONF_STRICTNESS,
    CONF_TIMEOUT,
    CONF_ZERO_POWER_WHEN_OFFLINE,
    DEFAULT_COMM_ADDR,
    DEFAULT_CONTROLS_ENABLED,
    DEFAULT_EMS_LEASE,
    DEFAULT_FILTER_ENABLED,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_GRID_MAX_POWER,
    DEFAULT_LEGACY_COMPAT,
    DEFAULT_MIDNIGHT_WINDOW,
    DEFAULT_PORT,
    DEFAULT_RATED_POWER,
    DEFAULT_RETRIES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STRICTNESS,
    DEFAULT_TIMEOUT,
    DEFAULT_ZERO_POWER_WHEN_OFFLINE,
    DOMAIN,
    FAMILIES,
    FAMILY_AUTO,
    MAX_EMS_LEASE,
    MAX_GRACE_PERIOD,
    MAX_GRID_MAX_POWER,
    MAX_MIDNIGHT_WINDOW,
    MAX_RATED_POWER,
    MAX_RETRIES,
    MAX_SCAN_INTERVAL,
    MAX_TIMEOUT,
    MIN_GRACE_PERIOD,
    MIN_MIDNIGHT_WINDOW,
    MIN_RETRIES,
    MIN_SCAN_INTERVAL,
    MIN_TIMEOUT,
    PROTOCOLS,
    PROTOCOL_TCP,
    PROTOCOL_UDP,
    STRICTNESS_LEVELS,
    UDP_PORT,
)

_LOGGER = logging.getLogger(__name__)


def _number(
    minimum: float, maximum: float, step: float = 1, unit: str | None = None
) -> selector.NumberSelector:
    config = selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _select(options: tuple[str, ...], translation_key: str) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=list(options),
            translation_key=translation_key,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def connection_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Return the schema of the connection form."""
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): str,
            vol.Required(
                CONF_PROTOCOL, default=defaults.get(CONF_PROTOCOL, PROTOCOL_UDP)
            ): _select(PROTOCOLS, CONF_PROTOCOL),
            vol.Required(
                CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT[PROTOCOL_UDP])
            ): _number(1, 65535),
            vol.Required(
                CONF_FAMILY, default=defaults.get(CONF_FAMILY, FAMILY_AUTO)
            ): _select(FAMILIES, CONF_FAMILY),
            vol.Required(
                CONF_COMM_ADDR, default=defaults.get(CONF_COMM_ADDR, DEFAULT_COMM_ADDR)
            ): _number(0, 255),
        }
    )


def normalize_connection(user_input: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Normalize the connection input and return (data, error key or None)."""
    data = {
        CONF_HOST: str(user_input[CONF_HOST]).strip(),
        CONF_PROTOCOL: user_input[CONF_PROTOCOL],
        CONF_PORT: int(user_input[CONF_PORT]),
        CONF_FAMILY: str(user_input[CONF_FAMILY]).lower(),
        CONF_COMM_ADDR: int(user_input[CONF_COMM_ADDR]),
    }
    protocol = data[CONF_PROTOCOL]
    if protocol == PROTOCOL_TCP and data[CONF_PORT] == UDP_PORT:
        # Convenience: switching to TCP while keeping the UDP default port.
        data[CONF_PORT] = DEFAULT_PORT[PROTOCOL_TCP]
    if data[CONF_FAMILY] == "es" and protocol != PROTOCOL_UDP:
        return data, "es_requires_udp"
    if protocol == PROTOCOL_UDP and data[CONF_PORT] != UDP_PORT:
        return data, "udp_port_must_be_8899"
    if protocol == PROTOCOL_TCP and data[CONF_PORT] == UDP_PORT:
        return data, "tcp_port_not_8899"
    return data, None


async def async_connect(data: dict[str, Any], detected: str | None = None) -> goodwe.Inverter:
    """Connect to the inverter with the given connection data."""
    family = data[CONF_FAMILY]
    return await goodwe.connect(
        host=data[CONF_HOST],
        port=data[CONF_PORT],
        family=family.upper() if family != FAMILY_AUTO else detected,
        comm_addr=data[CONF_COMM_ADDR],
        timeout=DEFAULT_TIMEOUT,
        retries=DEFAULT_RETRIES,
    )


def detected_family(inverter: goodwe.Inverter) -> str:
    """Return the library family of a connected inverter (ET, ES or DT)."""
    return type(inverter).__name__


CONF_TAKE_OVER = "take_over"


class GoodWeModbusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for GoodWe Modbus."""

    VERSION = 1
    MINOR_VERSION = 1

    _data: dict[str, Any]
    _title: str
    _legacy_entry: ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> GoodWeModbusOptionsFlow:
        """Return the options flow."""
        return GoodWeModbusOptionsFlow()

    async def _async_try_connect(
        self, user_input: dict[str, Any]
    ) -> tuple[dict[str, Any], goodwe.Inverter | None, dict[str, str]]:
        data, error = normalize_connection(user_input)
        if error:
            return data, None, {"base": error}
        try:
            inverter = await async_connect(data)
        except InverterError:
            return data, None, {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error while connecting to the inverter")
            return data, None, {"base": "unknown"}
        data[CONF_DETECTED_FAMILY] = detected_family(inverter)
        return data, inverter, {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        defaults: dict[str, Any] = {}
        if user_input is not None:
            data, inverter, errors = await self._async_try_connect(user_input)
            defaults = data
            if inverter is not None:
                await self.async_set_unique_id(str(inverter.serial_number))
                self._abort_if_unique_id_configured(
                    updates={
                        CONF_HOST: data[CONF_HOST],
                        CONF_PORT: data[CONF_PORT],
                        CONF_PROTOCOL: data[CONF_PROTOCOL],
                    }
                )
                self._data = data
                self._title = f"GoodWe {inverter.model_name}"
                self._legacy_entry = self._classic_entry(str(inverter.serial_number))
                if self._legacy_entry is not None:
                    return await self.async_step_legacy()
                return self.async_create_entry(title=self._title, data=data)
        return self.async_show_form(
            step_id="user", data_schema=connection_schema(defaults), errors=errors
        )

    def _classic_entry(self, serial: str) -> ConfigEntry | None:
        """Return the classic goodwe entry of the same inverter, if any."""
        return next(
            (
                entry
                for entry in self.hass.config_entries.async_entries(LEGACY_DOMAIN)
                if entry.unique_id == serial
            ),
            None,
        )

    async def async_step_legacy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to take over the entities of the classic GoodWe integration."""
        legacy_entry = self._legacy_entry
        assert legacy_entry is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            take_over = bool(user_input[CONF_TAKE_OVER])
            if take_over and legacy_entry.state is ConfigEntryState.LOADED:
                errors["base"] = "legacy_entry_loaded"
            else:
                data = dict(self._data)
                if take_over:
                    data[CONF_LEGACY_ENTRY_ID] = legacy_entry.entry_id
                return self.async_create_entry(
                    title=self._title,
                    data=data,
                    options={
                        CONF_LEGACY_COMPAT: take_over,
                        CONF_CONTROLS_ENABLED: bool(user_input[CONF_CONTROLS_ENABLED]),
                    },
                )
        return self.async_show_form(
            step_id="legacy",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TAKE_OVER, default=True): selector.BooleanSelector(),
                    vol.Required(
                        CONF_CONTROLS_ENABLED, default=True
                    ): selector.BooleanSelector(),
                }
            ),
            description_placeholders={"title": legacy_entry.title},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the connection settings of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        defaults: dict[str, Any] = dict(entry.data)
        if user_input is not None:
            data, inverter, errors = await self._async_try_connect(user_input)
            defaults = data
            if inverter is not None:
                await self.async_set_unique_id(str(inverter.serial_number))
                self._abort_if_unique_id_mismatch(reason="unique_id_mismatch")
                return self.async_update_reload_and_abort(entry, data_updates=data)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=connection_schema(defaults),
            errors=errors,
        )


def options_schema(options: dict[str, Any]) -> vol.Schema:
    """Return the schema of the options form."""

    def opt(key: str, default: Any) -> Any:
        return options.get(key, default)

    return vol.Schema(
        {
            vol.Required(
                CONF_SCAN_INTERVAL, default=opt(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ): _number(MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL, unit="s"),
            vol.Required(
                CONF_TIMEOUT, default=opt(CONF_TIMEOUT, DEFAULT_TIMEOUT)
            ): _number(MIN_TIMEOUT, MAX_TIMEOUT, unit="s"),
            vol.Required(
                CONF_RETRIES, default=opt(CONF_RETRIES, DEFAULT_RETRIES)
            ): _number(MIN_RETRIES, MAX_RETRIES),
            vol.Required(
                CONF_FILTER_ENABLED,
                default=opt(CONF_FILTER_ENABLED, DEFAULT_FILTER_ENABLED),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_STRICTNESS, default=opt(CONF_STRICTNESS, DEFAULT_STRICTNESS)
            ): _select(STRICTNESS_LEVELS, CONF_STRICTNESS),
            vol.Required(
                CONF_MIDNIGHT_WINDOW,
                default=opt(CONF_MIDNIGHT_WINDOW, DEFAULT_MIDNIGHT_WINDOW),
            ): _number(MIN_MIDNIGHT_WINDOW, MAX_MIDNIGHT_WINDOW, unit="min"),
            vol.Required(
                CONF_RATED_POWER, default=opt(CONF_RATED_POWER, DEFAULT_RATED_POWER)
            ): _number(0, MAX_RATED_POWER, step=0.1, unit="kW"),
            vol.Required(
                CONF_GRID_MAX_POWER,
                default=opt(CONF_GRID_MAX_POWER, DEFAULT_GRID_MAX_POWER),
            ): _number(0, MAX_GRID_MAX_POWER, step=0.1, unit="kW"),
            vol.Required(
                CONF_GRACE_PERIOD, default=opt(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD)
            ): _number(MIN_GRACE_PERIOD, MAX_GRACE_PERIOD, unit="s"),
            vol.Required(
                CONF_ZERO_POWER_WHEN_OFFLINE,
                default=opt(
                    CONF_ZERO_POWER_WHEN_OFFLINE, DEFAULT_ZERO_POWER_WHEN_OFFLINE
                ),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_LEGACY_COMPAT,
                default=opt(CONF_LEGACY_COMPAT, DEFAULT_LEGACY_COMPAT),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_CONTROLS_ENABLED,
                default=opt(CONF_CONTROLS_ENABLED, DEFAULT_CONTROLS_ENABLED),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_EMS_LEASE, default=opt(CONF_EMS_LEASE, DEFAULT_EMS_LEASE)
            ): _number(0, MAX_EMS_LEASE, unit="min"),
        }
    )


def normalize_options(user_input: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Convert selector floats to ints where needed and validate."""
    options = {
        CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
        CONF_TIMEOUT: int(user_input[CONF_TIMEOUT]),
        CONF_RETRIES: int(user_input[CONF_RETRIES]),
        CONF_FILTER_ENABLED: bool(user_input[CONF_FILTER_ENABLED]),
        CONF_STRICTNESS: user_input[CONF_STRICTNESS],
        CONF_MIDNIGHT_WINDOW: int(user_input[CONF_MIDNIGHT_WINDOW]),
        CONF_RATED_POWER: round(float(user_input[CONF_RATED_POWER]), 1),
        CONF_GRID_MAX_POWER: round(float(user_input[CONF_GRID_MAX_POWER]), 1),
        CONF_GRACE_PERIOD: int(user_input[CONF_GRACE_PERIOD]),
        CONF_ZERO_POWER_WHEN_OFFLINE: bool(user_input[CONF_ZERO_POWER_WHEN_OFFLINE]),
        CONF_LEGACY_COMPAT: bool(user_input[CONF_LEGACY_COMPAT]),
        CONF_CONTROLS_ENABLED: bool(user_input[CONF_CONTROLS_ENABLED]),
        CONF_EMS_LEASE: int(user_input.get(CONF_EMS_LEASE, DEFAULT_EMS_LEASE)),
    }
    if options[CONF_GRACE_PERIOD] < 2 * options[CONF_SCAN_INTERVAL]:
        return options, "grace_too_short"
    return options, None


class GoodWeModbusOptionsFlow(OptionsFlowWithReload):
    """Options: polling, communication and validation settings.

    Saving the options reloads the entry, so every setting applies immediately.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        current = dict(self.config_entry.options)
        if user_input is not None:
            options, error = normalize_options(user_input)
            if error is None:
                return self.async_create_entry(data=options)
            errors["base"] = error
            current = options
        return self.async_show_form(
            step_id="init", data_schema=options_schema(current), errors=errors
        )
