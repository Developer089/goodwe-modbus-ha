"""Daily counters (ENERGY_DAILY): resets, rollover, stale values."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging

import pytest

from custom_components.goodwe_modbus.validation import RejectReason

from .helpers import DAY, POLL, TZ, at, make_validator, reasons, run, seed_counters

R = RejectReason
NEXT = DAY + timedelta(days=1)


def seeded(value: float, accepted_at: datetime, **config: object):
    validator = make_validator(**config)
    seed_counters(validator, accepted_at, {"e_day": value}, accepted_at=accepted_at)
    return validator


def test_minus_point_one_sentinel() -> None:
    validator = seeded(4.9, at(11, 59, 50))
    outputs, results = run(validator, "e_day", [5.0, -0.1, 5.1], at(12))
    assert outputs == [5.0, 5.0, 5.1]
    assert reasons(results) == [R.SENTINEL]


def test_midnight_reset_battery_system_online() -> None:
    validator = seeded(19.9, at(23, 59, 40))
    assert validator.process({"e_day": 20.0}, at(23, 59, 50)).values["e_day"] == 20.0
    midnight = at(0, 0, 5, day=NEXT)
    assert validator.midnight_rollover(midnight) == []
    result = validator.process({"e_day": 0.0}, midnight)
    assert result.values["e_day"] == 0.0
    assert result.rejections == []
    assert validator.snapshot()["keys"]["e_day"]["day"] == NEXT.isoformat()


@pytest.mark.parametrize(
    ("now", "accepted"),
    [
        (at(23, 30, 0), True),
        (at(23, 29, 59), False),
        (at(0, 0, 0), True),
        (at(0, 30, 0), True),
        (at(0, 30, 1), False),
        (at(12, 0, 0), False),
    ],
)
def test_window_edges(now: datetime, accepted: bool) -> None:
    validator = seeded(20.0, now - POLL)
    result = validator.process({"e_day": 0.0}, now)
    if accepted:
        assert result.values["e_day"] == 0.0
        assert result.rejections == []
    else:
        assert result.values["e_day"] == 20.0
        assert reasons([result]) == [R.UNEXPECTED_RESET]


@pytest.mark.parametrize("dst_day", [date(2026, 3, 29), date(2026, 10, 25)])
@pytest.mark.parametrize(
    ("hour", "minute", "second", "accepted"),
    [(0, 25, 0, True), (0, 30, 0, True), (0, 30, 1, False), (23, 35, 0, True), (23, 29, 0, False)],
)
def test_window_on_dst_days(
    dst_day: date, hour: int, minute: int, second: int, accepted: bool
) -> None:
    now = at(hour, minute, second, day=dst_day)
    validator = seeded(18.0, now - POLL)
    result = validator.process({"e_day": 0.0}, now)
    assert (result.values["e_day"] == 0.0) is accepted


def test_wide_window_uses_real_elapsed_time_on_spring_forward() -> None:
    # 03:30 CEST on 29 March is 2.5 h after midnight CET (wall clock: 3.5 h).
    now = datetime(2026, 3, 29, 3, 30, tzinfo=TZ)
    validator = seeded(18.0, now - POLL, midnight_window_min=180)
    assert validator.process({"e_day": 0.0}, now).values["e_day"] == 0.0


def test_wide_window_uses_real_elapsed_time_on_fall_back() -> None:
    # The second 02:30 on 25 October is 3.5 h after midnight (wall clock: 2.5 h).
    now = datetime(2026, 10, 25, 2, 30, fold=1, tzinfo=TZ)
    validator = seeded(18.0, now - POLL, midnight_window_min=180)
    assert validator.process({"e_day": 0.0}, now).values["e_day"] == 18.0


def test_mid_day_reset_is_held_then_accepted(caplog: pytest.LogCaptureFixture) -> None:
    """HACS#328: today's PV generation resets to 0 at 13:00 while producing."""
    caplog.set_level(logging.WARNING)
    validator = seeded(7.9, at(12, 59, 50))
    assert validator.process({"e_day": 8.0}, at(13)).values["e_day"] == 8.0
    series = [round(0.01 * i, 2) for i in range(32)]
    outputs, results = run(validator, "e_day", series, at(13, 0, 10))
    assert outputs[:30] == [8.0] * 30
    assert outputs[30:] == [0.3, 0.31]
    # The first drop is evidence of a corrupted frame (whole poll); the
    # persisting lower values are then held per sensor only.
    assert reasons(results) == [R.UNEXPECTED_RESET, R.POLL_QUARANTINE] + [
        R.UNEXPECTED_RESET
    ] * 29
    assert [r.quarantined for r in results].count(True) == 1
    assert "unexpected reset 8 -> 0 awaiting confirmation (0/300 s)" in (
        results[0].rejections[0].detail
    )
    assert "outside the midnight window" in caplog.text


def test_mid_day_reset_with_other_counters_still_resolves() -> None:
    """The first lower poll is hard; the persisting ones are not."""
    validator = make_validator()
    seed_counters(validator, at(13), {"e_day": 8.0, "e_load_day": 9.0})
    now = at(13, 0, 10)
    first = validator.process({"e_day": 0.0, "e_load_day": 0.0}, now)
    assert first.quarantined
    for _ in range(31):
        now += POLL
        result = validator.process({"e_day": 0.0, "e_load_day": 0.0}, now)
        assert not result.quarantined
    assert result.values == {**result.values, "e_day": 0.0, "e_load_day": 0.0}


def test_single_poll_reset_glitch_at_noon() -> None:
    validator = seeded(7.9, at(11, 59, 50))
    outputs, results = run(validator, "e_day", [8.0, 0.0, 8.1], at(12))
    assert outputs == [8.0, 8.0, 8.1]
    assert reasons(results) == [R.UNEXPECTED_RESET, R.POLL_QUARANTINE]


def test_jitter_on_daily_counter() -> None:
    validator = seeded(5.1, at(11, 59, 50))
    outputs, results = run(validator, "e_day", [5.0, 5.1, 5.2], at(12))
    assert outputs == [5.1, 5.1, 5.2]
    assert reasons(results) == []


def test_restart_reset(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    validator = seeded(12.0, at(10))
    now = at(10, 0, 10)
    while now < at(10, 30):
        validator.on_comm_failure(now)
        now += POLL
    series = [round(0.1 + 0.01 * i, 2) for i in range(32)]
    outputs, results = run(validator, "e_day", series, at(10, 30))
    assert outputs[:30] == [12.0] * 30
    assert outputs[30] == 0.4
    assert "reset after inverter restart" in results[0].rejections[0].detail
    assert "after inverter restart" in caplog.text


def test_daily_spike() -> None:
    validator = seeded(5.0, at(11, 59, 50))
    outputs, results = run(validator, "e_day", [30.0, 5.1], at(12))
    assert outputs == [5.0, 5.1]
    assert reasons(results) == [R.SPIKE]


def test_daily_jump_is_not_published_by_repetition() -> None:
    """+4 kWh in 10 s is more than 15 kW can produce: repeating it does not
    make it true. The first poll is discarded as a whole."""
    validator = seeded(5.0, at(11, 59, 50))
    outputs, results = run(validator, "e_day", [5.0, 9.0, 9.0, 9.1, 9.2], at(12))
    assert outputs == [5.0, 5.0, 5.0, 5.0, 5.0]
    assert reasons(results) == [R.SPIKE, R.POLL_QUARANTINE, R.SPIKE, R.SPIKE, R.SPIKE]


def test_daily_jump_that_rated_power_explains_is_accepted_after_five_minutes() -> None:
    """+1 kWh in 10 s is held; it is published only once 15 kW x 1.5 could
    have produced it since the last accepted value (160 s)."""
    validator = seeded(5.0, at(11, 59, 50))
    series = [5.0] + [round(6.0 + 0.001 * i, 3) for i in range(30)]
    outputs, results = run(validator, "e_day", series, at(12))
    first = next(i for i, out in enumerate(outputs) if out > 5.0)
    assert 16 <= first <= 17  # 160-170 s after the last accepted 5.0
    assert outputs[-1] == series[-1]
    assert reasons(results).count(R.POLL_QUARANTINE) == 1


def test_daily_out_of_range() -> None:
    validator = seeded(5.0, at(11, 59, 50))
    outputs, results = run(validator, "e_day", [397.0], at(12))
    assert outputs == [5.0]
    assert reasons(results) == [R.OUT_OF_RANGE]


def test_first_daily_value_needs_confirmation() -> None:
    validator = make_validator()
    outputs, _ = run(validator, "e_day", [3.0, 3.0], at(9))
    assert outputs == [None, 3.0]
    assert validator.snapshot()["keys"]["e_day"]["day"] == DAY.isoformat()


def pv_only_evening() -> object:
    """PV-only inverter: last reading 31.2 at 20:00, then asleep."""
    validator = seeded(31.1, at(19, 59, 50))
    validator.process({"e_day": 31.2}, at(20))
    now = at(20, 0, 10)
    while now < at(20, 10):
        validator.on_comm_failure(now)
        now += POLL
    return validator


def test_pv_only_wake_up_with_stale_value() -> None:
    validator = pv_only_evening()
    assert validator.midnight_rollover(at(0, 0, 10, day=NEXT)) == ["e_day"]
    assert validator.current_values()["e_day"] == 0.0
    assert validator.is_available("e_day", at(0, 0, 10, day=NEXT))
    stale1 = validator.process({"e_day": 31.2}, at(7, 0, day=NEXT))
    stale2 = validator.process({"e_day": 31.3}, at(7, 0, 10, day=NEXT))
    fresh = validator.process({"e_day": 0.1}, at(7, 10, day=NEXT))
    assert [stale1.values["e_day"], stale2.values["e_day"], fresh.values["e_day"]] == [
        0.0,
        0.0,
        0.1,
    ]
    assert reasons([stale1, stale2, fresh]) == [R.STALE_DAILY, R.STALE_DAILY]
    assert not stale1.quarantined
    assert "yesterday" in stale1.rejections[0].detail


def test_stale_value_still_present_at_noon_is_genuine() -> None:
    validator = pv_only_evening()
    validator.midnight_rollover(at(0, 0, 10, day=NEXT))
    morning = validator.process({"e_day": 31.2}, at(11, 59, 59, day=NEXT))
    noon = validator.process({"e_day": 31.2}, at(12, 0, day=NEXT))
    assert morning.values["e_day"] == 0.0
    assert noon.values["e_day"] == 31.2
    assert noon.rejections == []


def test_rollover_needs_offline_inverter() -> None:
    validator = seeded(20.0, at(23, 59))
    assert validator.midnight_rollover(at(0, 0, 30, day=NEXT)) == []
    assert validator.current_values()["e_day"] == 20.0


def test_rollover_is_idempotent_and_keeps_yesterdays_total() -> None:
    validator = pv_only_evening()
    assert validator.midnight_rollover(at(0, 1, day=NEXT)) == ["e_day"]
    assert validator.midnight_rollover(at(0, 2, day=NEXT)) == []
    # Offline for a whole day: the second rollover keeps the closed value.
    day3 = NEXT + timedelta(days=1)
    assert validator.midnight_rollover(at(0, 1, day=day3)) == ["e_day"]
    result = validator.process({"e_day": 31.2}, at(7, day=day3))
    assert reasons([result]) == [R.STALE_DAILY]


def test_rollover_ignores_counters_without_value_and_other_classes() -> None:
    validator = make_validator()
    validator.process({"ppv": 100}, at(20))
    assert validator.midnight_rollover(at(1, day=NEXT)) == []


def test_rollover_does_not_record_zero_as_closed_value() -> None:
    validator = seeded(0.0, at(19))
    assert validator.midnight_rollover(at(0, 1, day=NEXT)) == ["e_day"]
    assert validator.snapshot()["keys"]["e_day"]["day_closed_value"] is None


def test_new_day_without_rollover() -> None:
    """HA was down over midnight and the inverter already reset itself."""
    small = seeded(20.0, at(23, 59, 50))
    assert small.process({"e_day": 0.2}, at(0, 45, day=NEXT)).values["e_day"] == 0.2
    large = seeded(20.0, at(23, 59, 50))
    result = large.process({"e_day": 15.0}, at(0, 45, day=NEXT))
    assert result.values["e_day"] == 20.0
    assert reasons([result]) == [R.UNEXPECTED_RESET]
    rise = seeded(3.0, at(18))
    assert rise.process({"e_day": 12.0}, at(14, day=NEXT)).values["e_day"] == 12.0
