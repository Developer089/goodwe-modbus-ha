"""Sensors for GoodWe Modbus."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .catalog import (
    GoodWeSensorEntityDescription,
    entity_description,
    legacy_measurement_keys,
)
from .const import (
    CONF_LEGACY_COMPAT,
    CONF_ZERO_POWER_WHEN_OFFLINE,
    DEFAULT_LEGACY_COMPAT,
    DEFAULT_ZERO_POWER_WHEN_OFFLINE,
    KEY_LAST_SUCCESSFUL_POLL,
    KEY_REJECTED_READINGS,
)
from .coordinator import GoodWeModbusConfigEntry, GoodWeModbusCoordinator
from .entity import GoodWeModbusEntity
from .validation import Rejection, SensorClass

PARALLEL_UPDATES = 0

MAX_RECENT_ATTRIBUTES = 10


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of a config entry."""
    coordinator = entry.runtime_data.coordinator
    zero_power = bool(
        entry.options.get(CONF_ZERO_POWER_WHEN_OFFLINE, DEFAULT_ZERO_POWER_WHEN_OFFLINE)
    )
    legacy_measurements = (
        legacy_measurement_keys(coordinator.inverter)
        if entry.options.get(CONF_LEGACY_COMPAT, DEFAULT_LEGACY_COMPAT)
        else None
    )
    entities: list[SensorEntity] = []
    for key, info in coordinator.infos.items():
        spec = coordinator.validator.specs.get(key)
        if spec is None:
            continue
        cls = spec.sensor_class
        if cls == SensorClass.IGNORED:
            continue
        entities.append(
            GoodWeModbusSensor(
                coordinator,
                entity_description(info, cls, legacy_measurements),
                zero_power,
            )
        )
    entities.append(RejectedReadingsSensor(coordinator))
    entities.append(LastSuccessfulPollSensor(coordinator))
    async_add_entities(entities)


class GoodWeModbusSensor(GoodWeModbusEntity, RestoreSensor):
    """A measurement or counter sensor showing validated values only."""

    entity_description: GoodWeSensorEntityDescription

    def __init__(
        self,
        coordinator: GoodWeModbusCoordinator,
        description: GoodWeSensorEntityDescription,
        zero_power_when_offline: bool = False,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._zero_when_offline = (
            zero_power_when_offline and description.zero_when_offline
        )
        self._restored_value: StateType | None = None

    async def async_added_to_hass(self) -> None:
        """Restore the last counter value until the coordinator has one.

        The restored value is only displayed. It is not fed into the validator: the
        validator's own Store is authoritative.
        """
        await super().async_added_to_hass()
        if not self.entity_description.is_counter or self._coordinator_value() is not None:
            return
        last = await self.async_get_last_sensor_data()
        if last is not None and isinstance(last.native_value, (int, float)):
            self._restored_value = last.native_value

    def _coordinator_value(self) -> Any:
        data = self.coordinator.data or {}
        return data.get(self._key)

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._restored_value is not None and self._coordinator_value() is not None:
            self._restored_value = None
        super()._handle_coordinator_update()

    def _offline_zero(self) -> bool:
        return self._zero_when_offline and not self.coordinator.is_value_available(
            self._key
        )

    @property
    def native_value(self) -> StateType | datetime:
        """Return the validated value."""
        if self._offline_zero():
            return 0
        value = self._coordinator_value()
        if value is None:
            return self._restored_value
        if (
            self.entity_description.sensor_class == SensorClass.OTHER
            and self.entity_description.state_class is not None
            and (isinstance(value, bool) or not isinstance(value, (int, float)))
        ):
            # Compatibility mode: a status code recorded as a measurement must be
            # numeric, or Home Assistant refuses the state.
            return None
        if self.entity_description.device_class == SensorDeviceClass.TIMESTAMP:
            if not isinstance(value, datetime):
                return None
            if value.tzinfo is None:
                value = value.replace(tzinfo=dt_util.get_default_time_zone())
        return value

    @property
    def available(self) -> bool:
        """Return availability as decided by the validator (grace period)."""
        if self._restored_value is not None and self._coordinator_value() is None:
            return True
        if not super().available:
            return False
        if self._zero_when_offline:
            return True
        return self.coordinator.is_value_available(self._key)


def _attr_value(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, int):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def rejection_as_dict(rejection: Rejection) -> dict[str, Any]:
    """Return a compact JSON-friendly dict of a rejection."""
    return {
        "sensor": rejection.key,
        "raw": _attr_value(rejection.raw),
        "kept": _attr_value(rejection.last_valid),
        "reason": str(rejection.reason),
        "at": rejection.at.isoformat(),
        "detail": rejection.detail,
    }


class RejectedReadingsSensor(GoodWeModbusEntity, SensorEntity):
    """Diagnostic count of readings rejected by the validator."""

    _attr_translation_key = KEY_REJECTED_READINGS
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _unrecorded_attributes = frozenset({"recent", "by_sensor"})

    def __init__(self, coordinator: GoodWeModbusCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, KEY_REJECTED_READINGS)

    @property
    def available(self) -> bool:
        """Always available: the count is kept across outages."""
        return True

    @property
    def native_value(self) -> int:
        """Return the total number of rejected readings."""
        return int(self.coordinator.validator.stats.total_rejected)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the rejection breakdown."""
        stats = self.coordinator.validator.stats
        recent = list(stats.recent)[-MAX_RECENT_ATTRIBUTES:]
        recent.reverse()
        return {
            "rejected_polls": stats.rejected_polls,
            "by_reason": {str(k): v for k, v in stats.by_reason.items()},
            "by_sensor": dict(stats.by_key),
            "last_rejected_at": stats.last_rejection_at.isoformat()
            if stats.last_rejection_at
            else None,
            "rebased_counters": {k: round(v, 3) for k, v in stats.rebased.items()},
            "recent": [rejection_as_dict(r) for r in recent],
        }


class LastSuccessfulPollSensor(GoodWeModbusEntity, SensorEntity):
    """Diagnostic timestamp of the last successful read."""

    _attr_translation_key = KEY_LAST_SUCCESSFUL_POLL
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: GoodWeModbusCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, KEY_LAST_SUCCESSFUL_POLL)

    @property
    def available(self) -> bool:
        """Always available; the value is None until the first successful read."""
        return True

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the last successful read."""
        return self.coordinator.last_success
