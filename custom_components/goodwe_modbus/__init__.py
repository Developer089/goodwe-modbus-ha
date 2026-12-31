"""The GoodWe Modbus integration."""

from __future__ import annotations

from datetime import timedelta
import logging

import goodwe
from goodwe.exceptions import InverterError

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

from .const import (
    CONF_COMM_ADDR,
    CONF_CONTROLS_ENABLED,
    CONF_DETECTED_FAMILY,
    CONF_EMS_LEASE,
    CONF_FAMILY,
    CONF_LEGACY_COMPAT,
    CONF_RETRIES,
    CONF_TIMEOUT,
    CONTROL_PLATFORMS,
    DEFAULT_COMM_ADDR,
    DEFAULT_CONTROLS_ENABLED,
    DEFAULT_EMS_LEASE,
    DEFAULT_LEGACY_COMPAT,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    DOMAIN,
    FAMILY_AUTO,
    KEY_LAST_SUCCESSFUL_POLL,
    KEY_REJECTED_READINGS,
    MANUFACTURER,
    PLATFORMS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .controls import GoodWeControls
from .coordinator import (
    GoodWeModbusConfigEntry,
    GoodWeModbusCoordinator,
    GoodWeModbusRuntimeData,
)
from .legacy import async_give_back, async_take_over
from .repairs import async_delete_entry_issues
from .validation import SensorClass

_LOGGER = logging.getLogger(__name__)


def controls_enabled(entry: GoodWeModbusConfigEntry) -> bool:
    """Return True if the writable controls are switched on for the entry."""
    return bool(entry.options.get(CONF_CONTROLS_ENABLED, DEFAULT_CONTROLS_ENABLED))


def entry_platforms(entry: GoodWeModbusConfigEntry) -> list:
    """Return the platforms of an entry."""
    return PLATFORMS + (CONTROL_PLATFORMS if controls_enabled(entry) else [])


def _provided_keys(
    coordinator: GoodWeModbusCoordinator, with_controls: bool
) -> dict[str, set[str]]:
    """Return the keys per entity domain that the entry will provide."""
    sensors = {
        key
        for key, spec in coordinator.validator.specs.items()
        if spec.sensor_class is not SensorClass.IGNORED and key in coordinator.infos
    }
    sensors |= {KEY_REJECTED_READINGS, KEY_LAST_SUCCESSFUL_POLL}
    keys: dict[str, set[str]] = {"sensor": sensors}
    if with_controls:
        # Imported here: the platform modules import the coordinator module.
        from .button import BUTTONS  # noqa: PLC0415
        from .number import NUMBERS  # noqa: PLC0415
        from .select import EMS_MODE, OPERATION_MODE  # noqa: PLC0415
        from .switch import SWITCHES  # noqa: PLC0415

        keys["number"] = {d.key for d in NUMBERS}
        keys["select"] = {OPERATION_MODE.key, EMS_MODE.key}
        keys["switch"] = {d.key for d in SWITCHES}
        keys["button"] = {d.key for d in BUTTONS}
    return keys


def connect_family(family: str | None, detected: str | None) -> str | None:
    """Return the family string for goodwe.connect (None = autodetect)."""
    if family and family != FAMILY_AUTO:
        return family.upper()
    return detected or None


async def async_setup_entry(hass: HomeAssistant, entry: GoodWeModbusConfigEntry) -> bool:
    """Set up GoodWe Modbus from a config entry."""
    data = entry.data
    options = entry.options
    try:
        inverter = await goodwe.connect(
            host=data[CONF_HOST],
            port=int(data[CONF_PORT]),
            family=connect_family(data.get(CONF_FAMILY), data.get(CONF_DETECTED_FAMILY)),
            comm_addr=int(data.get(CONF_COMM_ADDR, DEFAULT_COMM_ADDR)),
            timeout=int(options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)),
            retries=int(options.get(CONF_RETRIES, DEFAULT_RETRIES)),
        )
    except InverterError as err:
        raise ConfigEntryNotReady(
            f"Cannot connect to the inverter at {data[CONF_HOST]}: {err}"
        ) from err

    coordinator = GoodWeModbusCoordinator(hass, entry, inverter)
    await coordinator.async_load_state()
    await coordinator.async_config_entry_first_refresh()
    serial = str(inverter.serial_number or entry.unique_id)
    legacy = bool(entry.options.get(CONF_LEGACY_COMPAT, DEFAULT_LEGACY_COMPAT))
    with_controls = controls_enabled(entry)
    entry.runtime_data = GoodWeModbusRuntimeData(
        coordinator,
        inverter,
        serial=serial,
        legacy=legacy,
        controls=(
            GoodWeControls(
                hass,
                inverter,
                ems_lease=timedelta(minutes=int(options.get(CONF_EMS_LEASE, DEFAULT_EMS_LEASE))),
                support=coordinator.support,
            )
            if with_controls
            else None
        ),
        platforms=entry_platforms(entry),
    )

    # Before our device and entities are created, so they land on the classic ones.
    async_take_over(hass, entry, serial, _provided_keys(coordinator, with_controls))

    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, serial)},
        manufacturer=MANUFACTURER,
        # The classic integration names its device "GoodWe"; friendly names of
        # taken-over entities stay the same with that name.
        name=MANUFACTURER if legacy else entry.title,
        model=inverter.model_name,
        sw_version=str(inverter.firmware) if inverter.firmware else None,
        hw_version=str(inverter.arm_firmware) if inverter.arm_firmware else None,
        serial_number=serial,
    )

    await hass.config_entries.async_forward_entry_setups(
        entry, entry.runtime_data.platforms
    )
    # Every value and setting was read once: what the library still uses is supported.
    coordinator.support.remember()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeModbusConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, entry.runtime_data.platforms
    )
    if unload_ok:
        await entry.runtime_data.coordinator.async_shutdown()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: GoodWeModbusConfigEntry) -> None:
    """Give taken-over entities back; remove the validator state and issues."""
    async_give_back(hass, entry)
    await Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}").async_remove()
    async_delete_entry_issues(hass, entry.entry_id)
