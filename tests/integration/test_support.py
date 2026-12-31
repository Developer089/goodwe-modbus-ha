"""One wrong "illegal data address" answer must not block a control until a reload.

These tests use the real goodwe ET class down to the socket: a small register map
answers its Modbus frames, so they also show if the library changes its behaviour.
"""

from __future__ import annotations

from datetime import timedelta
import io
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import goodwe
from goodwe.modbus import ILLEGAL_DATA_ADDRESS
from goodwe.exceptions import RequestFailedException, RequestRejectedException
from goodwe.inverter import EMSMode
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.goodwe_modbus.const import DOMAIN
from custom_components.goodwe_modbus.support import VALUES_RETRY, InverterSupport
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import SERIAL

EMS_REGISTER = 47511


class Registers:
    """Answers the Modbus frames of the library from a register map."""

    def __init__(self) -> None:
        """Start with the EMS mode auto; every other register reads 0."""
        self.values: dict[int, int] = {EMS_REGISTER: EMSMode.AUTO.value}
        self.refuse_reads = 0  # wrong answers for the EMS mode still to give
        self.offline = False
        self.writes: list[tuple[int, int]] = []

    async def answer(self, command: Any) -> io.BytesIO:
        """Stand in for ``ET._read_from_socket``."""
        if self.offline:
            raise RequestFailedException("no answer", 1)
        frame = command.request
        function = frame[1]
        register = int.from_bytes(frame[2:4], "big")
        value = int.from_bytes(frame[4:6], "big")
        if function == 6:
            self.writes.append((register, value))
            self.values[register] = value
            return io.BytesIO(frame[4:6])
        if register == EMS_REGISTER and self.refuse_reads:
            self.refuse_reads -= 1
            raise RequestRejectedException(ILLEGAL_DATA_ADDRESS)
        data = b"".join(
            self.values.get(register + i, 0).to_bytes(2, "big") for i in range(value)
        )
        return io.BytesIO(data)

    @property
    def ems(self) -> EMSMode:
        """The mode the inverter holds."""
        return EMSMode(self.values[EMS_REGISTER])


@pytest.fixture
def registers(mock_inverter: goodwe.Inverter) -> Registers:
    """Put the register map behind the library."""
    fake = Registers()
    mock_inverter._read_from_socket = AsyncMock(side_effect=fake.answer)
    return fake


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, **options: Any
) -> MockConfigEntry:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={"controls_enabled": True, "ems_lease": 60, **options}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    registers: Registers,
) -> MockConfigEntry:
    """Entry with the controls and a one-hour EMS lease."""
    return await _setup(hass, mock_config_entry)


def _ems_entity(hass: HomeAssistant) -> str | None:
    return er.async_get(hass).async_get_entity_id("select", DOMAIN, f"{SERIAL}-ems_mode")


async def _select(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _ems_entity(hass), "option": option},
        blocking=True,
    )


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, step: timedelta) -> None:
    freezer.tick(step)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_library_drops_a_setting_after_one_refusal(
    mock_inverter: goodwe.Inverter, registers: Registers
) -> None:
    """The behaviour of the library this module makes up for."""
    registers.refuse_reads = 1
    with pytest.raises(ValueError):
        await mock_inverter.get_ems_mode()
    with pytest.raises(ValueError, match='Unknown setting "ems_mode"'):
        await mock_inverter.get_ems_mode()  # not even asked
    with pytest.raises(ValueError, match='Unknown setting "ems_mode"'):
        await mock_inverter.set_ems_mode(EMSMode.AUTO)
    assert registers.writes == []


async def test_one_refused_refresh_does_not_block_the_mode(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    registers: Registers,
    freezer: FrozenDateTimeFactory,
) -> None:
    """After a wrong answer to the periodic read the mode can be changed as before."""
    await _select(hass, "conserve")
    registers.refuse_reads = 1
    await _tick(hass, freezer, timedelta(minutes=6))
    assert registers.refuse_reads == 0  # the wrong answer was given

    registers.writes.clear()
    await _select(hass, "auto")
    assert registers.writes == [(EMS_REGISTER, EMSMode.AUTO.value)]
    assert hass.states.get(_ems_entity(hass)).state == "auto"


async def test_a_refused_update_entity_is_repaired_by_the_next_one(
    hass: HomeAssistant, entry: MockConfigEntry, registers: Registers
) -> None:
    """A caller that asks for a fresh read gets one as soon as the inverter answers."""
    assert await async_setup_component(hass, "homeassistant", {})
    eid = _ems_entity(hass)
    registers.values[EMS_REGISTER] = EMSMode.CONSERVE.value
    registers.refuse_reads = 1
    for _ in range(2):
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": eid}, blocking=True
        )
    assert hass.states.get(eid).state == "conserve"


async def test_lease_ends_a_forced_mode_that_cannot_be_read(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    registers: Registers,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The lease writes auto without a read, but not over and over."""
    await _select(hass, "conserve")
    registers.writes.clear()
    registers.refuse_reads = 10_000
    await _tick(hass, freezer, timedelta(minutes=61))
    assert registers.ems is EMSMode.AUTO
    for _ in range(20):
        await _tick(hass, freezer, timedelta(seconds=31))
    assert registers.writes == [(EMS_REGISTER, EMSMode.AUTO.value)] * 3

    registers.refuse_reads = 0  # readable again: the lease ends, nothing more is written
    await _tick(hass, freezer, timedelta(seconds=31))
    state = hass.states.get(_ems_entity(hass))
    assert (state.state, state.attributes["lease_expires"]) == ("auto", None)
    assert len(registers.writes) == 3


async def test_auto_is_written_as_soon_as_the_inverter_answers(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    registers: Registers,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Writes that never reached the inverter do not use up the unread writes."""
    await _select(hass, "conserve")
    registers.writes.clear()
    registers.offline = True
    await _tick(hass, freezer, timedelta(minutes=61))
    for _ in range(10):
        await _tick(hass, freezer, timedelta(seconds=31))
    assert registers.writes == []
    registers.offline = False
    await _tick(hass, freezer, timedelta(seconds=31))
    assert registers.writes[0] == (EMS_REGISTER, EMSMode.AUTO.value)
    assert registers.ems is EMSMode.AUTO


async def test_auto_on_request_does_not_need_a_read(
    hass: HomeAssistant, entry: MockConfigEntry, registers: Registers
) -> None:
    """One refused read right before the write: auto still arrives in the same call."""
    await _select(hass, "conserve")
    registers.writes.clear()
    registers.refuse_reads = 1
    await _select(hass, "auto")
    assert registers.writes == [(EMS_REGISTER, EMSMode.AUTO.value)]
    assert hass.states.get(_ems_entity(hass)).state == "auto"


async def test_a_forced_mode_is_not_written_without_a_read(
    hass: HomeAssistant, entry: MockConfigEntry, registers: Registers
) -> None:
    """The error says that nothing was written; the next attempt works."""
    registers.refuse_reads = 1
    with pytest.raises(HomeAssistantError) as err:
        await _select(hass, "import_ac")
    assert err.value.translation_key == "read_failed"
    assert registers.writes == []
    await _select(hass, "import_ac")
    assert registers.ems is EMSMode.IMPORT_AC


@pytest.mark.parametrize(("refusals", "created"), [(0, True), (1, True), (2, False)])
async def test_one_refusal_at_setup_keeps_the_control(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: AsyncMock,
    registers: Registers,
    refusals: int,
    created: bool,
) -> None:
    """The mode is asked for twice before it counts as unsupported."""
    registers.refuse_reads = refusals
    await _setup(hass, mock_config_entry)
    assert (_ems_entity(hass) is not None) is created
    assert registers.writes == []


def test_blocks_of_values_are_put_back(mock_inverter: goodwe.Inverter) -> None:
    """A block that worked at setup comes back, one that never worked does not."""
    mock_inverter._has_meter_extended = True
    mock_inverter._has_mppt = False
    sensors = mock_inverter._sensors_meter
    support = InverterSupport(mock_inverter)
    now = dt_util.utcnow()
    assert support.restore_values(now) == []  # nothing remembered yet
    support.remember()

    mock_inverter._has_meter_extended = False  # what the library does after a refusal
    mock_inverter._sensors_meter = sensors[:3]
    assert support.restore_values(now) == ["_has_meter_extended"]
    assert mock_inverter._has_meter_extended is True
    assert mock_inverter._has_mppt is False
    assert mock_inverter._sensors_meter == sensors

    mock_inverter._has_meter_extended = False
    assert support.restore_values(now + VALUES_RETRY / 2) == []
    assert support.restore_values(now + VALUES_RETRY) == ["_has_meter_extended"]


def test_another_inverter_family_without_these_attributes() -> None:
    """Nothing is assumed about the library object."""
    support = InverterSupport(object())  # type: ignore[arg-type]
    support.remember()
    assert support.restore_settings() == []
    assert support.restore_values(dt_util.utcnow()) == []
