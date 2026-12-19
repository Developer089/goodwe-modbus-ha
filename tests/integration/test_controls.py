"""Inverter controls: entities, ranges, write safety and read-back."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import goodwe
from goodwe import OperationMode
from goodwe.exceptions import InverterError
from goodwe.inverter import EMSMode
import pytest

from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)

from custom_components.goodwe_modbus.const import DOMAIN

from .conftest import SERIAL


class FakeEcoMode:
    """Stand-in for the library's EcoModeV2 value."""

    def __init__(self, power: int, soc: int) -> None:
        self.power = power
        self.soc = soc

    def get_power(self) -> int:
        return self.power


class FakeSettings:
    """In-memory inverter settings behind the library calls the entities use."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {
            "grid_export_limit": 6400,
            "battery_discharge_depth": 25,  # on-grid DoD 75 %
            "soc_upper_limit": 100,
            "battery_discharge_depth_offline": 10,  # backup DoD 90 %
            "fast_charging_power": 100,
            "fast_charging_soc": 92,
            "ems_power_limit": 0,
            "battery_soc_protection": 0,
            "load_control_switch": 0,
            "grid_export": 1,
            "fast_charging": 0,
            "backup_supply": 1,
            "dod_holding": 0,
            "time": datetime(2026, 12, 18, 12, 0, 0),
        }
        self.eco = FakeEcoMode(-25, 100)
        self.mode = OperationMode.GENERAL
        self.ems = EMSMode.AUTO
        self.writes: list[tuple[str, Any]] = []
        self.ignore_writes = False
        self.fail = False
        self.mode_lag = 0  # reads of the old work mode after a mode write

    def install(self, inverter: goodwe.Inverter) -> None:
        inverter.read_setting = AsyncMock(side_effect=self.read_setting)
        inverter.write_setting = AsyncMock(side_effect=self.write_setting)
        inverter.get_grid_export_limit = AsyncMock(side_effect=self._export_limit)
        inverter.set_grid_export_limit = AsyncMock(side_effect=self.set_grid_export_limit)
        inverter.get_ongrid_battery_dod = AsyncMock(side_effect=self._dod)
        inverter.set_ongrid_battery_dod = AsyncMock(side_effect=self.set_ongrid_dod)
        inverter.get_operation_modes = AsyncMock(
            return_value=(
                OperationMode.GENERAL,
                OperationMode.OFF_GRID,
                OperationMode.BACKUP,
                OperationMode.ECO,
                OperationMode.PEAK_SHAVING,
                OperationMode.ECO_CHARGE,
                OperationMode.ECO_DISCHARGE,
            )
        )
        inverter.get_operation_mode = AsyncMock(side_effect=self.get_mode)
        inverter.set_operation_mode = AsyncMock(side_effect=self.set_mode)
        inverter.get_ems_mode = AsyncMock(side_effect=self.get_ems)
        inverter.set_ems_mode = AsyncMock(side_effect=self.set_ems)

    async def _export_limit(self) -> int:
        return await self.read_setting("grid_export_limit")

    async def _dod(self) -> int:
        return 100 - await self.read_setting("battery_discharge_depth")

    async def read_setting(self, setting: str) -> Any:
        if self.fail:
            raise InverterError("timeout")
        if setting == "eco_mode_1":
            return self.eco
        if setting not in self.values:
            raise ValueError(f'Unknown setting "{setting}"')
        return self.values[setting]

    async def write_setting(self, setting: str, value: Any) -> None:
        if self.fail:
            raise InverterError("timeout")
        self.writes.append((setting, value))
        if setting not in self.values:
            raise ValueError(f'Unknown setting "{setting}"')
        if not self.ignore_writes:
            self.values[setting] = value

    async def set_grid_export_limit(self, value: int) -> None:
        if value >= 0:
            await self.write_setting("grid_export_limit", value)

    async def set_ongrid_dod(self, dod: int) -> None:
        if 0 <= dod <= 100:
            await self.write_setting("battery_discharge_depth", 100 - dod)

    async def get_mode(self) -> OperationMode:
        if self.fail:
            raise InverterError("timeout")
        if self.mode_lag:
            self.mode_lag -= 1
            return self._old_mode
        return self.mode

    async def set_mode(self, mode: OperationMode, power: int = 100, soc: int = 100) -> None:
        if self.fail:
            raise InverterError("timeout")
        self.writes.append(("operation_mode", (mode, power, soc)))
        self._old_mode = self.mode
        if not self.ignore_writes:
            self.mode = mode
            if mode in (OperationMode.ECO_CHARGE, OperationMode.ECO_DISCHARGE):
                sign = -1 if mode is OperationMode.ECO_CHARGE else 1
                self.eco = FakeEcoMode(sign * power, soc)
                if power == 0:
                    # goodwe reads an eco schedule with power 0 back as plain eco
                    self.mode = OperationMode.ECO

    async def get_ems(self) -> EMSMode:
        return self.ems

    async def set_ems(self, mode: EMSMode, limit: int | None = None) -> None:
        self.writes.append(("ems_mode", mode))
        self.ems = mode


@pytest.fixture
def settings(mock_inverter: goodwe.Inverter) -> FakeSettings:
    """Fake settings installed on the mocked inverter."""
    fake = FakeSettings()
    fake.install(mock_inverter)
    return fake


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, options: dict[str, Any]
) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def controls_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
) -> MockConfigEntry:
    """Entry with the controls switched on."""
    await _setup(hass, mock_config_entry, {"controls_enabled": True})
    return mock_config_entry


def _eid(hass: HomeAssistant, domain: str, key: str) -> str:
    eid = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{SERIAL}-{key}")
    assert eid is not None, (domain, key)
    return eid


def _state(hass: HomeAssistant, domain: str, key: str) -> str:
    return hass.states.get(_eid(hass, domain, key)).state


async def _set_number(hass: HomeAssistant, key: str, value: float) -> None:
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _eid(hass, "number", key), "value": value},
        blocking=True,
    )


NUMBER_KEYS = (
    "grid_export_limit",
    "battery_discharge_depth",
    "soc_upper_limit",
    "battery_discharge_depth_offline",
    "eco_mode_power",
    "eco_mode_soc",
    "fast_charging_power",
    "fast_charging_soc",
    "ems_power_limit",
    "battery_soc_protection",
)
SWITCH_KEYS = (
    "load_control",
    "grid_export_limit_switch",
    "fast_charging_switch",
    "backup_supply_switch",
    "dod_holding_switch",
)


async def test_controls_off_by_default(
    hass: HomeAssistant, setup_integration: MockConfigEntry, settings: FakeSettings
) -> None:
    """Without the option the integration is read-only: no control entities."""
    entries = er.async_entries_for_config_entry(
        er.async_get(hass), setup_integration.entry_id
    )
    assert {e.domain for e in entries} == {"sensor"}
    assert settings.writes == []


async def test_entities_and_values(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """Every control is created with the value read from the inverter."""
    expected = {
        "grid_export_limit": "6400.0",
        "battery_discharge_depth": "75.0",
        "soc_upper_limit": "100.0",
        "battery_discharge_depth_offline": "90.0",
        "eco_mode_power": "25.0",
        "eco_mode_soc": "100.0",
        "fast_charging_power": "100.0",
        "fast_charging_soc": "92.0",
        "ems_power_limit": "0.0",
        "battery_soc_protection": "0.0",
    }
    for key, value in expected.items():
        assert _state(hass, "number", key) == value, key
    assert {key: _state(hass, "switch", key) for key in SWITCH_KEYS} == {
        "load_control": "off",
        "grid_export_limit_switch": "on",
        "fast_charging_switch": "off",
        "backup_supply_switch": "on",
        "dod_holding_switch": "off",
    }
    assert _state(hass, "select", "operation_mode") == "general"
    assert _state(hass, "select", "ems_mode") == "auto"
    _eid(hass, "button", "synchronize_clock")
    registry = er.async_get(hass)
    # start/stop cannot be read on this inverter, so they are not created
    assert registry.async_get_entity_id("button", DOMAIN, f"{SERIAL}-start_inverter") is None

    attrs = hass.states.get(_eid(hass, "number", "grid_export_limit")).attributes
    assert (attrs["min"], attrs["max"], attrs["step"]) == (0, 20000, 100)
    assert attrs["unit_of_measurement"] == "W"
    attrs = hass.states.get(_eid(hass, "number", "battery_discharge_depth")).attributes
    assert (attrs["min"], attrs["max"], attrs["step"]) == (0, 99, 1)
    options = hass.states.get(_eid(hass, "select", "operation_mode")).attributes["options"]
    assert options == [
        "general",
        "off_grid",
        "backup",
        "eco",
        "peak_shaving",
        "eco_charge",
        "eco_discharge",
    ]


async def test_no_write_on_setup_reload_or_refresh(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Setup, reload and periodic refresh only read."""
    assert await hass.config_entries.async_reload(controls_entry.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert settings.writes == []
    inverter = controls_entry.runtime_data.inverter
    inverter.set_grid_export_limit.assert_not_awaited()
    inverter.set_operation_mode.assert_not_awaited()


@pytest.mark.parametrize(
    ("key", "value", "setting", "raw"),
    [
        ("grid_export_limit", 5000, "grid_export_limit", 5000),
        ("battery_discharge_depth", 80, "battery_discharge_depth", 20),
        ("soc_upper_limit", 95, "soc_upper_limit", 95),
        ("battery_discharge_depth_offline", 85, "battery_discharge_depth_offline", 15),
        ("fast_charging_power", 50, "fast_charging_power", 50),
        ("fast_charging_soc", 80, "fast_charging_soc", 80),
        ("ems_power_limit", 3000, "ems_power_limit", 3000),
        ("battery_soc_protection", 20, "battery_soc_protection", 20),
    ],
)
async def test_number_write_and_read_back(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    key: str,
    value: int,
    setting: str,
    raw: int,
) -> None:
    """A number writes the encoded value and shows what it reads back."""
    await _set_number(hass, key, value)
    assert settings.writes == [(setting, raw)]
    assert float(_state(hass, "number", key)) == value


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("grid_export_limit", 20100),  # above 2 x rated power
        ("battery_discharge_depth", 100),
        ("battery_discharge_depth_offline", 5),  # the library would ignore it
        ("soc_upper_limit", -1),
    ],
)
async def test_number_rejects_out_of_range(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    key: str,
    value: float,
) -> None:
    """Values outside the range never reach the inverter."""
    before = _state(hass, "number", key)
    with pytest.raises(ServiceValidationError):
        await _set_number(hass, key, value)
    assert settings.writes == []
    assert _state(hass, "number", key) == before


@pytest.mark.parametrize(
    ("key", "value", "setting", "raw"),
    [
        ("grid_export_limit", 150, "grid_export_limit", 150),
        ("fast_charging_soc", 80.7, "fast_charging_soc", 80),
    ],
)
async def test_number_truncates_like_classic(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    key: str,
    value: float,
    setting: str,
    raw: int,
) -> None:
    """Off-step values are written as int(value), as the classic integration did."""
    await _set_number(hass, key, value)
    assert settings.writes == [(setting, raw)]
    assert float(_state(hass, "number", key)) == raw


async def test_write_failure(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """A failed write raises and the state stays at the inverter's value."""
    settings.fail = True
    with pytest.raises(HomeAssistantError, match="failed"):
        await _set_number(hass, "fast_charging_soc", 80)
    assert _state(hass, "number", "fast_charging_soc") == "92.0"
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": _eid(hass, "switch", "load_control")},
            blocking=True,
        )
    assert _state(hass, "switch", "load_control") == "off"


async def test_read_back_mismatch(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """If the inverter keeps its old value, the entity shows it and the call fails."""
    settings.ignore_writes = True
    with pytest.raises(HomeAssistantError, match="reports 6400"):
        await _set_number(hass, "grid_export_limit", 5000)
    assert _state(hass, "number", "grid_export_limit") == "6400.0"


async def test_switches(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """Switches write 1/0 to their setting and read it back."""
    settings_of = {
        "load_control": "load_control_switch",
        "grid_export_limit_switch": "grid_export",
        "fast_charging_switch": "fast_charging",
        "backup_supply_switch": "backup_supply",
        "dod_holding_switch": "dod_holding",
    }
    for key, setting in settings_of.items():
        for service, raw, state in (("turn_on", 1, "on"), ("turn_off", 0, "off")):
            settings.writes.clear()
            await hass.services.async_call(
                "switch", service, {"entity_id": _eid(hass, "switch", key)}, blocking=True
            )
            assert settings.writes == [(setting, raw)], key
            assert _state(hass, "switch", key) == state


async def test_operation_mode_and_eco_parameters(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """Eco numbers are parameters; the select applies them like the classic one."""
    # Not in an eco mode: changing the parameter writes nothing.
    await _set_number(hass, "eco_mode_power", 10)
    assert settings.writes == []
    assert _state(hass, "number", "eco_mode_power") == "10.0"

    select = _eid(hass, "select", "operation_mode")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select, "option": "eco_discharge"},
        blocking=True,
    )
    assert settings.writes == [("operation_mode", (OperationMode.ECO_DISCHARGE, 10, 100))]
    assert hass.states.get(select).state == "eco_discharge"

    # In an eco mode, a new parameter is applied at once.
    settings.writes.clear()
    await _set_number(hass, "eco_mode_power", 15)
    assert settings.writes == [("operation_mode", (OperationMode.ECO_DISCHARGE, 15, 100))]

    # Automations stop charging with eco power 0.1: shown as set, applied as 0.
    # The inverter then reports plain eco; the selected option stays, as in the
    # classic integration, and no read-back error is raised.
    settings.writes.clear()
    await _set_number(hass, "eco_mode_power", 0.1)
    assert settings.writes == [("operation_mode", (OperationMode.ECO_DISCHARGE, 0, 100))]
    assert settings.mode is OperationMode.ECO
    assert _state(hass, "number", "eco_mode_power") == "0.1"
    assert hass.states.get(select).state == "eco_discharge"
    await _set_number(hass, "eco_mode_power", 15)
    assert hass.states.get(select).state == "eco_discharge"

    settings.writes.clear()
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select, "option": "general"}, blocking=True
    )
    assert settings.writes == [("operation_mode", (OperationMode.GENERAL, 15, 100))]
    assert hass.states.get(select).state == "general"


async def test_ems_mode_and_clock(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """EMS mode select and clock button use the library calls of the classic one."""
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _eid(hass, "select", "ems_mode"), "option": "charge_pv"},
        blocking=True,
    )
    assert settings.writes == [("ems_mode", EMSMode.CHARGE_PV)]
    assert _state(hass, "select", "ems_mode") == "charge_pv"

    settings.writes.clear()
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _eid(hass, "button", "synchronize_clock")},
        blocking=True,
    )
    assert len(settings.writes) == 1
    setting, value = settings.writes[0]
    assert setting == "time"
    assert isinstance(value, datetime) and value.tzinfo is None


async def test_rejected_runtime_poll_does_not_touch_controls(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Runtime-data failures leave the control states alone."""
    inverter = controls_entry.runtime_data.inverter
    inverter.read_runtime_data.side_effect = InverterError("timeout")
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, "number", "grid_export_limit") == "6400.0"
    assert _state(hass, "switch", "backup_supply_switch") == "on"


async def test_refresh_reads_changes_and_holds_on_failure(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Settings changed elsewhere show up; a failed refresh keeps the last value."""
    settings.values["grid_export_limit"] = 3000
    settings.values["fast_charging"] = 1
    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, "number", "grid_export_limit") == "3000.0"
    assert _state(hass, "switch", "fast_charging_switch") == "on"

    # While on, fast charging is re-read every 30 s (it ends by itself).
    settings.values["fast_charging"] = 0
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, "switch", "fast_charging_switch") == "off"

    settings.fail = True
    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state(hass, "number", "grid_export_limit") == "3000.0"
    assert settings.writes == []


async def test_legacy_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
) -> None:
    """Compatibility mode: classic names; SoC upper limit has no name there."""
    await _setup(hass, mock_config_entry, {"controls_enabled": True, "legacy_compat": True})
    registry = er.async_get(hass)
    soc = registry.async_get(_eid(hass, "number", "soc_upper_limit"))
    assert soc.translation_key is None
    assert soc.original_name is None
    assert hass.states.get(soc.entity_id).attributes["friendly_name"] == "GoodWe"
    export = hass.states.get(_eid(hass, "number", "grid_export_limit"))
    assert export.attributes["friendly_name"] == "GoodWe Grid export limit"
    switch = hass.states.get(_eid(hass, "switch", "grid_export_limit_switch"))
    assert switch.attributes["friendly_name"] == "GoodWe Grid export limit switch"


async def test_eco_option_restored_when_inverter_reports_eco(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
) -> None:
    """After a restart a paused eco charge (read as eco) keeps its option."""
    settings.mode = OperationMode.ECO
    registry = er.async_get(hass)
    mock_config_entry.add_to_hass(hass)
    registry.async_get_or_create(
        "select",
        DOMAIN,
        f"{SERIAL}-operation_mode",
        suggested_object_id="goodwe_operation_mode",
        config_entry=mock_config_entry,
    )
    mock_restore_cache(hass, [State("select.goodwe_operation_mode", "eco_charge")])
    hass.config_entries.async_update_entry(mock_config_entry, options={"controls_enabled": True})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("select.goodwe_operation_mode").state == "eco_charge"
    assert settings.writes == []


async def test_mode_applied_with_delay(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """The inverter reports the old work mode for a moment: re-read, no error."""
    settings.mode = OperationMode.ECO
    settings.mode_lag = 2
    select = _eid(hass, "select", "operation_mode")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select, "option": "general"}, blocking=True
    )
    assert hass.states.get(select).state == "general"
    assert len(settings.writes) == 1


async def _select_ems(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _eid(hass, "select", "ems_mode"), "option": option},
        blocking=True,
    )


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_update_entity_reads_the_inverter(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """homeassistant.update_entity reads the setting from the inverter now."""
    assert await async_setup_component(hass, "homeassistant", {})
    settings.ems = EMSMode.IMPORT_AC
    settings.values["ems_power_limit"] = 2500
    for domain, key in (("select", "ems_mode"), ("number", "ems_power_limit")):
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": _eid(hass, domain, key)}, blocking=True
        )
    assert _state(hass, "select", "ems_mode") == "import_ac"
    assert _state(hass, "number", "ems_power_limit") == "2500.0"
    assert settings.writes == []


async def test_update_entity_failure_keeps_state(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """A failed read writes no new state (the caller sees no fresh sample)."""
    assert await async_setup_component(hass, "homeassistant", {})
    eid = _eid(hass, "number", "ems_power_limit")
    before = hass.states.get(eid)
    settings.fail = True
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": eid}, blocking=True
    )
    after = hass.states.get(eid)
    assert after.state == before.state
    assert after.last_reported == before.last_reported


async def test_ems_mode_and_power_written_only_on_change(
    hass: HomeAssistant, controls_entry: MockConfigEntry, settings: FakeSettings
) -> None:
    """Setting the EMS mode or power the inverter already holds writes nothing."""
    await _select_ems(hass, "auto")
    await _set_number(hass, "ems_power_limit", 0)
    assert settings.writes == []

    await _set_number(hass, "ems_power_limit", 3000)
    await _select_ems(hass, "import_ac")
    assert settings.writes == [("ems_power_limit", 3000), ("ems_mode", EMSMode.IMPORT_AC)]
    settings.writes.clear()
    await _set_number(hass, "ems_power_limit", 3000)
    await _select_ems(hass, "import_ac")
    assert settings.writes == []
    assert _state(hass, "select", "ems_mode") == "import_ac"


async def test_ems_lease_off_by_default(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Without the lease option a forced EMS mode stays until changed."""
    await _select_ems(hass, "conserve")
    settings.writes.clear()
    await _tick(hass, freezer, timedelta(hours=3))
    assert settings.writes == []
    assert _state(hass, "select", "ems_mode") == "conserve"
    assert "lease_expires" not in hass.states.get(_eid(hass, "select", "ems_mode")).attributes


@pytest.fixture
async def lease_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
) -> MockConfigEntry:
    """Entry with the controls and a 30-minute EMS lease."""
    await _setup(hass, mock_config_entry, {"controls_enabled": True, "ems_lease": 30})
    return mock_config_entry


async def test_ems_lease_renewed_and_expired(
    hass: HomeAssistant,
    lease_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A renewed forced mode stays; one nobody renews goes back to auto."""
    await _set_number(hass, "ems_power_limit", 3000)
    await _select_ems(hass, "import_ac")
    settings.writes.clear()
    attrs = hass.states.get(_eid(hass, "select", "ems_mode")).attributes
    assert attrs["lease_expires"] is not None

    for _ in range(4):  # renewed every 15 minutes for an hour: nothing written
        await _tick(hass, freezer, timedelta(minutes=15))
        await _set_number(hass, "ems_power_limit", 3000)
        await _select_ems(hass, "import_ac")
    assert settings.writes == []
    assert _state(hass, "select", "ems_mode") == "import_ac"

    await _tick(hass, freezer, timedelta(minutes=25))
    assert settings.writes == []
    await _tick(hass, freezer, timedelta(minutes=6))
    assert settings.writes == [("ems_mode", EMSMode.AUTO), ("ems_power_limit", 0)]
    assert _state(hass, "select", "ems_mode") == "auto"
    assert _state(hass, "number", "ems_power_limit") == "0.0"
    assert hass.states.get(_eid(hass, "select", "ems_mode")).attributes["lease_expires"] is None

    settings.writes.clear()
    await _tick(hass, freezer, timedelta(hours=2))
    assert settings.writes == []


async def test_ems_lease_for_a_mode_found_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A forced mode left from before a restart (or set elsewhere) gets one lease."""
    settings.ems = EMSMode.EXPORT_AC
    await _setup(hass, mock_config_entry, {"controls_enabled": True, "ems_lease": 30})
    await _tick(hass, freezer, timedelta(minutes=20))
    assert settings.writes == []
    await _tick(hass, freezer, timedelta(minutes=11))
    assert settings.writes == [("ems_mode", EMSMode.AUTO)]


async def test_ems_lease_failed_switch_back_is_retried(
    hass: HomeAssistant,
    lease_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed write to auto is tried again on the next tick."""
    await _select_ems(hass, "export_ac")
    settings.writes.clear()
    settings.fail = True
    original = settings.set_ems

    async def failing(mode: EMSMode, limit: int | None = None) -> None:
        if settings.fail:
            raise InverterError("timeout")
        await original(mode, limit)

    lease_entry.runtime_data.inverter.set_ems_mode.side_effect = failing
    await _tick(hass, freezer, timedelta(minutes=31))
    assert settings.writes == []
    settings.fail = False
    await _tick(hass, freezer, timedelta(seconds=31))
    assert settings.writes == [("ems_mode", EMSMode.AUTO)]


async def test_update_entity_of_an_unchanged_value_gives_a_new_state(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A requested read changes ``read_at``: a caller sees a new sample even when the
    value did not change (Home Assistant keeps the old ``last_reported`` otherwise)."""
    assert await async_setup_component(hass, "homeassistant", {})
    eid = _eid(hass, "select", "ems_mode")
    stamps = []
    for _ in range(2):
        freezer.tick(timedelta(seconds=5))
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": eid}, blocking=True
        )
        state = hass.states.get(eid)
        assert state.state == "auto"
        stamps.append((state.attributes["read_at"], state.last_updated))
    assert stamps[0][0] != stamps[1][0] and stamps[0][1] < stamps[1][1]
    assert settings.writes == []


async def test_a_set_of_the_same_value_gives_a_new_state(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Setting the value the inverter holds writes nothing, but proves the read."""
    eid = _eid(hass, "number", "ems_power_limit")
    await _set_number(hass, "ems_power_limit", 0)
    first = hass.states.get(eid)
    freezer.tick(timedelta(seconds=5))
    await _set_number(hass, "ems_power_limit", 0)
    second = hass.states.get(eid)
    assert settings.writes == []
    assert first.attributes["read_at"] != second.attributes["read_at"]
    assert second.last_updated > first.last_updated


async def test_the_periodic_refresh_does_not_touch_read_at(
    hass: HomeAssistant,
    controls_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Only requested reads change the state; the refresh adds no recorder rows."""
    eid = _eid(hass, "select", "ems_mode")
    before = hass.states.get(eid)
    await _tick(hass, freezer, timedelta(hours=1))
    after = hass.states.get(eid)
    assert after.last_updated == before.last_updated
    assert "read_at" not in after.attributes


async def test_ems_lease_power_reset_is_retried_and_cancelled_by_a_new_mode(
    hass: HomeAssistant,
    lease_entry: MockConfigEntry,
    settings: FakeSettings,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed reset of the power is tried again; a new forced mode cancels it."""
    await _set_number(hass, "ems_power_limit", 2000)
    await _select_ems(hass, "export_ac")
    settings.writes.clear()
    original = settings.write_setting

    async def failing(setting: str, value: Any) -> None:
        if setting == "ems_power_limit":
            raise InverterError("timeout")
        await original(setting, value)

    lease_entry.runtime_data.inverter.write_setting.side_effect = failing
    await _tick(hass, freezer, timedelta(minutes=31))
    assert settings.writes == [("ems_mode", EMSMode.AUTO)]
    assert _state(hass, "number", "ems_power_limit") == "2000.0"
    lease_entry.runtime_data.inverter.write_setting.side_effect = original
    await _tick(hass, freezer, timedelta(seconds=31))
    assert settings.writes == [("ems_mode", EMSMode.AUTO), ("ems_power_limit", 0)]

    # expired again, the reset fails, then a caller sets a new forced mode: kept
    await _set_number(hass, "ems_power_limit", 1500)
    await _select_ems(hass, "import_ac")
    lease_entry.runtime_data.inverter.write_setting.side_effect = failing
    await _tick(hass, freezer, timedelta(minutes=31))
    lease_entry.runtime_data.inverter.write_setting.side_effect = original
    settings.writes.clear()
    await _select_ems(hass, "import_ac")
    await _tick(hass, freezer, timedelta(seconds=31))
    assert ("ems_power_limit", 0) not in settings.writes
    assert _state(hass, "number", "ems_power_limit") == "1500.0"
