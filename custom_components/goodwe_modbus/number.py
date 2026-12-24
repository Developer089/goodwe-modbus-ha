"""Number controls (same keys, ranges and library calls as the classic integration)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

import goodwe

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .controls import READ_ERRORS, GoodWeControlEntity, GoodWeControls, setting_unit
from .coordinator import GoodWeModbusConfigEntry

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

# Maximum of the W limits when the rated power is unknown (classic integration).
DEFAULT_MAX_POWER_W = 10000


async def _get_offline_dod(inverter: goodwe.Inverter) -> int:
    """Depth of discharge for backup output (register holds 100 - DoD)."""
    return 100 - int(await inverter.read_setting("battery_discharge_depth_offline"))


async def _set_offline_dod(inverter: goodwe.Inverter, dod: int) -> None:
    await inverter.write_setting("battery_discharge_depth_offline", 100 - dod)


def _eco_power(eco_mode: Any) -> int:
    power = eco_mode.get_power()
    return abs(power) if power else 0


def _eco_soc(eco_mode: Any) -> int:
    return eco_mode.soc or 0


@dataclass(frozen=True, kw_only=True)
class GoodWeNumberDescription(NumberEntityDescription):
    """Number control description."""

    getter: Callable[[goodwe.Inverter], Awaitable[Any]]
    mapper: Callable[[Any], int] = int
    # None: the value is a parameter of the operation mode (eco mode power/SoC).
    setter: Callable[[goodwe.Inverter, int], Awaitable[None]] | None = None
    filter: Callable[[goodwe.Inverter], bool] = lambda inv: True
    # Values the library itself would silently ignore are refused up front.
    valid_min: int | None = None
    max_from_rated_power: bool = False


NUMBERS: tuple[GoodWeNumberDescription, ...] = (
    # Export limit in W (only one of the two export-limit variants is created).
    GoodWeNumberDescription(
        key="grid_export_limit",
        translation_key="grid_export_limit",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_step=100,
        native_min_value=0,
        max_from_rated_power=True,
        getter=lambda inv: inv.get_grid_export_limit(),
        setter=lambda inv, val: inv.set_grid_export_limit(val),
        filter=lambda inv: setting_unit(inv, "grid_export_limit") != "%",
    ),
    # Export limit in %
    GoodWeNumberDescription(
        key="grid_export_limit",
        translation_key="grid_export_limit",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=200,
        getter=lambda inv: inv.get_grid_export_limit(),
        setter=lambda inv, val: inv.set_grid_export_limit(val),
        filter=lambda inv: setting_unit(inv, "grid_export_limit") == "%",
    ),
    GoodWeNumberDescription(
        key="battery_discharge_depth",
        translation_key="battery_discharge_depth",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=99,
        getter=lambda inv: inv.get_ongrid_battery_dod(),
        setter=lambda inv, val: inv.set_ongrid_battery_dod(val),
    ),
    GoodWeNumberDescription(
        key="soc_upper_limit",
        translation_key="soc_upper_limit",
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting("soc_upper_limit"),
        setter=lambda inv, val: inv.write_setting("soc_upper_limit", val),
    ),
    GoodWeNumberDescription(
        key="battery_discharge_depth_offline",
        translation_key="battery_discharge_depth_offline",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=99,
        # The classic integration silently ignored values below 10.
        valid_min=10,
        getter=_get_offline_dod,
        setter=_set_offline_dod,
    ),
    GoodWeNumberDescription(
        key="eco_mode_power",
        translation_key="eco_mode_power",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting("eco_mode_1"),
        mapper=_eco_power,
    ),
    GoodWeNumberDescription(
        key="eco_mode_soc",
        translation_key="eco_mode_soc",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting("eco_mode_1"),
        mapper=_eco_soc,
    ),
    GoodWeNumberDescription(
        key="fast_charging_power",
        translation_key="fast_charging_power",
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting("fast_charging_power"),
        setter=lambda inv, val: inv.write_setting("fast_charging_power", val),
    ),
    GoodWeNumberDescription(
        key="fast_charging_soc",
        translation_key="fast_charging_soc",
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting("fast_charging_soc"),
        setter=lambda inv, val: inv.write_setting("fast_charging_soc", val),
    ),
    GoodWeNumberDescription(
        key="ems_power_limit",
        translation_key="ems_power_limit",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_step=100,
        native_min_value=0,
        max_from_rated_power=True,
        getter=lambda inv: inv.read_setting("ems_power_limit"),
        setter=lambda inv, val: inv.write_setting("ems_power_limit", val),
    ),
    GoodWeNumberDescription(
        key="battery_soc_protection",
        translation_key="battery_soc_protection",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting("battery_soc_protection"),
        setter=lambda inv, val: inv.write_setting("battery_soc_protection", val),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the number controls the inverter supports (reads only)."""
    runtime = entry.runtime_data
    controls = runtime.controls
    if controls is None:
        return
    inverter = runtime.inverter
    entities: list[GoodWeNumberEntity] = []
    for description in NUMBERS:
        if not description.filter(inverter):
            continue
        try:
            value = description.mapper(await description.getter(inverter))
        except READ_ERRORS:
            _LOGGER.debug("Setting %s is not supported", description.key)
            continue
        if description.key == "eco_mode_power":
            controls.eco_mode_power = value
        elif description.key == "eco_mode_soc":
            controls.eco_mode_soc = value
        entities.append(
            GoodWeNumberEntity(controls, entry, runtime.serial, description, value, runtime.legacy)
        )
    async_add_entities(entities)


class GoodWeNumberEntity(GoodWeControlEntity, NumberEntity):
    """A numeric inverter setting."""

    entity_description: GoodWeNumberDescription
    _attr_mode = NumberMode.AUTO

    def __init__(
        self,
        controls: GoodWeControls,
        entry: GoodWeModbusConfigEntry,
        serial: str,
        description: GoodWeNumberDescription,
        value: int,
        legacy: bool,
    ) -> None:
        """Initialize with the value read at setup."""
        super().__init__(controls, entry, serial, description.key, legacy)
        self.entity_description = description
        self._attr_native_value = float(value)
        if description.max_from_rated_power:
            rated = controls.rated_power
            self._attr_native_max_value = float(rated * 2 if rated else DEFAULT_MAX_POWER_W)
        if legacy and description.key == "soc_upper_limit":
            # The classic integration had no name for it: the entity carries the
            # device name only.
            self._attr_translation_key = None
            self._attr_name = None

    async def async_added_to_hass(self) -> None:
        """Register the EMS power with the controls (reset to 0 after a lease)."""
        await super().async_added_to_hass()
        if self.entity_description.key == "ems_power_limit":
            self._controls.ems_power_entity = self

    async def async_will_remove_from_hass(self) -> None:
        """Unregister the EMS power."""
        await super().async_will_remove_from_hass()
        if self._controls.ems_power_entity is self:
            self._controls.ems_power_entity = None

    async def async_zero_after_lease(self) -> None:
        """Set the EMS power back to 0 after the lease of its mode expired
        (written only if the inverter holds another value)."""
        inverter = self._controls.inverter
        setter = self.entity_description.setter
        assert setter is not None
        await self._async_write_if_changed(
            lambda: setter(inverter, 0), 0, lambda: int(self._attr_native_value or 0)
        )

    @property
    def refresh_interval(self) -> timedelta | None:
        """Eco-mode parameters are kept as set, like the classic integration."""
        if self.entity_description.setter is None:
            return None
        return super().refresh_interval

    async def _async_read(self) -> None:
        desc = self.entity_description
        self._attr_native_value = float(desc.mapper(await desc.getter(self._controls.inverter)))

    def _validate(self, value: float) -> int:
        """Check the range and return the value the classic integration writes.

        Like the classic integration (and Home Assistant's number service), the
        step is not enforced: the value is truncated with ``int()``. Automations
        rely on that, for example eco mode power 0.1 meaning 0.
        """
        desc = self.entity_description
        lowest = desc.valid_min if desc.valid_min is not None else self.native_min_value
        if value < lowest or value > self.native_max_value:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_out_of_range",
                translation_placeholders={
                    "value": str(value),
                    "min": str(int(lowest)),
                    "max": str(int(self.native_max_value)),
                },
            )
        return int(value)

    async def async_set_native_value(self, value: float) -> None:
        """Validate, write and read the setting back."""
        desc = self.entity_description
        target = self._validate(value)
        if desc.setter is None:
            await self._async_set_eco_parameter(target, value)
            return
        inverter = self._controls.inverter
        if desc.key == "ems_power_limit":
            # Written only on a change; renews the lease of the EMS mode it powers.
            await self._async_write_if_changed(
                lambda: desc.setter(inverter, target),
                target,
                lambda: int(self._attr_native_value or 0),
            )
            ems = self._controls.ems_mode_entity
            self._controls.ems_zero_power_pending = False  # a caller set the power
            self._controls.ems_renewed(ems.current_option if ems is not None else None)
            return
        await self._async_write(
            lambda: desc.setter(inverter, target),
            target,
            lambda: int(self._attr_native_value or 0),
        )

    async def _async_set_eco_parameter(self, target: int, value: float) -> None:
        """Store an eco-mode parameter; apply it if an eco mode is active.

        As in the classic integration the entity shows the value as set and the
        inverter gets its integer part.
        """
        if self._key == "eco_mode_power":
            self._controls.eco_mode_power = target
        else:
            self._controls.eco_mode_soc = target
        self._attr_native_value = float(value)
        self.async_write_ha_state()
        select = self._controls.operation_mode_entity
        if select is not None:
            await select.async_apply_eco_parameters()
