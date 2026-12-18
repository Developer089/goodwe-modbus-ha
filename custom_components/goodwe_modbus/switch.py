"""Switch controls (same settings as the classic integration)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .controls import (
    FAST_CHARGING_REFRESH_INTERVAL,
    READ_ERRORS,
    GoodWeControlEntity,
    GoodWeControls,
)
from .coordinator import GoodWeModbusConfigEntry

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class GoodWeSwitchDescription(SwitchEntityDescription):
    """Switch control description: an on/off (1/0) inverter setting."""

    setting: str
    fast_refresh_when_on: bool = False


SWITCHES: tuple[GoodWeSwitchDescription, ...] = (
    GoodWeSwitchDescription(
        key="load_control",
        translation_key="load_control",
        device_class=SwitchDeviceClass.OUTLET,
        setting="load_control_switch",
    ),
    GoodWeSwitchDescription(
        key="grid_export_limit_switch",
        translation_key="grid_export_limit_switch",
        entity_category=EntityCategory.CONFIG,
        device_class=SwitchDeviceClass.SWITCH,
        setting="grid_export",
    ),
    GoodWeSwitchDescription(
        key="fast_charging_switch",
        translation_key="fast_charging_switch",
        device_class=SwitchDeviceClass.SWITCH,
        setting="fast_charging",
        fast_refresh_when_on=True,
    ),
    GoodWeSwitchDescription(
        key="backup_supply_switch",
        translation_key="backup_supply_switch",
        entity_category=EntityCategory.CONFIG,
        device_class=SwitchDeviceClass.SWITCH,
        setting="backup_supply",
    ),
    GoodWeSwitchDescription(
        key="dod_holding_switch",
        translation_key="dod_holding_switch",
        entity_category=EntityCategory.CONFIG,
        device_class=SwitchDeviceClass.SWITCH,
        setting="dod_holding",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches the inverter supports (reads only)."""
    runtime = entry.runtime_data
    controls = runtime.controls
    if controls is None:
        return
    entities: list[GoodWeSwitch] = []
    for description in SWITCHES:
        try:
            value = await runtime.inverter.read_setting(description.setting)
        except READ_ERRORS:
            _LOGGER.debug("Setting %s is not supported", description.setting)
            continue
        entities.append(
            GoodWeSwitch(
                controls, entry, runtime.serial, description, value == 1, runtime.legacy
            )
        )
    async_add_entities(entities)


class GoodWeSwitch(GoodWeControlEntity, SwitchEntity):
    """An on/off inverter setting."""

    entity_description: GoodWeSwitchDescription

    def __init__(
        self,
        controls: GoodWeControls,
        entry: GoodWeModbusConfigEntry,
        serial: str,
        description: GoodWeSwitchDescription,
        is_on: bool,
        legacy: bool,
    ) -> None:
        """Initialize with the state read at setup."""
        super().__init__(controls, entry, serial, description.key, legacy)
        self.entity_description = description
        self._attr_is_on = is_on

    @property
    def refresh_interval(self) -> timedelta | None:
        """Fast charging ends by itself; watch it closely while it is on."""
        if self.entity_description.fast_refresh_when_on and self._attr_is_on:
            return FAST_CHARGING_REFRESH_INTERVAL
        return super().refresh_interval

    async def _async_read(self) -> None:
        value = await self._controls.inverter.read_setting(self.entity_description.setting)
        self._attr_is_on = value == 1

    async def _async_set(self, on: bool) -> None:
        inverter = self._controls.inverter
        setting = self.entity_description.setting
        await self._async_write(
            lambda: inverter.write_setting(setting, 1 if on else 0),
            on,
            lambda: self._attr_is_on,
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._async_set(False)
