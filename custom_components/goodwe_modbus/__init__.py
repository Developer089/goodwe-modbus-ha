"""The GoodWe Modbus integration."""

from __future__ import annotations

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
    CONF_DETECTED_FAMILY,
    CONF_FAMILY,
    CONF_RETRIES,
    CONF_TIMEOUT,
    DEFAULT_COMM_ADDR,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    DOMAIN,
    FAMILY_AUTO,
    MANUFACTURER,
    PLATFORMS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .coordinator import (
    GoodWeModbusConfigEntry,
    GoodWeModbusCoordinator,
    GoodWeModbusRuntimeData,
)
from .repairs import async_delete_entry_issues

_LOGGER = logging.getLogger(__name__)


def connect_family(family: str | None, detected: str | None) -> str | None:
    """Return the family string for goodwe.connect (None = autodetect)."""
    if family and family != FAMILY_AUTO:
        return family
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
    entry.runtime_data = GoodWeModbusRuntimeData(coordinator, inverter)

    serial = inverter.serial_number or entry.unique_id
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, serial)},
        manufacturer=MANUFACTURER,
        name=entry.title,
        model=inverter.model_name,
        sw_version=str(inverter.firmware) if inverter.firmware else None,
        hw_version=str(inverter.arm_firmware) if inverter.arm_firmware else None,
        serial_number=serial,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: GoodWeModbusConfigEntry
) -> None:
    """Reload the entry when the options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeModbusConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.coordinator.async_shutdown()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: GoodWeModbusConfigEntry) -> None:
    """Remove the persisted validator state and the issues of a removed entry."""
    await Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}").async_remove()
    async_delete_entry_issues(hass, entry.entry_id)
