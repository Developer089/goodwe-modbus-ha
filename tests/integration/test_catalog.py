"""Catalog and translation consistency tests (goodwe installed, no network)."""

from __future__ import annotations

import json
from pathlib import Path
from zoneinfo import ZoneInfo

import goodwe
import pytest

from homeassistant.components.sensor import SensorStateClass
from homeassistant.const import EntityCategory

from custom_components.goodwe_modbus.catalog import (
    CLASS_OVERRIDES,
    TRANSLATED_KEYS,
    build_infos,
    entity_description,
    legacy_measurement_keys,
)
from custom_components.goodwe_modbus.const import (
    KEY_LAST_SUCCESSFUL_POLL,
    KEY_REJECTED_READINGS,
)
from custom_components.goodwe_modbus.validation import (
    DataValidator,
    SensorClass,
    ValidationConfig,
)

PACKAGE = Path(__file__).resolve().parents[2] / "custom_components" / "goodwe_modbus"
FAMILIES = (goodwe.ET, goodwe.DT, goodwe.ES)


def _validator(inverter: goodwe.Inverter) -> DataValidator:
    return DataValidator(
        build_infos(inverter),
        ValidationConfig(rated_power_w=10_000),
        ZoneInfo("Europe/Prague"),
        class_overrides=CLASS_OVERRIDES,
    )


@pytest.mark.parametrize("family", FAMILIES, ids=lambda f: f.__name__)
def test_known_classes(family: type[goodwe.Inverter]) -> None:
    """Key sensors get the expected validation class."""
    validator = _validator(family("192.0.2.1", 8899))
    specs = validator.specs
    assert specs["e_total"].sensor_class is SensorClass.ENERGY_TOTAL
    assert specs["e_day"].sensor_class is SensorClass.ENERGY_DAILY
    assert specs["ppv"].sensor_class is SensorClass.POWER
    assert specs["ppv"].kind == "PV"
    assert specs["h_total"].sensor_class is SensorClass.HOURS_TOTAL
    if "battery_soc" in specs:
        assert specs["battery_soc"].sensor_class is SensorClass.PERCENT


@pytest.mark.parametrize("family", FAMILIES, ids=lambda f: f.__name__)
def test_every_sensor_has_description(family: type[goodwe.Inverter]) -> None:
    """Every library sensor maps to a class and a consistent description."""
    inverter = family("192.0.2.1", 8899)
    validator = _validator(inverter)
    for info in build_infos(inverter):
        spec = validator.specs.get(info.key)
        if spec is None:
            continue
        desc = entity_description(info, spec.sensor_class)
        assert desc.key == info.key
        if desc.state_class is SensorStateClass.TOTAL_INCREASING:
            assert desc.is_counter, info.key
        if spec.sensor_class is SensorClass.OTHER:
            assert desc.state_class is None
            assert desc.native_unit_of_measurement is None
        if desc.translation_key is None:
            assert desc.name, info.key


def _strings(name: str) -> dict:
    return json.loads((PACKAGE / name).read_text(encoding="utf-8"))


def _shape(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _shape(v) for k, v in obj.items()}
    return None


# Names the classic goodwe integration has in English only; cs.json leaves them out
# so taken-over entities keep their names (Home Assistant falls back to English).
ENGLISH_ONLY = {
    "number": ("ems_power_limit", "battery_soc_protection"),
    "select": ("ems_mode",),
}


def test_translations_consistent() -> None:
    """en.json equals strings.json and cs.json has the same keys."""
    strings = _strings("strings.json")
    assert _strings("translations/en.json") == strings
    expected = _shape(strings)
    for platform, keys in ENGLISH_ONLY.items():
        for key in keys:
            del expected["entity"][platform][key]
    assert _shape(_strings("translations/cs.json")) == expected


def test_translated_keys_have_names() -> None:
    """Every translation key used by entities exists in strings.json."""
    sensors = _strings("strings.json")["entity"]["sensor"]
    expected = TRANSLATED_KEYS | {KEY_REJECTED_READINGS, KEY_LAST_SUCCESSFUL_POLL}
    assert set(sensors) == expected


def test_translated_keys_exist_in_library() -> None:
    """Translated keys are real sensor ids of some family."""
    ids = {s.id_ for family in FAMILIES for s in family("192.0.2.1", 8899).sensors()}
    assert TRANSLATED_KEYS <= ids, TRANSLATED_KEYS - ids


def test_manifest() -> None:
    """The manifest has the required fields."""
    manifest = _strings("manifest.json")
    assert manifest["domain"] == "goodwe_modbus"
    assert manifest["requirements"] == ["goodwe>=0.4.10"]
    assert manifest["config_flow"] is True
    assert manifest["iot_class"] == "local_polling"
    assert manifest["version"] == "0.2.3"
    keys = list(manifest)
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])


def test_legacy_compat_matches_classic_integration() -> None:
    """Compatibility mode reproduces the classic goodwe entity descriptions."""
    inverter = goodwe.ET("192.0.2.1", 8899)
    validator = _validator(inverter)
    legacy = legacy_measurement_keys(inverter)
    infos = {info.key: info for info in build_infos(inverter)}

    def desc(key: str):
        return entity_description(
            infos[key], validator.specs[key].sensor_class, legacy
        )

    ppv = desc("ppv")
    assert ppv.name == "PV Power"
    assert ppv.translation_key is None
    assert ppv.icon == "mdi:solar-power"
    assert ppv.entity_category is None
    assert ppv.state_class is SensorStateClass.MEASUREMENT

    e_total = desc("e_total")
    assert e_total.name == "Total PV Generation"
    assert e_total.state_class is SensorStateClass.TOTAL_INCREASING
    assert e_total.native_unit_of_measurement == "kWh"
    assert e_total.is_counter

    # Hours are a counter for validation but a measurement for statistics.
    h_total = desc("h_total")
    assert h_total.is_counter
    assert h_total.state_class is SensorStateClass.MEASUREMENT
    assert not h_total.entity_registry_enabled_default

    # Status codes keep their mean statistics; labels, bitmaps and text do not.
    assert "pv1_mode" in legacy
    assert desc("pv1_mode").state_class is SensorStateClass.MEASUREMENT
    assert desc("pv1_mode").entity_registry_enabled_default
    # ... with the library unit, as stored in their statistics metadata.
    assert desc("pv1_mode").native_unit_of_measurement == infos["pv1_mode"].unit
    assert desc("pv1_mode_label").native_unit_of_measurement is None
    for key in ("pv1_mode_label", "errors", "timestamp", "diagnose_result_label"):
        assert key not in legacy, key
        assert desc(key).state_class is None, key

    assert desc("vgrid").entity_category is EntityCategory.DIAGNOSTIC
    assert desc("meter_power_factor").device_class is None
    assert desc("meter_power_factor").native_unit_of_measurement == infos["meter_power_factor"].unit
    assert not desc("apparent_power").entity_registry_enabled_default


@pytest.mark.parametrize("family", FAMILIES, ids=lambda f: f.__name__)
def test_legacy_compat_keeps_validation_class(family: type[goodwe.Inverter]) -> None:
    """Compatibility mode changes presentation only, never the validation class."""
    inverter = family("192.0.2.1", 8899)
    validator = _validator(inverter)
    legacy = legacy_measurement_keys(inverter)
    for info in build_infos(inverter):
        spec = validator.specs.get(info.key)
        if spec is None:
            continue
        desc = entity_description(info, spec.sensor_class, legacy)
        assert desc.sensor_class is spec.sensor_class
        assert desc.name
        if spec.sensor_class is SensorClass.OTHER:
            # Numeric codes keep the library unit like the classic integration.
            expected = info.unit if info.key in legacy else None
            assert desc.native_unit_of_measurement == expected, info.key
