"""Coordinator tests: validation before state, outages, persistence."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from goodwe.exceptions import RequestFailedException

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.const import STORAGE_KEY

from .conftest import SERIAL, runtime_data


def entity_id(hass: HomeAssistant, key: str) -> str:
    """Return the entity id of a sensor key."""
    eid = er.async_get(hass).async_get_entity_id("sensor", "goodwe_modbus", f"{SERIAL}-{key}")
    assert eid is not None, key
    return eid


def state_of(hass: HomeAssistant, key: str) -> str:
    """Return the state string of a sensor key."""
    state = hass.states.get(entity_id(hass, key))
    assert state is not None, key
    return state.state


async def poll(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    data: dict[str, Any] | Exception,
    seconds: float = 10,
) -> None:
    """Advance time and run one coordinator refresh with the given reading."""
    inverter = entry.runtime_data.inverter
    if isinstance(data, Exception):
        inverter.read_runtime_data = AsyncMock(side_effect=data)
    else:
        inverter.read_runtime_data = AsyncMock(return_value=data)
    freezer.tick(timedelta(seconds=seconds))
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def warm_up(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory, polls: int = 4
) -> None:
    """Feed identical readings until first-value confirmation is done."""
    for _ in range(polls):
        await poll(hass, entry, freezer, runtime_data())


async def test_setup_and_unload(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The entry loads and unloads cleanly."""
    entry = setup_integration
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retry_on_connect_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_connect: AsyncMock
) -> None:
    """A failed connect makes HA retry later."""
    mock_connect.side_effect = RequestFailedException("no answer", 3)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_values_after_warm_up(
    hass: HomeAssistant, setup_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Plausible readings reach the entities."""
    await warm_up(hass, setup_integration, freezer)
    assert float(state_of(hass, "ppv")) == 3452
    assert float(state_of(hass, "e_total")) == 1000.0
    assert float(state_of(hass, "battery_soc")) == 64
    assert state_of(hass, "work_mode_label") == "General mode"


async def test_glitch_sequence_never_decreases(
    hass: HomeAssistant, setup_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Spikes, dips, sentinels and -0.1 never make a counter go back or jump."""
    entry = setup_integration
    await warm_up(hass, entry, freezer)
    sequence = [1000.0, 1000.1, 4454.4, 1000.2, 0, 1000.3, -0.1, 1000.4, 65535, 1000.5, None, 1000.6]
    seen: list[float] = []
    for value in sequence:
        await poll(hass, entry, freezer, runtime_data(e_total=value))
        seen.append(float(state_of(hass, "e_total")))
    assert seen == sorted(seen), seen
    assert seen[-1] == 1000.6
    assert max(seen) <= 1000.6

    stats = entry.runtime_data.coordinator.validator.stats
    assert stats.total_rejected >= 3
    rejected = hass.states.get(entity_id(hass, "rejected_readings"))
    assert int(rejected.state) == stats.total_rejected
    assert rejected.attributes["by_sensor"]["e_total"] >= 3
    assert rejected.attributes["recent"]


async def test_absurd_power_rejected(
    hass: HomeAssistant, setup_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """An absurd PV power value (goodwe#147) never reaches the state."""
    entry = setup_integration
    await warm_up(hass, entry, freezer)
    await poll(hass, entry, freezer, runtime_data(ppv=187_895_908))
    assert float(state_of(hass, "ppv")) == 3452


async def test_multi_counter_garbage_poll_quarantined(
    hass: HomeAssistant, setup_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A poll with several garbage counters is discarded entirely."""
    entry = setup_integration
    await warm_up(hass, entry, freezer)
    await poll(
        hass,
        entry,
        freezer,
        runtime_data(e_total=1000.0 + 2560, e_total_exp=400.0 + 256, ppv=3000),
    )
    assert float(state_of(hass, "e_total")) == 1000.0
    assert float(state_of(hass, "e_total_exp")) == 400.0
    assert float(state_of(hass, "ppv")) == 3452
    assert entry.runtime_data.coordinator.validator.stats.rejected_polls >= 1


async def test_comm_failure_grace_then_unavailable(
    hass: HomeAssistant, setup_integration: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Within the grace period values stay; afterwards instantaneous ones go
    unavailable while counters keep their last value."""
    entry = setup_integration
    await warm_up(hass, entry, freezer)
    error = RequestFailedException("timeout", 1)
    for _ in range(3):
        await poll(hass, entry, freezer, error)
    assert float(state_of(hass, "ppv")) == 3452
    assert float(state_of(hass, "e_total")) == 1000.0

    await poll(hass, entry, freezer, error, seconds=300)
    assert state_of(hass, "ppv") == STATE_UNAVAILABLE
    assert float(state_of(hass, "e_total")) == 1000.0
    assert float(state_of(hass, "e_day")) == 5.0
    assert state_of(hass, "rejected_readings") != STATE_UNAVAILABLE


async def test_zero_power_when_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """With the option on, PV power reports 0 W instead of unavailable."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={"zero_power_when_offline": True}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await warm_up(hass, mock_config_entry, freezer)
    await poll(hass, mock_config_entry, freezer, RequestFailedException("x", 1), seconds=400)
    assert float(state_of(hass, "ppv")) == 0
    assert state_of(hass, "vpv1") == STATE_UNAVAILABLE
    assert float(state_of(hass, "e_total")) == 1000.0


async def test_store_survives_reload_and_rejects_garbage_first_read(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_inverter,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """The persisted baseline is used for the first read after a reload."""
    entry = setup_integration
    await warm_up(hass, entry, freezer)
    await poll(hass, entry, freezer, runtime_data(e_total=1000.1))
    assert float(state_of(hass, "e_total")) == 1000.1

    mock_inverter.read_runtime_data = AsyncMock(
        return_value=runtime_data(e_total=26600.0)
    )
    freezer.tick(timedelta(seconds=10))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    store_key = f"{STORAGE_KEY}.{entry.entry_id}"
    assert store_key in hass_storage
    assert hass_storage[store_key]["data"]["keys"]["e_total"]["value"] == 1000.1
    assert float(state_of(hass, "e_total")) == 1000.1

    await poll(hass, entry, freezer, runtime_data(e_total=1000.2))
    assert float(state_of(hass, "e_total")) == 1000.2


async def test_store_removed_with_entry(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """Removing the entry deletes its validator state."""
    entry = setup_integration
    await warm_up(hass, entry, freezer)
    await hass.config_entries.async_unload(entry.entry_id)
    store_key = f"{STORAGE_KEY}.{entry.entry_id}"
    assert store_key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert store_key not in hass_storage


async def test_rated_power_fallback_creates_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    mock_inverter,
) -> None:
    """Unknown rated power raises the rated_power_unknown repair issue."""
    from homeassistant.helpers import issue_registry as ir

    mock_inverter.rated_power = 0
    mock_inverter.model_name = "Mystery"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = mock_config_entry.runtime_data.coordinator
    assert coordinator.rated_power_source == "fallback"
    assert coordinator.rated_power_w == 30_000
    issue = ir.async_get(hass).async_get_issue(
        "goodwe_modbus", f"rated_power_unknown_{mock_config_entry.entry_id}"
    )
    assert issue is not None


async def test_options_change_reloads_entry(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Saving the options reloads the entry once and applies the new settings."""
    entry = setup_integration
    old_coordinator = entry.runtime_data.coordinator
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "scan_interval": 30,
            "timeout": 3,
            "retries": 2,
            "filter_enabled": True,
            "strictness": "strict",
            "midnight_window": 30,
            "rated_power": 0,
            "grid_max_power": 0,
            "grace_period": 600,
            "zero_power_when_offline": False,
        },
    )
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.coordinator
    assert coordinator is not old_coordinator
    assert coordinator.update_interval == timedelta(seconds=30)
    assert coordinator.validator.config.grace_period_s == 600
    assert str(coordinator.validator.config.strictness) == "strict"
