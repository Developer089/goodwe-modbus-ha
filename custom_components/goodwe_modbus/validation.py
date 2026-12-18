"""Validation of inverter readings before they reach entity state.

This module is pure: it imports neither Home Assistant nor the ``goodwe``
library, and it never reads the clock. Every time-dependent call receives an
aware ``datetime``. See ``docs/architecture.md`` section 3 for the binding
specification.

The guarantees for counters are:

* a lifetime counter (``ENERGY_TOTAL``/``HOURS_TOTAL``) never decreases and
  never rises faster than ``rated power x elapsed time x margin`` unless the
  rise is confirmed by several consecutive polls;
* a daily counter (``ENERGY_DAILY``) is reset only near local midnight, after
  a detected inverter restart, or after a lower value has persisted for a
  while; it never spikes;
* a poll in which several sensors fail at once is discarded as a whole;
* a poll that contains one provably corrupted value (a physically impossible
  reading of a sensor that was valid in the previous poll) is discarded as a
  whole, because a corrupted frame damages its neighbouring registers too;
* a poll whose values contradict each other physically (power != voltage x
  current, total != sum of phases, DC input != AC output, a counter rising
  faster than its power allows, an inverter clock jump) is discarded as a
  whole (see ``consistency.py``). A relation that fails persistently on an
  installation is a modelling error, not corruption, and is switched off.
"""

from __future__ import annotations

import logging
import math
import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from typing import Any

from .consistency import CheckReport, frame_checks

_LOGGER = logging.getLogger(__name__)

SNAPSHOT_VERSION = 1

# A counter that drops by at most this much is rounding/jitter (HACS#214).
COUNTER_JITTER = 0.1
# Tolerance when comparing a morning reading with yesterday's closed value.
STALE_TOLERANCE = 0.05
# A stale daily value that is still reported at this local time is genuine.
STALE_UNTIL = time(12, 0)
# Minimum allowance for HOURS_TOTAL. The library reports whole hours, so a
# smaller allowance would turn every regular hourly increment into a spike.
HOURS_MIN_STEP = 1.0
# Counter outputs are rounded to the source resolution.
COUNTER_DECIMALS = 3
# A daily reset is "small enough" when the new value is <= max(abs, rel * last).
DAILY_RESET_ABS = 0.5
DAILY_RESET_REL = 0.25
# A counter rise that is physically impossible but persists is accepted as
# real energy after this time if the rated power could have produced it since
# the last accepted value; otherwise a lifetime counter is rebased.
JUMP_ACCEPT_S = 300
# Slack of the "counter rise <= integral of its power" check: the counter
# resolution (0.1 kWh) plus the hidden fraction below it.
ENERGY_INTEGRAL_SLACK_KWH = 0.2
# Power samples further apart than this do not form a usable integral.
MAX_SEGMENT_S = 120
# A cross-check that fails this often on one installation is a modelling
# error (a register with a different meaning), not corruption: it is disabled.
CHECK_WINDOW = 500
CHECK_MAX_FAILURES = 25
# A relation broken in this many polls in a row is a real state of the
# installation (a disconnected phase, another register meaning): disabled.
CHECK_MAX_CONSECUTIVE = 40
# Inverter clock: plausible years and the largest jump against the HA clock
# between two polls; a new offset seen twice in a row is a clock change.
TIMESTAMP_MIN_YEAR = 2015
TIMESTAMP_JUMP_S = 300
TIMESTAMP_CONFIRM_TOL_S = 60
# State of charge: smallest plausible battery capacity and resolution slack.
SOC_MIN_CAPACITY_KWH = 2.0
SOC_SLACK = 2.0
# Battery voltage: largest step between two polls (sag under full load).
BATTERY_V_STEP_MIN = 5.0
BATTERY_V_STEP_REL = 0.10
# Grid frequency: physically possible steps between two connected readings.
FREQ_MAX_STEP = 2.0
# An instantaneous power or current step larger than its full limit, not
# backed by a passed cross-check, must repeat once before it is published.
UNCOVERED_STEP_CONFIRM_POLLS = 2
# Counter -> power sensors whose integral bounds the counter's rise (first
# available wins). Absolute values are used: only an upper bound is checked.
COUNTER_POWER: dict[str, tuple[str, ...]] = {
    "e_total": ("ppv",),
    "e_day": ("ppv",),
    "e_load_total": ("house_consumption",),
    "e_load_day": ("house_consumption",),
    "e_bat_charge_total": ("pbattery1",),
    "e_bat_charge_day": ("pbattery1",),
    "e_bat_discharge_total": ("pbattery1",),
    "e_bat_discharge_day": ("pbattery1",),
    "e_total_exp": ("active_power",),
    "e_day_exp": ("active_power",),
    "e_total_imp": ("active_power",),
    "e_day_imp": ("active_power",),
    "meter_e_total_exp": ("meter_active_power_total", "active_power"),
    "meter_e_total_imp": ("meter_active_power_total", "active_power"),
}
# Allowed bands of AC voltages: off, 100-127 V grids, 220-240 V grids.
_AC_PHASE_KEYS = re.compile(r"^(vgrid\d?|backup_v\d|vload|meter_voltage\d)$")
_CONSUMPTION_KEYS = re.compile(r"^(house_consumption|load_p\d|load_ptotal)$")
_AC_LINE_KEYS = re.compile(r"^vline\d$")
AC_PHASE_GAPS: tuple[tuple[float, float], ...] = ((10.0, 90.0), (140.0, 180.0))
AC_PHASE_MAX = 270.0
AC_LINE_GAPS: tuple[tuple[float, float], ...] = ((10.0, 160.0), (240.0, 310.0))
AC_LINE_MAX = 480.0
FREQ_GAPS: tuple[tuple[float, float], ...] = ((0.0, 45.0),)
FREQ_MAX = 65.0
# An instantaneous value this many times beyond its range bound is garbage.
IMPOSSIBLE_RANGE_FACTOR = 10.0
# Negative counter values down to this are no-data markers (-0.1, -1); lower
# ones are out of range.
COUNTER_NEGATIVE_SENTINEL_MIN = -1.0

_ABS_TOL = 1e-9


class SensorClass(StrEnum):
    """Validation class of a sensor."""

    POWER = "power"
    VOLTAGE = "voltage"
    CURRENT = "current"
    FREQUENCY = "frequency"
    TEMPERATURE = "temperature"
    PERCENT = "percent"
    POWER_FACTOR = "power_factor"
    ENERGY_DAILY = "energy_daily"
    ENERGY_TOTAL = "energy_total"
    HOURS_TOTAL = "hours_total"
    OTHER = "other"
    IGNORED = "ignored"


class Strictness(StrEnum):
    """How aggressively readings are filtered."""

    RELAXED = "relaxed"
    NORMAL = "normal"
    STRICT = "strict"


class RejectReason(StrEnum):
    """Machine-readable reason of a rejection."""

    NOT_NUMERIC = "not_numeric"
    SENTINEL = "sentinel"
    OUT_OF_RANGE = "out_of_range"
    SPIKE = "spike"
    DECREASE = "decrease"
    UNEXPECTED_RESET = "unexpected_reset"
    STALE_DAILY = "stale_daily"
    INCONSISTENT = "inconsistent"
    POLL_QUARANTINE = "poll_quarantine"


# Rejections that count toward the poll quarantine.
HARD_REASONS: frozenset[RejectReason] = frozenset(
    {
        RejectReason.OUT_OF_RANGE,
        RejectReason.SPIKE,
        RejectReason.DECREASE,
        RejectReason.UNEXPECTED_RESET,
        RejectReason.INCONSISTENT,
    }
)

COUNTER_CLASSES: frozenset[SensorClass] = frozenset(
    {SensorClass.ENERGY_DAILY, SensorClass.ENERGY_TOTAL, SensorClass.HOURS_TOTAL}
)
LIFETIME_CLASSES: frozenset[SensorClass] = frozenset(
    {SensorClass.ENERGY_TOTAL, SensorClass.HOURS_TOTAL}
)
INSTANT_CLASSES: frozenset[SensorClass] = frozenset(
    {
        SensorClass.POWER,
        SensorClass.VOLTAGE,
        SensorClass.CURRENT,
        SensorClass.FREQUENCY,
        SensorClass.TEMPERATURE,
        SensorClass.PERCENT,
        SensorClass.POWER_FACTOR,
    }
)

_COMMON_SENTINELS: tuple[float, ...] = (
    65535,
    6553.5,
    655.35,
    -32768,
    -3276.8,
    32767,
    3276.7,
    4294967295,
    429496729.5,
    2147483647,
    -2147483648,
)
_COUNTER_SENTINELS: tuple[float, ...] = (-0.1,)
_PERCENT_SENTINELS: tuple[float, ...] = (255, 200)
_PV_POWER_SENTINELS: tuple[float, ...] = (-1,)


@dataclass(frozen=True, slots=True)
class SensorInfo:
    """Library-independent description of one sensor."""

    key: str
    unit: str
    kind: str | None
    name: str = ""


@dataclass(frozen=True, slots=True)
class SensorSpec:
    """Validation limits of one sensor."""

    key: str
    sensor_class: SensorClass
    kind: str | None
    min_value: float | None
    max_value: float | None
    max_rate_per_hour: float | None
    max_step: float | None
    sentinels: frozenset[float]
    # Open intervals inside [min, max] that are out of range as well.
    gaps: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True, slots=True)
class ValidationConfig:
    """User-tunable validation settings."""

    enabled: bool = True
    strictness: Strictness = Strictness.NORMAL
    rated_power_w: int = 10_000
    grid_max_power_w: int | None = None
    confirm_polls: int | None = None
    energy_margin: float | None = None
    min_energy_step_kwh: float = 0.5
    midnight_window_min: int = 30
    grace_period_s: int = 300
    daily_reset_confirm_s: int = 300
    lifetime_rebase_after_s: int = 3600
    quarantine_threshold: int = 2
    history_size: int = 20

    def __post_init__(self) -> None:
        """Reject settings that would make validation meaningless."""
        if self.rated_power_w <= 0:
            raise ValueError("rated_power_w must be > 0")
        if self.grid_max_power_w is not None and self.grid_max_power_w <= 0:
            raise ValueError("grid_max_power_w must be > 0 or None")
        if self.confirm_polls is not None and self.confirm_polls < 1:
            raise ValueError("confirm_polls must be >= 1")
        if self.energy_margin is not None and self.energy_margin <= 0:
            raise ValueError("energy_margin must be > 0")
        if self.quarantine_threshold < 1:
            raise ValueError("quarantine_threshold must be >= 1")
        if self.history_size < 1:
            raise ValueError("history_size must be >= 1")

    @property
    def effective_confirm_polls(self) -> int:
        """Polls a suspicious value must persist before it is accepted."""
        if self.confirm_polls is not None:
            return self.confirm_polls
        return {Strictness.RELAXED: 2, Strictness.NORMAL: 3, Strictness.STRICT: 5}[
            Strictness(self.strictness)
        ]

    @property
    def effective_energy_margin(self) -> float:
        """Safety factor applied to the counter rate limit."""
        if self.energy_margin is not None:
            return self.energy_margin
        return {
            Strictness.RELAXED: 2.0,
            Strictness.NORMAL: 1.5,
            Strictness.STRICT: 1.2,
        }[Strictness(self.strictness)]

    @property
    def effective_grid_max_power_w(self) -> int:
        """Grid connection limit in W."""
        if self.grid_max_power_w:
            return self.grid_max_power_w
        return max(4 * self.rated_power_w, 50_000)

    @property
    def initial_confirm_polls(self) -> int:
        """Polls a counter's very first value must persist (no baseline yet)."""
        confirm = self.effective_confirm_polls
        if confirm <= 1:
            return 1
        return max(2, confirm - 1)


@dataclass(frozen=True, slots=True)
class Rejection:
    """One rejected reading."""

    key: str
    raw: Any
    reason: RejectReason
    last_valid: float | None
    at: datetime
    detail: str = ""


@dataclass(slots=True)
class ValidationResult:
    """Outcome of one poll."""

    values: dict[str, Any]
    rejections: list[Rejection]
    pending: dict[str, int]
    quarantined: bool


@dataclass(slots=True)
class ValidatorStats:
    """Cumulative rejection statistics (persisted, except ``recent``).

    ``recent`` holds the newest rejections, oldest first (newest at the end).
    """

    total_rejected: int = 0
    rejected_polls: int = 0
    by_reason: dict[str, int] = field(default_factory=dict)
    by_key: dict[str, int] = field(default_factory=dict)
    recent: deque[Rejection] = field(default_factory=lambda: deque(maxlen=20))
    last_rejection_at: datetime | None = None
    rebased: dict[str, float] = field(default_factory=dict)
    # Cross-checks switched off on this installation: name -> reason.
    disabled_checks: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class _KeyState:
    value: float | Any | None = None
    raw_value: float | None = None
    accepted_at: datetime | None = None
    offset: float = 0.0
    day: date | None = None
    day_closed_value: float | None = None
    # Spike / initial-value confirmation (section 3.3).
    candidate: float | None = None
    candidate_count: int = 0
    candidate_since: datetime | None = None
    candidate_at: datetime | None = None
    # Persisting lower value of a counter: lifetime rebase (3.5) or daily
    # reset outside the window (3.6).
    low: float | None = None
    low_since: datetime | None = None
    low_at: datetime | None = None
    # Energy (kWh) of the paired power since the counter last changed;
    # None while it is unknown (start, communication gap).
    integ: float | None = None

    def clear_candidate(self) -> None:
        self.candidate = None
        self.candidate_count = 0
        self.candidate_since = None
        self.candidate_at = None

    def clear_low(self) -> None:
        self.low = None
        self.low_since = None
        self.low_at = None


# ---------------------------------------------------------------------------
# Classification and limits
# ---------------------------------------------------------------------------


def _norm_kind(kind: str | None) -> str | None:
    return kind.strip().upper() if isinstance(kind, str) and kind.strip() else None


def classify(info: SensorInfo) -> SensorClass:
    """Return the validation class of a sensor (first match wins)."""
    unit = (info.unit or "").strip()
    key = info.key
    if unit == "kWh":
        if "_day" in key or (info.name or "").lower().startswith("today"):
            return SensorClass.ENERGY_DAILY
        return SensorClass.ENERGY_TOTAL
    if unit == "h" and key == "h_total":
        return SensorClass.HOURS_TOTAL
    if unit in ("W", "kW", "VA", "var"):
        return SensorClass.POWER
    if unit == "V":
        return SensorClass.VOLTAGE
    if unit in ("A", "mA"):
        return SensorClass.CURRENT
    if unit == "Hz":
        return SensorClass.FREQUENCY
    if unit in ("C", "°C"):
        return SensorClass.TEMPERATURE
    if unit == "%":
        return SensorClass.PERCENT
    if unit == "" and "power_factor" in key:
        return SensorClass.POWER_FACTOR
    return SensorClass.OTHER


def kind_limit_w(kind: str | None, config: ValidationConfig) -> float:
    """Physical power limit in W for a sensor kind (scaled by strictness)."""
    rated = config.rated_power_w
    kind = _norm_kind(kind)
    if kind == "PV":
        limit = 1.5 * rated
    elif kind in ("AC", "UPS"):
        limit = 1.2 * rated
    elif kind in ("BAT", "BMS"):
        limit = 1.5 * rated
    else:
        limit = float(config.effective_grid_max_power_w)
    if Strictness(config.strictness) is Strictness.RELAXED:
        limit *= 1.5
    return limit


def _counter_kind(info: SensorInfo) -> str:
    """Kind whose power limit bounds an energy counter.

    PV counters use the PV limit, battery counters the BAT limit, and import,
    export, load and meter counters the GRID limit.
    """
    kind = _norm_kind(info.kind)
    if kind == "PV":
        return "PV"
    if kind in ("BAT", "BMS") or "bat" in info.key.lower():
        return "BAT"
    return "GRID"


def build_spec(
    info: SensorInfo, cls: SensorClass, config: ValidationConfig
) -> SensorSpec:
    """Build the validation limits for one sensor."""
    kind = _norm_kind(info.kind)
    unit = (info.unit or "").strip()
    sentinels: set[float] = set()
    min_value: float | None = None
    max_value: float | None = None
    rate: float | None = None
    step: float | None = None
    gaps: tuple[tuple[float, float], ...] = ()

    if cls in INSTANT_CLASSES or cls in COUNTER_CLASSES:
        sentinels.update(_COMMON_SENTINELS)

    if cls is SensorClass.POWER:
        scale = 0.001 if unit == "kW" else 1.0
        # House load is supplied by the grid as well: it is bounded by the
        # grid connection, not by the inverter (the library marks it AC).
        limit_kind = "GRID" if _CONSUMPTION_KEYS.match(info.key) else kind
        limit = kind_limit_w(limit_kind, config) * scale
        # Apparent power is signed by GoodWe meters (direction of the flow), so
        # VA uses the same symmetric bound as active power.
        min_value = -50 * scale if kind == "PV" else -limit
        max_value = limit
        if Strictness(config.strictness) is Strictness.STRICT:
            step = limit
        if kind == "PV":
            sentinels.update(_PV_POWER_SENTINELS)
    elif cls is SensorClass.VOLTAGE:
        min_value = 0
        if _AC_PHASE_KEYS.match(info.key):
            max_value, gaps = AC_PHASE_MAX, AC_PHASE_GAPS
        elif _AC_LINE_KEYS.match(info.key):
            max_value, gaps = AC_LINE_MAX, AC_LINE_GAPS
        elif "cell_voltage" in info.key:
            max_value = 5.0  # one lithium cell
        elif kind in ("PV", "BAT", "BMS") or "bus_voltage" in info.key:
            # The DC bus of a three-phase inverter runs at 700-850 V.
            max_value = 1000
        else:
            max_value = 500
    elif cls is SensorClass.CURRENT:
        rated = config.rated_power_w
        if unit == "mA":
            limit = 200_000.0
        elif kind == "PV":
            limit = 50.0  # per MPPT input
        elif kind in ("BAT", "BMS"):
            limit = max(100.0, 1.5 * rated / 40)  # 40 V: lowest LV battery
        elif kind in ("AC", "UPS"):
            limit = max(20.0, 1.5 * rated / 200)  # one phase at 200 V
        else:
            limit = max(20.0, config.effective_grid_max_power_w / 200)
        min_value, max_value = -limit, limit
        if "limit" in info.key:
            # A BMS current limit is a setting that changes in steps, rarely.
            step = 10.0
    elif cls is SensorClass.FREQUENCY:
        # 0 Hz without grid, otherwise 45-65 Hz (50 and 60 Hz grids).
        min_value, max_value, step, gaps = 0, FREQ_MAX, FREQ_MAX_STEP, FREQ_GAPS
    elif cls is SensorClass.TEMPERATURE:
        if kind in ("BAT", "BMS"):
            min_value, max_value, step = -30, 80, 10
        else:
            min_value, max_value, step = -40, 110, 10
    elif cls is SensorClass.PERCENT:
        min_value, max_value = 0, 100
        if "soc" in info.key.lower():
            step = 20
        elif "soh" in info.key.lower():
            step = 3  # state of health changes over months
        sentinels.update(_PERCENT_SENTINELS)
    elif cls is SensorClass.POWER_FACTOR:
        # Every runtime power factor of goodwe 0.4.10 is decoded with scale
        # 1000, so |pf| > 1 is impossible. A sensor reported in % would need a
        # PERCENT class override in catalog.CLASS_OVERRIDES.
        min_value, max_value = -1, 1
    elif cls in (SensorClass.ENERGY_DAILY, SensorClass.ENERGY_TOTAL):
        limit_kw = kind_limit_w(_counter_kind(info), config) / 1000
        rate = limit_kw
        min_value = 0
        if cls is SensorClass.ENERGY_DAILY:
            max_value = limit_kw * 24 * 1.1
        else:
            max_value = 10_000_000
        sentinels.update(_COUNTER_SENTINELS)
    elif cls is SensorClass.HOURS_TOTAL:
        min_value, max_value, rate = 0, 1_000_000, 1.0
        sentinels.update(_COUNTER_SENTINELS)

    return SensorSpec(
        key=info.key,
        sensor_class=cls,
        kind=kind,
        min_value=min_value,
        max_value=max_value,
        max_rate_per_hour=rate,
        max_step=step,
        sentinels=frozenset(sentinels),
        gaps=gaps,
    )


_RATED_KW = re.compile(r"GW(\d+(?:\.\d+)?)K", re.IGNORECASE)
_RATED_W = re.compile(r"GW(\d{3,6})[A-Z-]", re.IGNORECASE)


def parse_rated_power(model_name: str | None) -> int | None:
    """Parse the rated power in W from a GoodWe model name."""
    if not model_name or not isinstance(model_name, str):
        return None
    if match := _RATED_KW.search(model_name):
        watts = round(float(match.group(1)) * 1000)
        return watts if watts > 0 else None
    if match := _RATED_W.search(model_name):
        watts = int(match.group(1))
        return watts if watts > 0 else None
    return None


def resolve_rated_power(
    option_kw: float | None, inverter_w: int | None, model_name: str | None
) -> tuple[int, str]:
    """Resolve the rated power in W and where it came from."""
    if option_kw is not None and option_kw > 0:
        return round(option_kw * 1000), "option"
    if inverter_w is not None and inverter_w > 0:
        return int(inverter_w), "inverter"
    if (parsed := parse_rated_power(model_name)) is not None:
        return parsed, "model"
    return 30_000, "fallback"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _aware_utc(now: datetime) -> datetime:
    if not isinstance(now, datetime):
        raise TypeError("a datetime is required")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone-aware datetime required")
    return now.astimezone(UTC)


_NOT_NUMERIC = object()


def _to_number(raw: Any) -> Any:
    """Return a float/int, or ``_NOT_NUMERIC``."""
    if isinstance(raw, bool):
        return _NOT_NUMERIC
    if isinstance(raw, (int, float)):
        return raw
    if isinstance(raw, str):
        try:
            return float(raw.strip())
        except ValueError:
            return _NOT_NUMERIC
    return _NOT_NUMERIC


def _is_sentinel(value: float, spec: SensorSpec) -> bool:
    if math.isnan(value) or math.isinf(value):
        return True
    if (
        spec.sensor_class in COUNTER_CLASSES
        and COUNTER_NEGATIVE_SENTINEL_MIN - _ABS_TOL <= value < 0
    ):
        return True
    return any(math.isclose(value, s, rel_tol=0.0, abs_tol=_ABS_TOL) for s in spec.sentinels)


def _out_of_range(value: float, spec: SensorSpec) -> bool:
    if spec.min_value is not None and value < spec.min_value - _ABS_TOL:
        return True
    if spec.max_value is not None and value > spec.max_value + _ABS_TOL:
        return True
    return any(low < value < high for low, high in spec.gaps)


def _impossible(value: float, spec: SensorSpec) -> bool:
    """Whether an out-of-range value cannot be a measurement at all.

    Such a value proves that the frame it came from is corrupted, unlike a
    merely implausible value (for example 35 Hz or a power slightly above the
    configured limit).
    """
    cls = spec.sensor_class
    if cls in (SensorClass.FREQUENCY, SensorClass.POWER_FACTOR) or cls in COUNTER_CLASSES:
        # No grid frequency outside 0 or 45-65 Hz, no |pf| > 1, no energy
        # below -1 or above 10 GWh.
        return True
    if spec.gaps:
        # An AC voltage between the bands of real grids (e.g. 50 V while the
        # frequency says the grid is there) or above them.
        return True
    bound = max(abs(spec.min_value or 0.0), abs(spec.max_value or 0.0))
    return bound > 0 and abs(value) > IMPOSSIBLE_RANGE_FACTOR * bound


def _round(value: float) -> float:
    return round(value, COUNTER_DECIMALS)


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


@dataclass(slots=True)
class _Poll:
    now: datetime
    local: datetime
    after_gap: bool = False
    rejections: list[tuple[Rejection, bool]] = field(default_factory=list)
    rebased: dict[str, float] = field(default_factory=dict)
    valid: set[str] = field(default_factory=set)
    # Keys with an out-of-range or impossible value in this poll.
    bad: set[str] = field(default_factory=set)
    # Proof of a corrupted frame: "key: description".
    evidence: list[str] = field(default_factory=list)
    # Keys backed by a passed cross-check in this poll.
    covered: set[str] = field(default_factory=set)
    # Keys of a cross-check that keeps failing: held, never published.
    suspect: dict[str, str] = field(default_factory=dict)
    # Energy (kWh) of each power sensor since the previous poll, or None.
    segments: dict[str, float | None] = field(default_factory=dict)
    # Largest |power| (W) of each power sensor over the last segment.
    peak_power: dict[str, float] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


class DataValidator:
    """Stateful validator of inverter polls."""

    def __init__(
        self,
        infos: Iterable[SensorInfo],
        config: ValidationConfig,
        tz: tzinfo,
        class_overrides: Mapping[str, SensorClass] | None = None,
    ) -> None:
        """Create a validator for the given sensors.

        ``class_overrides`` (optional) replaces the heuristic class of
        individual keys, e.g. ``catalog.CLASS_OVERRIDES``. Keys classified as
        ``IGNORED`` are not validated and do not appear in the output.
        """
        self.config = config
        self.tz = tz
        overrides = dict(class_overrides or {})
        self.infos: dict[str, SensorInfo] = {}
        self.specs: dict[str, SensorSpec] = {}
        for info in infos:
            cls = overrides.get(info.key) or classify(info)
            self.infos[info.key] = info
            if cls is SensorClass.IGNORED:
                continue
            self.specs[info.key] = build_spec(info, cls, config)
        self.stats = ValidatorStats(recent=deque(maxlen=config.history_size))
        self._states: dict[str, _KeyState] = {k: _KeyState() for k in self.specs}
        self._valid_prev: set[str] = set()
        # Keys that were out of range or impossible in the previous poll,
        # quarantined or not. A register that stays broken is no evidence of
        # a corrupted frame and must not discard every poll.
        self._bad_prev: set[str] = set()
        # Cross-checks: passed in the previous poll, recent fresh failures.
        self._check_prev_passed: set[str] = set()
        self._check_history: dict[str, deque[bool]] = {}
        self._check_consecutive: dict[str, int] = {}
        # Counter -> its power sensor; previous power samples.
        self._counter_power: dict[str, str] = {}
        for counter, powers in COUNTER_POWER.items():
            if counter not in self.specs:
                continue
            for power in powers:
                spec = self.specs.get(power)
                if spec is not None and spec.sensor_class is SensorClass.POWER:
                    self._counter_power[counter] = power
                    break
        self._power_prev: dict[str, float] = {}
        self._power_prev_at: datetime | None = None
        self._last_now: datetime | None = None
        self.last_failure_at: datetime | None = None
        self.consecutive_failures = 0

    # -- public API ---------------------------------------------------------

    def process(self, raw: Mapping[str, Any] | None, now: datetime) -> ValidationResult:
        """Validate one poll and return the values to expose."""
        now = _aware_utc(now)
        self._touch(now)
        after_gap = self.consecutive_failures > 0
        self.consecutive_failures = 0
        raw = raw or {}
        poll = _Poll(now=now, local=now.astimezone(self.tz), after_gap=after_gap)
        tentative = {key: replace(st) for key, st in self._states.items()}
        numbers = self._plausible_numbers(raw)
        self._power_segments(numbers, poll)
        passed_checks: set[str] = set()
        if self.config.enabled:
            passed_checks = self._run_frame_checks(numbers, poll)

        for key, spec in self.specs.items():
            st = tentative[key]
            present = key in raw
            value = raw.get(key)
            cls = spec.sensor_class
            if key in self._counter_power:
                seg = poll.segments.get(self._counter_power[key])
                st.integ = None if seg is None or st.integ is None else st.integ + seg
            if cls is SensorClass.OTHER:
                self._process_other(key, st, value, present, poll)
            elif not self.config.enabled:
                self._process_passthrough(key, spec, st, value, present, poll)
            elif cls in LIFETIME_CLASSES:
                self._process_lifetime(key, spec, st, value, present, poll)
            elif cls is SensorClass.ENERGY_DAILY:
                self._process_daily(key, spec, st, value, present, poll)
            else:
                self._process_instant(key, spec, st, value, present, poll)

        hard = sum(1 for _, is_hard in poll.rejections if is_hard)
        evidence = poll.evidence if self.config.enabled else []
        quarantined = self.config.enabled and (
            hard >= self.config.quarantine_threshold or bool(evidence)
        )
        rejections = [rej for rej, _ in poll.rejections]
        self._bad_prev = poll.bad
        self._check_prev_passed = passed_checks
        self._update_power_prev(numbers, poll, quarantined)

        if quarantined:
            # Discard the whole poll. Only the observation of persisting lower
            # counter values survives, so a genuine simultaneous reset of
            # several counters can still be recognised over time.
            for key, st in tentative.items():
                real = self._states[key]
                real.low, real.low_since, real.low_at = st.low, st.low_since, st.low_at
                if key in self._counter_power:
                    # Time passed: count the poll at the full power limit.
                    real.integ = self._quarantine_integral(key, real.integ, poll)
            self.stats.rejected_polls += 1
            if evidence:
                detail = "corrupted frame (" + "; ".join(evidence) + "); poll discarded"
            else:
                detail = (
                    f"{hard} hard rejections >= threshold "
                    f"{self.config.quarantine_threshold}; poll discarded"
                )
            rejections.append(
                Rejection(
                    key="*",
                    raw=None,
                    reason=RejectReason.POLL_QUARANTINE,
                    last_valid=None,
                    at=now,
                    detail=detail,
                )
            )
            _LOGGER.debug("Poll quarantined: %s", detail)
        else:
            self._states = tentative
            self._valid_prev = poll.valid
            for key, offset in poll.rebased.items():
                self.stats.rebased[key] = offset

        for rej in rejections:
            self._record(rej)

        return ValidationResult(
            values=self.current_values(),
            rejections=rejections,
            pending={
                key: st.candidate_count
                for key, st in self._states.items()
                if st.candidate is not None
            },
            quarantined=quarantined,
        )

    def on_comm_failure(self, now: datetime) -> None:
        """Record a failed poll. Values are not changed."""
        now = _aware_utc(now)
        self._touch(now)
        self.last_failure_at = now
        self.consecutive_failures += 1
        # No power samples during the gap: the energy integral is unknown.
        self._power_prev.clear()
        self._power_prev_at = None

    def midnight_rollover(self, now: datetime) -> list[str]:
        """Reset daily counters of an offline inverter after local midnight."""
        now = _aware_utc(now)
        self._touch(now)
        today = now.astimezone(self.tz).date()
        grace = timedelta(seconds=self.config.grace_period_s)
        reset: list[str] = []
        for key, spec in self.specs.items():
            if spec.sensor_class is not SensorClass.ENERGY_DAILY:
                continue
            st = self._states[key]
            if st.day is None or st.value is None or st.day >= today:
                continue
            if st.accepted_at is not None and now - st.accepted_at <= grace:
                continue  # online across midnight: the inverter resets itself
            previous = float(st.value)
            if previous > 0:
                st.day_closed_value = previous
            st.value = 0.0
            st.raw_value = 0.0
            st.day = today
            st.clear_candidate()
            st.clear_low()
            reset.append(key)
        return reset

    def is_available(self, key: str, now: datetime) -> bool:
        """Whether the entity of ``key`` should be available."""
        now = _aware_utc(now)
        spec = self.specs.get(key)
        if spec is None:
            return False
        st = self._states[key]
        if spec.sensor_class in COUNTER_CLASSES:
            return st.value is not None
        if st.accepted_at is None:
            return False
        return (now - st.accepted_at).total_seconds() <= self.config.grace_period_s

    def any_available(self, now: datetime) -> bool:
        """Whether at least one key is available."""
        now = _aware_utc(now)
        return any(self.is_available(key, now) for key in self.specs)

    def current_values(self) -> dict[str, Any]:
        """Last valid value of every known key (``None`` if none yet)."""
        return {key: st.value for key, st in self._states.items()}

    def snapshot(self) -> dict[str, Any]:
        """JSON-serialisable state of the counters and the statistics."""
        keys: dict[str, Any] = {}
        for key, spec in self.specs.items():
            st = self._states[key]
            if spec.sensor_class not in COUNTER_CLASSES or st.value is None:
                continue
            keys[key] = {
                "value": st.value,
                "raw_value": st.raw_value,
                "accepted_at": st.accepted_at.isoformat() if st.accepted_at else None,
                "offset": st.offset,
                "day": st.day.isoformat() if st.day else None,
                "day_closed_value": st.day_closed_value,
            }
        stats = self.stats
        return {
            "version": SNAPSHOT_VERSION,
            "saved_at": self._last_now.isoformat() if self._last_now else None,
            "keys": keys,
            "stats": {
                "total_rejected": stats.total_rejected,
                "rejected_polls": stats.rejected_polls,
                "by_reason": dict(stats.by_reason),
                "by_key": dict(stats.by_key),
                "rebased": dict(stats.rebased),
                "disabled_checks": dict(stats.disabled_checks),
                "last_rejection_at": stats.last_rejection_at.isoformat()
                if stats.last_rejection_at
                else None,
            },
        }

    def restore(self, data: Mapping[str, Any] | None, now: datetime) -> None:
        """Seed counter state and statistics from a ``snapshot()``."""
        now = _aware_utc(now)
        if not isinstance(data, Mapping):
            if data is not None:
                _LOGGER.warning("Ignoring validator state of unexpected type")
            return
        if data.get("version") != SNAPSHOT_VERSION:
            _LOGGER.warning(
                "Ignoring validator state with unknown version %r", data.get("version")
            )
            return
        saved_at = _parse_dt(data.get("saved_at"))
        keys = data.get("keys")
        for key, item in (keys.items() if isinstance(keys, Mapping) else ()):
            spec = self.specs.get(key)
            if spec is None or spec.sensor_class not in COUNTER_CLASSES:
                continue
            try:
                state = _state_from_json(item, saved_at, now)
            except (TypeError, ValueError, AttributeError) as err:
                _LOGGER.warning("Ignoring stored state of %s: %s", key, err)
                continue
            if state is not None:
                self._states[key] = state
        self._restore_stats(data.get("stats"))

    # -- internals ----------------------------------------------------------

    def _touch(self, now: datetime) -> None:
        if self._last_now is None or now > self._last_now:
            self._last_now = now

    def _restore_stats(self, raw: Any) -> None:
        if not isinstance(raw, Mapping):
            return
        stats = self.stats
        try:
            stats.total_rejected = int(raw.get("total_rejected", 0))
            stats.rejected_polls = int(raw.get("rejected_polls", 0))
            stats.by_reason = {
                str(k): int(v) for k, v in dict(raw.get("by_reason") or {}).items()
            }
            stats.by_key = {
                str(k): int(v) for k, v in dict(raw.get("by_key") or {}).items()
            }
            stats.rebased = {
                str(k): float(v) for k, v in dict(raw.get("rebased") or {}).items()
            }
            stats.disabled_checks = {
                str(k): str(v)
                for k, v in dict(raw.get("disabled_checks") or {}).items()
            }
            stats.last_rejection_at = _parse_dt(raw.get("last_rejection_at"))
        except (TypeError, ValueError) as err:
            _LOGGER.warning("Ignoring stored validator statistics: %s", err)
            self.stats = ValidatorStats(recent=deque(maxlen=self.config.history_size))

    def _record(self, rej: Rejection) -> None:
        stats = self.stats
        stats.total_rejected += 1
        reason = str(rej.reason)
        stats.by_reason[reason] = stats.by_reason.get(reason, 0) + 1
        if rej.key != "*":
            stats.by_key[rej.key] = stats.by_key.get(rej.key, 0) + 1
        stats.recent.append(rej)
        stats.last_rejection_at = rej.at

    def _reject(
        self,
        poll: _Poll,
        key: str,
        raw: Any,
        reason: RejectReason,
        st: _KeyState,
        detail: str,
        hard: bool | None = None,
    ) -> None:
        if hard is None:
            hard = reason in HARD_REASONS
        last = st.value if isinstance(st.value, (int, float)) else None
        poll.rejections.append(
            (
                Rejection(
                    key=key,
                    raw=raw,
                    reason=reason,
                    last_valid=last,
                    at=poll.now,
                    detail=detail,
                ),
                hard,
            )
        )

    def _plausible_numbers(self, raw: Mapping[str, Any]) -> dict[str, float]:
        """Finite, in-range numbers of the instantaneous sensors of a poll."""
        numbers: dict[str, float] = {}
        for key, spec in self.specs.items():
            if spec.sensor_class not in INSTANT_CLASSES or key not in raw:
                continue
            number = _to_number(raw[key])
            if number is _NOT_NUMERIC:
                continue
            value = float(number)
            if _is_sentinel(value, spec) or _out_of_range(value, spec):
                continue
            numbers[key] = value
        return numbers

    def _power_limit_w(self, key: str) -> float:
        spec = self.specs[key]
        return max(abs(spec.min_value or 0.0), abs(spec.max_value or 0.0))

    def _power_segments(self, numbers: Mapping[str, float], poll: _Poll) -> None:
        """Energy of every paired power sensor since the previous poll.

        The larger of the two samples is used for the whole interval, so the
        result is an upper bound. A missing sample counts at the full limit.
        """
        prev_at = self._power_prev_at
        dt = (poll.now - prev_at).total_seconds() if prev_at is not None else None
        for power in set(self._counter_power.values()) | {"pbattery1"}:
            if power not in self.specs:
                continue
            now_w = abs(numbers.get(power, self._power_limit_w(power)))
            prev_w = self._power_prev.get(power)
            peak = max(now_w, prev_w) if prev_w is not None else now_w
            poll.peak_power[power] = peak
            if prev_w is None or dt is None or dt < 0 or dt > MAX_SEGMENT_S:
                poll.segments[power] = None
            else:
                poll.segments[power] = peak * dt / 3_600_000

    def _update_power_prev(
        self, numbers: Mapping[str, float], poll: _Poll, quarantined: bool
    ) -> None:
        for power in poll.peak_power:
            if quarantined or power not in numbers:
                # Untrusted or missing sample: assume the full limit.
                self._power_prev[power] = self._power_limit_w(power)
            else:
                self._power_prev[power] = abs(numbers[power])
        self._power_prev_at = poll.now

    def _quarantine_integral(
        self, key: str, integ: float | None, poll: _Poll
    ) -> float | None:
        if integ is None:
            return None
        power = self._counter_power[key]
        prev_at = self._power_prev_at
        if prev_at is None or power not in self._power_prev:
            return None
        dt = (poll.now - prev_at).total_seconds()
        if dt < 0 or dt > MAX_SEGMENT_S:
            return None
        return integ + self._power_limit_w(power) * dt / 3_600_000

    def _check_enabled(self, name: str) -> bool:
        return name not in self.stats.disabled_checks

    def _check_outcome(self, name: str, ok: bool, fresh: bool) -> None:
        """Record one evaluation; disable a check that fails too often.

        Corrupted frames are rare, single polls. A relation that keeps
        breaking every few polls (``CHECK_MAX_FAILURES`` fresh failures in
        ``CHECK_WINDOW`` evaluations), or stays broken for
        ``CHECK_MAX_CONSECUTIVE`` polls in a row, is a real property of the
        installation (another register meaning, a disconnected phase): the
        check is switched off and the decision is kept across restarts.
        """
        if ok:
            self._check_consecutive[name] = 0
        else:
            self._check_consecutive[name] = self._check_consecutive.get(name, 0) + 1
        history = self._check_history.setdefault(name, deque(maxlen=CHECK_WINDOW))
        history.append(ok or not fresh)
        if ok:
            return
        failures = sum(1 for passed in history if not passed)
        consecutive = self._check_consecutive[name]
        if failures >= CHECK_MAX_FAILURES:
            reason = f"failed {failures} times in the last {len(history)} evaluations"
        elif consecutive >= CHECK_MAX_CONSECUTIVE:
            reason = f"failed in {consecutive} polls in a row"
        else:
            return
        self.stats.disabled_checks[name] = reason
        self._check_consecutive.pop(name, None)
        _LOGGER.warning(
            "Cross-check %s disabled on this installation: %s. A relation "
            "that fails this often is a property of the installation, not "
            "corrupted data",
            name,
            reason,
        )

    def _run_frame_checks(self, numbers: Mapping[str, float], poll: _Poll) -> set[str]:
        """Evaluate the cross-checks of ``consistency.py``; return the passed ones.

        A *fresh* failure (the relation held in the previous poll) is proof
        of a corrupted frame: the poll is discarded. A relation that has not
        held in the previous poll (first poll, a lasting fault) holds its
        keys at their last valid value until it holds again or is disabled,
        so a value it contradicts is never published.
        """
        report: CheckReport = frame_checks(
            numbers, self.config.rated_power_w, self._check_enabled
        )
        failed = {failure.check for failure in report.failures}
        poll.covered = report.passed_keys
        for failure in report.failures:
            fresh = failure.check in self._check_prev_passed
            self._check_outcome(failure.check, False, fresh)
            detail = f"{failure.check}: {failure.detail}"
            if not fresh:
                if failure.check in self.stats.disabled_checks:
                    continue  # disabled just now: its keys are free again
                for key in failure.keys:
                    poll.suspect.setdefault(key, detail)
                continue
            poll.evidence.append(detail)
            poll.bad.update(failure.keys)
            first = failure.keys[0]
            self._reject(
                poll,
                first,
                numbers.get(first),
                RejectReason.INCONSISTENT,
                self._states[first],
                detail,
            )
        for name in report.evaluated:
            if name not in failed:
                self._check_outcome(name, True, False)
        return set(report.evaluated) - failed

    def _evidence(self, poll: _Poll, key: str, detail: str) -> None:
        """Record proof of a corrupted frame, if ``key`` was fine before.

        Only a key that was valid in the previous accepted poll and was not
        already broken in the previous poll counts: a register that reports
        garbage permanently (an unused input, a missing meter) must not
        discard every poll.
        """
        poll.bad.add(key)
        if key in self._valid_prev and key not in self._bad_prev:
            poll.evidence.append(f"{key}: {detail}")

    def _numeric(
        self,
        key: str,
        spec: SensorSpec,
        st: _KeyState,
        raw: Any,
        present: bool,
        poll: _Poll,
    ) -> float | None:
        """Common first checks: missing, numeric, sentinel.

        Missing values and sentinels keep the last value. They are recorded as
        a (soft) rejection only when the key was valid in the previous poll,
        so a permanently unused register does not flood the statistics.
        """
        if not present:
            return None
        report = key in self._valid_prev
        if raw is None:
            if report:
                self._reject(poll, key, raw, RejectReason.NOT_NUMERIC, st, "no value")
            return None
        number = _to_number(raw)
        if number is _NOT_NUMERIC:
            if report:
                self._reject(
                    poll, key, raw, RejectReason.NOT_NUMERIC, st, "value is not numeric"
                )
            return None
        if _is_sentinel(float(number), spec):
            if not math.isfinite(float(number)):
                # A float register decoded from foreign bytes; an integer
                # register can never produce it.
                self._evidence(poll, key, f"{_fmt(number)} is not a finite number")
            if report:
                self._reject(
                    poll,
                    key,
                    raw,
                    RejectReason.SENTINEL,
                    st,
                    f"{_fmt(number)} is a no-data marker",
                )
            return None
        return number

    def _check_range(
        self, key: str, spec: SensorSpec, st: _KeyState, raw: Any, value: float, poll: _Poll
    ) -> bool:
        if not _out_of_range(value, spec):
            return True
        detail = f"{_fmt(value)} outside [{_fmt(spec.min_value)}, {_fmt(spec.max_value)}]"
        # A value that was already out of range in the previous poll is a
        # broken register, not a corrupted frame: it is still rejected, but
        # does not count toward the poll quarantine.
        persistent = key in self._bad_prev
        if _impossible(value, spec):
            self._evidence(poll, key, detail)
        else:
            poll.bad.add(key)
        self._reject(
            poll, key, raw, RejectReason.OUT_OF_RANGE, st, detail, hard=not persistent
        )
        return False

    def _process_other(
        self, key: str, st: _KeyState, raw: Any, present: bool, poll: _Poll
    ) -> None:
        if present and raw is None and isinstance(st.value, datetime):
            # The library maps a decode error of a single sensor to None and
            # keeps the rest of the frame. A clock that decoded in the previous
            # poll and fails now (e.g. hour 247) marks a corrupted frame.
            self._evidence(poll, key, "timestamp could not be decoded")
            return
        if not present or raw is None:
            return
        if isinstance(raw, datetime) and self.config.enabled:
            if not self._timestamp_plausible(key, st, raw, poll):
                return
            poll.valid.add(key)
        st.value = raw
        st.accepted_at = poll.now

    def _timestamp_plausible(
        self, key: str, st: _KeyState, stamp: datetime, poll: _Poll
    ) -> bool:
        """Inverter clock: a plausible year and no jump against the HA clock.

        The inverter clock may be off by any amount, so only its offset to the
        Home Assistant clock is followed. A jump discards the poll; a new
        offset that the next two polls confirm is a clock change (DST, manual
        setting) and accepted.
        """
        local = poll.local.replace(tzinfo=None)
        naive = (
            stamp.astimezone(self.tz).replace(tzinfo=None)
            if stamp.tzinfo is not None and stamp.utcoffset() is not None
            else stamp
        )
        if not TIMESTAMP_MIN_YEAR <= naive.year <= local.year + 1:
            detail = f"inverter clock {naive.isoformat()} has an impossible year"
            self._evidence(poll, key, detail)
            self._reject(
                poll, key, stamp, RejectReason.OUT_OF_RANGE, st, detail,
                hard=key not in self._bad_prev,
            )
            return False
        offset = (naive - local).total_seconds()
        last = st.raw_value
        if last is None or abs(offset - last) <= TIMESTAMP_JUMP_S:
            st.raw_value = offset
            st.clear_candidate()
            return True
        if st.candidate is not None and abs(offset - st.candidate) <= TIMESTAMP_CONFIRM_TOL_S:
            _LOGGER.info(
                "%s: inverter clock moved by %.0f s; new offset confirmed",
                key,
                offset - last,
            )
            st.raw_value = offset
            st.clear_candidate()
            return True
        st.candidate = offset
        st.candidate_at = poll.now
        detail = f"inverter clock jumped by {offset - last:.0f} s against Home Assistant"
        self._evidence(poll, key, detail)
        self._reject(
            poll, key, stamp, RejectReason.INCONSISTENT, st, detail,
            hard=key not in self._bad_prev,
        )
        return False

    def _process_passthrough(
        self,
        key: str,
        spec: SensorSpec,
        st: _KeyState,
        raw: Any,
        present: bool,
        poll: _Poll,
    ) -> None:
        number = self._numeric(key, spec, st, raw, present, poll)
        if number is None:
            return
        poll.valid.add(key)
        st.accepted_at = poll.now
        st.clear_candidate()
        st.clear_low()
        if spec.sensor_class in COUNTER_CLASSES:
            st.raw_value = float(number)
            st.value = _round(float(number) + st.offset)
            if spec.sensor_class is SensorClass.ENERGY_DAILY:
                st.day = poll.local.date()
                st.day_closed_value = None
        else:
            st.value = number

    # -- instantaneous --------------------------------------------------------

    def _process_instant(
        self,
        key: str,
        spec: SensorSpec,
        st: _KeyState,
        raw: Any,
        present: bool,
        poll: _Poll,
    ) -> None:
        number = self._numeric(key, spec, st, raw, present, poll)
        if number is None:
            return
        value = float(number)
        if not self._check_range(key, spec, st, raw, value, poll):
            st.clear_candidate()
            return
        if key in poll.suspect:
            # Contradicted by a cross-check that keeps failing: held (and
            # unavailable after the grace period), never published.
            st.clear_candidate()
            self._reject(
                poll, key, raw, RejectReason.INCONSISTENT, st, poll.suspect[key],
                hard=False,
            )
            return
        poll.valid.add(key)

        recent = (
            st.value is not None
            and st.accepted_at is not None
            and (poll.now - st.accepted_at).total_seconds() <= self.config.grace_period_s
        )
        step, confirm = self._instant_step(key, spec, st, value, poll)
        if step is None or not recent:
            self._accept_instant(st, number, poll)
            return

        if st.candidate is not None:
            tolerance = max(0.01 * abs(st.candidate), step / 4)
            if abs(value - st.candidate) <= tolerance + _ABS_TOL:
                self._advance_candidate(st, value, poll)
                if st.candidate_count + 1 >= confirm:
                    _LOGGER.info(
                        "%s: change %s -> %s confirmed after %d polls",
                        key,
                        _fmt(st.value),
                        _fmt(number),
                        st.candidate_count + 1,
                    )
                    self._accept_instant(st, number, poll)
                    return
                self._reject(
                    poll,
                    key,
                    raw,
                    RejectReason.SPIKE,
                    st,
                    f"change awaiting confirmation ({st.candidate_count + 1}/{confirm})",
                )
                return
            st.clear_candidate()

        change = abs(value - float(st.value))
        if change <= step + _ABS_TOL:
            self._accept_instant(st, number, poll)
            return
        self._start_candidate(st, value, poll)
        if confirm <= 1:
            self._accept_instant(st, number, poll)
            return
        self._reject(
            poll,
            key,
            raw,
            RejectReason.SPIKE,
            st,
            f"step {_fmt(change)} > allowed {_fmt(step)}",
        )

    def _instant_step(
        self, key: str, spec: SensorSpec, st: _KeyState, value: float, poll: _Poll
    ) -> tuple[float | None, int]:
        """Largest step accepted at once, and polls needed to confirm a larger one."""
        cls = spec.sensor_class
        confirm = self.config.effective_confirm_polls
        step = spec.max_step
        last = st.value if isinstance(st.value, (int, float)) else None
        if cls is SensorClass.FREQUENCY and (value == 0 or last == 0):
            return None, confirm  # grid lost or back: a real jump to/from 0 Hz
        if cls is SensorClass.VOLTAGE and key.startswith("vbattery") and last:
            # A battery voltage sags under load by a few % only.
            step = max(BATTERY_V_STEP_MIN, BATTERY_V_STEP_REL * abs(last))
        if cls is SensorClass.PERCENT and "soc" in key.lower() and "pbattery1" in poll.peak_power:
            # A battery cannot charge faster than its power allows: at most
            # P x t into the smallest plausible capacity, plus resolution.
            since = st.accepted_at or poll.now
            hours = max(0.0, (poll.now - since).total_seconds()) / 3600
            energy = poll.peak_power["pbattery1"] / 1000 * hours
            step = min(
                step if step is not None else 100.0,
                SOC_SLACK + 100 * energy / SOC_MIN_CAPACITY_KWH,
            )
        if cls in (SensorClass.POWER, SensorClass.CURRENT) and key not in poll.covered:
            # A swing by more than the full limit that no physical relation in
            # the same frame backs up must repeat once before it is published.
            limit = max(abs(spec.min_value or 0.0), abs(spec.max_value or 0.0))
            if step is None or limit < step:
                step = limit
                confirm = min(confirm, UNCOVERED_STEP_CONFIRM_POLLS)
        return step, confirm

    @staticmethod
    def _accept_instant(st: _KeyState, number: Any, poll: _Poll) -> None:
        st.value = number
        st.accepted_at = poll.now
        st.clear_candidate()

    @staticmethod
    def _start_candidate(st: _KeyState, value: float, poll: _Poll) -> None:
        st.candidate = value
        st.candidate_count = 0
        st.candidate_since = poll.now
        st.candidate_at = poll.now

    @staticmethod
    def _advance_candidate(st: _KeyState, value: float, poll: _Poll) -> None:
        st.candidate = value
        st.candidate_count += 1
        st.candidate_at = poll.now

    # -- counters -------------------------------------------------------------

    def _allowance(self, spec: SensorSpec, since: datetime | None, now: datetime) -> float:
        if spec.sensor_class is SensorClass.HOURS_TOTAL:
            min_step = HOURS_MIN_STEP
        else:
            min_step = self.config.min_energy_step_kwh
        elapsed = (now - since).total_seconds() if since is not None else 0.0
        rate = spec.max_rate_per_hour or 0.0
        return max(
            min_step,
            rate * max(0.0, elapsed) / 3600 * self.config.effective_energy_margin,
        )

    def _counter_consistent(
        self, spec: SensorSpec, st: _KeyState, value: float, now: datetime
    ) -> bool:
        """Counter rule of 3.3: not below the candidate, plausible rise."""
        assert st.candidate is not None
        rise = value - st.candidate
        return rise >= -_ABS_TOL and rise <= self._allowance(
            spec, st.candidate_at, now
        ) + _ABS_TOL

    def _accept_counter(
        self, spec: SensorSpec, st: _KeyState, value: float, poll: _Poll
    ) -> None:
        if st.raw_value is None or abs(value - st.raw_value) > _ABS_TOL:
            st.integ = 0.0  # the counter moved: integrate its power anew
        st.raw_value = value
        st.value = _round(value + st.offset)
        st.accepted_at = poll.now
        st.clear_candidate()
        st.clear_low()
        if spec.sensor_class is SensorClass.ENERGY_DAILY:
            st.day = poll.local.date()
            st.day_closed_value = None

    def _counter_first_value(
        self, key: str, spec: SensorSpec, st: _KeyState, value: float, poll: _Poll
    ) -> None:
        """No baseline yet: the first value must repeat consistently."""
        if st.candidate is not None and self._counter_consistent(spec, st, value, poll.now):
            self._advance_candidate(st, value, poll)
        else:
            self._start_candidate(st, value, poll)
        if st.candidate_count + 1 >= self.config.initial_confirm_polls:
            self._accept_counter(spec, st, value, poll)
            _LOGGER.debug("%s: initial value %s accepted", key, _fmt(value))

    def _integral_bound(self, key: str, st: _KeyState) -> float | None:
        """Largest rise the paired power can explain since the last change."""
        if key not in self._counter_power or st.integ is None:
            return None
        if not self._check_enabled(f"energy:{key}"):
            return None
        return (
            self.config.effective_energy_margin * st.integ + ENERGY_INTEGRAL_SLACK_KWH
        )

    def _counter_rise(
        self, key: str, spec: SensorSpec, st: _KeyState, raw: Any, value: float, poll: _Poll
    ) -> None:
        """Rise above the last accepted value.

        A rise is accepted only when the rated power could have produced it
        since the last accepted value **and**, where the paired power sensor
        was sampled without a gap, the measured power could have produced it
        since the counter last changed. Any other rise is nonsense: it is
        rejected and is evidence of a corrupted frame.
        """
        assert st.raw_value is not None
        rise = value - st.raw_value
        allow = self._allowance(spec, st.accepted_at, poll.now)
        elapsed = (poll.now - st.accepted_at).total_seconds() if st.accepted_at else 0.0
        detail: str | None = None
        if rise > allow + _ABS_TOL:
            detail = (
                f"rise {_fmt(_round(rise))} > physical limit {_fmt(_round(allow))} "
                f"in {elapsed:.0f} s"
            )
        else:
            bound = self._integral_bound(key, st)
            if bound is not None:
                ok = rise <= bound + _ABS_TOL
                self._check_outcome(f"energy:{key}", ok, fresh=True)
                if not ok:
                    detail = (
                        f"rise {_fmt(_round(rise))} > {_fmt(_round(bound))} that "
                        f"{self._counter_power[key]} can explain"
                    )
        if detail is None:
            self._accept_counter(spec, st, value, poll)
            return
        if self._persisting_jump(key, spec, st, value, poll):
            return
        self._evidence(poll, key, detail)
        self._reject(
            poll,
            key,
            raw,
            RejectReason.SPIKE,
            st,
            detail,
            # Repeated polls of a held jump are not new evidence.
            hard=key not in self._bad_prev,
        )

    def _persisting_jump(
        self, key: str, spec: SensorSpec, st: _KeyState, value: float, poll: _Poll
    ) -> bool:
        """Follow an impossible rise that persists. Return True if resolved.

        Random data does not persist. A higher value that keeps rising
        plausibly for ``JUMP_ACCEPT_S`` is accepted as real energy if the rated
        power could have produced it since the last accepted value (e.g. a
        counter that updates in bursts). Otherwise a lifetime counter is
        rebased after ``lifetime_rebase_after_s`` so the exposed value
        continues without the jump; a daily counter is then accepted.
        """
        if (
            st.candidate is not None
            and value >= st.candidate - COUNTER_JITTER - _ABS_TOL
            and value - st.candidate <= self._allowance(spec, st.candidate_at, poll.now) + _ABS_TOL
        ):
            st.candidate = max(st.candidate, value)
            st.candidate_count += 1
            st.candidate_at = poll.now
        else:
            self._start_candidate(st, value, poll)
        assert st.candidate_since is not None and st.raw_value is not None
        persisted = (poll.now - st.candidate_since).total_seconds()
        rise = value - st.raw_value
        if (
            persisted >= JUMP_ACCEPT_S
            and rise <= self._allowance(spec, st.accepted_at, poll.now) + _ABS_TOL
        ):
            _LOGGER.info(
                "%s: rise %s -> %s persisted %.0f s and is physically possible; accepted",
                key,
                _fmt(st.raw_value),
                _fmt(value),
                persisted,
            )
            self._accept_counter(spec, st, value, poll)
            return True
        if persisted < self.config.lifetime_rebase_after_s:
            poll.bad.add(key)
            return False
        if spec.sensor_class is SensorClass.ENERGY_DAILY:
            _LOGGER.warning(
                "%s: daily counter jump %s -> %s persisted %.0f s; accepted",
                key,
                _fmt(st.raw_value),
                _fmt(value),
                persisted,
            )
            self._accept_counter(spec, st, value, poll)
            return True
        out = float(st.value)
        offset = _round(out - value)
        _LOGGER.warning(
            "%s: counter jump detected (raw %s above %s for %.0f s, more than "
            "the rated power can produce); continuing from %s with offset %s",
            key,
            _fmt(value),
            _fmt(st.raw_value),
            persisted,
            _fmt(out),
            _fmt(offset),
        )
        st.offset = offset
        self._accept_counter(spec, st, value, poll)
        poll.rebased[key] = offset
        return True

    def _track_low(self, spec: SensorSpec, st: _KeyState, value: float, poll: _Poll) -> bool:
        """Follow a persisting lower value. Return True if it continues a track."""
        if st.low is not None:
            rise = value - st.low
            if rise >= -COUNTER_JITTER - _ABS_TOL and rise <= self._allowance(
                spec, st.low_at, poll.now
            ) + _ABS_TOL:
                st.low = max(st.low, value)
                st.low_at = poll.now
                return True
        st.low = value
        st.low_since = poll.now
        st.low_at = poll.now
        return False

    def _process_lifetime(
        self,
        key: str,
        spec: SensorSpec,
        st: _KeyState,
        raw: Any,
        present: bool,
        poll: _Poll,
    ) -> None:
        number = self._numeric(key, spec, st, raw, present, poll)
        if number is None:
            return
        value = float(number)
        if not self._check_range(key, spec, st, raw, value, poll):
            return
        poll.valid.add(key)

        if st.raw_value is None:
            self._counter_first_value(key, spec, st, value, poll)
            return

        last = st.raw_value
        if value > last + _ABS_TOL:
            self._counter_rise(key, spec, st, raw, value, poll)
            return
        if value >= last - _ABS_TOL:
            self._accept_counter(spec, st, value, poll)
            return
        st.clear_candidate()  # a held jump did not persist
        if last - value <= COUNTER_JITTER + _ABS_TOL:
            st.clear_low()
            return  # rounding jitter: hold, not a rejection

        continuing = self._track_low(spec, st, value, poll)
        assert st.low_since is not None
        persisted = (poll.now - st.low_since).total_seconds()
        if not continuing and not poll.after_gap:
            # A lifetime counter never decreases between two consecutive
            # polls. A genuine reset costs this one poll; the following lower
            # values are no longer evidence (continuing).
            self._evidence(
                poll, key, f"lifetime counter fell from {_fmt(last)} to {_fmt(value)}"
            )
        if continuing and persisted >= self.config.lifetime_rebase_after_s:
            out = float(st.value)
            offset = _round(out - value)
            st.offset = offset
            st.raw_value = value
            st.value = _round(value + offset)
            st.accepted_at = poll.now
            st.integ = 0.0
            st.clear_candidate()
            st.clear_low()
            poll.rebased[key] = offset
            _LOGGER.warning(
                "%s: counter reset detected (raw %s below %s for %.0f s); "
                "continuing from %s with offset %s",
                key,
                _fmt(value),
                _fmt(last),
                persisted,
                _fmt(out),
                _fmt(offset),
            )
            return
        self._reject(
            poll,
            key,
            raw,
            RejectReason.DECREASE,
            st,
            f"decrease {_fmt(_round(last - value))} below last {_fmt(last)}"
            + (f" (persisting {persisted:.0f} s)" if continuing else ""),
            # A persisting lower value is no longer a sign of a garbage frame.
            hard=not continuing,
        )

    def _in_window(self, now: datetime) -> bool:
        local = now.astimezone(self.tz)
        day = local.date()
        midnights = (
            datetime.combine(day, time(0), tzinfo=self.tz),
            datetime.combine(day + timedelta(days=1), time(0), tzinfo=self.tz),
        )
        window = timedelta(minutes=self.config.midnight_window_min)
        return any(abs(now - m.astimezone(UTC)) <= window for m in midnights)

    def _process_daily(
        self,
        key: str,
        spec: SensorSpec,
        st: _KeyState,
        raw: Any,
        present: bool,
        poll: _Poll,
    ) -> None:
        number = self._numeric(key, spec, st, raw, present, poll)
        if number is None:
            return
        value = float(number)
        if not self._check_range(key, spec, st, raw, value, poll):
            return
        poll.valid.add(key)
        today = poll.local.date()

        # Rule 4: yesterday's total repeated after the rollover.
        if st.day_closed_value is not None:
            closed = st.day_closed_value
            if value >= closed - STALE_TOLERANCE - _ABS_TOL:
                if poll.local.time() < STALE_UNTIL:
                    self._reject(
                        poll,
                        key,
                        raw,
                        RejectReason.STALE_DAILY,
                        st,
                        f"{_fmt(value)} repeats yesterday's total {_fmt(closed)}",
                    )
                    return
                _LOGGER.info(
                    "%s: value %s equal to yesterday's total accepted at noon",
                    key,
                    _fmt(value),
                )
                self._accept_counter(spec, st, value, poll)
                return
            st.day_closed_value = None

        if st.raw_value is None:
            self._counter_first_value(key, spec, st, value, poll)
            return

        last = st.raw_value
        if value > last + _ABS_TOL:
            self._counter_rise(key, spec, st, raw, value, poll)
            return
        if value >= last - _ABS_TOL:
            self._accept_counter(spec, st, value, poll)
            return
        st.clear_candidate()  # a held jump did not persist
        if last - value <= COUNTER_JITTER + _ABS_TOL:
            st.clear_low()
            return

        small = value <= max(DAILY_RESET_ABS, DAILY_RESET_REL * last) + _ABS_TOL
        new_day = st.day is not None and today > st.day
        if small and (new_day or self._in_window(poll.now)):
            _LOGGER.debug("%s: daily reset %s -> %s", key, _fmt(last), _fmt(value))
            self._accept_counter(spec, st, value, poll)
            return

        continuing = self._track_low(spec, st, value, poll)
        assert st.low_since is not None
        persisted = (poll.now - st.low_since).total_seconds()
        # Restart: the lower value appeared after the inverter was silent for
        # longer than the grace period (measured when the drop was first seen).
        restart = (
            small
            and st.day == today
            and st.accepted_at is not None
            and (st.low_since - st.accepted_at).total_seconds()
            > self.config.grace_period_s
        )
        if not continuing and not restart and not poll.after_gap:
            # A daily counter does not fall during the day between two
            # consecutive polls of a running inverter.
            self._evidence(
                poll, key, f"daily counter fell from {_fmt(last)} to {_fmt(value)}"
            )
        if continuing and persisted >= self.config.daily_reset_confirm_s:
            if restart:
                _LOGGER.info(
                    "%s: daily counter reset after inverter restart (%s -> %s)",
                    key,
                    _fmt(last),
                    _fmt(value),
                )
            else:
                _LOGGER.warning(
                    "%s: daily counter reset outside the midnight window "
                    "(%s -> %s) accepted after %.0f s",
                    key,
                    _fmt(last),
                    _fmt(value),
                    persisted,
                )
            self._accept_counter(spec, st, value, poll)
            return
        kind = "reset after inverter restart" if restart else "unexpected reset"
        self._reject(
            poll,
            key,
            raw,
            RejectReason.UNEXPECTED_RESET,
            st,
            f"{kind} {_fmt(last)} -> {_fmt(value)} awaiting confirmation "
            f"({persisted:.0f}/{self.config.daily_reset_confirm_s} s)",
            hard=not continuing,
        )


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        parsed = raw
    elif isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _opt_float(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise TypeError("boolean is not a number")
    number = float(raw)
    if math.isnan(number) or math.isinf(number):
        raise ValueError("not a finite number")
    return number


def _state_from_json(
    item: Any, saved_at: datetime | None, now: datetime
) -> _KeyState | None:
    if not isinstance(item, Mapping):
        raise TypeError("state is not a mapping")
    value = _opt_float(item.get("value"))
    if value is None:
        return None
    offset = _opt_float(item.get("offset")) or 0.0
    raw_value = _opt_float(item.get("raw_value"))
    if raw_value is None:
        raw_value = _round(value - offset)
    accepted_at = _parse_dt(item.get("accepted_at")) or saved_at or now
    accepted_at = min(accepted_at, now)
    day_raw = item.get("day")
    day = date.fromisoformat(day_raw) if day_raw else None
    return _KeyState(
        value=value,
        raw_value=raw_value,
        accepted_at=accepted_at,
        offset=offset,
        day=day,
        day_closed_value=_opt_float(item.get("day_closed_value")),
    )
