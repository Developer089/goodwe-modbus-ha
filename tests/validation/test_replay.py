"""Replayed day-long sequences modelled on the reports in docs/research.md."""

from __future__ import annotations

from datetime import datetime, timedelta
import math

from custom_components.goodwe_modbus.validation import RejectReason, ValidationResult

from .helpers import DAY, at, make_validator, reasons, seed_counters

R = RejectReason
NEXT = DAY + timedelta(days=1)
STEP = timedelta(seconds=30)


def pv_curve(now: datetime) -> float:
    """Clear-sky PV power of a 10 kW array, 06:00-20:00, in W."""
    hour = now.hour + now.minute / 60
    if hour < 6 or hour > 20:
        return 0.0
    return 9_000 * math.sin(math.pi * (hour - 6) / 14)


def test_pv_only_inverter_full_day_with_night_shutdown() -> None:
    """DT inverter: asleep at night (no answer), wakes with 0 W and yesterday's
    e_day, clouds in the afternoon, goes to sleep again in the evening."""
    validator = make_validator()
    seed_counters(
        validator, at(19, 59), {"e_total": 20_000.0, "e_day": 31.2}, accepted_at=at(19, 59)
    )
    results: list[ValidationResult] = []
    outputs_total: list[float] = []
    outputs_day: list[float] = []
    now = at(20)
    end = at(20, 30, day=NEXT)
    e_total = 20_000.0
    e_day = 0.0
    while now < end:
        validator.midnight_rollover(now)
        hour = now.hour + now.minute / 60
        if now.date() == DAY or hour < 6.5 or hour >= 20.25:
            validator.on_comm_failure(now)  # asleep: no answer at all
        else:
            if hour < 6.75:
                # Just woke up: 0 W, no temperature yet, yesterday's e_day.
                raw = {"ppv": 0, "e_day": 31.2, "e_total": e_total, "vgrid": 0,
                       "fgrid": 0, "temperature": 65535, "work_mode": "Wait"}
            else:
                power = pv_curve(now)
                if 14 <= now.hour < 16 and (now.minute * 2 + now.second // 30) % 2:
                    power *= 0.08  # clouds: power collapses every other poll
                produced = power * STEP.total_seconds() / 3_600_000
                e_total += produced
                e_day += produced
                raw = {
                    "ppv": round(power),
                    "e_day": round(e_day, 1),
                    "e_total": round(e_total, 1),
                    "vgrid": 231.0,
                    "fgrid": 50.0,
                    "temperature": 35.0,
                    "work_mode": "Normal",
                }
            result = validator.process(raw, now)
            results.append(result)
            outputs_total.append(result.values["e_total"])
            outputs_day.append(result.values["e_day"])
        now += STEP

    hard = [
        rej for res in results for rej in res.rejections
        if rej.reason not in (R.STALE_DAILY, R.SENTINEL, R.NOT_NUMERIC)
    ]
    assert hard == []
    assert not any(res.quarantined for res in results)
    assert all(b >= a for a, b in zip(outputs_total, outputs_total[1:]))
    # The daily counter starts the morning at 0 (never 31.2) and only rises.
    assert outputs_day[0] == 0.0
    assert all(b >= a for a, b in zip(outputs_day, outputs_day[1:]))
    assert outputs_day[-1] == round(e_day, 1)
    assert reasons(results).count(R.STALE_DAILY) == 30
    assert validator.current_values()["e_total"] == round(e_total, 1)
    # Night: instantaneous values become unavailable, counters do not.
    night = at(3, day=NEXT)
    assert validator.is_available("e_total", night)
    assert validator.is_available("e_day", night)


def test_hybrid_battery_day_without_false_rejections() -> None:
    """ET hybrid: battery switches between charging and discharging, loads
    switch on and off, the grid flips between import and export."""
    validator = make_validator()
    counters = {
        "e_total": 5_000.0,
        "e_bat_charge_total": 800.0,
        "e_bat_discharge_total": 750.0,
        "e_total_imp": 3_000.0,
        "e_total_exp": 2_000.0,
        "e_load_total": 6_000.0,
        "e_day": 0.0,
        "e_load_day": 0.0,
    }
    seed_counters(validator, at(0), counters, accepted_at=at(0))
    soc = 50.0
    now = at(0)
    pattern = [
        # (pv W, battery W (+ discharge / - charge), load W)
        (0, 400, 400), (0, 2_500, 2_600), (3_000, -2_000, 900), (8_000, -5_000, 2_500),
        (8_500, -9_000, 300), (9_000, 8_000, 16_000), (1_000, 9_500, 4_000),
        (7_000, -6_000, 1_200), (500, 3_000, 3_400), (0, 0, 250),
    ]
    results = []
    for i in range(2_880):  # 24 h at 30 s
        now = at(0) + STEP * (i + 1)
        pv, battery, load = pattern[(i // 7) % len(pattern)]
        grid = pv + battery - load  # + export / - import
        hours = STEP.total_seconds() / 3600
        counters["e_total"] += pv * hours / 1000
        counters["e_day"] += pv * hours / 1000
        counters["e_load_total"] += load * hours / 1000
        counters["e_load_day"] += load * hours / 1000
        if battery > 0:
            counters["e_bat_discharge_total"] += battery * hours / 1000
        else:
            counters["e_bat_charge_total"] += -battery * hours / 1000
        if grid > 0:
            counters["e_total_exp"] += grid * hours / 1000
        else:
            counters["e_total_imp"] += -grid * hours / 1000
        soc = min(100.0, max(5.0, soc - battery * hours / 100))
        raw = {key: round(value, 1) for key, value in counters.items()}
        raw.update(
            ppv=pv, pbattery1=battery, house_consumption=load, active_power=grid,
            battery_soc=round(soc), ibattery1=round(battery / 52, 1), vbattery1=52.0,
            temperature=38.0, battery_temperature=24.0, fgrid=50.02, vgrid=232.0,
        )
        results.append(validator.process(raw, now))
    assert [rej for res in results for rej in res.rejections] == []
    final = results[-1].values
    for key, value in counters.items():
        assert final[key] == round(value, 1)


def test_hacs441_garbage_block_every_few_hours() -> None:
    """Two counters jump by multiples of 25.6 kWh for one poll, then return."""
    validator = make_validator()
    seed_counters(validator, at(0), {"e_bat_charge_total": 1.5, "e_bat_discharge_total": 7.0})
    now = at(0)
    charge, discharge = 1.5, 7.0
    shown_charge = []
    for i in range(1, 1000):
        now = at(0) + timedelta(seconds=10 * i)
        charge = round(charge + 0.01, 2)
        discharge = round(discharge + 0.005, 3)
        raw = {"e_bat_charge_total": charge, "e_bat_discharge_total": discharge}
        if i % 97 == 0:
            raw = {"e_bat_charge_total": charge + 25.6 * 174, "e_bat_discharge_total": discharge + 256}
        result = validator.process(raw, now)
        shown_charge.append(result.values["e_bat_charge_total"])
        assert result.values["e_bat_charge_total"] <= charge + 1e-9
    assert all(b >= a for a, b in zip(shown_charge, shown_charge[1:]))
    assert validator.stats.rejected_polls == 1000 // 97
    assert validator.stats.by_reason["poll_quarantine"] == 1000 // 97
