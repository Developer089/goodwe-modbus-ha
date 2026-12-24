"""End-to-end register check: entity action -> goodwe library -> Modbus register.

The inverter is a real goodwe ET object whose socket is replaced by a register
memory, so every number, select, switch and button runs the real library code and
the test sees exactly which holding registers are written and how values are
encoded. The expected registers are those of the classic integration, which calls
the same library functions (goodwe 0.4.10).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import goodwe
from goodwe.protocol import ProtocolResponse
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_modbus.const import DOMAIN

from .conftest import SERIAL


class RegisterMemory:
    """16-bit holding registers behind a goodwe inverter object."""

    def __init__(self, inverter: goodwe.Inverter, initial: dict[int, int]) -> None:
        self.words: dict[int, int] = dict(initial)
        self.writes: list[tuple[int, tuple[int, ...]]] = []
        inverter._read_command = lambda offset, count: ("r", offset, count)
        inverter._write_command = lambda register, value: ("w", register, value)
        inverter._write_multi_command = lambda offset, values: ("m", offset, values)
        inverter._read_from_socket = AsyncMock(side_effect=self._execute)

    def _word(self, register: int) -> int:
        return self.words.get(register, 0) & 0xFFFF

    async def _execute(self, command: tuple) -> ProtocolResponse:
        kind, offset, arg = command
        if kind == "r":
            data = b"".join(self._word(offset + i).to_bytes(2, "big") for i in range(arg))
            return ProtocolResponse(data, None)
        if kind == "w":
            self.words[offset] = arg & 0xFFFF
            self.writes.append((offset, (arg & 0xFFFF,)))
        else:
            words = tuple(
                int.from_bytes(arg[i : i + 2], "big") for i in range(0, len(arg), 2)
            )
            for i, word in enumerate(words):
                self.words[offset + i] = word
            self.writes.append((offset, words))
        return ProtocolResponse(b"", None)


# Values as read on a GW10K-ET with ARM firmware >= 22 (eco mode V2 present).
INITIAL = {
    47510: 6400,  # grid_export_limit W
    45356: 25,  # battery_discharge_depth (100 - DoD)
    47760: 100,  # soc_upper_limit
    45358: 10,  # battery_discharge_depth_offline (100 - DoD)
    47603: 100,  # fast_charging_power
    47546: 92,  # fast_charging_soc
    47512: 0,  # ems_power_limit
    47500: 0,  # battery_soc_protection
    47596: 0,  # load_control_switch
    47509: 1,  # grid_export
    47545: 0,  # fast_charging
    45252: 1,  # backup_supply
    47602: 0,  # dod_holding
    47000: 0,  # work_mode general
    47511: 1,  # ems_mode auto
    45200: (26 << 8) | 12,  # time: 2026-12
    45201: (18 << 8) | 12,
    45202: 0,
}


@pytest.fixture
def memory(mock_inverter: goodwe.Inverter) -> RegisterMemory:
    """Register memory with the firmware-dependent settings of the ET family."""
    inv: Any = mock_inverter
    inv._settings.update({s.id_: s for s in inv._ET__settings_arm_fw_19})
    inv._settings.update({s.id_: s for s in inv._ET__settings_arm_fw_22})
    return RegisterMemory(mock_inverter, INITIAL)


@pytest.fixture
async def entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    memory: RegisterMemory,
) -> MockConfigEntry:
    """Entry with controls on."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={"controls_enabled": True}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


def _eid(hass: HomeAssistant, domain: str, key: str) -> str:
    eid = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{SERIAL}-{key}")
    assert eid is not None, (domain, key)
    return eid


async def test_setup_reads_only(entry: MockConfigEntry, memory: RegisterMemory) -> None:
    """Creating the control entities reads registers and writes none."""
    assert memory.writes == []


@pytest.mark.parametrize(
    ("key", "value", "register", "raw"),
    [
        ("grid_export_limit", 5000, 47510, 5000),
        ("battery_discharge_depth", 80, 45356, 20),
        ("soc_upper_limit", 95, 47760, 95),
        ("battery_discharge_depth_offline", 85, 45358, 15),
        ("fast_charging_power", 50, 47603, 50),
        ("fast_charging_soc", 80, 47546, 80),
        ("ems_power_limit", 3000, 47512, 3000),
        ("battery_soc_protection", 20, 47500, 20),
    ],
)
async def test_number_registers(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    memory: RegisterMemory,
    key: str,
    value: int,
    register: int,
    raw: int,
) -> None:
    """Each number writes one register with the classic encoding."""
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _eid(hass, "number", key), "value": value},
        blocking=True,
    )
    assert memory.writes == [(register, (raw,))]
    assert float(hass.states.get(_eid(hass, "number", key)).state) == value


@pytest.mark.parametrize(
    ("key", "register"),
    [
        ("load_control", 47596),
        ("grid_export_limit_switch", 47509),
        ("fast_charging_switch", 47545),
        ("backup_supply_switch", 45252),
        ("dod_holding_switch", 47602),
    ],
)
async def test_switch_registers(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    memory: RegisterMemory,
    key: str,
    register: int,
) -> None:
    """Switches write 1 / 0 to their register."""
    eid = _eid(hass, "switch", key)
    await hass.services.async_call("switch", "turn_on", {"entity_id": eid}, blocking=True)
    await hass.services.async_call("switch", "turn_off", {"entity_id": eid}, blocking=True)
    assert memory.writes == [(register, (1,)), (register, (0,))]
    assert hass.states.get(eid).state == "off"


async def test_ems_mode_register(
    hass: HomeAssistant, entry: MockConfigEntry, memory: RegisterMemory
) -> None:
    """EMS mode is register 47511."""
    eid = _eid(hass, "select", "ems_mode")
    assert hass.states.get(eid).state == "auto"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": eid, "option": "charge_pv"}, blocking=True
    )
    assert memory.writes == [(47511, (goodwe.inverter.EMSMode.CHARGE_PV.value,))]
    assert hass.states.get(eid).state == "charge_pv"


async def test_operation_mode_registers(
    hass: HomeAssistant, entry: MockConfigEntry, memory: RegisterMemory
) -> None:
    """Operation modes write the work mode and the library's companion registers."""
    eid = _eid(hass, "select", "operation_mode")
    assert hass.states.get(eid).state == "general"

    await hass.services.async_call(
        "select", "select_option", {"entity_id": eid, "option": "backup"}, blocking=True
    )
    assert memory.writes == [
        (47000, (2,)),  # work_mode backup
        (47511, (0x0001, 0x0000)),  # library _set_offline(False)
        (47533, (1,)),  # library _clear_battery_mode_param (0xB9AD)
    ]
    assert hass.states.get(eid).state == "backup"

    memory.writes.clear()
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _eid(hass, "number", "eco_mode_power"), "value": 10},
        blocking=True,
    )
    assert memory.writes == []  # a parameter only, as in the classic integration

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": eid, "option": "eco_discharge"},
        blocking=True,
    )
    registers = [register for register, _ in memory.writes]
    assert registers == [47547, 47555, 47561, 47567, 47000, 47511]
    assert memory.writes[4] == (47000, (3,))  # work_mode eco
    assert hass.states.get(eid).state == "eco_discharge"


async def test_clock_register(
    hass: HomeAssistant, entry: MockConfigEntry, memory: RegisterMemory
) -> None:
    """Clock synchronization writes the 3-register timestamp at 45200."""
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _eid(hass, "button", "synchronize_clock")},
        blocking=True,
    )
    assert len(memory.writes) == 1
    register, words = memory.writes[0]
    assert register == 45200
    assert len(words) == 3
