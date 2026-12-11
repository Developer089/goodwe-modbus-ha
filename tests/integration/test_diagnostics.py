"""Diagnostics tests."""

from __future__ import annotations

import json

from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import HOST, SERIAL


async def test_diagnostics_redacted(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Host and serial number never appear in diagnostics."""
    result = await async_get_config_entry_diagnostics(hass, setup_integration)
    dumped = json.dumps(result)
    assert HOST not in dumped
    assert SERIAL not in dumped
    assert result["entry"]["data"]["host"] == REDACTED
    assert result["entry"]["unique_id"] == REDACTED
    assert result["inverter"]["serial_number"] == REDACTED
    assert result["inverter"]["family"] == "ET"
    assert result["inverter"]["rated_power_source"] == "inverter"
    assert result["validation"]["config"]["rated_power_w"] == 10000
    assert "e_total" in result["validation"]["specs"]
    assert result["raw_last_poll"]["ppv"] == 3452
