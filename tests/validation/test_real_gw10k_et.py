"""Regression tests with the exact readings captured on a real GW10K-ET installation.

The inverter is read over a LAN dongle with Modbus TCP (unit 247, goodwe
0.4.10) every 8 seconds. Every glitch below lasted exactly one poll; the next
poll was correct again. In Home Assistant the original integration published
the glitches, and ``total_increasing`` turned each ``A -> B -> A`` into a
counter reset that added ``B`` (or the whole counter) to the statistics.

Every test feeds the sequence *before -> glitch -> after* and checks that

* the glitch never reaches the exposed value (the last valid value is held),
* the exposed lifetime counter never decreases and never gains more than the
  real energy, so ``total_increasing`` sees neither a reset nor a giant rise,
* the next correct poll is accepted without any further rejection.

The second half checks that genuine events are not rejected: midnight reset,
a genuine counter reset, a Home Assistant restart, an inverter outage and
short power peaks.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import pairwise
import math
import struct
from typing import Any

import pytest

from custom_components.goodwe_modbus.consistency import frame_checks
from custom_components.goodwe_modbus.validation import (
    DataValidator,
    RejectReason,
    SensorInfo,
    ValidationResult,
)

from .helpers import ET_INFOS, TZ, at, make_validator, reasons, seed_counters

R = RejectReason
STEP = timedelta(seconds=8)  # polling interval of the real installation

# Library sensor key <- Home Assistant entity of the original integration.
PV = "e_total"  # total_pv_generation
LOAD = "e_load_total"  # total_load
CHARGE = "e_bat_charge_total"  # total_battery_charge
DISCHARGE = "e_bat_discharge_total"  # total_battery_discharge
EXPORT = "meter_e_total_exp"  # meter_total_energy_export
IMPORT = "meter_e_total_imp"  # meter_total_energy_import
COUNTERS = (PV, LOAD, CHARGE, DISCHARGE, EXPORT, IMPORT, "e_total_imp", "e_total_exp")

INFOS: tuple[SensorInfo, ...] = (
    *ET_INFOS,
    # Meter block 36000+ of goodwe 0.4.10 et.py.
    SensorInfo("meter_active_power1", "W", "GRID", "Meter Active Power L1"),
    SensorInfo("meter_power_factor1", "", "GRID", "Meter Power Factor L1"),
    SensorInfo("meter_power_factor", "", "GRID", "Meter Power Factor"),
    SensorInfo("meter_freq", "Hz", "GRID", "Meter Frequency"),
    SensorInfo(EXPORT, "kWh", "GRID", "Meter Total Energy (export)"),
    SensorInfo(IMPORT, "kWh", "GRID", "Meter Total Energy (import)"),
)

# A normal night-time poll of the installation (values before the glitches).
NORMAL: dict[str, Any] = {
    "ppv": 0,
    "ppv1": 0,
    "vpv1": 0.0,
    "ipv1": 0.0,
    "vgrid": 231.4,
    "igrid": 1.9,
    "fgrid": 49.96,
    "total_inverter_power": 420,
    "active_power": -15,
    "house_consumption": 436,
    "pbattery1": 452,
    "vbattery1": 51.2,
    "ibattery1": 8.8,
    "battery_soc": 63,
    "battery_soh": 100,
    "battery_temperature": 21.0,
    "temperature": 33.5,
    "power_factor": 0.99,
    "work_mode": 1,
    "timestamp": datetime(2026, 12, 11, 4, 37, 24),
    PV: 23_161.1,
    "e_day": 0.0,
    "e_total_exp": 10_480.3,
    "e_total_imp": 622.9,
    "e_day_exp": 0.0,
    LOAD: 16_385.7,
    "e_load_day": 3.4,
    CHARGE: 7_163.3,
    DISCHARGE: 4_259.1,
    "h_total": 21_012,
    "meter_active_power1": -15,
    "meter_power_factor1": 0.412,
    "meter_power_factor": -0.035,
    "meter_freq": 49.96,
    EXPORT: 10_574.28,
    IMPORT: 3_018.55,
}

T0 = at(3, 0)


def flows(pv: float = 0.0, battery: float = 452.0, grid: float = -15.0) -> dict[str, Any]:
    """A physically consistent set of power registers.

    ``battery`` > 0 discharges, ``grid`` > 0 exports. One PV string at 600 V,
    a 51.2 V battery, 97 % inverter efficiency, as the library calculates
    house consumption.
    """
    ibat = round(battery / 51.2, 1)
    inverter = round(0.97 * (pv + battery))
    return {
        "ppv": round(pv),
        "ppv1": round(pv),
        "vpv1": 600.0 if pv else 0.0,
        "ipv1": round(pv / 600, 2) if pv else 0.0,
        "pbattery1": round(51.2 * ibat),
        "ibattery1": ibat,
        "vbattery1": 51.2,
        "total_inverter_power": inverter,
        "active_power": round(grid),
        "meter_active_power1": round(grid),
        "house_consumption": round(pv + 51.2 * ibat - grid),
    }


def float32_kwh(raw_hex: str) -> float:
    """Decode four bytes like goodwe ``Float(..., scale=1000)``."""
    return round(struct.unpack(">f", bytes.fromhex(raw_hex))[0] / 1000, 3)


def uint32_kwh(raw_hex: str) -> float:
    """Decode four bytes like goodwe ``Energy4`` (unsigned 32 bit, /10)."""
    return int(raw_hex, 16) / 10


def ticking(raw: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """The poll with the inverter clock running with Home Assistant's."""
    poll = dict(raw)
    if isinstance(poll.get("timestamp"), datetime):
        poll["timestamp"] = now.astimezone(TZ).replace(tzinfo=None)
    return poll


def started(base: Mapping[str, Any] = NORMAL, now: datetime = T0) -> DataValidator:
    """Validator with the counters restored and one good poll behind it."""
    validator = make_validator(INFOS)
    seed_counters(
        validator,
        now - STEP,
        {key: base[key] for key in COUNTERS} | {"e_day": base["e_day"],
                                                 "e_load_day": base["e_load_day"],
                                                 "e_day_exp": base["e_day_exp"],
                                                 "h_total": base["h_total"]},
    )
    first = validator.process(ticking(base, now), now)
    assert first.rejections == []
    return validator


def replay(
    validator: DataValidator, polls: Iterable[Mapping[str, Any]], start: datetime
) -> list[ValidationResult]:
    """Feed whole polls 8 s apart."""
    results = []
    now = start
    for raw in polls:
        results.append(validator.process(ticking(raw, now), now))
        now += STEP
    return results


def ha_total_increasing_growth(states: Sequence[float]) -> float:
    """Growth that HA long-term statistics add for a ``total_increasing`` state.

    A drop of more than 10 % is a new meter cycle: the new state is added in
    full. Smaller drops are ignored. Rises are added.
    """
    growth = 0.0
    for old, new in pairwise(states):
        if new >= old:
            growth += new - old
        elif new < 0.9 * old:
            growth += new
    return growth


def assert_glitch_held(
    results: Sequence[ValidationResult],
    glitch: Mapping[str, Any],
    before: Mapping[str, Any] = NORMAL,
) -> None:
    """``results`` = [glitch poll, next correct poll]."""
    bad, good = results
    assert bad.quarantined, "a provably corrupted poll must be discarded as a whole"
    for key in glitch:
        if key != "timestamp":  # the clock ticks; checked separately
            assert bad.values[key] == before[key], key
    # Nothing of the corrupted frame is published, not even plausible values.
    for key, value in before.items():
        if key != "timestamp":
            assert bad.values[key] == value, key
    # The published clock is the one of the previous (good) poll.
    bad_at = bad.rejections[-1].at
    assert bad.values["timestamp"] == (bad_at - STEP).astimezone(TZ).replace(tzinfo=None)
    assert bad.pending == {}
    # The next correct poll is accepted as it is, with no further rejection.
    assert good.rejections == []
    assert not good.quarantined


# ---------------------------------------------------------------------------
# Captured glitches
# ---------------------------------------------------------------------------


def test_decoders_reproduce_the_captured_numbers() -> None:
    """The glitches are foreign bytes decoded by the goodwe sensor types."""
    assert float32_kwh("5fffdd13") == pytest.approx(36_873_826_680_491_200, rel=1e-6)
    assert float32_kwh("65fffc13") == pytest.approx(1.51106675216578e20, rel=1e-6)
    assert uint32_kwh("00F78302") == 1_622_093.0  # unit 247 + exception 83 02
    assert uint32_kwh("00185500") == 159_462.4  # import 622.9 shifted by a byte
    assert uint32_kwh("02801100") == 4_194_739.2  # load 16 385.7 x 256
    assert uint32_kwh("0117D100") == 1_833_804.8  # charge 7 163.3 x 256
    assert uint32_kwh("00000100") == 25.6


def test_meter_export_float_with_negative_frequency_and_power_factor() -> None:
    """2 Dec: export 10 574.28 -> 36 873 826 680 491 200 kWh -> 10 574.28, in
    the same poll meter frequency 49.96 -> -28.16 Hz and PF L1 4.607."""
    validator = started()
    glitch = {
        EXPORT: float32_kwh("5fffdd13"),
        "meter_freq": -28.16,
        "meter_power_factor1": 4.607,
        # The rest of the meter block looks plausible, but comes from the
        # same corrupted frame and must not be published either.
        "meter_active_power1": 3_310,
        "meter_power_factor": 0.0,
    }
    results = replay(validator, [NORMAL | glitch, NORMAL], T0 + STEP)
    assert_glitch_held(results, glitch)
    assert {rej.key for rej in results[0].rejections} == {
        EXPORT, "meter_freq", "meter_power_factor1", "*"
    }
    assert all(r.reason is R.OUT_OF_RANGE for r in results[0].rejections[:-1])
    series = [NORMAL[EXPORT], results[0].values[EXPORT], results[1].values[EXPORT]]
    assert series == [10_574.28] * 3
    assert ha_total_increasing_growth(series) == 0


@pytest.mark.parametrize(
    "raw_hex",
    [
        "65fffc13",  # 8 Dec: 1.51e20 kWh
        "6b000713",  # 1 Dec: 1.55e23 kWh
    ],
)
def test_meter_export_float_alone(raw_hex: str) -> None:
    """8 Dec: export 10 574.61 -> 1.51e20 kWh -> 10 574.61, nothing else known
    to be wrong in the poll. One impossible value is enough to drop it."""
    before = NORMAL | {EXPORT: 10_574.61}
    validator = started(before)
    glitch = {EXPORT: float32_kwh(raw_hex)}
    results = replay(validator, [before | glitch, before], T0 + STEP)
    assert_glitch_held(results, glitch, before)
    assert reasons(results) == [R.OUT_OF_RANGE, R.POLL_QUARANTINE]
    assert "corrupted frame" in results[0].rejections[-1].detail


def test_meter_export_negative_float() -> None:
    """2 Dec: a negative export of -2.658e33 kWh was also recorded."""
    validator = started()
    glitch = {EXPORT: -2.658e33}
    results = replay(validator, [NORMAL | glitch, NORMAL], T0 + STEP)
    assert_glitch_held(results, glitch)


def test_load_contains_unit_id_and_modbus_exception() -> None:
    """11 Dec 02:45:16: total_load 16 385.5 -> 1 622 093.0 (bytes 00 F7 83 02)
    -> 16 385.5."""
    before = NORMAL | {LOAD: 16_385.5}
    validator = started(before)
    glitch = {LOAD: uint32_kwh("00F78302")}
    results = replay(validator, [before | glitch, before], T0 + STEP)
    assert_glitch_held(results, glitch, before)
    assert reasons(results) == [R.SPIKE, R.POLL_QUARANTINE]
    series = [16_385.5, results[0].values[LOAD], results[1].values[LOAD]]
    assert ha_total_increasing_growth(series) == 0


def test_five_byte_shift_hits_three_counters_and_the_clock() -> None:
    """11 Dec 03:37:24: total_load 16 385.7 -> 159 462.4, battery charge
    7 163.3 -> 4 194 739.2 (= load x 256), discharge 4 259.1 -> 1 833 804.8
    (= charge x 256), and the inverter clock failed to decode (hour 247)."""
    validator = started()
    glitch = {
        LOAD: uint32_kwh("00185500"),
        CHARGE: uint32_kwh("02801100"),
        DISCHARGE: uint32_kwh("0117D100"),
        "timestamp": None,  # goodwe maps the ValueError of one sensor to None
    }
    assert glitch[CHARGE] == pytest.approx(NORMAL[LOAD] * 256, abs=0.1)
    assert glitch[DISCHARGE] == pytest.approx(NORMAL[CHARGE] * 256, abs=0.1)
    results = replay(validator, [NORMAL | glitch, NORMAL], T0 + STEP)
    assert_glitch_held(results, glitch)
    assert results[0].values["timestamp"] == T0.replace(tzinfo=None)
    for key in (LOAD, CHARGE, DISCHARGE):
        series = [NORMAL[key], results[0].values[key], results[1].values[key]]
        assert ha_total_increasing_growth(series) == 0


@pytest.mark.parametrize("garbage", [25.6, 0.0])
def test_pv_lifetime_counter_drops(garbage: float) -> None:
    """11 Dec 03:28:04 and 06:37:32: total_pv_generation 23 161.1 -> 25.6 and
    23 161.1 -> 0 -> 23 161.1. HA would have added the whole counter again."""
    validator = started()
    glitch = {PV: garbage}
    results = replay(validator, [NORMAL | glitch, NORMAL], T0 + STEP)
    assert_glitch_held(results, glitch)
    assert reasons(results) == [R.DECREASE, R.POLL_QUARANTINE]
    series = [23_161.1, results[0].values[PV], results[1].values[PV]]
    assert ha_total_increasing_growth(series) == 0
    # Without the filter HA would have recorded a whole new cycle.
    assert ha_total_increasing_growth([23_161.1, garbage, 23_161.1]) >= 23_161.1


def test_pv_drop_after_failed_read() -> None:
    """06:37:32: the zero followed an ILLEGAL DATA ADDRESS failure. A failed
    read changes no value; the zero after it is still held back."""
    validator = started()
    validator.on_comm_failure(T0 + STEP)
    results = replay(validator, [NORMAL | {PV: 0.0}, NORMAL], T0 + 2 * STEP)
    assert results[0].values[PV] == 23_161.1
    assert reasons(results[:1]) == [R.DECREASE]
    assert results[1].rejections == []
    assert results[1].values[PV] == 23_161.1


@pytest.mark.parametrize(
    ("glitches", "label"),
    [
        (
            # 19 Sep 11:00: hourly increments 116 326.9 / 3 942 374.5 /
            # 1 766 528.3 kWh. 116 326.4 = import 454.4 shifted by a byte.
            {LOAD: uint32_kwh("0011C000"), CHARGE: 3_942_374.5, DISCHARGE: 1_766_528.3},
            "19 Sep",
        ),
        # 8 Oct 23:00: 1 781 222.4 kWh = charge 6 957.9 x 256.
        ({DISCHARGE: uint32_kwh("010FCB00")}, "8 Oct"),
        # 15 Oct 16:00: 327 155 712 kWh on the PV counter.
        ({PV: 327_155_712.0}, "15 Oct"),
    ],
)
def test_hourly_statistics_of_the_older_audit(
    glitches: dict[str, float], label: str
) -> None:
    """One hour of 8 s polls with a running house load, battery and PV. A
    single glitch poll in the middle must not change the hourly growth."""
    assert uint32_kwh("010FCB00") == 1_781_222.4
    validator = started()
    true = {key: NORMAL[key] for key in COUNTERS}
    exposed: dict[str, list[float]] = {key: [true[key]] for key in COUNTERS}
    rates_kw = {PV: 3.1, LOAD: 1.4, CHARGE: 1.6, DISCHARGE: 0.5, IMPORT: 0.3,
                "e_total_imp": 0.3, EXPORT: 0.2, "e_total_exp": 0.2}
    polls = 450  # 1 hour
    now = T0
    for i in range(polls):
        now += STEP
        for key, kw in rates_kw.items():
            true[key] += kw * STEP.total_seconds() / 3600
        raw = NORMAL | {key: round(value, 2) for key, value in true.items()}
        if i == polls // 2:
            raw |= glitches
        result = validator.process(raw, now)
        if i == polls // 2:
            assert result.quarantined, label
        elif i == polls // 2 + 1:
            assert result.rejections == [], label
        for key in COUNTERS:
            exposed[key].append(result.values[key])
    for key in COUNTERS:
        series = exposed[key]
        assert all(b >= a for a, b in pairwise(series)), (label, key)
        expected = round(true[key], 2) - NORMAL[key]
        growth = ha_total_increasing_growth(series)
        assert growth == pytest.approx(expected, abs=0.02), (label, key)
        assert growth <= rates_kw[key] + 0.02


# ---------------------------------------------------------------------------
# Genuine events that must not be rejected
# ---------------------------------------------------------------------------


def test_midnight_daily_reset_at_8_seconds() -> None:
    late = at(23, 59, 52)
    day_values = {"e_day": 25.3, "e_load_day": 31.7, "e_day_exp": 9.1}
    validator = started(NORMAL | day_values, late)
    after = NORMAL | {"e_day": 0.0, "e_load_day": 0.0, "e_day_exp": 0.0}
    results = replay(validator, [after, after | {"e_load_day": 0.1}], late + STEP)
    assert [r.rejections for r in results] == [[], []]
    assert results[1].values["e_load_day"] == 0.1


def test_genuine_lifetime_reset_costs_one_poll_and_is_rebased() -> None:
    """A replaced inverter or firmware reset: PV total 23 161.1 -> 3.2 and it
    keeps rising from there. The first poll looks like a corrupted frame; the
    persisting lower values do not discard any further poll."""
    validator = started(NORMAL | flows(pv=3_000))
    raw_total = 3.2
    now = T0
    quarantined = 0
    ppv_values = []
    for i in range(500):  # a little over an hour
        now += STEP
        raw_total += 3.0 * STEP.total_seconds() / 3600
        result = validator.process(
            NORMAL | flows(pv=3_000 + i) | {PV: round(raw_total, 1)}, now
        )
        quarantined += result.quarantined
        ppv_values.append(result.values["ppv"])
        assert result.values[PV] >= 23_161.1
    assert quarantined == 1
    assert ppv_values[1:] == [3_000 + i for i in range(1, 500)]
    assert PV in validator.stats.rebased
    offset = validator.stats.rebased[PV]
    # The exposed total continues from 23 161.1 at the moment of the rebase.
    assert 23_150 < offset < 23_161.1
    assert validator.current_values()[PV] == pytest.approx(
        round(raw_total, 1) + offset, abs=0.001
    )


def test_home_assistant_restart_restores_and_accepts_progress() -> None:
    validator = started()
    for _ in range(3):
        validator.process(NORMAL, T0 + STEP)
    snapshot = validator.snapshot()
    restarted = make_validator(INFOS)
    later = T0 + timedelta(minutes=10)
    restarted.restore(snapshot, later)
    grown = NORMAL | {LOAD: NORMAL[LOAD] + 0.3, IMPORT: NORMAL[IMPORT] + 0.2}
    result = restarted.process(grown, later)
    assert result.rejections == []
    assert result.values[LOAD] == grown[LOAD]
    # A glitch in the very first poll after the restart is still held back.
    restarted2 = make_validator(INFOS)
    restarted2.restore(snapshot, later)
    first = restarted2.process(NORMAL | {LOAD: 1_622_093.0}, later)
    assert first.values[LOAD] == NORMAL[LOAD]
    assert restarted2.process(grown, later + STEP).values[LOAD] == grown[LOAD]


def test_inverter_outage_then_plausible_catch_up() -> None:
    validator = started(NORMAL | flows(pv=6_000))
    now = T0
    for _ in range(225):  # 30 minutes without an answer
        now += STEP
        validator.on_comm_failure(now)
    back = NORMAL | flows(pv=6_100) | {PV: NORMAL[PV] + 3.0, LOAD: NORMAL[LOAD] + 0.8}
    result = validator.process(ticking(back, now + STEP), now + STEP)
    assert result.rejections == []
    assert result.values[PV] == back[PV]


def test_short_power_peaks_are_published() -> None:
    validator = started()
    # PV at full power, battery charging at 14 kW, a 24 kW load from the grid.
    peak = NORMAL | flows(pv=14_900, battery=-14_000, grid=-23_100) | {
        "meter_power_factor1": -0.97,
    }
    results = replay(validator, [peak, NORMAL, peak, NORMAL], T0 + STEP)
    assert [r.rejections for r in results] == [[]] * 4
    assert results[2].values["house_consumption"] == peak["house_consumption"]
    assert peak["house_consumption"] > 24_000


def test_grid_loss_frequency_zero_is_not_corruption() -> None:
    validator = started()
    outage = NORMAL | {"meter_freq": 0.0, "fgrid": 0.0, "vgrid": 0.0, "igrid": 0.0}
    results = replay(validator, [outage] * 2, T0 + STEP)
    assert [r.rejections for r in results] == [[], []]


def test_permanently_broken_register_does_not_discard_every_poll() -> None:
    """A missing meter that reports NaN, or a register that breaks for good,
    is held back without quarantining every following poll."""
    never = make_validator(INFOS)
    results = replay(never, [NORMAL | {EXPORT: math.nan}] * 5, T0)
    assert not any(r.quarantined for r in results)
    assert results[-1].values["ppv"] == NORMAL["ppv"]

    breaks = started()
    polls = [NORMAL | {"meter_freq": -28.16, "ppv": 100 + i} for i in range(5)]
    results = replay(breaks, polls, T0 + STEP)
    assert [r.quarantined for r in results] == [True, False, False, False, False]
    assert [r.values["ppv"] for r in results] == [0, 101, 102, 103, 104]
    assert results[-1].values["meter_freq"] == NORMAL["meter_freq"]


# Polls the cross-checks of 0.2.4 discarded on the real installation, at night
# with the house drawing 100-150 W and the meter seeing mostly reactive power.
# Every value comes from one poll; none of these polls was corrupted.
REAL_VALID_POLLS: list[dict[str, float]] = [
    # The inverter's per-phase frequencies scatter while the meter holds 50 Hz.
    {"fgrid": 50.2, "fgrid2": 49.99, "fgrid3": 49.76, "meter_freq": 49.99,
     "backup_f1": 50.2, "backup_f2": 49.99, "backup_f3": 49.76},
    {"fgrid": 49.69, "fgrid2": 49.8, "fgrid3": 49.68, "meter_freq": 49.99,
     "backup_f1": 49.69, "backup_f2": 49.8, "backup_f3": 49.68},
    {"fgrid": 50.03, "fgrid2": 50.21, "fgrid3": 50.33, "meter_freq": 50.01,
     "backup_f1": 50.03, "backup_f2": 50.21, "backup_f3": 50.33},
    {"fgrid": 49.93, "fgrid2": 49.72, "fgrid3": 50.16, "meter_freq": 49.96,
     "backup_f1": 49.93, "backup_f2": 49.72, "backup_f3": 50.16},
    # The power factor of a phase carrying tens of W jumps by hundredths.
    {"meter_power_factor2": -0.107, "meter_apparent_power2": -181.0,
     "meter_active_power2": 7.0},
    {"meter_power_factor2": -0.009, "meter_apparent_power2": -192.0,
     "meter_active_power2": 20.0},
    {"meter_power_factor2": -0.048, "meter_apparent_power2": -337.0,
     "meter_active_power2": 34.0},
    {"meter_power_factor2": -0.06, "meter_apparent_power2": -327.0,
     "meter_active_power2": 1.0},
    # A load switching on: the power factors lag the active power.
    {"meter_power_factor2": -0.433, "meter_apparent_power2": 179.0,
     "meter_active_power2": 0.0, "meter_power_factor3": 0.364,
     "meter_apparent_power3": 251.0, "meter_active_power3": 69.0,
     "meter_power_factor": -0.101, "meter_apparent_power_total": 782.0,
     "meter_active_power_total": 40.0},
    {"meter_power_factor1": -0.263, "meter_apparent_power1": 400.0,
     "meter_active_power1": 6.0, "meter_power_factor2": 0.794,
     "meter_apparent_power2": 277.0, "meter_active_power2": 203.0,
     "meter_power_factor": 0.036, "meter_apparent_power_total": 969.0,
     "meter_active_power_total": 87.0},
    # The meter's total apparent power is the sum of the phase |S|, above the
    # vector sum sqrt(Ptot^2 + Qtot^2) = 581 VA.
    {"meter_apparent_power_total": 675.0, "meter_active_power_total": 2.0,
     "meter_reactive_power_total": 581.0, "meter_apparent_power1": 284.0,
     "meter_apparent_power2": -183.0, "meter_apparent_power3": -208.0},
    # A whole meter block: phase 2 carries ~200 VA of distortion power.
    {"meter_power_factor1": 0.08, "meter_power_factor2": -0.081,
     "meter_power_factor3": -0.039, "meter_power_factor": 0.072,
     "meter_active_power1": 31.0, "meter_active_power2": -23.0,
     "meter_active_power3": -5.0, "meter_active_power_total": 70.0,
     "meter_reactive_power1": 361.0, "meter_reactive_power2": 138.0,
     "meter_reactive_power3": 202.0, "meter_reactive_power_total": 702.0,
     "meter_apparent_power1": 366.0, "meter_apparent_power2": -337.0,
     "meter_apparent_power3": -200.0, "meter_apparent_power_total": 783.0,
     "active_power": 61.0, "active_power_total": 70.0},
]


@pytest.mark.parametrize("poll", REAL_VALID_POLLS, ids=range(len(REAL_VALID_POLLS)))
def test_real_valid_poll_passes_the_cross_checks(poll: dict[str, float]) -> None:
    report = frame_checks(poll, 10_000)
    assert report.evaluated
    assert report.failures == []


@pytest.mark.parametrize(
    "change",
    [
        {"fgrid2": 47.44},  # 50.00 Hz with its low byte off by 256
        {"meter_power_factor2": -0.9},  # 300 VA at 0.9 is 270 W, not 34 W
        {"meter_apparent_power2": -33.7},  # below sqrt(P^2 + Q^2)
        {"meter_apparent_power2": -3_370.0},  # ten times the phase current
        {"meter_apparent_power_total": 7_830.0},
    ],
    ids=lambda c: ",".join(f"{k}={v}" for k, v in c.items()),
)
def test_real_poll_with_a_corrupted_value_still_fails(change: dict[str, float]) -> None:
    base = {**REAL_VALID_POLLS[0], **REAL_VALID_POLLS[-1]}
    base.update({"meter_apparent_power2": -337.0, "meter_active_power2": 34.0,
                 "meter_power_factor2": -0.1})
    assert frame_checks(base, 10_000).failures == []
    assert frame_checks({**base, **change}, 10_000).failures
