"""Config flow and options flow tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

from goodwe.exceptions import InverterError
import pytest

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.const import (
    CONF_COMM_ADDR,
    CONF_DETECTED_FAMILY,
    CONF_FAMILY,
    CONF_FILTER_ENABLED,
    CONF_GRACE_PERIOD,
    CONF_GRID_MAX_POWER,
    CONF_LEGACY_COMPAT,
    CONF_MIDNIGHT_WINDOW,
    CONF_PROTOCOL,
    CONF_RATED_POWER,
    CONF_RETRIES,
    CONF_SCAN_INTERVAL,
    CONF_STRICTNESS,
    CONF_TIMEOUT,
    CONF_ZERO_POWER_WHEN_OFFLINE,
    DOMAIN,
)

from .conftest import HOST, MODEL, SERIAL

USER_INPUT = {
    CONF_HOST: HOST,
    CONF_PROTOCOL: "udp",
    CONF_PORT: 8899,
    CONF_FAMILY: "auto",
    CONF_COMM_ADDR: 0,
}


@pytest.fixture(autouse=True)
async def mock_setup_entry(hass: HomeAssistant) -> AsyncGenerator[AsyncMock]:
    """Do not set the entry up (or unload it) while testing the flow."""
    with (
        patch(
            "custom_components.goodwe_modbus.async_setup_entry", return_value=True
        ) as setup,
        patch("custom_components.goodwe_modbus.async_unload_entry", return_value=True),
    ):
        yield setup
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def _start(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_user_flow_success(hass: HomeAssistant, mock_connect: AsyncMock) -> None:
    """A reachable inverter creates an entry keyed by its serial number."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"GoodWe {MODEL}"
    assert result["result"].unique_id == SERIAL
    assert result["data"] == {**USER_INPUT, CONF_DETECTED_FAMILY: "ET"}
    mock_connect.assert_awaited_once()
    assert mock_connect.call_args.kwargs["family"] is None
    assert mock_connect.call_args.kwargs["port"] == 8899


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """A connection error shows cannot_connect and the flow can recover."""
    mock_connect.side_effect = InverterError("timeout")
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_unknown_error(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """An unexpected exception shows unknown."""
    mock_connect.side_effect = RuntimeError("boom")
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "unknown"}


async def test_es_requires_udp(hass: HomeAssistant, mock_connect: AsyncMock) -> None:
    """ES family over TCP is refused without connecting."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_PROTOCOL: "tcp", CONF_PORT: 502, CONF_FAMILY: "es"},
    )
    assert result["errors"] == {"base": "es_requires_udp"}
    mock_connect.assert_not_awaited()


async def test_udp_port_must_be_8899(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """UDP on another port is refused (the library picks UDP only on 8899)."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_PORT: 502}
    )
    assert result["errors"] == {"base": "udp_port_must_be_8899"}
    mock_connect.assert_not_awaited()


async def test_tcp_default_port_replaced(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """Switching to TCP while keeping 8899 uses 502 instead."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_PROTOCOL: "tcp"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PORT] == 502
    assert mock_connect.call_args.kwargs["port"] == 502


async def test_explicit_family_passed(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """A chosen family is passed to the library."""
    result = await _start(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_FAMILY: "et"}
    )
    assert mock_connect.call_args.kwargs["family"] == "ET"


async def test_duplicate_serial_aborts(
    hass: HomeAssistant, mock_connect: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """The same inverter cannot be added twice; the host is updated."""
    mock_config_entry.add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "192.0.2.99"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.0.2.99"


async def test_reconfigure(
    hass: HomeAssistant, mock_connect: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Reconfigure updates the connection of the same inverter."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_HOST: "192.0.2.20", CONF_PROTOCOL: "tcp", CONF_PORT: 502},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.0.2.20"
    assert mock_config_entry.data[CONF_PORT] == 502
    assert mock_config_entry.data[CONF_PROTOCOL] == "tcp"


async def test_reconfigure_other_inverter(
    hass: HomeAssistant,
    mock_connect: AsyncMock,
    mock_inverter,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconfigure refuses a different serial number."""
    mock_config_entry.add_to_hass(hass)
    mock_inverter.serial_number = "OTHER-SERIAL"
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "192.0.2.20"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data[CONF_HOST] == HOST


OPTIONS_INPUT = {
    CONF_SCAN_INTERVAL: 15,
    CONF_TIMEOUT: 3,
    CONF_RETRIES: 2,
    CONF_FILTER_ENABLED: True,
    CONF_STRICTNESS: "strict",
    CONF_MIDNIGHT_WINDOW: 45,
    CONF_RATED_POWER: 8.5,
    CONF_GRID_MAX_POWER: 0,
    CONF_GRACE_PERIOD: 600,
    CONF_ZERO_POWER_WHEN_OFFLINE: True,
    CONF_LEGACY_COMPAT: True,
}


async def test_options_flow(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Valid options are stored as ints/floats."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**OPTIONS_INPUT, CONF_SCAN_INTERVAL: 15.0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[CONF_SCAN_INTERVAL] == 15
    assert isinstance(mock_config_entry.options[CONF_SCAN_INTERVAL], int)
    assert mock_config_entry.options[CONF_RATED_POWER] == 8.5
    assert mock_config_entry.options[CONF_STRICTNESS] == "strict"
    assert mock_config_entry.options[CONF_LEGACY_COMPAT] is True


async def test_options_grace_too_short(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """The grace period must cover at least two polls."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**OPTIONS_INPUT, CONF_SCAN_INTERVAL: 300, CONF_GRACE_PERIOD: 400},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "grace_too_short"}
