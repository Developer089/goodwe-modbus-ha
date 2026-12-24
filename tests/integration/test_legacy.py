"""Taking over the entities of the classic goodwe integration, and giving them back."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.const import DOMAIN

from .conftest import SERIAL
from .test_config_flow import USER_INPUT
from .test_controls import FakeSettings


def _classic(hass: HomeAssistant, *, loaded: bool = False) -> MockConfigEntry:
    """Register a classic goodwe entry with a device and a few entities."""
    entry = MockConfigEntry(
        domain="goodwe",
        title="GoodWe",
        unique_id=SERIAL,
        disabled_by=None if loaded else ConfigEntryDisabler.USER,
        state=ConfigEntryState.LOADED if loaded else ConfigEntryState.NOT_LOADED,
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("goodwe", SERIAL)},
        name="GoodWe",
    )
    registry = er.async_get(hass)
    disabled = None if loaded else er.RegistryEntryDisabler.CONFIG_ENTRY
    for domain, unique_id, object_id in (
        ("sensor", f"goodwe-ppv-{SERIAL}", "pv_power"),
        ("sensor", f"goodwe-e_total-{SERIAL}", "total_pv_generation"),
        ("sensor", f"goodwe-not_a_key-{SERIAL}", "unknown_thing"),
        ("number", f"goodwe-eco_mode_power-{SERIAL}", "goodwe_vykon_v_ekonomickem_rezimu"),
        ("select", f"goodwe-operation_mode-{SERIAL}", "goodwe_provozni_rezim_stridace"),
        ("switch", f"grid_export_limit_switch-{SERIAL}", "goodwe_rizeni_dodavky_do_site"),
    ):
        created = registry.async_get_or_create(
            domain,
            "goodwe",
            unique_id,
            config_entry=entry,
            device_id=device.id,
            disabled_by=disabled,
        )
        registry.async_update_entity(
            created.entity_id, new_entity_id=f"{domain}.{object_id}"
        )
    return entry


@pytest.fixture
def settings(mock_inverter) -> FakeSettings:
    """Fake settings on the mocked inverter."""
    fake = FakeSettings()
    fake.install(mock_inverter)
    return fake


async def test_take_over_and_give_back(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
) -> None:
    """Entity ids, registry ids and the device survive both directions."""
    classic = _classic(hass)
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    before = {e.entity_id: e.id for e in er.async_entries_for_config_entry(registry, classic.entry_id)}
    device_id = devices.async_get_device(identifiers={("goodwe", SERIAL)}).id

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, "legacy_entry_id": classic.entry_id},
        options={"legacy_compat": True, "controls_enabled": True},
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for entity_id, key, domain in (
        ("sensor.pv_power", "ppv", "sensor"),
        ("sensor.total_pv_generation", "e_total", "sensor"),
        ("number.goodwe_vykon_v_ekonomickem_rezimu", "eco_mode_power", "number"),
        ("select.goodwe_provozni_rezim_stridace", "operation_mode", "select"),
        ("switch.goodwe_rizeni_dodavky_do_site", "grid_export_limit_switch", "switch"),
    ):
        entry = registry.async_get(entity_id)
        assert entry.platform == DOMAIN, entity_id
        assert entry.unique_id == f"{SERIAL}-{key}"
        assert entry.id == before[entity_id]  # device automations refer to this id
        assert entry.device_id == device_id
        assert entry.disabled_by is None
        assert hass.states.get(entity_id) is not None, entity_id
    assert hass.states.get("sensor.pv_power").attributes["friendly_name"] == "GoodWe PV Power"
    assert hass.states.get("switch.goodwe_rizeni_dodavky_do_site").state == "on"
    # Keys this integration does not provide stay with the classic entry.
    assert registry.async_get("sensor.unknown_thing").platform == "goodwe"

    device = devices.async_get(device_id)
    assert (DOMAIN, SERIAL) in device.identifiers
    assert device.disabled_by is None
    assert devices.async_get_device(identifiers={(DOMAIN, SERIAL)}).id == device_id
    assert settings.writes == []

    # Removing the entry gives everything back.
    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    for entity_id, old_id in before.items():
        entry = registry.async_get(entity_id)
        assert entry is not None, entity_id
        assert entry.platform == "goodwe", entity_id
        assert entry.id == old_id
        assert entry.config_entry_id == classic.entry_id
    assert registry.async_get("sensor.pv_power").unique_id == f"goodwe-ppv-{SERIAL}"
    assert (
        registry.async_get("switch.goodwe_rizeni_dodavky_do_site").unique_id
        == f"grid_export_limit_switch-{SERIAL}"
    )
    device = devices.async_get(device_id)
    assert device is not None
    assert ("goodwe", SERIAL) in device.identifiers


async def test_take_over_refused_while_classic_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    settings: FakeSettings,
) -> None:
    """Two integrations must not talk to the inverter: setup fails, nothing moves."""
    classic = _classic(hass, loaded=True)
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, "legacy_entry_id": classic.entry_id},
        options={"legacy_compat": True},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert er.async_get(hass).async_get("sensor.pv_power").platform == "goodwe"


async def test_config_flow_offers_take_over(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """The flow finds the classic entry and requires it to be disabled."""
    classic = _classic(hass, loaded=True)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "legacy"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"take_over": True, "controls_enabled": True}
    )
    assert result["errors"] == {"base": "legacy_entry_loaded"}

    # Declining the takeover is allowed while the classic entry runs.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "custom_components.goodwe_modbus.async_setup_entry", AsyncMock(return_value=True)
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"take_over": False, "controls_enabled": False}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "legacy_entry_id" not in result["data"]
    assert result["options"] == {"legacy_compat": False, "controls_enabled": False}
    assert classic.state is ConfigEntryState.LOADED


async def test_config_flow_take_over_when_disabled(
    hass: HomeAssistant, mock_connect: AsyncMock
) -> None:
    """With the classic entry disabled the takeover is stored in the new entry."""
    classic = _classic(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "custom_components.goodwe_modbus.async_setup_entry", AsyncMock(return_value=True)
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"take_over": True, "controls_enabled": True}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["legacy_entry_id"] == classic.entry_id
    assert result["options"] == {"legacy_compat": True, "controls_enabled": True}
