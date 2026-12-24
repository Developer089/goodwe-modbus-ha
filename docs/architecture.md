# Architecture and data-validation specification

This document is binding for implementation. When something here is ambiguous, choose the behaviour that **never lets a `total_increasing` sensor go backwards or spike**, and record the choice in the PR description. Background and evidence: [`research.md`](research.md).

## 1. Key decisions

| Decision | Choice | Reason |
|---|---|---|
| Protocol layer | Use the **`goodwe` PyPI library, requirement `goodwe>=0.4.10`** (HA core and HACS 0.9.9.31 pin 0.4.10; hassfest requires a minimum version for a package core already depends on). No hand-written register maps. | It covers ET/EH/BT/BH (+ESA/EHA), ES/EM/BP and DT/MS/D-NS/XS, autodetection, UDP AA55, Modbus-RTU-over-UDP and Modbus TCP. All known data glitches are value-level problems (corrupt frames, inverter bugs), not decoding errors in the library, so a validation layer on top of the library fixes them. Following the core version avoids dependency conflicts in one HA install. A hand-written map would re-create years of model-specific fixes. |
| Domain | `goodwe_modbus` | Must not collide with core/HACS `goodwe`. Both can be installed side by side. |
| Scope v1 | **Read-only**: sensors + diagnostic sensors. No settings writes, numbers, selects or buttons. | The differentiator is clean data. Writes can come in v2 through the library's `write_setting`. |
| Validation location | Pure module `validation.py` (stdlib only). The coordinator applies it to every poll **before** `coordinator.data` is set. | Unit-testable without HA. Entities never see raw data. |
| Persistence | `helpers.storage.Store` per config entry (authoritative validator state, loaded **before** the first refresh) **plus** `RestoreSensor` on the entities (to show the last value if the first poll fails). | `RestoreSensor` data is available only after entities are added, which is after the first refresh. Without the Store, the first post-restart reading could not be checked. |
| Counters' state class | Lifetime counters: `TOTAL_INCREASING`. Daily counters: `TOTAL_INCREASING` (same as core, so the Energy dashboard accepts them). | Compatibility. The validator guarantees monotonicity within a day. |
| Python / HA | Python 3.13, HA 2026.x APIs: `entry.runtime_data`, `DataUpdateCoordinator(config_entry=...)`, `_attr_has_entity_name = True`, translation keys, `AddConfigEntryEntitiesCallback`. | Project rules. |

## 2. File layout

```
custom_components/goodwe_modbus/
  __init__.py          setup / unload / options-update listener
  manifest.json
  const.py             constants, option keys, defaults
  validation.py        PURE: classification, specs, DataValidator (no homeassistant, no goodwe imports)
  consistency.py       PURE: cross-checks between values of one poll, used by validation.py
  catalog.py           goodwe Sensor -> SensorInfo + HA entity description mapping
  coordinator.py       GoodWeModbusCoordinator (polling, validation, persistence, failure handling)
  entity.py            GoodWeModbusEntity base (device info, unique ids)
  sensor.py            measurement/counter sensors + diagnostic sensors
  config_flow.py       ConfigFlow (user, reconfigure) + OptionsFlow
  diagnostics.py       config-entry diagnostics (redacted)
  repairs.py           helpers that create/delete issue-registry issues (no fix flows in v1)
  strings.json
  translations/en.json
  translations/cs.json
  icons.json
  brand/icon.png       (follow the owner's existing integrations)
tests/
  conftest.py
  test_validation.py   plain pytest, no HA
  test_catalog.py
  test_config_flow.py  pytest-homeassistant-custom-component
  test_coordinator.py
  test_sensor.py
  test_diagnostics.py
  fixtures/            recorded runtime-data dicts (ET, DT, ES) + glitch sequences
hacs.json, README.md, README.cs.md, info.md, LICENSE (MIT), .github/workflows/{validate.yml,tests.yml}
```

### 2.1 `manifest.json`

```json
{
  "domain": "goodwe_modbus",
  "name": "GoodWe Modbus",
  "codeowners": ["@Developer089"],
  "config_flow": true,
  "documentation": "https://github.com/Developer089/goodwe-modbus-ha",
  "issue_tracker": "https://github.com/Developer089/goodwe-modbus-ha/issues",
  "integration_type": "device",
  "iot_class": "local_polling",
  "loggers": ["goodwe"],
  "requirements": ["goodwe>=0.4.10"],
  "version": "0.2.5"
}
```

### 2.2 `const.py`

```python
DOMAIN: Final = "goodwe_modbus"
PLATFORMS: Final = [Platform.SENSOR]

CONF_PROTOCOL = "protocol"            # "udp" | "tcp"
CONF_FAMILY = "family"                # "auto" | "et" | "es" | "dt"
CONF_COMM_ADDR = "comm_addr"          # int, 0 = library default
CONF_SCAN_INTERVAL = "scan_interval"  # seconds
CONF_TIMEOUT = "timeout"              # seconds, library per-request timeout
CONF_RETRIES = "retries"
CONF_FILTER_ENABLED = "filter_enabled"
CONF_STRICTNESS = "strictness"        # "relaxed" | "normal" | "strict"
CONF_MIDNIGHT_WINDOW = "midnight_window"   # minutes
CONF_RATED_POWER = "rated_power"      # kW, 0 = auto
CONF_GRID_MAX_POWER = "grid_max_power"  # kW, 0 = auto
CONF_GRACE_PERIOD = "grace_period"    # seconds
CONF_ZERO_POWER_WHEN_OFFLINE = "zero_power_when_offline"  # bool

PROTOCOL_UDP, PROTOCOL_TCP = "udp", "tcp"
DEFAULT_PORT = {PROTOCOL_UDP: 8899, PROTOCOL_TCP: 502}
FAMILIES = ("auto", "et", "es", "dt")  # lowercase: hassfest requires lowercase selector keys
DEFAULT_SCAN_INTERVAL = 10      # min 5, max 300
DEFAULT_TIMEOUT = 2             # 1..10
DEFAULT_RETRIES = 3             # 0..10
DEFAULT_GRACE_PERIOD = 300      # 30..3600
DEFAULT_MIDNIGHT_WINDOW = 30    # 5..180
STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.validator"   # Store key: f"{STORAGE_KEY}.{entry_id}"
```

### 2.3 `validation.py` (pure; spec in §3)

Allowed imports: `dataclasses`, `datetime`, `enum`, `math`, `re`, `collections`, `typing`, `logging`. **Never** `homeassistant` or `goodwe`.

### 2.4 `catalog.py`

```python
def sensor_info_from_goodwe(sensor: goodwe.Sensor) -> validation.SensorInfo
    # key=sensor.id_, unit=sensor.unit, kind=sensor.kind.name if sensor.kind else None, name=sensor.name
def build_infos(inverter: goodwe.Inverter) -> list[validation.SensorInfo]
def entity_description(info: validation.SensorInfo, cls: validation.SensorClass) -> GoodWeSensorEntityDescription
    # unit -> device_class/state_class/native unit:
    #   W -> POWER/MEASUREMENT, V -> VOLTAGE, A -> CURRENT, Hz -> FREQUENCY, C -> TEMPERATURE (°C),
    #   % -> BATTERY for battery_soc else None/MEASUREMENT, kWh -> ENERGY/TOTAL_INCREASING,
    #   VA -> APPARENT_POWER, var -> REACTIVE_POWER, h -> DURATION/TOTAL_INCREASING,
    #   "" or unknown -> no device class, no state class (text/enum)
    # entity_registry_enabled_default=False for: VA, var, BMS kind, and sensors whose id is in
    #   catalog.DISABLED_BY_DEFAULT (timestamps, raw code sensors such as *_code, diagnostic bitmaps).
    # translation_key = info.key when a translation exists, else name=info.name.
```

`GoodWeSensorEntityDescription(SensorEntityDescription)` adds `sensor_class: validation.SensorClass`. `catalog.py` may import `homeassistant` and `goodwe`. It contains no validation logic.

### 2.5 `coordinator.py`

```python
type GoodWeModbusConfigEntry = ConfigEntry[GoodWeModbusRuntimeData]

@dataclass
class GoodWeModbusRuntimeData:
    coordinator: GoodWeModbusCoordinator
    inverter: goodwe.Inverter

class GoodWeModbusCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: GoodWeModbusConfigEntry, inverter: goodwe.Inverter) -> None
    validator: validation.DataValidator
    infos: dict[str, validation.SensorInfo]
    rated_power_w: int               # resolved, see §3.2
    rated_power_source: str          # "option" | "inverter" | "model" | "fallback"
    last_success: datetime | None
    async def async_load_state(self) -> None      # load Store -> validator.restore(); call BEFORE first refresh
    async def _async_update_data(self) -> dict[str, Any]
    def is_value_available(self, key: str) -> bool   # validator.is_available(key, dt_util.utcnow())
    async def async_shutdown(self) -> None        # save Store immediately, then super()
```

`_async_update_data` algorithm:

1. `now = dt_util.utcnow()` (aware). Call `self.validator.midnight_rollover(now)`. It is cheap and idempotent, and it resets daily counters to 0 when the local date has changed and the inverter is offline (§3.6).
2. `raw = await inverter.read_runtime_data()`.
   * On `RequestFailedException` / `InverterError` / `asyncio.TimeoutError` / `OSError`: `self.validator.on_comm_failure(now)`. If `self.validator.any_available(now)` is true, **return** `self.validator.current_values()`. Do not raise, so entities stay available during the grace period and each entity decides with `is_value_available`. Otherwise raise `UpdateFailed`. Any other exception from the library (for example the ValueError in goodwe#147) is treated the same way and logged at debug level with the traceback.
3. `result = self.validator.process(raw, now)`. If filtering is disabled, the validator still runs in pass-through mode: sentinels are mapped to `None`, nothing else is checked (§3.9).
4. Log every rejection at debug level. Call `repairs.async_update_issues(hass, entry, self.validator.stats, ...)` (§5).
5. `self._store.async_delay_save(self.validator.snapshot, 60)`.
6. Return `result.values`.

`coordinator.data` therefore **always** contains only validated values (a rejected value is replaced by the last valid value, or `None` if none exists).

### 2.6 `__init__.py`

```python
async def async_setup_entry(hass, entry: GoodWeModbusConfigEntry) -> bool:
    inverter = await goodwe.connect(host, port, family or None, comm_addr, timeout, retries)  # InverterError -> ConfigEntryNotReady
    coordinator = GoodWeModbusCoordinator(hass, entry, inverter)
    await coordinator.async_load_state()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = GoodWeModbusRuntimeData(coordinator, inverter)
    device registry: identifiers {(DOMAIN, serial)}, manufacturer "GoodWe", model=model_name,
                     sw_version=firmware, hw_version=arm_firmware, serial_number=serial
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))  # options -> reload
async def async_unload_entry(hass, entry) -> bool        # unload platforms, coordinator.async_shutdown()
async def async_remove_entry(hass, entry) -> None       # Store(...).async_remove()
```

The family string passed to `goodwe.connect` is `None` for "auto", otherwise the stored lowercase value upper-cased: "ET", "ES" or "DT".

### 2.7 `entity.py`, `sensor.py`

```python
class GoodWeModbusEntity(CoordinatorEntity[GoodWeModbusCoordinator]):
    _attr_has_entity_name = True
    def __init__(self, coordinator, key: str) -> None   # unique_id = f"{serial}-{key}", device_info by serial

class GoodWeModbusSensor(GoodWeModbusEntity, RestoreSensor):
    entity_description: GoodWeSensorEntityDescription
    native_value -> coordinator.data.get(key)   # already validated
    available -> coordinator.is_value_available(key)   # §3.7
    async_added_to_hass: restore last native value via async_get_last_sensor_data();
        show it only until the first coordinator update that contains a value for this key.
        The restored value is NOT fed into the validator (the Store is authoritative).

class RejectedReadingsSensor(GoodWeModbusEntity, SensorEntity)   # §5, EntityCategory.DIAGNOSTIC
class LastSuccessfulPollSensor(GoodWeModbusEntity, SensorEntity)  # TIMESTAMP, DIAGNOSTIC
```

Create one `GoodWeModbusSensor` for every `SensorInfo` whose `SensorClass` is not `IGNORED`. With `zero_power_when_offline` on, power sensors of class `POWER` with kind PV, AC or UPS report `0` instead of unavailable once the grace period is over. Counters are never set to 0 this way.

## 3. Validation specification (`validation.py`)

### 3.1 Public API

```python
class SensorClass(StrEnum):
    POWER = "power"                 # W (also VA, var: same rules with their own limits)
    VOLTAGE = "voltage"             # V
    CURRENT = "current"             # A
    FREQUENCY = "frequency"         # Hz
    TEMPERATURE = "temperature"     # C
    PERCENT = "percent"             # % (SoC, SoH, load %, power factor in %)
    POWER_FACTOR = "power_factor"   # unitless pf (-1..1)
    ENERGY_DAILY = "energy_daily"   # kWh, resets daily
    ENERGY_TOTAL = "energy_total"   # kWh, lifetime
    HOURS_TOTAL = "hours_total"     # h, lifetime (h_total)
    OTHER = "other"                 # enums, text, timestamps, codes: pass-through (None stays None)
    IGNORED = "ignored"             # not exposed as an entity

class Strictness(StrEnum):
    RELAXED = "relaxed"; NORMAL = "normal"; STRICT = "strict"

class RejectReason(StrEnum):
    NOT_NUMERIC = "not_numeric"
    SENTINEL = "sentinel"
    OUT_OF_RANGE = "out_of_range"
    SPIKE = "spike"                     # rise above the allowed rate, not (yet) confirmed
    DECREASE = "decrease"               # a lifetime counter went down
    UNEXPECTED_RESET = "unexpected_reset"  # a daily counter dropped outside the window
    STALE_DAILY = "stale_daily"         # yesterday's daily value repeated after a rollover
    POLL_QUARANTINE = "poll_quarantine" # discarded because too many sensors failed in this poll

@dataclass(frozen=True, slots=True)
class SensorInfo:
    key: str
    unit: str
    kind: str | None        # "PV" | "AC" | "UPS" | "BAT" | "GRID" | "BMS" | None
    name: str = ""

@dataclass(frozen=True, slots=True)
class SensorSpec:
    key: str
    sensor_class: SensorClass
    kind: str | None
    min_value: float | None          # inclusive physical minimum (None = unbounded)
    max_value: float | None          # inclusive physical maximum
    max_rate_per_hour: float | None  # counters only: max increase per hour (kWh/h = kW; h/h for hours)
    max_step: float | None           # instantaneous only: max |change| between polls before confirmation is needed (None = no step check)
    sentinels: frozenset[float]      # raw values treated as "no data"

@dataclass(frozen=True, slots=True)
class ValidationConfig:
    enabled: bool = True
    strictness: Strictness = Strictness.NORMAL
    rated_power_w: int = 10_000          # resolved by the coordinator (§3.2); must be > 0
    grid_max_power_w: int | None = None  # None -> max(4 * rated_power_w, 50_000)
    confirm_polls: int | None = None     # None -> from strictness: relaxed 2, normal 3, strict 5
    energy_margin: float | None = None   # None -> relaxed 2.0, normal 1.5, strict 1.2
    min_energy_step_kwh: float = 0.5     # allowance always granted regardless of elapsed time
    midnight_window_min: int = 30        # ± minutes around local midnight
    grace_period_s: int = 300
    daily_reset_confirm_s: int = 300     # how long a lower daily value must persist outside the window
    lifetime_rebase_after_s: int = 3600  # how long a lower lifetime value must persist before rebasing
    quarantine_threshold: int = 2        # >= this many hard rejections in one poll -> whole poll discarded
    history_size: int = 20               # rejections kept in stats.recent

@dataclass(frozen=True, slots=True)
class Rejection:
    key: str
    raw: Any
    reason: RejectReason
    last_valid: float | None
    at: datetime                         # aware UTC
    detail: str = ""                     # human-readable, e.g. "rise 4452.9 kWh > allowed 0.5 kWh in 10 s"

@dataclass(slots=True)
class ValidationResult:
    values: dict[str, Any]               # every known key -> validated value (last valid or None)
    rejections: list[Rejection]
    pending: dict[str, int]              # key -> consecutive confirmations collected so far
    quarantined: bool

@dataclass(slots=True)
class ValidatorStats:
    total_rejected: int = 0
    rejected_polls: int = 0
    by_reason: dict[str, int] = field(default_factory=dict)
    by_key: dict[str, int] = field(default_factory=dict)
    recent: deque[Rejection] = ...       # maxlen = config.history_size
    last_rejection_at: datetime | None = None
    rebased: dict[str, float] = field(default_factory=dict)   # key -> current offset (§3.5)

def classify(info: SensorInfo) -> SensorClass
def build_spec(info: SensorInfo, cls: SensorClass, config: ValidationConfig) -> SensorSpec
def parse_rated_power(model_name: str | None) -> int | None
def resolve_rated_power(option_kw: float | None, inverter_w: int | None, model_name: str | None) -> tuple[int, str]

class DataValidator:
    def __init__(self, infos: Iterable[SensorInfo], config: ValidationConfig, tz: tzinfo) -> None
    config: ValidationConfig
    specs: dict[str, SensorSpec]
    stats: ValidatorStats
    def process(self, raw: Mapping[str, Any], now: datetime) -> ValidationResult
    def on_comm_failure(self, now: datetime) -> None
    def midnight_rollover(self, now: datetime) -> list[str]      # keys reset to 0
    def is_available(self, key: str, now: datetime) -> bool
    def any_available(self, now: datetime) -> bool
    def current_values(self) -> dict[str, Any]
    def snapshot(self) -> dict[str, Any]                         # JSON-serialisable
    def restore(self, data: Mapping[str, Any], now: datetime) -> None
```

All `datetime` arguments must be timezone-aware. Raise `ValueError` for a naive datetime. The local date is `now.astimezone(tz).date()`. The validator keeps per-key state:

```python
@dataclass(slots=True)
class _KeyState:
    value: float | Any | None = None      # last accepted (output) value
    raw_value: float | None = None        # last accepted raw value (before rebase offset)
    accepted_at: datetime | None = None
    offset: float = 0.0                   # lifetime rebase offset (§3.5)
    day: date | None = None               # local date of value (daily counters)
    day_closed_value: float | None = None # daily value at the moment of rollover (stale detection)
    candidate: float | None = None        # value awaiting confirmation
    candidate_count: int = 0
    candidate_since: datetime | None = None
```

### 3.2 Classification and limits

`classify(info)`:

| Condition (first match wins) | Class |
|---|---|
| unit `kWh` and (key contains `_day` or name starts with "Today") | `ENERGY_DAILY` |
| unit `kWh` | `ENERGY_TOTAL` |
| unit `h` and key `h_total` | `HOURS_TOTAL` |
| unit `W`, `kW`, `VA`, `var` | `POWER` |
| unit `V` | `VOLTAGE` |
| unit `A`, `mA` | `CURRENT` |
| unit `Hz` | `FREQUENCY` |
| unit `C` | `TEMPERATURE` |
| unit `%` | `PERCENT` |
| unit `""` and key contains `power_factor` | `POWER_FACTOR` |
| anything else | `OTHER` |

`catalog.py` may override the class through a small dict `CLASS_OVERRIDES: dict[str, SensorClass]` for keys that the heuristics get wrong (each override needs a comment that cites the register).

`resolve_rated_power`: option (kW × 1000) if > 0 → `"option"`; else `inverter.rated_power` if > 0 → `"inverter"` (ET); else `parse_rated_power(model_name)` → `"model"`; else `30_000, "fallback"` (and create the repair issue `rated_power_unknown`). `parse_rated_power` patterns, case-insensitive, first match wins: `GW(\d+(?:\.\d+)?)K` → ×1000 (GW10K-ET, GW29.9K-ET, GW25K-ETA-G20); `GW(\d{3,6})[A-Z-]` → that number in W (GW5000-DT, GW5048D-ES → 5048, GW3600-EH). Otherwise `None`.

Let `P = rated_power_w` and `G = grid_max_power_w or max(4 * P, 50_000)`. `kind_limit_w(kind)`: PV → `1.5 * P` (DC oversizing), AC/UPS → `1.2 * P`, BAT/BMS → `1.5 * P`, GRID or None → `G`.

Ranges (inclusive; a value outside → `OUT_OF_RANGE`):

| Class | min | max | max_step (needs confirmation if exceeded) |
|---|---|---|---|
| POWER, kind PV | −50 | `kind_limit_w` | none |
| POWER, other kinds | `−kind_limit_w` | `kind_limit_w` | none |
| VOLTAGE, kind PV/BAT/BMS | 0 | 1000 | none |
| VOLTAGE, AC/UPS/GRID/None | 0 | 500 | none |
| CURRENT, BAT/BMS | −400 | 400 | none |
| CURRENT, others | −200 | 200 | none |
| FREQUENCY | 0 | 70, and any value in (0, 40) is out of range | none |
| TEMPERATURE | −40 | 120 | 25 °C |
| PERCENT (SoC/SoH/other) | 0 | 100 | 20 (SoC only: key contains `soc`) |
| POWER_FACTOR | −1 | 1 (every runtime power factor of goodwe 0.4.10 is decoded with scale 1000; a sensor in % needs a `PERCENT` override) | none |
| ENERGY_DAILY | 0 | `kind_limit_w/1000 × 24 × 1.1` kWh | — |
| ENERGY_TOTAL | 0 | 10_000_000 kWh | — |
| HOURS_TOTAL | 0 | 1_000_000 h | — |

Power has **no** step check: real power changes by the full rated power within seconds (clouds, kettles, battery mode switches). It is protected by the range and by poll quarantine.

Counter `max_rate_per_hour`: ENERGY_* → `kind_limit_w / 1000` kWh per hour (PV counters use the PV limit, battery counters the BAT limit, import/export/load/meter counters the GRID limit). HOURS_TOTAL → 1.0 h per hour.

Sentinels (after the library's scaling; compared with `math.isclose(abs_tol=1e-9)`). A raw value equal to a sentinel is treated as missing (`SENTINEL`, does not count toward quarantine):

* all numeric classes: `None`, NaN, ±inf, `65535`, `6553.5`, `655.35`, `−32768`, `−3276.8`, `32767`, `3276.7`, `4294967295`, `429496729.5`, `2147483647`, `−2147483648`, `−1` for POWER with kind PV (unused MPPT, goodwe#51);
* ENERGY_* / HOURS_TOTAL additionally `−0.1` and any negative value down to `−1` (`NOT_NUMERIC` for non-numbers, `SENTINEL` for these negatives); a counter below `−1` is `OUT_OF_RANGE` (a float decoded from foreign bytes, e.g. −2.658e33 kWh);
* PERCENT additionally `255`, `200`.

Booleans are not numeric. A string that parses as a float is accepted as numeric. OTHER-class values are passed through unchanged, and only `None` is replaced by the last value.

Strictness also scales ranges: relaxed multiplies `kind_limit_w` by 1.5, strict by 1.0 (normal 1.0); strict adds a step check on POWER of `kind_limit_w` (a full-scale swing in one poll must be confirmed).

### 3.3 Confirmation mechanism (all classes)

A suspicious value (step too large, counter rise too large) is **not** shown. It becomes `candidate`. On each next poll:

* if the new raw value is "consistent with the candidate" — for instantaneous classes within `max(1 % of |candidate|, max_step/4)`; for counters `>= candidate` and the rise from the candidate is within the normal rate allowance — increment `candidate_count`, and update `candidate` to the new value;
* otherwise drop the candidate, increment the rejection stats and evaluate the new value normally against the last accepted value.

When `candidate_count + 1 >= confirm_polls`, the latest consistent value is accepted. A confirmed counter jump is logged at info level with the size of the jump. Every poll in which a value is held as a candidate creates one `Rejection(reason=SPIKE)`. A value that is out of range is **never** confirmed: it is always rejected.

### 3.4 Instantaneous classes

Order of checks: numeric → sentinel → range → step (only if `max_step` is set and a previous accepted value is less than `grace_period_s` old). On rejection the output stays the last accepted value. Its `accepted_at` is not updated, so availability ages out naturally (§3.7).

### 3.5 Lifetime counters (ENERGY_TOTAL, HOURS_TOTAL)

Let `last` = last accepted raw value, `out` = last output (= `last + offset`), `dt_h = (now − accepted_at)` in hours, and `allow = max(min_energy_step_kwh, max_rate_per_hour × dt_h × energy_margin)` (for HOURS_TOTAL `min_step = 0.1`).

1. No previous value (first run without a Store): accept if within range. To protect against a garbage first value, when `confirm_polls > 1` the first value must be confirmed like a candidate (2 consistent polls in normal mode, using the counter rule above).
2. `raw == last` → accept (refresh `accepted_at`).
3. `last < raw <= last + allow` → accept.
4. `raw > last + allow` → `SPIKE` candidate (§3.3). Garbage like `1.5 → 4454.4 → 1.5` (HACS#441) is never shown.
5. `raw < last`:
   * `last − raw <= 0.1` (rounding/jitter, HACS#214): hold `out`, no rejection counted.
   * otherwise `DECREASE` rejection: output stays `out`. Track the lower value as a *rebase candidate*. If values keep arriving that are below `last`, monotonic among themselves and with plausible rates, for at least `lifetime_rebase_after_s`, the counter was really reset (inverter replaced, firmware reset). Then set `offset = out − raw_now`, accept, record `stats.rebased[key] = offset`, and raise the repair issue `counter_rebased`. **The output never decreases.** The offset is persisted. If the raw counter later returns above `out − offset`, nothing special happens: the output simply continues to rise.
6. The output value is `raw + offset`, rounded to the source resolution (3 decimals).

### 3.6 Daily counters (ENERGY_DAILY)

Let `local = now.astimezone(tz)`. In the window means `|local − nearest local midnight| <= midnight_window_min`. `new_day` means `state.day` is not `None` and `local.date() > state.day`.

1. Range, sentinel and negative checks as for lifetime counters.
2. Rise check as in §3.5 (rule 3/4) against the last accepted value of the **same day**.
3. Decrease (`raw < last − 0.1`):
   * if (`in window` or `new_day`) and `raw <= max(0.5, 0.25 × last)` → genuine reset: accept, set `day = local.date()`, clear `day_closed_value`;
   * else if the last poll was more than `grace_period_s` ago (inverter was offline, i.e. it restarted) and `raw` is small (`<= max(0.5, 0.25 × last)`) and `local.date() == state.day` → **restart reset**: accept the new lower value only after it persisted for `daily_reset_confirm_s` while rising plausibly. Until then hold. HA then sees a single reset, and only the energy after the reset is counted again.
   * else → `UNEXPECTED_RESET` rejection, hold `last`. If the lower value persists and rises plausibly for `daily_reset_confirm_s`, accept it as a mid-day reset by the inverter (HACS#328) and log a warning. This cannot create phantom energy: HA counts a reset once and from then on only the increases.
4. **Stale value after rollover:** after `midnight_rollover` set the counter to 0 (`day_closed_value = v`), a raw value `abs(raw − v) <= 0.05` on the new day is rejected with `STALE_DAILY` (the PV-only inverter wakes up still showing yesterday's total) until the raw value drops below `v` or `local` is past 12:00. If the raw value is still equal at noon, accept it as a genuine reading.
5. `day` is updated to `local.date()` on every accepted value.

`midnight_rollover(now)`: for each daily key whose `state.day < local.date()`, **and** whose last accepted value is older than `grace_period_s` (inverter offline), and `local` is inside the window or later: set output to 0, `day_closed_value = previous`, `day = local.date()`. Return the keys. If the inverter is online across midnight (battery systems), do nothing: the inverter resets the counter itself, and rule 3 accepts the reset inside the window.

### 3.7 Poll quarantine, communication errors, availability

* **Quarantine:** count the *hard* rejections in one poll (OUT_OF_RANGE, SPIKE, DECREASE beyond jitter, UNEXPECTED_RESET). If `>= quarantine_threshold`, discard **all** numeric values of that poll. Every key keeps its last value. Candidates of this poll are not advanced, `stats.rejected_polls += 1`, one extra `Rejection(key="*", reason=POLL_QUARANTINE)` is recorded, and `result.quarantined = True`. OTHER-class values from a quarantined poll are also discarded. Rationale: a corrupted frame (goodwe#147, HACS#441) hits many registers at once. Accepting the plausible-looking parts of a garbage frame is unsafe.
* **Corrupted-frame evidence:** one provably corrupted value is enough to quarantine the poll the same way (the detail of the `*` rejection starts with `corrupted frame`). Evidence is:
  * NaN or ±inf (only a float register decoded from foreign bytes can produce it);
  * an `OUT_OF_RANGE` value that is physically impossible: any counter (above 10 000 000 kWh / 1 000 000 h or below −1), any power factor with |pf| > 1, a negative frequency or one above twice the range, any other value beyond ten times its range bound;
  * a counter rise above `IMPOSSIBLE_RISE_FACTOR` (1000) × the allowance (0.5 kWh → 500 kWh between two 8 s polls);
  * a lifetime counter that falls by more than 1 kWh **and** to at most half of its last value, between two polls without a communication failure in between;
  * a `datetime` (the inverter clock) that decoded in the previous poll and is `None` now (goodwe maps a decode error of one sensor to `None` and keeps the rest of the frame).

  A value only counts as evidence if its key was valid in the previous accepted poll **and** was not already out of range or impossible in the previous poll (`_bad_prev`, updated after every poll, quarantined or not). A register that stays broken (a missing meter reporting NaN, an unused input) therefore quarantines at most one poll. For the same reason an `OUT_OF_RANGE` value of a key that was already out of range in the previous poll is a soft rejection. A genuine lifetime reset costs one quarantined poll; the persisting lower values are then soft (`continuing`).
* **No frame check in the transport.** goodwe 0.4.10 does not compare the Modbus TCP transaction ID, protocol ID or unit ID of a response with the request and tolerates extra bytes. The integration does not patch this: the commands are private attributes built per family in the library constructors, the MBAP length check was disabled in the library because of firmware bugs in V2.0 dongles, and a stricter check cannot be verified without captured frames from the affected dongles. A response whose function code is an exception (`0x83`) already raises `RequestRejectedException` in the library and is a communication failure (values unchanged). Exception bytes *inside* an accepted payload are caught by the value checks above.
* **`on_comm_failure(now)`:** records the failure time and does not change values.
* **`is_available(key, now)`:**
  * ENERGY_TOTAL / HOURS_TOTAL / ENERGY_DAILY: `True` once any value was ever accepted or restored (counters hold their last valid value through outages and at night; never 0, never `unavailable` → no reset pattern in the statistics).
  * all others: `accepted_at is not None and now − accepted_at <= grace_period_s`.
* **`any_available(now)`:** true if any key is available.
* `None` from the library for a key (decode error) → missing: keep the last value, no rejection is counted unless the key is numeric and was valid in the previous poll (then `NOT_NUMERIC`, a soft rejection that does not count toward quarantine).

### 3.8 Persistence across restarts

`snapshot()` returns:

```json
{"version": 1, "saved_at": "2026-12-11T15:00:00+00:00",
 "keys": {"e_total": {"value": 12345.6, "raw_value": 12345.6, "accepted_at": "...", "offset": 0.0,
                      "day": null, "day_closed_value": null},
          "e_day": {"value": 12.3, "raw_value": 12.3, "accepted_at": "...", "offset": 0.0,
                    "day": "2026-12-11", "day_closed_value": null}},
 "stats": {"total_rejected": 7, "rejected_polls": 2, "by_reason": {}, "by_key": {}, "rebased": {}}}
```

Only counter classes are persisted (instantaneous values must not be restored as fresh). Candidates are not persisted. `restore(data, now)` seeds `_KeyState` for those keys. After restore, the first reading is validated against the restored value with `dt_h = now − accepted_at`. A restart can therefore produce neither a dip nor a spike: a lower reading is a `DECREASE`, and a higher reading is accepted only within `rate × elapsed × margin`. A restored daily value from an earlier local date is handled by §3.6 (new day). Unknown `version` → ignore the data and log a warning.

The coordinator stores it with `Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry_id}")`, `async_delay_save(..., 60)` after each poll, and saves immediately in `async_shutdown`.

### 3.9 Filter disabled

With `enabled = False`, `process` only maps sentinels/non-numerics to `None` and still replaces `None` with the last value. There are no range, rate, monotonicity or quarantine checks. Persistence still runs, so turning the filter on later has a baseline.

### 3.10 Worked examples (must exist as unit tests)

| Scenario (P = 10 kW, poll 10 s, normal) | Input sequence | Output |
|---|---|---|
| Byte-shift spike (HACS#441) | `e_bat_charge_total` 1.5, 4454.4, 1.5 | 1.5, 1.5, 1.5; 1 SPIKE, poll quarantined (rise > 1000 × allowance) |
| Multi-counter garbage poll | e_total +2560, e_total_exp +256 in one poll | whole poll quarantined |
| Dip to 0 (goodwe#4) | e_total 1000.0, 0, 1000.0 | 1000.0 ×3; poll quarantined |
| −0.1 sentinel | e_day 5.0, −0.1, 5.1 | 5.0, 5.0, 5.1 |
| Daily midnight reset, battery system online | e_day 20.0 at 23:59:50, 0.0 at 00:00:05 | 20.0, 0.0 |
| Mid-day reset (HACS#328) | e_day 8.0 at 13:00, 0.0 at 13:00:10 … | held at 8.0 for 300 s, then the rising post-reset value |
| PV-only wake-up with stale value | offline 20:00–07:00, rollover → 0 at 00:00, 07:00 reads 31.2 (yesterday), 07:10 reads 0.1 | 0, 0 (STALE_DAILY), 0.1 |
| HA restart, offline 2 h | stored e_total 1000.0, first read 1012.0 (P limit 15 kW × 2 h × 1.5 = 45 kWh) | 1012.0 |
| HA restart, garbage first read | stored 1000.0, reads 26600.0, 1000.1 | 1000.0, 1000.1 |
| Absurd PV power (goodwe#147) | ppv 187 895 908 | rejected OUT_OF_RANGE, poll quarantined |
| Comm loss | 3 failures over 30 s, grace 300 s | instantaneous values available with last value; after 300 s unavailable; counters stay |
| Genuine counter reset | e_total reads 5.0 instead of 1000.0 for > 1 h, rising | output stays 1000.0, then 1000.0 + Δ (offset 995.0), repair issue; only the first lower poll is quarantined |
| Real GW10K-ET, meter float | meter_e_total_exp 10 574.28 → 3.69e16, meter_freq −28.16, PF L1 4.607 → normal | held, poll quarantined; next poll accepted |
| Real GW10K-ET, 5-byte shift | e_load_total 159 462.4, e_bat_charge_total 4 194 739.2, e_bat_discharge_total 1 833 804.8, timestamp `None` | held, poll quarantined |
| Real GW10K-ET, PV drop | e_total 23 161.1 → 25.6 (or 0) → 23 161.1 | 23 161.1 ×3; poll quarantined |
| Broken register | meter_e_total_exp NaN in every poll | held; no poll quarantined (or only the first, if it was valid before) |

## 4. Config flow and options

### 4.1 `ConfigFlow` (`VERSION = 1`, `MINOR_VERSION = 1`)

Step `user`, `data` fields:

| Field | Type / selector | Default | Validation |
|---|---|---|---|
| `host` | text | — | required; IP or hostname |
| `protocol` | select `udp`/`tcp` | `udp` | ES family requires `udp` (error `es_requires_udp`) |
| `port` | number 1–65535 | 8899 (udp) / 502 (tcp) | for `udp` must be 8899 (the library chooses UDP only on 8899): error `udp_port_must_be_8899`; for `tcp` must not be 8899 |
| `family` | select `auto`/`et`/`es`/`dt` | `auto` | — |
| `comm_addr` | number 0–255 | 0 | 0 = library default (0xF7 ET/ES, 0x7F DT) |

Port pre-fill: show the form once with the default 8899. If the user changes the protocol to tcp but leaves port 8899, replace it with 502 instead of showing an error (convenience). Then `goodwe.connect(host, port, family_or_None, comm_addr, timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES)`. `InverterError` → error `cannot_connect`. `await async_set_unique_id(inverter.serial_number)`, `_abort_if_unique_id_configured(updates={host, port, protocol})`. Title: `f"GoodWe {inverter.model_name}"`. Store the detected family (`type(inverter).__name__`: ET/ES/DT) in `data["detected_family"]` so later reloads can skip discovery: pass it to `connect` when `family == "auto"`.

Step `reconfigure`: the same fields. The unique_id must match the existing entry (`_abort_if_unique_id_mismatch`). Use `async_update_reload_and_abort`.

Errors/aborts in `strings.json`: `cannot_connect`, `es_requires_udp`, `udp_port_must_be_8899`, `tcp_port_not_8899`, `unknown`; aborts `already_configured`, `reconfigure_successful`, `unique_id_mismatch`.

### 4.2 `OptionsFlow` (`entry.options`)

| Option | Selector | Default | Range |
|---|---|---|---|
| `scan_interval` | number s | 10 | 5–300 |
| `timeout` | number s | 2 | 1–10 |
| `retries` | number | 3 | 0–10 |
| `filter_enabled` | boolean | true | — |
| `strictness` | select | `normal` | relaxed/normal/strict |
| `midnight_window` | number min | 30 | 5–180 |
| `rated_power` | number kW, step 0.1 | 0 (auto) | 0–200 |
| `grid_max_power` | number kW | 0 (auto) | 0–500 |
| `grace_period` | number s | 300 | 30–3600; must be ≥ 2 × scan_interval (error `grace_too_short`) |
| `zero_power_when_offline` | boolean | false | — |
| `legacy_compat` | boolean | false | — |
| `controls_enabled` | boolean | false | — |
| `ems_lease` | number min | 0 (off) | 0–1440 |

With `controls_enabled` the entry also loads the `button`, `number`, `select` and `switch` platforms (`controls.py`, ET family only; entities exist only for settings the inverter answers at setup). Control entities are not coordinator entities: they read their setting once at setup, re-read it every 5 minutes (fast charging every 30 s while on) under a shared lock, and keep the last value on read errors. A write validates the range (`ServiceValidationError value_out_of_range`) and, like the classic integration, writes `int(value)` without enforcing the step (eco parameters show the value as set), writes under the lock, reads the setting back (re-reading up to 4 times, 2 s apart, while it still shows the old value) and writes that value to the state; errors raise `HomeAssistantError` `write_failed`, `readback_failed` or `readback_mismatch`. Nothing is written during setup, reload or restore.

Every control implements `async_update`, so `homeassistant.update_entity` reads its setting under the lock; a failed read raises and no state is written (a caller's proof needs a state reported after its refresh). The EMS mode select and the EMS power limit number write only on a change (`_async_write_if_changed` reads first). With `ems_lease` > 0, `GoodWeControls` keeps `ems_lease_until`: every set of the EMS mode or its power renews it (cleared for `auto`); a read of a forced mode without a lease starts one (setup, a change from SEMS); the 30 s tick writes `auto` once it expired (`set_ems_mode(EMSMode.AUTO)`, read back), then the EMS power 0 (`ems_zero_power_pending`, cancelled by a new forced mode or power), and tries each step again on the next tick after a failure. A requested read (`async_update`, a write or a set of the same value) sets the attribute `read_at`, so the state changes and a caller gets a new `last_reported`; the periodic refresh does not. The select's attribute `lease_expires` shows the end. The library's `set_operation_mode` writes 47511 = 1 (auto) and 47512 = 0 for every operation mode, so an operation mode change ends a forced EMS mode.

Step `legacy` of the config flow appears when an entry of the classic `goodwe` domain has the same unique_id (serial). Fields `take_over` (default true) and `controls_enabled` (default true). Taking over requires the classic entry not to be loaded (error `legacy_entry_loaded`), stores `data["legacy_entry_id"]` and sets `legacy_compat`. `legacy.py` then, on every setup, moves registry entries of the classic platform whose key this entry provides (`async_update_entity_platform`, which keeps registry id and entity_id) and the classic device (new identifiers `(goodwe_modbus, serial)`), and records them in `data["legacy_taken_over"]`. `async_remove_entry` gives them back.

Changing options reloads the entry. The validator state survives because it is in the Store.

## 5. Diagnostics, repairs, rejected-readings sensor

**`RejectedReadingsSensor`**: key `rejected_readings`, translation key `rejected_readings`, `EntityCategory.DIAGNOSTIC`, `state_class=TOTAL_INCREASING`, no unit (count). State = `stats.total_rejected`, persisted through the Store so it does not drop on restart. Attributes:

```python
{"rejected_polls": int,
 "by_reason": {"spike": 3, ...},
 "by_sensor": {"e_total": 2, ...},
 "last_rejected_at": iso | None,
 "rebased_counters": {"e_total": 995.0},
 "recent": [ {"sensor": "e_bat_charge_total", "raw": 4454.4, "kept": 1.5,
              "reason": "spike", "at": iso, "detail": "..."} ]   # newest first, at most 10 in attributes
}
```

Keep the attribute size small (≤ 10 recent, values rounded). Exclude `recent` from the recorder with `_unrecorded_attributes = frozenset({"recent", "by_sensor"})`.

**`LastSuccessfulPollSensor`**: key `last_successful_poll`, `SensorDeviceClass.TIMESTAMP`, diagnostic, `coordinator.last_success`.

**Repairs (`repairs.py`)** use `homeassistant.helpers.issue_registry.async_create_issue` with `is_fixable=False`, severity WARNING, and a translation key + placeholders. Each issue is deleted once its condition clears.

```python
def async_update_issues(hass, entry, stats: ValidatorStats, rated_power_source: str, now: datetime) -> None
```

| issue_id | Condition | Message hint |
|---|---|---|
| `rated_power_unknown_{entry_id}` | `rated_power_source == "fallback"` | Set the rated power in the options |
| `counter_rebased_{entry_id}_{key}` | `key in stats.rebased` | The inverter counter was reset. The integration continues from the last value. |
| `many_rejections_{entry_id}` | > 50 rejections within the last hour (tracked by a rolling deque of timestamps in the coordinator) | Check the connection (UDP vs TCP, WiFi/LAN kit) and the firmware, or lower the strictness. Link to the README. |

**`diagnostics.py`**: `async_get_config_entry_diagnostics` returns `{"entry": async_redact_data(entry.as_dict(), {CONF_HOST, "unique_id", "title", "serial_number"}), "inverter": {model_name, family, firmware, arm_firmware, rated_power, rated_power_source, serial_number: REDACTED}, "validation": {config (dataclass asdict), stats (with all recent), specs summary}, "data": coordinator.data, "raw_last_poll": coordinator.last_raw}`. Keep the last raw dict in the coordinator (`last_raw: dict[str, Any] | None`) for diagnostics only.

## 6. Test strategy

* **`tests/test_validation.py`** — plain `pytest`, no HA. Required: every row of §3.10, plus for every class: sentinel, range edges, step confirmation (accept after N, reset of the candidate on an inconsistent value), quarantine threshold, daily window edges (`23:30`, `00:30` with ±30 min and with DST transition days using `zoneinfo("Europe/Prague")`), restart reset of daily counters, rebase, snapshot/restore round-trip (JSON dumps/loads), `ValueError` on a naive datetime, `parse_rated_power` table (GW10K-ET, GW29.9K-ET, GW25K-ETA-G20, GW5000-DT, GW5048D-ES, GW3600-EH, garbage). Property-style test: random glitch injection into a monotonic series → the output stays monotonic, and its total increase ≤ the true increase + `min_energy_step`.
* **`tests/test_catalog.py`** — with `goodwe` installed, build infos for `goodwe.ET("h", 8899)`, `DT`, `ES` (instantiation does not connect) and assert classes for the known keys (`e_total` → ENERGY_TOTAL, `e_day` → ENERGY_DAILY, `ppv` → POWER/PV, `battery_soc` → PERCENT, `h_total` → HOURS_TOTAL), and that every sensor maps to some class.
* **HA tests** — `pytest-homeassistant-custom-component` (version matching the HA dev target), `asyncio_mode = auto`. Patch `goodwe.connect` / `inverter.read_runtime_data` with an `AsyncMock` that returns fixture dicts.
  * config flow: success, cannot_connect, es_requires_udp, port rules, duplicate serial abort, reconfigure, options validation (`grace_too_short`).
  * coordinator: glitch sequence → entity states never decrease; comm failure → available within grace, unavailable after (freezer), counters stay; Store save/load across `hass.config_entries.async_reload` (the restored baseline rejects a garbage first read).
  * sensor: unique ids, device info, disabled-by-default set, `rejected_readings` attributes.
  * diagnostics: host and serial redacted.
* CI (`.github/workflows/tests.yml`): Python 3.13, `pip install -r requirements_test.txt`, `pytest`; plus `hassfest` and HACS validation in `validate.yml`, as in the owner's other repositories. Python is not installed on the development machine, so CI is the source of truth for test runs.

## 7. Known limitations (document in README)

* Wrong register mappings in the library (e.g. ESA `e_day_exp`, HACS#482/#493) cannot be detected by validation. Report them upstream.
* A 16-bit overflow of `active_power` above 32.768 kW (HACS#502) is not corrected. Values that stay within range pass through. Prefer `meter_active_power_total` on large installations.
* ES/EM/BP work over UDP only.
* Long-term statistics that were already damaged in another integration are not repaired (use StatisticsGuard).
