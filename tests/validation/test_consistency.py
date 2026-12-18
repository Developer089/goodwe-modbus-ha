"""Cross-checks within one poll (consistency.py), one by one.

Every check gets a consistent frame that passes and a corrupted but
plausible frame (each value within its own range) that it rejects.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

pytest.importorskip("goodwe")

from custom_components.goodwe_modbus.consistency import frame_checks

from .et_sim import EtSimulator, decode_all
from .helpers import at

RATED = 10_000


def _numbers(raw: dict[str, Any]) -> dict[str, float]:
    return {
        k: float(v)
        for k, v in raw.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def _frames(hours: range, seed: int = 3) -> list[dict[str, float]]:
    """Frames of a simulated day, every 10 minutes of ``hours``."""
    sim = EtSimulator(seed)
    now = at(0)
    frames = []
    for i in range(24 * 450):
        raw = decode_all(sim.step(now, 8))
        local = now
        if local.hour in hours and i % 75 == 0:
            frames.append(_numbers(raw))
        now += timedelta(seconds=8)
    return frames


@pytest.fixture(scope="module")
def noon() -> dict[str, float]:
    """A noon frame: PV producing, battery charging at full power."""
    sim = EtSimulator(1)
    now = at(11)
    raw: dict[str, Any] = {}
    for _ in range(3):
        raw = decode_all(sim.step(now, 8))
        now += timedelta(seconds=8)
    return _numbers(raw)


def test_every_check_passes_over_a_simulated_day() -> None:
    """Night, morning, clouds, kettle, oven, wallbox: no check ever fails."""
    for frame in _frames(range(24)):
        report = frame_checks(frame, RATED)
        assert report.failures == [], report.failures


def test_noon_frame_evaluates_the_checks(noon: dict[str, float]) -> None:
    report = frame_checks(noon, RATED)
    assert report.failures == []
    for name in (
        "pv1_power", "battery_power", "ac1_power", "ac1_current",
        "inverter_phase_sum", "load_phase_sum", "meter_phase_sum_32",
        "dc_ac_balance", "grid1_frequency", "frequency_agreement",
        "grid_phase_voltages", "backup1_voltage", "meter_triangle",
        "meter_power_factor", "grid_power_meter_active_power_total",
        "meter_active_registers", "dc_bus_voltage", "battery_voltage",
    ):
        assert name in report.evaluated, name


# (check, corrupted values) — each value alone is within its own range.
CORRUPTED: list[tuple[str, dict[str, float]]] = [
    ("pv1_power", {"ppv1": 1_200.0}),  # 583 V x 8 A is 4.7 kW
    ("pv1_power", {"vpv1": 0.0}),  # 8 A without voltage
    ("pv2_power", {"ipv2": 1.3}),  # swapped decimal byte
    ("battery_power", {"pbattery1": -2_000.0}),  # 52 V x 153 A is 8 kW
    ("battery_power", {"vbattery1": 5.2}),  # shifted by one byte
    ("ac1_power", {"pgrid": 2_500.0, "pgrid2": -1_165.0}),  # sum unchanged
    ("ac1_current", {"igrid": 30.0}),  # 7 kVA for 165 W
    ("inverter_phase_sum", {"total_inverter_power": 2_495.0}),
    ("load_phase_sum", {"load_p2": 1_400.0}),
    ("meter_phase_sum", {"active_power2": 2_025.0}),
    ("meter_phase_sum_32", {"meter_active_power_total": 3_075.0}),
    ("dc_ac_balance", {"ppv": 4_525.0}),  # strings still say 8.5 kW
    ("grid1_frequency", {"fgrid": 0.0}),  # grid present
    ("grid1_voltage_present", {"vgrid": 0.0}),  # 50 Hz without voltage
    ("frequency_agreement", {"fgrid2": 47.44}),  # low byte off by 256
    ("grid_phase_voltages", {"vgrid3": 202.5}),  # 25.6 V byte error
    ("backup1_voltage", {"backup_v1": 253.2}),
    ("backup1_current", {"backup_i1": 19.2}),  # no backup power
    ("backup1_frequency", {"backup_f1": 0.0}),
    ("dc_bus_voltage", {"bus_voltage": 0.0}),
    ("dc_nbus_voltage", {"nbus_voltage": 0.0}),
    ("battery_voltage", {"vbattery1": 0.0, "ibattery1": 0.0, "pbattery1": 0.0}),
    ("inverter_apparent_power", {"apparent_power": 0.0}),
    ("ups_load", {"ups_load": 67.0}),
    ("meter_triangle", {"meter_apparent_power_total": 1_168.0}),
    ("meter1_triangle", {"meter_reactive_power1": -7_680.0}),
    ("meter_power_factor", {"meter_power_factor": 0.95}),
    ("grid_power_meter_active_power_total", {"active_power": 3_074.0}),
    ("meter_active_registers", {"active_power_total": 1_075.0,
                                "active_power1": 1_025.0}),
    ("meter_reactive_registers", {"reactive_power_total": -2_410.0}),
]


@pytest.mark.parametrize(("check", "change"), CORRUPTED, ids=[c for c, _ in CORRUPTED])
def test_corrupted_frame_fails_its_check(
    noon: dict[str, float], check: str, change: dict[str, float]
) -> None:
    frame = {**noon, **change}
    report = frame_checks(frame, RATED)
    failed = {f.check for f in report.failures}
    assert check in failed, report.failures
    failure = next(f for f in report.failures if f.check == check)
    assert set(change) & set(failure.keys) or check in (
        "ac1_power", "dc_ac_balance", "meter_active_registers",
    )


def test_missing_keys_skip_a_check(noon: dict[str, float]) -> None:
    frame = {k: v for k, v in noon.items() if k != "ipv1"}
    report = frame_checks(frame, RATED)
    assert "pv1_power" not in report.evaluated


def test_disabled_check_is_not_evaluated(noon: dict[str, float]) -> None:
    frame = {**noon, "ppv1": 1_200.0}
    report = frame_checks(frame, RATED, enabled=lambda name: name != "pv1_power")
    assert "pv1_power" not in report.evaluated
    assert "pv1_power" not in {f.check for f in report.failures}


def test_grid_outage_frame_passes(noon: dict[str, float]) -> None:
    """Grid lost: voltage, frequency, current and grid power 0, backup feeds."""
    frame = dict(noon)
    for k in ("vgrid", "vgrid2", "vgrid3", "fgrid", "fgrid2", "fgrid3",
              "igrid", "igrid2", "igrid3", "meter_freq"):
        frame[k] = 0.0
    for k in ("pgrid", "pgrid2", "pgrid3", "total_inverter_power", "active_power",
              "active_power1", "active_power2", "active_power3", "active_power_total",
              "meter_active_power1", "meter_active_power2", "meter_active_power3",
              "meter_active_power_total"):
        frame[k] = 0.0
    frame.update(
        backup_p1=1_000.0, backup_p2=1_000.0, backup_p3=1_000.0, backup_ptotal=3_000.0,
        backup_i1=4.3, backup_i2=4.3, backup_i3=4.4, ups_load=30.0,
        backup_v1=230.0, backup_v2=230.0, backup_v3=230.0,
        backup_f1=50.0, backup_f2=50.0, backup_f3=50.0,
        ppv=3_500.0, ppv1=1_925.0, ipv1=3.3, ppv2=1_575.0, ipv2=2.7,
        pbattery1=0.0, ibattery1=0.0,
        meter_reactive_power1=0.0, meter_reactive_power2=0.0, meter_reactive_power3=0.0,
        meter_reactive_power_total=0.0, reactive_power_total=0.0,
        meter_apparent_power1=0.0, meter_apparent_power2=0.0, meter_apparent_power3=0.0,
        meter_apparent_power_total=0.0,
    )
    report = frame_checks(frame, RATED)
    assert report.failures == [], report.failures
