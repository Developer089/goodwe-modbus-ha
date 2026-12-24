"""Sensor entity tests: ids, device, classes, diagnostics sensors."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_UNIT_OF_MEASUREMENT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.const import DOMAIN

from .conftest import MODEL, SERIAL


def _entry(hass: HomeAssistant, key: str) -> er.RegistryEntry:
    registry = er.async_get(hass)
    eid = registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}-{key}")
    assert eid is not None, key
    entry = registry.async_get(eid)
    assert entry is not None
    return entry


async def test_device_info(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """The device is registered with serial, model and firmware."""
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, SERIAL)})
    assert device is not None
    assert device.manufacturer == "GoodWe"
    assert device.model == MODEL
    assert device.serial_number == SERIAL
    assert device.sw_version == "04029-23-S11"
    assert device.hw_version == "02041-19-S00"


async def test_unique_ids_and_device(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Every entity has a serial-based unique id and belongs to the device."""
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, SERIAL)})
    entries = er.async_entries_for_config_entry(
        er.async_get(hass), setup_integration.entry_id
    )
    assert len(entries) > 50
    for entry in entries:
        assert entry.unique_id.startswith(f"{SERIAL}-")
        assert entry.device_id == device.id


async def test_energy_sensor_classes(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Counters are energy/total_increasing in kWh; power is W/measurement."""
    e_total = _entry(hass, "e_total")
    assert e_total.capabilities == {"state_class": SensorStateClass.TOTAL_INCREASING}
    assert e_total.original_device_class == SensorDeviceClass.ENERGY
    assert e_total.unit_of_measurement == "kWh"
    assert e_total.translation_key == "e_total"

    e_day = _entry(hass, "e_day")
    assert e_day.capabilities == {"state_class": SensorStateClass.TOTAL_INCREASING}

    h_total = _entry(hass, "h_total")
    assert h_total.original_device_class == SensorDeviceClass.DURATION

    ppv = _entry(hass, "ppv")
    assert ppv.capabilities == {"state_class": SensorStateClass.MEASUREMENT}
    assert ppv.original_device_class == SensorDeviceClass.POWER
    assert ppv.unit_of_measurement == "W"

    soc = _entry(hass, "battery_soc")
    assert soc.original_device_class == SensorDeviceClass.BATTERY

    temp = _entry(hass, "temperature")
    assert temp.unit_of_measurement == "°C"


async def test_disabled_by_default(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Raw codes, timestamps, VA/var and BMS sensors are disabled by default."""
    for key in ("timestamp", "warning_code", "apparent_power", "reactive_power", "battery_bms"):
        assert _entry(hass, key).disabled_by is er.RegistryEntryDisabler.INTEGRATION, key
    for key in ("ppv", "e_total", "battery_soc", "work_mode_label"):
        assert _entry(hass, key).disabled_by is None, key


async def test_named_without_translation(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Sensors without a translation use the library's name."""
    entry = _entry(hass, "vgrid")
    assert entry.translation_key is None
    assert entry.original_name == "On-grid L1 Voltage"


async def test_rejected_readings_sensor(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The diagnostic sensor exposes the counter and its breakdown."""
    entry = _entry(hass, "rejected_readings")
    assert entry.entity_category is EntityCategory.DIAGNOSTIC
    state = hass.states.get(entry.entity_id)
    assert state.state == "0"
    for attr in (
        "rejected_polls",
        "by_reason",
        "by_sensor",
        "last_rejected_at",
        "rebased_counters",
        "recent",
    ):
        assert attr in state.attributes


async def test_last_successful_poll_sensor(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The timestamp sensor shows the first successful read."""
    entry = _entry(hass, "last_successful_poll")
    assert entry.entity_category is EntityCategory.DIAGNOSTIC
    state = hass.states.get(entry.entity_id)
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TIMESTAMP
    assert state.state not in ("unknown", "unavailable")
    assert ATTR_UNIT_OF_MEASUREMENT not in state.attributes


async def test_restored_counter_shown_until_first_valid_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect,
    freezer,
) -> None:
    """Without a Store baseline, the restored counter is shown until the
    validator has confirmed a value of its own."""
    from datetime import timedelta

    from homeassistant.core import State

    from pytest_homeassistant_custom_component.common import (
        mock_restore_cache_with_extra_data,
    )

    mock_config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{SERIAL}-e_total",
        suggested_object_id="goodwe_e_total",
        config_entry=mock_config_entry,
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.goodwe_e_total", "999.5"),
                {"native_value": 999.5, "native_unit_of_measurement": "kWh"},
            )
        ],
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = mock_config_entry.runtime_data.coordinator
    if coordinator.data.get("e_total") is None:
        assert float(hass.states.get("sensor.goodwe_e_total").state) == 999.5

    for _ in range(4):
        freezer.tick(timedelta(seconds=10))
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert float(hass.states.get("sensor.goodwe_e_total").state) == 1000.0


async def test_legacy_compat_mode(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_connect
) -> None:
    """Compatibility mode: classic names and state classes, numeric codes only."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={"legacy_compat": True}
    )
    mock_connect.return_value.read_runtime_data.return_value = {
        **mock_connect.return_value.read_runtime_data.return_value,
        "pv1_mode": 2,
        "grid_mode": "not a number",
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ppv = _entry(hass, "ppv")
    assert ppv.original_name == "PV Power"
    assert ppv.translation_key is None
    assert ppv.original_icon == "mdi:solar-power"

    h_total = _entry(hass, "h_total")
    assert h_total.capabilities == {"state_class": SensorStateClass.MEASUREMENT}

    pv1_mode = _entry(hass, "pv1_mode")
    assert pv1_mode.capabilities == {"state_class": SensorStateClass.MEASUREMENT}
    assert pv1_mode.disabled_by is None
    assert hass.states.get(pv1_mode.entity_id).state == "2"

    grid_mode = _entry(hass, "grid_mode")
    assert hass.states.get(grid_mode.entity_id).state == "unknown"
