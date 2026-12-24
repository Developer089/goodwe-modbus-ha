"""Fixtures for the Home Assistant tests."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import goodwe
import pytest

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.const import (
    CONF_COMM_ADDR,
    CONF_DETECTED_FAMILY,
    CONF_FAMILY,
    CONF_PROTOCOL,
    DOMAIN,
)

HOST = "192.0.2.10"
SERIAL = "9010KETU000W0001"
MODEL = "GW10K-ET"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of custom_components in every test."""


def runtime_data(**overrides: Any) -> dict[str, Any]:
    """Return a plausible ET runtime-data dict."""
    data: dict[str, Any] = {
        "vpv1": 350.2,
        "ipv1": 5.1,
        "ppv1": 1786,
        "vpv2": 340.0,
        "ipv2": 4.9,
        "ppv2": 1666,
        "ppv": 3452,
        "vgrid": 231.4,
        "igrid": 5.0,
        "fgrid": 50.01,
        "active_power": -1200,
        "house_consumption": 1800,
        "temperature": 38.5,
        "vbattery1": 52.1,
        "ibattery1": -8.5,
        "pbattery1": -443,
        "battery_soc": 64,
        "battery_soh": 98,
        "work_mode_label": "General mode",
        "e_total": 1000.0,
        "e_day": 5.0,
        "e_total_exp": 400.0,
        "e_total_imp": 300.0,
        "h_total": 2000,
        "e_load_total": 900.0,
        "e_bat_charge_total": 150.0,
        "e_bat_discharge_total": 140.0,
    }
    data.update(overrides)
    return data


def make_inverter() -> goodwe.Inverter:
    """Return a real goodwe ET object (no network) with a mocked read."""
    inverter = goodwe.ET(HOST, 8899)
    inverter.serial_number = SERIAL
    inverter.model_name = MODEL
    inverter.firmware = "04029-23-S11"
    inverter.arm_firmware = "02041-19-S00"
    inverter.rated_power = 10000
    inverter.read_runtime_data = AsyncMock(return_value=runtime_data())
    return inverter


@pytest.fixture
def mock_inverter() -> goodwe.Inverter:
    """Return the mocked inverter."""
    return make_inverter()


@pytest.fixture
def mock_connect(mock_inverter: goodwe.Inverter) -> Generator[AsyncMock]:
    """Patch goodwe.connect everywhere."""
    with patch("goodwe.connect", AsyncMock(return_value=mock_inverter)) as connect:
        yield connect


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry for the mocked inverter."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"GoodWe {MODEL}",
        unique_id=SERIAL,
        data={
            CONF_HOST: HOST,
            CONF_PORT: 8899,
            CONF_PROTOCOL: "udp",
            CONF_FAMILY: "auto",
            CONF_COMM_ADDR: 0,
            CONF_DETECTED_FAMILY: "ET",
        },
        options={},
    )


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_connect: AsyncMock
) -> MockConfigEntry:
    """Set up the integration with the mocked inverter."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture(autouse=True)
def no_readback_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-read written settings without waiting."""
    monkeypatch.setattr("custom_components.goodwe_modbus.controls.READBACK_DELAY_S", 0)
