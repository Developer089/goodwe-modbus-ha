"""Classification, limits, configuration and rated-power parsing."""

from __future__ import annotations

import pytest

from custom_components.goodwe_modbus.validation import (
    SensorClass,
    SensorInfo,
    Strictness,
    ValidationConfig,
    build_spec,
    classify,
    kind_limit_w,
    parse_rated_power,
    resolve_rated_power,
)

from .helpers import ET_INFOS, info, make_validator

C = SensorClass


@pytest.mark.parametrize(
    ("sensor", "expected"),
    [
        (info("e_day", "kWh", "PV"), C.ENERGY_DAILY),
        (info("e_load_day", "kWh"), C.ENERGY_DAILY),
        (info("e_bat_charge_today", "kWh", "BAT", "Today Battery Charge"), C.ENERGY_DAILY),
        (info("e_total", "kWh", "PV"), C.ENERGY_TOTAL),
        (info("meter_e_total_exp", "kWh", "GRID"), C.ENERGY_TOTAL),
        (info("h_total", "h"), C.HOURS_TOTAL),
        (info("work_time", "h"), C.OTHER),
        (info("ppv", "W", "PV"), C.POWER),
        (info("pgrid", "kW", "AC"), C.POWER),
        (info("apparent_power", "VA", "AC"), C.POWER),
        (info("reactive_power", "var", "AC"), C.POWER),
        (info("vgrid", "V", "AC"), C.VOLTAGE),
        (info("igrid", "A", "AC"), C.CURRENT),
        (info("leak_current", "mA"), C.CURRENT),
        (info("fgrid", "Hz", "AC"), C.FREQUENCY),
        (info("temperature", "C"), C.TEMPERATURE),
        (info("temperature2", "°C"), C.TEMPERATURE),
        (info("battery_soc", "%", "BAT"), C.PERCENT),
        (info("power_factor", ""), C.POWER_FACTOR),
        (info("meter_power_factor1", "", "GRID"), C.POWER_FACTOR),
        (info("work_mode", ""), C.OTHER),
        (info("timestamp", ""), C.OTHER),
        (info("something", "rpm"), C.OTHER),
        (SensorInfo("odd", None, None), C.OTHER),  # type: ignore[arg-type]
    ],
)
def test_classify(sensor: SensorInfo, expected: SensorClass) -> None:
    assert classify(sensor) is expected


def test_every_et_sensor_has_a_class() -> None:
    validator = make_validator()
    assert set(validator.specs) == {i.key for i in ET_INFOS}
    assert validator.specs["work_mode"].sensor_class is C.OTHER


CFG = ValidationConfig()  # P = 10 kW, G = 50 kW, normal


@pytest.mark.parametrize(
    ("sensor", "minimum", "maximum", "step"),
    [
        (info("ppv", "W", "PV"), -50, 15_000, None),
        (info("total_inverter_power", "W", "AC"), -12_000, 12_000, None),
        (info("backup_p1", "W", "UPS"), -12_000, 12_000, None),
        (info("pbattery1", "W", "BAT"), -15_000, 15_000, None),
        (info("bms_power", "W", "BMS"), -15_000, 15_000, None),
        (info("active_power", "W", "GRID"), -50_000, 50_000, None),
        (info("house_consumption", "W", None), -50_000, 50_000, None),
        (info("pgrid", "kW", "AC"), -12, 12, None),
        (info("ppv_kw", "kW", "PV"), -0.05, 15, None),
        (info("vpv1", "V", "PV"), 0, 1000, None),
        (info("vbattery1", "V", "BAT"), 0, 1000, None),
        (info("vgrid", "V", "AC"), 0, 270, None),
        (info("vload", "V", None), 0, 270, None),
        (info("vline1", "V", "AC"), 0, 480, None),
        (info("bus_voltage", "V", None), 0, 1000, None),  # DC bus of a GW10K-ET reads ~790 V
        (info("nbus_voltage", "V", None), 0, 1000, None),
        (info("meter_apparent_power_total", "VA", "GRID"), -50_000, 50_000, None),  # signed by the meter
        (info("ibattery1", "A", "BAT"), -375, 375, None),
        (info("ipv1", "A", "PV"), -50, 50, None),
        (info("igrid", "A", "AC"), -75, 75, None),
        (info("meter_current1", "A", "GRID"), -250, 250, None),
        (info("leak", "mA", None), -200_000, 200_000, None),
        (info("fgrid", "Hz", "AC"), 0, 65, 2),
        (info("temperature", "C", "AC"), -40, 110, 10),
        (info("battery_temperature", "C", "BAT"), -30, 80, 10),
        (info("battery_soc", "%", "BAT"), 0, 100, 20),
        (info("battery_soh", "%", "BAT"), 0, 100, 3),
        (info("power_factor", "", None), -1, 1, None),
        (info("e_total", "kWh", "PV"), 0, 10_000_000, None),
        (info("h_total", "h", None), 0, 1_000_000, None),
    ],
)
def test_ranges_and_steps(
    sensor: SensorInfo, minimum: float, maximum: float, step: float | None
) -> None:
    spec = build_spec(sensor, classify(sensor), CFG)
    assert spec.min_value == pytest.approx(minimum)
    assert spec.max_value == pytest.approx(maximum)
    assert spec.max_step == step
    assert spec.kind == (sensor.kind.upper() if sensor.kind else None)


@pytest.mark.parametrize(
    ("sensor", "rate", "daily_max"),
    [
        (info("e_day", "kWh", "PV"), 15.0, 15 * 24 * 1.1),
        (info("e_total", "kWh", "PV"), 15.0, None),
        (info("e_bat_charge_total", "kWh", "BAT"), 15.0, None),
        # Kind missing: the key still marks a battery counter.
        (info("e_bat_discharge_day", "kWh", None), 15.0, 15 * 24 * 1.1),
        (info("e_total_exp", "kWh", "AC"), 50.0, None),
        (info("e_load_day", "kWh", None), 50.0, 50 * 24 * 1.1),
        (info("meter_e_total_imp", "kWh", "GRID"), 50.0, None),
        (info("h_total", "h", "PV"), 1.0, None),
    ],
)
def test_counter_rates(sensor: SensorInfo, rate: float, daily_max: float | None) -> None:
    spec = build_spec(sensor, classify(sensor), CFG)
    assert spec.max_rate_per_hour == pytest.approx(rate)
    assert spec.max_step is None
    if daily_max is not None:
        assert spec.max_value == pytest.approx(daily_max)
    assert -0.1 in spec.sentinels


def test_sentinel_sets() -> None:
    ppv = build_spec(info("ppv", "W", "PV"), C.POWER, CFG)
    grid = build_spec(info("active_power", "W", "GRID"), C.POWER, CFG)
    soc = build_spec(info("battery_soc", "%", "BAT"), C.PERCENT, CFG)
    other = build_spec(info("work_mode", ""), C.OTHER, CFG)
    ignored = build_spec(info("x", "W"), C.IGNORED, CFG)
    assert -1 in ppv.sentinels and -1 not in grid.sentinels
    assert {65535, 6553.5, 655.35, 32767, 3276.7, -32768, -3276.8} <= grid.sentinels
    assert {4294967295, 429496729.5, 2147483647, -2147483648} <= grid.sentinels
    assert {255, 200} <= soc.sentinels and 200 not in grid.sentinels
    assert other.sentinels == frozenset() and other.min_value is None
    assert ignored.sentinels == frozenset() and ignored.max_value is None


def test_strictness_scales_limits() -> None:
    relaxed = ValidationConfig(strictness=Strictness.RELAXED)
    strict = ValidationConfig(strictness="strict")  # type: ignore[arg-type]
    ppv = info("ppv", "W", "PV")
    assert build_spec(ppv, C.POWER, relaxed).max_value == pytest.approx(22_500)
    assert build_spec(ppv, C.POWER, strict).max_value == pytest.approx(15_000)
    assert build_spec(ppv, C.POWER, strict).max_step == pytest.approx(15_000)
    assert build_spec(ppv, C.POWER, CFG).max_step is None
    e_total = info("e_total", "kWh", "PV")
    assert build_spec(e_total, C.ENERGY_TOTAL, relaxed).max_rate_per_hour == pytest.approx(22.5)


def test_kind_limit_and_grid() -> None:
    assert kind_limit_w("pv", CFG) == pytest.approx(15_000)
    assert kind_limit_w(" ", CFG) == pytest.approx(50_000)
    assert kind_limit_w(None, ValidationConfig(rated_power_w=20_000)) == 80_000
    assert kind_limit_w("GRID", ValidationConfig(grid_max_power_w=17_000)) == 17_000


@pytest.mark.parametrize(
    ("strictness", "confirm", "margin", "initial"),
    [("relaxed", 2, 2.0, 2), ("normal", 3, 1.5, 2), ("strict", 5, 1.2, 4)],
)
def test_strictness_defaults(strictness: str, confirm: int, margin: float, initial: int) -> None:
    cfg = ValidationConfig(strictness=Strictness(strictness))
    assert cfg.effective_confirm_polls == confirm
    assert cfg.effective_energy_margin == margin
    assert cfg.initial_confirm_polls == initial


def test_explicit_config_overrides() -> None:
    cfg = ValidationConfig(confirm_polls=1, energy_margin=3.0, grid_max_power_w=20_000)
    assert cfg.effective_confirm_polls == 1
    assert cfg.initial_confirm_polls == 1
    assert cfg.effective_energy_margin == 3.0
    assert cfg.effective_grid_max_power_w == 20_000
    assert ValidationConfig().effective_grid_max_power_w == 50_000
    assert ValidationConfig(rated_power_w=30_000).effective_grid_max_power_w == 120_000


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rated_power_w": 0},
        {"rated_power_w": -5},
        {"grid_max_power_w": 0},
        {"confirm_polls": 0},
        {"energy_margin": 0},
        {"quarantine_threshold": 0},
        {"history_size": 0},
    ],
)
def test_invalid_config(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        ValidationConfig(**kwargs)


@pytest.mark.parametrize(
    ("model", "watts"),
    [
        ("GW10K-ET", 10_000),
        ("GW29.9K-ET", 29_900),
        ("GW25K-ETA-G20", 25_000),
        ("gw8kn-et", 8_000),
        ("GW5000-DT", 5_000),
        ("GW5048D-ES", 5_048),
        ("GW3600-EH", 3_600),
        ("GW0K-ET", None),
        ("GW000-DT", None),
        ("GoodWe inverter", None),
        ("GW12", None),
        ("", None),
        (None, None),
        (1234, None),
    ],
)
def test_parse_rated_power(model: object, watts: int | None) -> None:
    assert parse_rated_power(model) == watts  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("option_kw", "inverter_w", "model", "expected"),
    [
        (12.5, 10_000, "GW10K-ET", (12_500, "option")),
        (0, 10_000, "GW8K-ET", (10_000, "inverter")),
        (None, 0, "GW8K-ET", (8_000, "model")),
        (None, None, "GW5000-DT", (5_000, "model")),
        (None, None, "unknown", (30_000, "fallback")),
        (-1, -1, None, (30_000, "fallback")),
    ],
)
def test_resolve_rated_power(
    option_kw: float | None, inverter_w: int | None, model: str | None, expected: tuple
) -> None:
    assert resolve_rated_power(option_kw, inverter_w, model) == expected


def test_class_overrides_and_ignored() -> None:
    from custom_components.goodwe_modbus.validation import DataValidator

    validator = DataValidator(
        [info("e_day", "kWh", "PV"), info("diag", "W"), info("weird", "")],
        CFG,
        __import__("datetime").UTC,
        class_overrides={"diag": C.IGNORED, "weird": C.ENERGY_TOTAL},
    )
    assert "diag" not in validator.specs
    assert "diag" in validator.infos
    assert validator.specs["weird"].sensor_class is C.ENERGY_TOTAL
    assert set(validator.current_values()) == {"e_day", "weird"}
