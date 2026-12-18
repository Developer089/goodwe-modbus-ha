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
  whole, because a corrupted frame damages its neighbouring registers too.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
import logging
import math
import re
from typing import Any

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
# A counter rise this many times above the allowance cannot be energy: it is
# evidence of a corrupted frame (e.g. bytes shifted by one register, x256).
IMPOSSIBLE_RISE_FACTOR = 1000.0
# A lifetime counter that falls to at most this fraction of its last value
# (and by more than IMPOSSIBLE_DROP_MIN) is evidence of a corrupted frame.
IMPOSSIBLE_DROP_REL = 0.5
IMPOSSIBLE_DROP_MIN = 1.0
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
    POLL_QUARANTINE = "poll_quarantine"


# Rejections that count toward the poll quarantine.
HARD_REASONS: frozenset[RejectReason] = frozenset(
    {
        RejectReason.OUT_OF_RANGE,
        RejectReason.SPIKE,
        RejectReason.DECREASE,
        RejectReason.UNEXPECTED_RESET,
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

    if cls in INSTANT_CLASSES or cls in COUNTER_CLASSES:
        sentinels.update(_COMMON_SENTINELS)

    if cls is SensorClass.POWER:
        scale = 0.001 if unit == "kW" else 1.0
        limit = kind_limit_w(kind, config) * scale
        min_value = -50 * scale if kind == "PV" else -limit
        max_value = limit
        if Strictness(config.strictness) is Strictness.STRICT:
            step = limit
        if kind == "PV":
            sentinels.update(_PV_POWER_SENTINELS)
    elif cls is SensorClass.VOLTAGE:
        min_value = 0
        max_value = 1000 if kind in ("PV", "BAT", "BMS") else 500
    elif cls is SensorClass.CURRENT:
        scale = 1000.0 if unit == "mA" else 1.0
        limit = (400 if kind in ("BAT", "BMS") else 200) * scale
        min_value, max_value = -limit, limit
    elif cls is SensorClass.FREQUENCY:
        min_value, max_value = 0, 70
    elif cls is SensorClass.TEMPERATURE:
        min_value, max_value, step = -40, 120, 25
    elif cls is SensorClass.PERCENT:
        min_value, max_value = 0, 100
        if "soc" in info.key.lower():
            step = 20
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
    return spec.sensor_class is SensorClass.FREQUENCY and 0 < value < 40


def _impossible(value: float, spec: SensorSpec) -> bool:
    """Whether an out-of-range value cannot be a measurement at all.

    Such a value proves that the frame it came from is corrupted, unlike a
    merely implausible value (for example 35 Hz or a power slightly above the
    configured limit).
    """
    cls = spec.sensor_class
    if cls is SensorClass.FREQUENCY:
        # A grid frequency is never negative and never above twice the range
        # (140 Hz); 0 Hz (no grid) is in range and 35 Hz merely out of range.
        return value < 0 or (spec.max_value is not None and value > 2 * spec.max_value)
    if cls is SensorClass.POWER_FACTOR or cls in COUNTER_CLASSES:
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

        for key, spec in self.specs.items():
            st = tentative[key]
            present = key in raw
            value = raw.get(key)
            cls = spec.sensor_class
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

        if quarantined:
            # Discard the whole poll. Only the observation of persisting lower
            # counter values survives, so a genuine simultaneous reset of
            # several counters can still be recognised over time.
            for key, st in tentative.items():
                real = self._states[key]
                real.low, real.low_since, real.low_at = st.low, st.low_since, st.low_at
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
        st.value = raw
        st.accepted_at = poll.now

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
        poll.valid.add(key)

        step = spec.max_step
        recent = (
            st.value is not None
            and st.accepted_at is not None
            and (poll.now - st.accepted_at).total_seconds() <= self.config.grace_period_s
        )
        if step is None or not recent:
            self._accept_instant(st, number, poll)
            return

        if st.candidate is not None:
            tolerance = max(0.01 * abs(st.candidate), step / 4)
            if abs(value - st.candidate) <= tolerance + _ABS_TOL:
                self._advance_candidate(st, value, poll)
                if st.candidate_count + 1 >= self.config.effective_confirm_polls:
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
                    f"change awaiting confirmation "
                    f"({st.candidate_count + 1}/{self.config.effective_confirm_polls})",
                )
                return
            st.clear_candidate()

        change = abs(value - float(st.value))
        if change <= step + _ABS_TOL:
            self._accept_instant(st, number, poll)
            return
        self._start_candidate(st, value, poll)
        if self.config.effective_confirm_polls <= 1:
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

    def _counter_candidate(
        self, key: str, spec: SensorSpec, st: _KeyState, raw: Any, value: float, poll: _Poll
    ) -> bool:
        """Handle a pending spike candidate. Return True if the poll is done."""
        if st.candidate is None:
            return False
        if not self._counter_consistent(spec, st, value, poll.now):
            st.clear_candidate()
            return False
        self._advance_candidate(st, value, poll)
        if st.candidate_count + 1 >= self.config.effective_confirm_polls:
            _LOGGER.info(
                "%s: counter jump %s -> %s (+%s) confirmed after %d polls",
                key,
                _fmt(st.raw_value),
                _fmt(value),
                _fmt(_round(value - (st.raw_value or 0.0))),
                st.candidate_count + 1,
            )
            self._accept_counter(spec, st, value, poll)
            return True
        self._reject(
            poll,
            key,
            raw,
            RejectReason.SPIKE,
            st,
            f"jump awaiting confirmation "
            f"({st.candidate_count + 1}/{self.config.effective_confirm_polls})",
        )
        return True

    def _counter_rise(
        self, key: str, spec: SensorSpec, st: _KeyState, raw: Any, value: float, poll: _Poll
    ) -> None:
        """Rise above the last accepted value (rules 3 and 4 of 3.5)."""
        assert st.raw_value is not None
        rise = value - st.raw_value
        allow = self._allowance(spec, st.accepted_at, poll.now)
        if rise <= allow + _ABS_TOL:
            self._accept_counter(spec, st, value, poll)
            return
        if rise > IMPOSSIBLE_RISE_FACTOR * allow:
            self._evidence(
                poll,
                key,
                f"rise {_fmt(_round(rise))} > {IMPOSSIBLE_RISE_FACTOR:g} x allowed "
                f"{_fmt(_round(allow))}",
            )
        self._start_candidate(st, value, poll)
        if self.config.effective_confirm_polls <= 1:
            self._accept_counter(spec, st, value, poll)
            return
        elapsed = (
            (poll.now - st.accepted_at).total_seconds() if st.accepted_at else 0.0
        )
        self._reject(
            poll,
            key,
            raw,
            RejectReason.SPIKE,
            st,
            f"rise {_fmt(_round(rise))} > allowed {_fmt(_round(allow))} "
            f"in {elapsed:.0f} s",
        )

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
        if self._counter_candidate(key, spec, st, raw, value, poll):
            return

        last = st.raw_value
        if value > last + _ABS_TOL:
            self._counter_rise(key, spec, st, raw, value, poll)
            return
        if value >= last - _ABS_TOL:
            self._accept_counter(spec, st, value, poll)
            return
        if last - value <= COUNTER_JITTER + _ABS_TOL:
            st.clear_low()
            return  # rounding jitter: hold, not a rejection

        continuing = self._track_low(spec, st, value, poll)
        assert st.low_since is not None
        persisted = (poll.now - st.low_since).total_seconds()
        if (
            not continuing
            and not poll.after_gap
            and last - value > IMPOSSIBLE_DROP_MIN
            and value <= IMPOSSIBLE_DROP_REL * last
        ):
            # A lifetime counter does not lose half its value between two
            # consecutive polls. A genuine reset costs this one poll; the
            # following lower values are no longer evidence (continuing).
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
        if self._counter_candidate(key, spec, st, raw, value, poll):
            return

        last = st.raw_value
        if value > last + _ABS_TOL:
            self._counter_rise(key, spec, st, raw, value, poll)
            return
        if value >= last - _ABS_TOL:
            self._accept_counter(spec, st, value, poll)
            return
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
