"""Base entity for GoodWe Modbus."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import GoodWeModbusCoordinator


def device_serial(coordinator: GoodWeModbusCoordinator) -> str:
    """Return the serial number that identifies the device."""
    return str(
        coordinator.inverter.serial_number or coordinator.config_entry.unique_id
    )


class GoodWeModbusEntity(CoordinatorEntity[GoodWeModbusCoordinator]):
    """Common base: device info and unique ids."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: GoodWeModbusCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        serial = device_serial(coordinator)
        self._key = key
        self._attr_unique_id = f"{serial}-{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
