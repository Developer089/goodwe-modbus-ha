"""Lifetime counters (ENERGY_TOTAL, HOURS_TOTAL)."""

from __future__ import annotations

from datetime import timedelta
import logging
import random

import pytest

from custom_components.goodwe_modbus.validation import RejectReason, Strictness

from .helpers import POLL, at, make_validator, reasons, run, seed_counters

R = RejectReason
T0 = at(12)


def seeded(key: str, value: float, **config: object):
    validator = make_validator(**config)
    seed_counters(validator, T0 - POLL, {key: value})
    return validator


# --- worked examples of architecture.md 3.10 --------------------------------


def test_byte_shift_spike() -> None:
    """HACS#441: e_bat_charge_total 1.5 -> 4454.4 -> 1.5."""
    validator = seeded("e_bat_charge_total", 1.5)
    outputs, results = run(validator, "e_bat_charge_total", [1.5, 4454.4, 1.5], T0)
    assert outputs == [1.5, 1.5, 1.5]
    # x3000 the allowance: impossible, the whole poll is discarded.
    assert reasons(results) == [R.SPIKE, R.POLL_QUARANTINE]
    rejection = results[1].rejections[0]
    assert rejection.raw == 4454.4 and rejection.last_valid == 1.5
    assert rejection.detail.startswith("rise 4452.9 > physical limit 0.5 in 10 s")
    assert results[2].pending == {}


def test_dip_to_zero() -> None:
    """goodwe#4: e_total 1000.0, 0, 1000.0."""
    validator = seeded("e_total", 1000.0)
    outputs, results = run(validator, "e_total", [1000.0, 0, 1000.0], T0)
    assert outputs == [1000.0, 1000.0, 1000.0]
    assert reasons(results) == [R.DECREASE, R.POLL_QUARANTINE]


def test_minus_point_one_on_lifetime_counter() -> None:
    validator = seeded("e_total", 1000.0)
    outputs, results = run(validator, "e_total", [1000.0, -0.1, -5, 1000.1], T0)
    assert outputs == [1000.0, 1000.0, 1000.0, 1000.1]
    # -0.1 is a no-data marker; -5 is no marker but an impossible energy.
    assert reasons(results) == [R.SENTINEL, R.OUT_OF_RANGE]


def test_restart_after_two_hours_offline() -> None:
    """Allowed: 15 kW x 2 h x 1.5 = 45 kWh."""
    validator = make_validator()
    seed_counters(validator, T0, {"e_total": 1000.0}, accepted_at=T0 - timedelta(hours=2))
    result = validator.process({"e_total": 1012.0}, T0)
    assert result.values["e_total"] == 1012.0
    assert result.rejections == []


def test_restart_with_garbage_first_read() -> None:
    validator = make_validator()
    seed_counters(validator, T0, {"e_total": 1000.0}, accepted_at=T0 - timedelta(minutes=2))
    outputs, results = run(validator, "e_total", [26600.0, 1000.1], T0)
    assert outputs == [1000.0, 1000.1]
    assert reasons(results) == [R.SPIKE]


def test_genuine_counter_reset_is_rebased(caplog: pytest.LogCaptureFixture) -> None:
    validator = seeded("e_total", 1000.0)
    caplog.set_level(logging.WARNING)
    minute = timedelta(minutes=1)
    outputs = []
    all_results = []
    now = T0
    # 61 minutes of 5.0, then the replacement inverter starts producing.
    for i in range(62):
        result = validator.process({"e_total": 5.0}, now)
        outputs.append(result.values["e_total"])
        all_results.append(result)
        now += minute
    assert outputs == [1000.0] * 62
    assert validator.stats.rebased == {"e_total": 995.0}
    # Only the first lower reading is a hard rejection; the rest persist.
    assert reasons(all_results).count(R.DECREASE) == 60
    assert "counter reset detected" in caplog.text
    for raw in (5.2, 5.5, 6.0):
        result = validator.process({"e_total": raw}, now)
        now += minute
    assert result.values["e_total"] == 1001.0
    snap = validator.snapshot()
    assert snap["keys"]["e_total"]["offset"] == 995.0
    assert snap["stats"]["rebased"] == {"e_total": 995.0}


def test_lower_value_that_returns_is_not_rebased() -> None:
    validator = seeded("e_total", 1000.0)
    minute = timedelta(minutes=1)
    now = T0
    for _ in range(30):
        validator.process({"e_total": 5.0}, now)
        now += minute
    result = validator.process({"e_total": 1000.2}, now)
    assert result.values["e_total"] == 1000.2
    assert validator.stats.rebased == {}
    # A new dip starts the persistence timer from scratch.
    for _ in range(40):
        now += minute
        result = validator.process({"e_total": 7.0}, now)
    assert result.values["e_total"] == 1000.2
    assert validator.stats.rebased == {}


def test_rebase_track_restarts_when_lower_values_are_not_monotonic() -> None:
    validator = seeded("e_total", 1000.0)
    minute = timedelta(minutes=1)
    now = T0
    for i in range(70):
        # Alternating garbage never forms a monotonic track.
        validator.process({"e_total": 5.0 if i % 2 else 300.0}, now)
        now += minute
    assert validator.current_values()["e_total"] == 1000.0
    assert validator.stats.rebased == {}


def test_jitter_decrease_is_held_without_rejection() -> None:
    """HACS#214: 5.1 then 5.0 must not reach HA."""
    validator = seeded("e_load_total", 5.1)
    outputs, results = run(validator, "e_load_total", [5.0, 5.05, 5.1, 5.2], T0)
    assert outputs == [5.1, 5.1, 5.1, 5.2]
    assert reasons(results) == []


def test_first_value_without_baseline_needs_confirmation() -> None:
    validator = make_validator()
    validator.process({"e_total": 1000.0}, T0 - POLL)
    assert not validator.is_available("e_total", T0)
    outputs, results = run(validator, "e_total", [1000.0, 1000.1], T0)
    assert outputs == [1000.0, 1000.1]
    assert reasons(results) == []
    assert validator.is_available("e_total", T0)
    fresh = make_validator()
    assert fresh.process({"e_total": 5.0}, T0).pending == {"e_total": 0}


def test_garbage_first_value_is_replaced() -> None:
    validator = make_validator()
    outputs, _ = run(validator, "e_total", [26600.0, 1000.0, 1000.0, 1000.1], T0)
    assert outputs == [None, None, 1000.0, 1000.1]


def test_first_value_strict_needs_four_polls() -> None:
    validator = make_validator(strictness=Strictness.STRICT)
    outputs, _ = run(validator, "e_total", [10.0, 10.0, 10.0, 10.0], T0)
    assert outputs == [None, None, None, 10.0]


def test_first_value_confirm_one_is_immediate() -> None:
    validator = make_validator(confirm_polls=1)
    outputs, _ = run(validator, "e_total", [10.0, 10.1, 40.0], T0)
    # The first value needs no confirmation; +30 kWh in 10 s is still nonsense.
    assert outputs == [10.0, 10.1, 10.1]


def test_impossible_jump_is_never_published_by_repetition(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """+100 kWh in 10 s cannot be energy, however often it repeats. If it
    persists for an hour, the counter continues from 1000 with an offset."""
    caplog.set_level(logging.WARNING)
    validator = seeded("e_total", 1000.0)
    series = [1000.0] + [round(1100.0 + 0.001 * i, 3) for i in range(370)]
    outputs, results = run(validator, "e_total", series, T0)
    assert reasons(results[:3]) == [R.SPIKE, R.POLL_QUARANTINE, R.SPIKE]
    assert all(out == 1000.0 for out in outputs[:360])
    assert all(b >= a for a, b in zip(outputs, outputs[1:]))
    assert outputs[-1] < 1000.1
    assert "counter jump detected" in caplog.text
    assert "e_total" in validator.stats.rebased


def test_spike_candidate_dropped_by_lower_value() -> None:
    validator = seeded("e_total", 1000.0)
    outputs, results = run(validator, "e_total", [1100.0, 1099.0, 1000.2], T0)
    # 1099 is below the candidate: dropped, then a new spike vs 1000.0.
    assert outputs == [1000.0, 1000.0, 1000.2]
    assert reasons(results) == [R.SPIKE, R.SPIKE]


def test_allowance_grows_with_elapsed_time() -> None:
    hour = timedelta(hours=1)
    ok = make_validator()
    seed_counters(ok, T0, {"e_total": 100.0}, accepted_at=T0 - hour)
    assert ok.process({"e_total": 122.4}, T0).values["e_total"] == 122.4  # < 22.5
    too_much = make_validator()
    seed_counters(too_much, T0, {"e_total": 100.0}, accepted_at=T0 - hour)
    result = too_much.process({"e_total": 123.0}, T0)
    assert result.values["e_total"] == 100.0
    assert reasons([result]) == [R.SPIKE]


def test_grid_counter_uses_grid_limit() -> None:
    hour = timedelta(hours=1)
    validator = make_validator()
    seed_counters(validator, T0, {"e_total_imp": 100.0}, accepted_at=T0 - hour)
    # 50 kW x 1 h x 1.5 = 75 kWh
    assert validator.process({"e_total_imp": 170.0}, T0).values["e_total_imp"] == 170.0


def test_out_of_range_lifetime_counter() -> None:
    validator = seeded("e_total", 1000.0)
    outputs, results = run(validator, "e_total", [10_000_001.0, 1000.0], T0)
    assert outputs == [1000.0, 1000.0]
    assert reasons(results) == [R.OUT_OF_RANGE]


def test_hours_counter() -> None:
    validator = seeded("h_total", 5000)
    outputs, results = run(validator, "h_total", [5000, 5001, 5001, 5009, 5001, 4000], T0)
    assert outputs == [5000, 5001, 5001, 5001, 5001, 5001]
    assert reasons(results) == [R.SPIKE, R.POLL_QUARANTINE, R.DECREASE, R.POLL_QUARANTINE]


def test_hours_counter_hourly_increment_over_long_polls() -> None:
    validator = seeded("h_total", 5000)
    outputs, results = run(validator, "h_total", [5001, 5002, 5003], T0, step=timedelta(hours=1))
    assert outputs == [5001, 5002, 5003]
    assert reasons(results) == []


def test_numeric_string_counter_and_rounding() -> None:
    validator = seeded("e_total", 1000.0)
    outputs, _ = run(validator, "e_total", ["1000.1234567", 1000.2], T0)
    assert outputs == [1000.123, 1000.2]


@pytest.mark.parametrize("seed", range(8))
def test_random_glitches_never_break_monotonicity(seed: int) -> None:
    """Property: whatever garbage is injected, the output stays monotonic and
    never gains more than the true increase plus the minimum step."""
    rng = random.Random(seed)
    validator = make_validator()
    true_value = 1234.5
    seed_counters(validator, T0 - POLL, {"e_total": true_value, "e_bat_charge_total": 50.0})
    start_out = true_value
    now = T0
    previous = true_value
    glitched_last = False
    battery_true = 50.0
    for _ in range(2000):
        # At most 0.1 kWh per 10 s poll, 9 kWh/h on average: within 15 kW.
        true_value = round(true_value + rng.choice((0, 0, 0, 0.1)), 1)
        battery_true = round(battery_true + rng.choice((0, 0.1)), 1)
        raw_e, raw_b = true_value, battery_true
        if not glitched_last and rng.random() < 0.15:
            glitch = rng.choice(("zero", "neg", "shift", "sentinel", "none", "jitter", "both"))
            if glitch == "zero":
                raw_e = 0
            elif glitch == "neg":
                raw_e = -0.1
            elif glitch == "shift":
                raw_e = round(true_value + 25.6 * rng.randint(1, 200), 1)
            elif glitch == "sentinel":
                raw_e = 6553.5
            elif glitch == "none":
                raw_e = None
            elif glitch == "jitter":
                raw_e = round(true_value - 0.1, 1)
            else:
                raw_e = round(true_value + 256 * rng.randint(1, 9), 1)
                raw_b = round(battery_true + 25.6, 1)
            glitched_last = True
        else:
            glitched_last = False
        result = validator.process({"e_total": raw_e, "e_bat_charge_total": raw_b}, now)
        out = result.values["e_total"]
        assert out >= previous - 1e-9
        assert result.values["e_bat_charge_total"] <= battery_true + 1e-9
        previous = out
        now += POLL
    assert previous - start_out <= true_value - start_out + 0.5
    assert previous >= true_value - 0.2
