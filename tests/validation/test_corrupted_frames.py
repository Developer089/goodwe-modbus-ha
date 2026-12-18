"""Corrupted but plausible frames from a simulated GoodWe ET.

The simulator (et_sim.py) encodes a physically consistent installation into
real register bytes and the goodwe library decodes them, so a corruption of
the bytes yields exactly what the integration would receive. Two properties
are tested:

* no nonsense value from a corrupted frame reaches the published values
  (state and statistics), and
* not a single valid reading of a realistic day is rejected.
"""

from __future__ import annotations

import random
from collections import Counter, deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("goodwe")

from custom_components.goodwe_modbus.validation import (
    COUNTER_CLASSES,
    DataValidator,
    ValidationResult,
)
from custom_components.goodwe_modbus.validation import RejectReason as R
from custom_components.goodwe_modbus.validation import SensorClass as C

from .et_sim import (
    CORRUPTIONS,
    EtSimulator,
    corrupt,
    decode_all,
    sensor_infos,
)
from .helpers import at, make_validator

POLL_S = 8
DAY_POLLS = 24 * 3600 // POLL_S

# How far a published value may be from the truth before it is "nonsense".
TOLERANCE = {
    C.POWER: 500.0,
    C.VOLTAGE: 15.0,
    C.CURRENT: 3.0,
    C.FREQUENCY: 0.5,
    C.TEMPERATURE: 10.0,
    C.PERCENT: 5.0,
    C.POWER_FACTOR: 0.2,
}
COUNTER_TOLERANCE = 0.5  # kWh; the hours counter: 1.5 h

# Values that a corrupted frame can replace with another *possible* state,
# which no relation in the same frame contradicts: the DC bus of an idle
# inverter, a string that goes dark at dusk, the apparent power register
# (its meaning differs between firmwares), a BMS current limit within its
# step. A leak of one of these is counted, not failed; everything else and
# every counter must be exact.
WEAKLY_CHECKED = frozenset({
    "bus_voltage", "nbus_voltage", "apparent_power",
    "vpv1", "vpv2", "ppv1", "ppv2", "ppv", "house_consumption",
    "battery_charge_limit", "battery_discharge_limit",
})
MAX_WEAK_LEAKS = 8  # per simulated day with ~600 corrupted frames


def validator() -> DataValidator:
    return make_validator(sensor_infos())


def run_polls(
    v: DataValidator,
    sim: EtSimulator,
    start: datetime,
    polls: int,
    on_poll: Callable[[int, dict[str, Any], dict[str, Any], ValidationResult], None]
    | None = None,
    mutate: Callable[[int, dict[str, bytes]], dict[str, bytes] | None] | None = None,
) -> datetime:
    """Poll the simulator every 8 s; ``mutate`` may corrupt or drop a poll."""
    now = start
    for i in range(polls):
        blocks = {k: bytes(b) for k, b in sim.step(now, POLL_S).items()}
        sent = mutate(i, blocks) if mutate else blocks
        if sent is None:
            v.on_comm_failure(now)
        else:
            raw = decode_all(sent)
            result = v.process(raw, now)
            if on_poll:
                on_poll(i, raw, decode_all(blocks) if sent is not blocks else raw, result)
        now += timedelta(seconds=POLL_S)
    return now


def assert_no_rejections(v: DataValidator, results: list[ValidationResult]) -> None:
    rejected = [r for res in results for r in res.rejections]
    assert rejected == [], rejected[:5]
    assert not any(res.quarantined for res in results)
    assert v.stats.disabled_checks == {}


def collect(results: list[ValidationResult]):
    def on_poll(_i, _raw, _truth, result):
        results.append(result)

    return on_poll


# -- a clean day -------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2])
def test_realistic_day_has_no_false_rejection(seed: int) -> None:
    """Night, sunrise, clouds every few minutes, kettle, oven, heat pump,
    11 kW wallbox, full and empty battery, midnight: nothing is rejected."""
    v = validator()
    sim = EtSimulator(seed)
    results: list[ValidationResult] = []
    run_polls(v, sim, at(12), DAY_POLLS + 600, collect(results))
    assert_no_rejections(v, results)
    socs = [res.values.get("battery_soc") for res in results]
    assert max(socs) == 100 and min(socs) <= 12  # full and (nearly) empty


def test_grid_outage_and_return_pass() -> None:
    v = validator()
    sim = EtSimulator(4)
    results: list[ValidationResult] = []
    now = run_polls(v, sim, at(10), 100, collect(results))
    sim.grid_lost = True
    now = run_polls(v, sim, now, 200, collect(results))
    assert results[-1].values["vgrid"] == 0.0
    assert results[-1].values["fgrid"] == 0.0
    assert results[-1].values["backup_ptotal"] > 0
    sim.grid_lost = False
    run_polls(v, sim, now, 100, collect(results))
    assert results[-1].values["fgrid"] > 49
    assert_no_rejections(v, results)


def test_long_communication_outage_is_accepted() -> None:
    """30 minutes without a reply, then the counters have moved on."""
    v = validator()
    sim = EtSimulator(5)
    results: list[ValidationResult] = []

    def mutate(i: int, blocks: dict[str, bytes]) -> dict[str, bytes] | None:
        return None if 100 <= i < 325 else blocks

    run_polls(v, sim, at(11), 400, collect(results), mutate)
    assert_no_rejections(v, results)


def test_restart_mid_day_is_accepted() -> None:
    v = validator()
    sim = EtSimulator(6)
    results: list[ValidationResult] = []
    now = run_polls(v, sim, at(13), 200, collect(results))
    snapshot = v.snapshot()
    # HA is down for 10 minutes; the inverter keeps running.
    for _ in range(75):
        sim.step(now, POLL_S)
        now += timedelta(seconds=POLL_S)
    restored = validator()
    restored.restore(snapshot, now)
    run_polls(restored, sim, now, 200, collect(results))
    assert_no_rejections(restored, results)


# -- fuzz ----------------------------------------------------------------------


class Fuzz:
    """Corrupt every n-th poll and compare the published values to the truth."""

    def __init__(self, seed: int, every: int) -> None:
        self.rng = random.Random(seed + 1000)
        self.every = every
        self.history: deque[dict[str, bytes]] = deque(maxlen=30)
        self.truths: deque[dict[str, Any]] = deque(maxlen=30)
        self.kind: str | None = None
        self.corrupted = 0
        self.quarantined = 0
        self.leaks: list[tuple[str, str, Any, Any]] = []
        self.false_rejections: list[Any] = []
        self.by_kind: Counter[str] = Counter()

    def mutate(self, i: int, blocks: dict[str, bytes]) -> dict[str, bytes]:
        self.kind = None
        if i % self.every == self.every // 2 and self.history:
            block = self.rng.choice(["running"] * 6 + ["meter"] * 3 + ["battery"])
            kind = self.rng.choice(CORRUPTIONS)
            stale = self.history[self.rng.randrange(len(self.history))][block]
            bad = dict(blocks)
            bad[block] = corrupt(self.rng, blocks[block], kind, stale)
            if decode_all(bad) != decode_all(blocks):
                self.kind = kind
                self.history.append(blocks)
                return bad
        self.history.append(blocks)
        return blocks

    def on_poll(self, specs, raw_of: Callable[[], dict[str, Any]]):
        def check(_i, raw: dict[str, Any], truth: dict[str, Any], result: ValidationResult) -> None:
            self.truths.append(truth)
            if self.kind is None:
                if result.rejections:
                    self.false_rejections.extend(result.rejections)
            else:
                self.corrupted += 1
                self.by_kind[self.kind] += 1
                self.quarantined += result.quarantined
            for key, spec in specs.items():
                out, real = result.values.get(key), truth.get(key)
                if not isinstance(out, (int, float)) or not isinstance(real, (int, float)):
                    continue
                cls = spec.sensor_class
                if cls in COUNTER_CLASSES:
                    tol = 1.5 if cls is C.HOURS_TOTAL else COUNTER_TOLERANCE
                    if abs(out - real) > tol:
                        self.leaks.append((key, self.kind or "-", real, out))
                elif self.kind is not None and cls in TOLERANCE:
                    if out != raw.get(key) or abs(out - real) <= TOLERANCE[cls]:
                        continue  # the last valid value is held, or close
                    if cls is C.POWER_FACTOR and abs(truth.get("meter_active_power_total", 0)) < 300:
                        continue  # the power factor of ~0 W is undefined
                    if self.kind == "stale_tail" and any(
                        abs(out - past.get(key, out + 1e9)) <= TOLERANCE[cls]
                        for past in self.truths
                    ):
                        continue  # a real value of the last 4 minutes
                    self.leaks.append((key, self.kind, real, out))

        return check


@pytest.mark.parametrize("seed", [1, 3])
def test_fuzz_day_leaks_no_nonsense_and_rejects_nothing_valid(seed: int) -> None:
    """One poll in 16 corrupted for a whole day (~600 corrupted frames):
    shifted bytes, swapped registers, random bytes, an exception reply
    inside the data, a stale tail. No nonsense is published, no valid
    reading is rejected."""
    v = validator()
    sim = EtSimulator(seed)
    fuzz = Fuzz(seed, every=16)
    run_polls(v, sim, at(0), DAY_POLLS, fuzz.on_poll(v.specs, dict), fuzz.mutate)
    assert fuzz.corrupted > 550
    assert set(fuzz.by_kind) == set(CORRUPTIONS)
    strong = [leak for leak in fuzz.leaks if leak[0] not in WEAKLY_CHECKED]
    weak = [leak for leak in fuzz.leaks if leak[0] in WEAKLY_CHECKED]
    assert strong == []
    assert len(weak) <= MAX_WEAK_LEAKS, weak
    assert fuzz.false_rejections == []
    assert v.stats.disabled_checks == {}
    # Most corrupted frames are discarded as a whole.
    assert fuzz.quarantined / fuzz.corrupted > 0.75


def test_fuzz_counters_never_move_wrongly_under_heavy_corruption() -> None:
    """Every 4th poll corrupted: counters (statistics) stay exact."""
    v = validator()
    sim = EtSimulator(9)
    fuzz = Fuzz(9, every=4)
    run_polls(v, sim, at(6), DAY_POLLS // 2, fuzz.on_poll(v.specs, dict), fuzz.mutate)
    counter_leaks = [leak for leak in fuzz.leaks if leak[1] == "-"]
    assert counter_leaks == []


# -- synthetic corruption, one by one ------------------------------------------


def _noon_validator(seed: int = 1) -> tuple[DataValidator, EtSimulator, datetime]:
    v = validator()
    sim = EtSimulator(seed)
    now = run_polls(v, sim, at(11), 40)
    return v, sim, now


def _process(v: DataValidator, sim: EtSimulator, now: datetime, change) -> ValidationResult:
    blocks = {k: bytes(b) for k, b in sim.step(now, POLL_S).items()}
    raw = decode_all(change(blocks) if callable(change) else blocks)
    if isinstance(change, dict):
        raw.update(change)
    return v.process(raw, now)


@pytest.mark.parametrize("shift", [2, 3, 4])
@pytest.mark.parametrize("block", ["running", "meter", "battery"])
def test_shifted_block_is_discarded(shift: int, block: str) -> None:
    v, sim, now = _noon_validator()
    before = dict(v.current_values())

    def change(blocks: dict[str, bytes]) -> dict[str, bytes]:
        data = blocks[block]
        at_ = 10 if block != "battery" else 6
        blocks[block] = (data[:at_] + bytes(shift) + data[at_:])[: len(data)]
        return blocks

    result = _process(v, sim, now, change)
    assert result.quarantined
    assert result.values == {k: before[k] for k in result.values}


@pytest.mark.parametrize(
    "change",
    [
        {"vgrid3": 202.5},  # one byte off by 25.6 V
        {"ppv1": 1_200},  # string power that V x I contradicts
        {"pbattery1": -2_000},
        {"fgrid2": 49.19},
        {"meter_active_power_total": 3_075},
        {"bus_voltage": 0.0},
        {"apparent_power": 0},
        {"igrid": 30.0},
        {"pgrid": 2_500, "pgrid2": -1_170},  # swapped bytes, sum kept
    ],
    ids=lambda c: ",".join(c),
)
def test_plausible_but_inconsistent_value_discards_the_poll(change: dict) -> None:
    v, sim, now = _noon_validator()
    result = _process(v, sim, now, change)
    assert result.quarantined
    for key, value in change.items():
        assert result.values[key] != value


def test_lasting_inconsistency_is_held_then_unavailable_never_published() -> None:
    """A string power that V x I keeps contradicting is never published;
    after the grace period the entity becomes unavailable."""
    v, sim, now = _noon_validator()
    published = []
    for _ in range(39):  # just below the auto-disable
        result = _process(v, sim, now, {"ppv1": 1_200})
        published.append(result.values["ppv1"])
        now += timedelta(seconds=POLL_S)
    assert 1_200 not in published
    assert not v.is_available("ppv1", now)
    assert v.is_available("ppv2", now)
    assert any(r.reason is R.INCONSISTENT for r in v.stats.recent)


def test_relation_that_stays_broken_is_disabled_after_40_polls() -> None:
    """A real lasting state (another register meaning) frees the keys."""
    v, sim, now = _noon_validator()
    for _ in range(45):
        result = _process(v, sim, now, {"ppv1": 1_200})
        now += timedelta(seconds=POLL_S)
    assert "pv1_power" in v.stats.disabled_checks
    assert result.values["ppv1"] == 1_200
    assert "pv1_power" in v.snapshot()["stats"]["disabled_checks"]


def test_out_of_range_value_is_never_published_even_after_grace() -> None:
    v, sim, now = _noon_validator()
    for _ in range(60):  # 8 minutes
        result = _process(v, sim, now, {"pbattery1": 30_000})
        assert result.values["pbattery1"] != 30_000
        now += timedelta(seconds=POLL_S)
    assert not v.is_available("pbattery1", now)


# -- inverter clock ------------------------------------------------------------


def _with_clock(blocks: dict[str, bytes], when: datetime) -> dict[str, bytes]:
    data = bytearray(blocks["running"])
    data[0:6] = bytes(
        [when.year - 2000, when.month, when.day, when.hour, when.minute, when.second]
    )
    blocks["running"] = bytes(data)
    return blocks


@pytest.mark.parametrize(
    "clock",
    [
        lambda now: now.replace(year=2087),  # far future
        lambda now: now.replace(year=2001),  # far past
        lambda now: now + timedelta(hours=3),  # sudden jump
        lambda now: now - timedelta(minutes=20),
    ],
    ids=["future", "past", "jump_forward", "jump_back"],
)
def test_nonsense_inverter_clock_discards_the_poll(clock) -> None:
    v, sim, now = _noon_validator()
    local = now.astimezone(now.tzinfo).replace(tzinfo=None)
    result = _process(v, sim, now, lambda b: _with_clock(b, clock(local)))
    assert result.quarantined
    assert result.values["timestamp"] == (local - timedelta(seconds=POLL_S))


def test_inverter_clock_set_by_the_owner_is_accepted_after_confirmation() -> None:
    """A lasting new offset: only the first poll is discarded, the clock
    is published once two further polls confirm the offset."""
    v, sim, now = _noon_validator()
    accepted, quarantined = [], []
    for _ in range(4):
        local = now.replace(tzinfo=None) + timedelta(minutes=17)
        result = _process(v, sim, now, lambda b, t=local: _with_clock(b, t))
        accepted.append(result.values["timestamp"] == local)
        quarantined.append(result.quarantined)
        now += timedelta(seconds=POLL_S)
    assert accepted == [False, False, True, True]
    assert quarantined == [True, False, False, False]


# -- per-key physics -----------------------------------------------------------


def test_soc_cannot_rise_faster_than_the_battery_charges() -> None:
    """56 -> 75 % in 8 s needs 1.5 MW on a 10 kWh battery: rejected."""
    v, sim, now = _noon_validator()
    soc = v.current_values()["battery_soc"]
    result = _process(v, sim, now, {"battery_soc": soc + 19})
    assert result.values["battery_soc"] == soc
    assert any(r.key == "battery_soc" for r in result.rejections)


def test_counter_rise_without_power_is_rejected_at_night() -> None:
    """+0.3 kWh of PV generation at 2 a.m. (ppv 0) is impossible."""
    v = validator()
    sim = EtSimulator(1)
    now = run_polls(v, sim, at(2), 40)
    e_total = v.current_values()["e_total"]
    result = _process(v, sim, now, {"e_total": e_total + 0.3})
    assert result.values["e_total"] == e_total
    assert result.quarantined


def test_small_counter_jump_is_never_published() -> None:
    """+100 kWh in 8 s on a 10 kW inverter, repeated for 30 minutes."""
    v, sim, now = _noon_validator()
    base = v.current_values()["e_total_exp"]
    for _ in range(225):
        blocks = {k: bytes(b) for k, b in sim.step(now, POLL_S).items()}
        raw = decode_all(blocks)
        raw["e_total_exp"] = raw["e_total_exp"] + 100
        result = v.process(raw, now)
        assert result.values["e_total_exp"] < base + 10
        now += timedelta(seconds=POLL_S)
