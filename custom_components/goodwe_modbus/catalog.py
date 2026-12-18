"""Mapping of goodwe library sensors to validation infos and HA entity descriptions.

This module contains no validation logic. The sensor class used here is the one the
validator decided on (``DataValidator.specs[key].sensor_class``), so entities and
validation always agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfReactivePower,
    UnitOfTemperature,
    UnitOfTime,
)

from .validation import SensorClass, SensorInfo

if TYPE_CHECKING:
    import goodwe

# Keys the validation heuristics classify wrongly. Each entry must cite the register.
# None are known for goodwe 0.4.10.
CLASS_OVERRIDES: Final[dict[str, SensorClass]] = {}

# Sensors that are created disabled: timestamps, raw codes and diagnostic bitmaps.
DISABLED_BY_DEFAULT: Final = frozenset(
    {
        "timestamp",
        "function_bit",
        "diagnose_result",
        "error_codes",
        "warning_code",
        "safety_country",
        "battery_bms",
        "battery_status",
        "battery_warning",
        "battery_error",
        "battery_error_l",
        "battery_error_h",
        "battery_warning_l",
        "battery_warning_h",
        "battery_sw_version",
        "battery_hw_version",
        "battery_max_cell_temp_id",
        "battery_min_cell_temp_id",
        "battery_max_cell_voltage_id",
        "battery_min_cell_voltage_id",
        "pv1_mode",
        "pv2_mode",
        "pv3_mode",
        "pv4_mode",
        "pv_mode",
        "grid_in_out",
        "battery_mode",
        "work_mode",
        "operation_mode",
        "meter_test_status",
        "meter_comm_status",
        "rssi",
        "derating_mode",
        "manufacture_code",
    }
)

# Diagnostic entity category for sensors that describe the device, not the energy flow.
DIAGNOSTIC_KEYS: Final = frozenset(
    {
        "timestamp",
        "function_bit",
        "diagnose_result",
        "diagnose_result_label",
        "error_codes",
        "errors",
        "warning_code",
        "safety_country",
        "safety_country_label",
        "rssi",
        "meter_test_status",
        "meter_comm_status",
        "derating_mode",
        "derating_mode_label",
        "manufacture_code",
    }
)

# Sensor keys that have a translated name in strings.json (entity.sensor.<key>.name).
TRANSLATED_KEYS: Final = frozenset(
    {
        "ppv",
        "ppv1",
        "ppv2",
        "ppv3",
        "ppv4",
        "vpv1",
        "vpv2",
        "vpv3",
        "vpv4",
        "ipv1",
        "ipv2",
        "ipv3",
        "ipv4",
        "active_power",
        "house_consumption",
        "battery_soc",
        "battery_soh",
        "battery_temperature",
        "pbattery1",
        "vbattery1",
        "ibattery1",
        "temperature",
        "work_mode_label",
        "e_total",
        "e_day",
        "e_total_exp",
        "e_day_exp",
        "e_total_imp",
        "e_day_imp",
        "e_load_total",
        "e_load_day",
        "e_bat_charge_total",
        "e_bat_discharge_total",
        "e_bat_charge_day",
        "e_bat_discharge_day",
        "meter_e_total_exp",
        "meter_e_total_imp",
        "h_total",
    }
)

_POWER_KINDS_ZERO_WHEN_OFFLINE: Final = frozenset({"PV", "AC", "UPS"})

# Classic goodwe integration (core and the mletenay custom component), used by the
# optional compatibility mode. Entities taken over from it keep their long-term
# statistics only if the state class stays the same.
LEGACY_UNITS: Final = frozenset({"A", "V", "W", "kWh", "VA", "var", "C", "Hz", "h", "%"})
LEGACY_MAIN_SENSORS: Final = frozenset(
    {
        "ppv",
        "house_consumption",
        "active_power",
        "battery_soc",
        "e_day",
        "e_total",
        "meter_e_total_exp",
        "meter_e_total_imp",
        "e_bat_charge_total",
        "e_bat_discharge_total",
    }
)
LEGACY_ICONS: Final = {
    "PV": "mdi:solar-power",
    "AC": "mdi:power-plug-outline",
    "UPS": "mdi:power-plug-off-outline",
    "BAT": "mdi:battery-high",
    "GRID": "mdi:transmission-tower",
}
_LEGACY_ENUM_TYPES: Final = ("Enum", "EnumH", "EnumL", "Enum2", "EnumCalculated")
_LEGACY_TEXT_TYPES: Final = ("EnumBitmap4", "EnumBitmap22")


def legacy_measurement_keys(inverter: goodwe.Inverter) -> frozenset[str]:
    """Return keys the classic integration recorded as unit-less measurements.

    The classic integration gives every sensor whose unit it does not know, and that
    is not an enum, a bitmap or the timestamp, ``state_class=measurement``. These are
    mostly status codes; they have mean statistics there.
    """
    keys: set[str] = set()
    for sensor in inverter.sensors():
        unit = sensor.unit or ""
        if not sensor.id_ or unit in LEGACY_UNITS or sensor.id_ == "timestamp":
            continue
        type_names = {cls.__name__ for cls in type(sensor).__mro__}
        if type_names & set(_LEGACY_ENUM_TYPES + _LEGACY_TEXT_TYPES):
            continue
        keys.add(sensor.id_)
    return frozenset(keys)


@dataclass(frozen=True, kw_only=True)
class GoodWeSensorEntityDescription(SensorEntityDescription):
    """Entity description with the validation class attached."""

    sensor_class: SensorClass
    kind: str | None = None

    @property
    def is_counter(self) -> bool:
        """Return True for counters that must never go backwards."""
        return self.sensor_class in (
            SensorClass.ENERGY_DAILY,
            SensorClass.ENERGY_TOTAL,
            SensorClass.HOURS_TOTAL,
        )

    @property
    def zero_when_offline(self) -> bool:
        """Return True if this power sensor may report 0 W when the inverter is off."""
        return (
            self.sensor_class == SensorClass.POWER
            and self.native_unit_of_measurement == UnitOfPower.WATT
            and self.kind in _POWER_KINDS_ZERO_WHEN_OFFLINE
        )


def sensor_info_from_goodwe(sensor: goodwe.Sensor) -> SensorInfo:
    """Convert a goodwe library sensor to a validation SensorInfo."""
    kind = getattr(sensor, "kind", None)
    return SensorInfo(
        key=sensor.id_,
        unit=sensor.unit or "",
        kind=kind.name if kind is not None else None,
        name=sensor.name or "",
    )


def build_infos(inverter: goodwe.Inverter) -> list[SensorInfo]:
    """Build SensorInfos for every runtime sensor of the inverter (unique keys)."""
    infos: dict[str, SensorInfo] = {}
    for sensor in inverter.sensors():
        info = sensor_info_from_goodwe(sensor)
        if info.key and info.key not in infos:
            infos[info.key] = info
    return list(infos.values())


def _numeric_description(
    info: SensorInfo, cls: SensorClass
) -> tuple[SensorDeviceClass | None, SensorStateClass | None, str | None]:
    """Return device class, state class and unit for a numeric class."""
    unit = info.unit
    match cls:
        case SensorClass.ENERGY_DAILY | SensorClass.ENERGY_TOTAL:
            return (
                SensorDeviceClass.ENERGY,
                SensorStateClass.TOTAL_INCREASING,
                UnitOfEnergy.KILO_WATT_HOUR,
            )
        case SensorClass.HOURS_TOTAL:
            return (
                SensorDeviceClass.DURATION,
                SensorStateClass.TOTAL_INCREASING,
                UnitOfTime.HOURS,
            )
        case SensorClass.POWER:
            if unit == "VA":
                return (
                    SensorDeviceClass.APPARENT_POWER,
                    SensorStateClass.MEASUREMENT,
                    UnitOfApparentPower.VOLT_AMPERE,
                )
            if unit == "var":
                return (
                    SensorDeviceClass.REACTIVE_POWER,
                    SensorStateClass.MEASUREMENT,
                    UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
                )
            if unit == "kW":
                return (
                    SensorDeviceClass.POWER,
                    SensorStateClass.MEASUREMENT,
                    UnitOfPower.KILO_WATT,
                )
            return (
                SensorDeviceClass.POWER,
                SensorStateClass.MEASUREMENT,
                UnitOfPower.WATT,
            )
        case SensorClass.VOLTAGE:
            return (
                SensorDeviceClass.VOLTAGE,
                SensorStateClass.MEASUREMENT,
                UnitOfElectricPotential.VOLT,
            )
        case SensorClass.CURRENT:
            return (
                SensorDeviceClass.CURRENT,
                SensorStateClass.MEASUREMENT,
                UnitOfElectricCurrent.MILLIAMPERE
                if unit == "mA"
                else UnitOfElectricCurrent.AMPERE,
            )
        case SensorClass.FREQUENCY:
            return (
                SensorDeviceClass.FREQUENCY,
                SensorStateClass.MEASUREMENT,
                UnitOfFrequency.HERTZ,
            )
        case SensorClass.TEMPERATURE:
            return (
                SensorDeviceClass.TEMPERATURE,
                SensorStateClass.MEASUREMENT,
                UnitOfTemperature.CELSIUS,
            )
        case SensorClass.PERCENT:
            if info.key == "battery_soc":
                return (
                    SensorDeviceClass.BATTERY,
                    SensorStateClass.MEASUREMENT,
                    PERCENTAGE,
                )
            return None, SensorStateClass.MEASUREMENT, PERCENTAGE
        case SensorClass.POWER_FACTOR:
            return SensorDeviceClass.POWER_FACTOR, SensorStateClass.MEASUREMENT, None
    return None, None, None


def entity_description(
    info: SensorInfo,
    cls: SensorClass,
    legacy_measurements: frozenset[str] | None = None,
) -> GoodWeSensorEntityDescription:
    """Build the HA entity description for one sensor.

    ``legacy_measurements`` switches on the compatibility mode (see
    ``legacy_measurement_keys``): names, icons, categories and state classes then
    match the classic goodwe integration. Validation is not affected.
    """
    if legacy_measurements is not None:
        return _legacy_description(info, cls, legacy_measurements)
    if cls == SensorClass.OTHER:
        # Text, enums, codes: no unit and no state class, so HA accepts any value.
        device_class = SensorDeviceClass.TIMESTAMP if info.key == "timestamp" else None
        state_class = None
        unit = None
    else:
        device_class, state_class, unit = _numeric_description(info, cls)

    enabled = not (
        info.unit in ("VA", "var")
        or info.kind == "BMS"
        or info.key in DISABLED_BY_DEFAULT
        or info.key.endswith("_code")
    )
    entity_category = (
        EntityCategory.DIAGNOSTIC
        if info.key in DIAGNOSTIC_KEYS or info.kind == "BMS"
        else None
    )

    if info.key in TRANSLATED_KEYS:
        naming: dict = {"translation_key": info.key}
    else:
        naming = {"name": info.name or info.key}

    return GoodWeSensorEntityDescription(
        key=info.key,
        sensor_class=cls,
        kind=info.kind,
        device_class=device_class,
        state_class=state_class,
        native_unit_of_measurement=unit,
        entity_registry_enabled_default=enabled,
        entity_category=entity_category,
        **naming,
    )


def _legacy_description(
    info: SensorInfo, cls: SensorClass, legacy_measurements: frozenset[str]
) -> GoodWeSensorEntityDescription:
    """Build a description that matches the classic goodwe integration."""
    if cls == SensorClass.OTHER:
        device_class = SensorDeviceClass.TIMESTAMP if info.key == "timestamp" else None
        measured = info.key in legacy_measurements
        state_class = SensorStateClass.MEASUREMENT if measured else None
        # The classic integration kept the library unit (usually "") on numeric
        # codes; the statistics metadata stores it, so it must stay the same.
        unit = info.unit if measured else None
    else:
        device_class, state_class, unit = _numeric_description(info, cls)
        if cls == SensorClass.HOURS_TOTAL:
            # The classic integration records operating hours as a measurement.
            state_class = SensorStateClass.MEASUREMENT
        elif cls == SensorClass.POWER_FACTOR:
            # The classic integration had no device class and the library unit
            # (an empty string), which its statistics metadata keeps.
            device_class = None
            unit = info.unit
    return GoodWeSensorEntityDescription(
        key=info.key,
        sensor_class=cls,
        kind=info.kind,
        device_class=device_class,
        state_class=state_class,
        native_unit_of_measurement=unit,
        entity_registry_enabled_default=info.unit not in ("VA", "var", "h"),
        entity_category=None
        if info.key in LEGACY_MAIN_SENSORS
        else EntityCategory.DIAGNOSTIC,
        icon=LEGACY_ICONS.get(info.kind or ""),
        name=(info.name or info.key).strip(),
    )
