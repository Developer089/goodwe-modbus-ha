"""Select controls: operation mode and EMS mode (as in the classic integration)."""

from __future__ import annotations

import logging
from typing import Any

from goodwe import OperationMode
from goodwe.inverter import EMSMode

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .controls import (
    EMS_AUTO,
    MAX_UNREAD_WRITES,
    READ_ERRORS,
    ControlReadError,
    GoodWeControlEntity,
    GoodWeControls,
)
from .coordinator import GoodWeModbusConfigEntry

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

MODE_TO_OPTION: dict[OperationMode, str] = {
    OperationMode.GENERAL: "general",
    OperationMode.OFF_GRID: "off_grid",
    OperationMode.BACKUP: "backup",
    OperationMode.ECO: "eco",
    OperationMode.PEAK_SHAVING: "peak_shaving",
    OperationMode.SELF_USE: "self_use",
    OperationMode.ECO_CHARGE: "eco_charge",
    OperationMode.ECO_DISCHARGE: "eco_discharge",
}
OPTION_TO_MODE: dict[str, OperationMode] = {v: k for k, v in MODE_TO_OPTION.items()}
ECO_MODES = (OperationMode.ECO_CHARGE, OperationMode.ECO_DISCHARGE)
_ECO_OPTIONS = ("eco_charge", "eco_discharge")

EMS_OPTIONS: dict[str, EMSMode] = {mode.name.lower(): mode for mode in EMSMode}

OPERATION_MODE = SelectEntityDescription(
    key="operation_mode",
    translation_key="operation_mode",
    entity_category=EntityCategory.CONFIG,
)
EMS_MODE = SelectEntityDescription(
    key="ems_mode",
    translation_key="ems_mode",
    entity_category=EntityCategory.CONFIG,
    options=list(EMS_OPTIONS),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the selects the inverter supports (reads only)."""
    runtime = entry.runtime_data
    controls = runtime.controls
    if controls is None:
        return
    inverter = runtime.inverter
    entities: list[SelectEntity] = []

    try:
        supported = await inverter.get_operation_modes(True)
        active = await inverter.get_operation_mode()
    except READ_ERRORS:
        _LOGGER.debug("Operation mode is not supported", exc_info=True)
    else:
        current = MODE_TO_OPTION.get(active) if active is not None else None
        if current is None:
            _LOGGER.warning(
                "Active operation mode %s is unknown; the operation mode select is not created",
                active,
            )
        else:
            select = GoodWeOperationModeSelect(
                controls,
                entry,
                runtime.serial,
                [opt for mode, opt in MODE_TO_OPTION.items() if mode in supported],
                current,
                runtime.legacy,
            )
            controls.operation_mode_entity = select
            entities.append(select)

    try:
        ems = await controls.support.async_read_at_setup(inverter.get_ems_mode)
    except READ_ERRORS:
        _LOGGER.debug("EMS mode is not supported", exc_info=True)
    else:
        entities.append(
            GoodWeEmsModeSelect(
                controls,
                entry,
                runtime.serial,
                ems.name.lower() if ems is not None else None,
                runtime.legacy,
            )
        )
    async_add_entities(entities)


class GoodWeOperationModeSelect(GoodWeControlEntity, SelectEntity, RestoreEntity):
    """Inverter operation mode, including the emulated eco charge/discharge modes.

    Eco charge and eco discharge are eco mode with a schedule. With eco power 0
    (automations set 0.1 to pause charging) the library reads such a schedule back
    as plain eco. The classic integration kept the selected option in that case,
    and automations depend on it (for example "selected option is eco_charge"),
    so the selected eco charge/discharge option is kept while the inverter reports
    eco, also across restarts.
    """

    def __init__(
        self,
        controls: GoodWeControls,
        entry: GoodWeModbusConfigEntry,
        serial: str,
        options: list[str],
        current: str,
        legacy: bool,
    ) -> None:
        """Initialize with the mode read at setup."""
        super().__init__(controls, entry, serial, OPERATION_MODE.key, legacy)
        self.entity_description = OPERATION_MODE
        self._attr_options = options
        self._attr_current_option = current
        self._eco_option: str | None = current if current in _ECO_OPTIONS else None

    async def async_added_to_hass(self) -> None:
        """Restore a selected eco charge/discharge option the inverter reads as eco."""
        await super().async_added_to_hass()
        if self._attr_current_option != "eco":
            return
        last = await self.async_get_last_state()
        if last is not None and last.state in _ECO_OPTIONS and last.state in self.options:
            self._eco_option = last.state
            self._attr_current_option = last.state
            self.async_write_ha_state()

    def _option_for(self, mode: OperationMode | None) -> str | None:
        option = MODE_TO_OPTION.get(mode) if mode is not None else None
        if option == "eco" and self._eco_option is not None:
            return self._eco_option
        if option in _ECO_OPTIONS:
            self._eco_option = option
        elif option is not None and option != "eco":
            self._eco_option = None
        return option if option in self.options else None

    async def _async_read(self) -> None:
        mode = await self._controls.inverter.get_operation_mode()
        self._attr_current_option = self._option_for(mode)

    async def async_select_option(self, option: str) -> None:
        """Switch the operation mode with the stored eco-mode parameters."""
        await self._async_set_mode(OPTION_TO_MODE[option], option)

    async def _async_set_mode(self, mode: OperationMode, option: str) -> None:
        controls = self._controls
        power, soc = controls.eco_mode_power, controls.eco_mode_soc
        _LOGGER.debug("Setting operation mode %s, eco power %d, eco SoC %d", option, power, soc)
        self._eco_option = option if option in _ECO_OPTIONS else None
        await self._async_write(
            lambda: controls.inverter.set_operation_mode(mode, power, soc),
            option,
            lambda: self._attr_current_option,
        )

    async def async_apply_eco_parameters(self) -> None:
        """Re-apply an active eco charge/discharge mode after its parameters changed."""
        option = self._attr_current_option
        if option is None or OPTION_TO_MODE[option] not in ECO_MODES:
            return
        await self._async_set_mode(OPTION_TO_MODE[option], option)


class GoodWeEmsModeSelect(GoodWeControlEntity, SelectEntity):
    """EMS mode.

    The mode is written only when the inverter holds another one. Every set,
    also one that writes nothing, renews the EMS mode lease (option
    ``ems_lease``): a forced mode nobody renews in time is switched back to auto.

    Going back to auto does not depend on a read: when the mode cannot be read, auto
    is written anyway. A forced mode is written only after a successful read.
    """

    def __init__(
        self,
        controls: GoodWeControls,
        entry: GoodWeModbusConfigEntry,
        serial: str,
        current: str | None,
        legacy: bool,
    ) -> None:
        """Initialize with the mode read at setup."""
        super().__init__(controls, entry, serial, EMS_MODE.key, legacy)
        self.entity_description = EMS_MODE
        self._attr_current_option = current
        self._unread_writes = 0  # writes of auto since the mode could last be read

    async def async_added_to_hass(self) -> None:
        """Register for the lease; a forced mode found at setup gets one lease."""
        await super().async_added_to_hass()
        self._controls.ems_mode_entity = self
        self._controls.ems_observed(self._attr_current_option)

    async def async_will_remove_from_hass(self) -> None:
        """Stop the lease checks of this entity."""
        await super().async_will_remove_from_hass()
        if self._controls.ems_mode_entity is self:
            self._controls.ems_mode_entity = None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """When an active lease ends (only with the lease option on)."""
        attrs = dict(super().extra_state_attributes or {})
        if self._controls.ems_lease is not None:
            until = self._controls.ems_lease_until
            attrs["lease_expires"] = until.isoformat() if until else None
        return attrs or None

    async def _async_read(self) -> None:
        mode = await self._controls.inverter.get_ems_mode()
        self._attr_current_option = mode.name.lower() if mode is not None else None
        self._unread_writes = 0
        self._controls.ems_observed(self._attr_current_option)

    async def async_select_option(self, option: str) -> None:
        """Set the EMS mode (written only on a change) and renew the lease."""
        await self._async_set_ems(option)
        self._controls.ems_renewed(option)
        self.async_write_ha_state()

    async def async_expire_lease(self) -> None:
        """Switch a forced mode whose lease expired back to auto."""
        await self._async_set_ems(EMS_AUTO)
        self._controls.ems_renewed(EMS_AUTO)
        self.async_write_ha_state()

    async def _async_set_ems(self, option: str) -> None:
        inverter = self._controls.inverter
        mode = EMS_OPTIONS[option]

        async def write() -> None:
            await inverter.set_ems_mode(mode)

        def read_back() -> str | None:
            return self._attr_current_option

        try:
            await self._async_write_if_changed(write, option, read_back)
        except ControlReadError:
            if option != EMS_AUTO or self._unread_writes >= MAX_UNREAD_WRITES:
                raise
            _LOGGER.warning("The EMS mode cannot be read; writing auto without reading it")
            try:
                await self._async_write(write, option, read_back)
            except HomeAssistantError as err:
                if err.translation_key != "write_failed":
                    self._unread_writes += 1  # the inverter took it, only the read failed
                raise
