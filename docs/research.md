# Research: existing GoodWe integrations and invalid-data reports

Status: 2026-12-11. Sources were read directly from GitHub and PyPI (source code, issues and comments).

## 1. The landscape

| Project | Kind | Transport | Notes |
|---|---|---|---|
| [`goodwe` PyPI library](https://pypi.org/project/goodwe/) ([marcelblijleven/goodwe](https://github.com/marcelblijleven/goodwe), maintained by mletenay) | Python library | UDP 8899 (AA55 + Modbus-RTU-over-UDP), Modbus TCP 502 (since 0.4.x) | **Current version 0.4.10** (2026-03-29). Used by both HA integrations below. |
| HA core [`goodwe`](https://www.home-assistant.io/integrations/goodwe) | Core integration | via library | `requirements: ["goodwe==0.4.10"]`, `integration_type: device`, `local_polling`, fixed `SCAN_INTERVAL`. |
| HACS [`mletenay/home-assistant-goodwe-inverter`](https://github.com/mletenay/home-assistant-goodwe-inverter) | Custom integration, domain `goodwe` (overrides core) | via library | v0.9.9.31 (2026-07-01). Has the newest features (settings, EMS, eco modes). Options include scan interval, network timeout/retries, keep_alive, modbus id, model family. |
| [`TimSoethout/goodwe-sems-home-assistant`](https://github.com/TimSoethout/goodwe-sems-home-assistant) | Custom integration | SEMS cloud API | Cloud polling, not local. Out of scope. |
| [`davidrapan/ha-solarman`](https://github.com/davidrapan/ha-solarman) | Solarman V5 logger integration | Solarman | No GoodWe profile, because GoodWe does not use Solarman loggers. Useful as **prior art for validation**: profiles declare `validation: {min, max, default, invalidate_all}` per register, and energy totals use `min: 0.1` so that a 0 reading is rejected. |
| `theneweinstein/ha-goodwe-modbus`, `Howaner/goodwe_modbus` (RS485), `thgau/goodwe_modbus` (evcc bridge), others | Small custom projects | Modbus | 0 to 4 stars. Not relevant prior art. |

None of the existing local integrations validates readings beyond "0 for a total counter → keep the previous value".

## 2. The `goodwe` library (0.4.10): API facts we rely on

```python
inverter: goodwe.Inverter = await goodwe.connect(
    host: str, port: int = 8899, family: str | None = None,
    comm_addr: int = 0, timeout: int = 1, retries: int = 3, do_discover: bool = True)
data: dict[str, Any] = await inverter.read_runtime_data()
inverter.sensors() -> tuple[goodwe.Sensor, ...]   # id_, offset, name, size_, unit, kind
inverter.model_name, .serial_number, .firmware, .arm_firmware, .rated_power  # rated_power is set only by ET
inverter.set_keep_alive(bool)
```

* **The port selects the transport.** `Inverter._create_protocol` uses `UdpInverterProtocol` when `port == 8899` (`GOODWE_UDP_PORT`) and `TcpInverterProtocol` for any other port. A separate "protocol" switch does not exist, so UDP on a port other than 8899 is impossible.
* **Families.** `ET_FAMILY = ET, EH, BT, BH` (also GEH and the ESA/EHA-G20 platforms by serial tag), `ES_FAMILY = ES, EM, BP`, `DT_FAMILY = DT, MS, NS, XS`. Family names accepted by `connect()` are exactly those strings. Auto-discovery over UDP 8899 sends the AA55 `010200` probe and matches the serial number against `ET_MODEL_TAGS`, `ES_MODEL_TAGS` and `DT_MODEL_TAGS`. On TCP, or if the probe fails, it tries ET, then DT, then ES, reading device info and runtime data.
* **ES/EM/BP use only the legacy AA55 protocol** (`es.py`: `Aa55ProtocolCommand`, no Modbus). In practice they work only over UDP 8899. ET and DT speak Modbus (RTU-over-UDP or TCP).
* **Default comm address:** 0xF7 for ET/ES, 0x7F for DT (`comm_addr=0` selects the default).
* **Sensor kinds:** `SensorKind.PV, AC, UPS, BAT, GRID, BMS` (or `None`). Units come as strings: `"W"`, `"V"`, `"A"`, `"Hz"`, `"C"`, `"%"`, `"kWh"`, `"h"`, `"VA"`, `"var"`, `""` (enums and text) and others.
* **Energy encodings:** `Energy` (2 B, /10), `Energy4` (4 B, /10), `Energy4W` (4 B, /1000, meter), `Energy8` (8 B, /100, meter). All map the all-ones raw value (0xFFFF, 0xFFFFFFFF and so on) to `None`. Signed 4-byte readers do **not** map −1, so `ppv3`/`ppv4` on 2-MPPT ET models read −1 and `ppv` (a calculated sum) reads −2 W ([goodwe#51](https://github.com/marcelblijleven/goodwe/issues/51)).
* **Temperature:** `read_temp` maps −1 and 32767 to `None`.
* **Sensor decode errors:** `_map_response` catches `ValueError` per sensor and sets `None`, but any other exception aborts the whole read.
* **Failures:** `RequestFailedException.consecutive_failures_count` counts consecutive failed requests. Both HA integrations tolerate fewer than 3 failures by returning the previous data.
* **ET runtime read is several block reads** (running data, battery, battery 2, meter extended). A poll can therefore combine blocks read at slightly different times. If one block is corrupted, only some sensors are affected.
* **Daily counters:** ET `e_day` is `Energy4` at 35193. DT `e_day` is `Energy` at 30144. ES `e_day` is at AA55 offset 67. Lifetime counters: `e_total`, `e_total_exp`/`e_total_imp`, `e_bat_charge_total`/`e_bat_discharge_total`, `meter_e_total_exp`/`imp` (Energy8 on newer ET meters, Energy4W on DT), `e_load_total`, and `h_total` (hours, Long).
* **Rated power:** ET reads it from device info. DT and ES leave `rated_power = 0`, but their model name carries the rating (`GW10K-DT`, `GW5000-DT`, `GW5048D-ES`).

## 3. How the existing HA integrations handle data (and why it is not enough)

Core and HACS coordinators are almost identical:

```python
self._last_data = self.data or {}
return await self.inverter.read_runtime_data()   # on <3 consecutive failures: return self._last_data
def sensor_value(s):       val = data.get(s); return val if val is not None else _last_data.get(s)
def total_sensor_value(s): val = data.get(s); return val or _last_data.get(s)   # 0 -> previous
```

* kWh sensors are all `TOTAL_INCREASING` (daily counters included). They stay `available` while `coordinator.data is not None`.
* `DAILY_RESET = ["e_day", "e_load_day"]`: at local midnight, if the last update failed (the inverter is asleep), the value is forced to 0.
* **Gaps:**
  1. Only an exact `0` is filtered. Any garbage value that is not zero (spikes, byte-shifted values, −0.1, negative values) goes straight to the state.
  2. `_last_data` is "the previous poll", not "the last *valid* value", so a garbage value that came through becomes the fallback.
  3. Nothing checks monotonicity, rate of change or physical range.
  4. After an HA restart the first reading is accepted without question, because nothing persists the last valid value.
  5. A 0 filtered at midnight is ambiguous: at a real daily reset the integration shows the previous value until the inverter reports more than 0.

**How HA statistics react:** for `total_increasing`, a drop of more than 10 % is treated as a meter reset (smaller drops are logged as "not strictly increasing" and also distort the sum). The new value then counts as the start of a new cycle, and every later increase is added. So a single glitch `A → x → A` adds **A − x** of phantom energy (a dip to 0 adds the whole counter). A spike `A → A+S → A` adds **S**, then reads as a reset, and the return to A adds A again. Glitches of either kind ruin the Energy dashboard. HA also logs "state class total_increasing, but its state is not strictly increasing" for small decreases ([HACS#214](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/214)).

## 4. Catalogue of invalid-data reports

| # | Link | Family / transport | Symptom | Sensors | Root cause (if known) |
|---|---|---|---|---|---|
| 1 | [HACS#379](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/379) "Extreme values since last update" (2025, open, 11 comments) | GW10KN-ET, GW6000-EH, GW8KN-ET; LAN kit (TCP) and WiFi | Daily random **huge spikes** in the Energy dashboard; often at `hh:mm:00` and at night | `e_total`, `e_bat_charge_total`, `e_bat_discharge_total`, `meter_e_total_exp/imp` | Corrupted response from the inverter. Users reported fixes from firmware 1333/1334, from switching LAN→WiFi (did not hold), and from template-sensor filters |
| 2 | [HACS#441](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/441) "Unplausible Values" (2026, open) | 2× GW29.9K-ET (master/slave), Modbus TCP | Implausible energy all day, fixed by hand. [Comment](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/441#issuecomment-6838363402): **one 10 s poll returns garbage for several kWh counters at once**, e.g. battery charge `1.5 → 4454.4 → 1.5`, **often multiples of 25.6 kWh** (= 256 × 0.1, a byte shift) | several kWh counters at the same time | Garbage response block. The user's workaround drops the whole poll when any kWh counter rises more than `max(2 kWh, 30 kW × hours)` and accepts a jump only after 3 consecutive identical polls |
| 3 | [goodwe#147](https://github.com/marcelblijleven/goodwe/issues/147) (2026, open) | ET | `ValueError: day 0 must be in range` while decoding the timestamp, plus **PV power 187 895 908 W** instead of about 999 W | `timestamp`, `ppv` | Corrupted frame. The timestamp error shows the whole frame is bad, but the other sensors in it are still decoded |
| 4 | [HACS#328](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/328) (2024, open) | ET | `today_s_pv_generation` **resets to 0 during the day** while PV is producing | `e_day` | Inverter side. The user wrapped it in a template sensor |
| 5 | [HACS#214](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/214) (2023) | ET | "total_increasing … not strictly increasing", 4.8 after 5.1 | `e_day`, `e_load_total` | Small decreases |
| 6 | [goodwe#4](https://github.com/marcelblijleven/goodwe/issues/4) (2021) | GW5K-DT, UDP | `e_day`, `e_total`, `h_total` **regularly −0.1** | lifetime counters, hours | Sentinel/garbage handling (fixed later in the library; a −0.1 here means a corrupted read) |
| 7 | [HACS#74](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/74) (2021) | DT | **"Waaaay too high" numbers in the Energy dashboard**; `e_total`/`e_day` sometimes −0.1 | `e_total`, `e_day` | Same as #6: one dip makes HA count a reset |
| 8 | [HACS#502](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/502) (2026, open) | GW25K-ETA-G20 | `active_power` **wraps above 32.768 kW** import; house consumption goes negative | `active_power`, `house_consumption` | 16-bit signed register overflow. The meter's own `meter_active_power_total` is correct |
| 9 | [goodwe#51](https://github.com/marcelblijleven/goodwe/issues/51) (2023) | GW3600-EH | `ppv` reads **−2 W** at night | `ppv` | Unused MPPT registers read −1 (signed 4-byte, no sentinel mapping) |
| 10 | [goodwe#107](https://github.com/marcelblijleven/goodwe/issues/107) (2025) | GW10K-MS-30 | `active_power` is −1/0 on **port 502**, correct on 8899 | `active_power` | Transport-dependent register behaviour |
| 11 | [HACS#281](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/281) (2024) | GW10K-ET | Daily entities become "not numeric" right after midnight | `e_day`, battery daily | Bug in the integration's midnight reset |
| 12 | [HACS#93](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/93) (2021) | DT | PV power has no value while the inverter is "waiting"/offline at night | `ppv` | PV-only inverter sleeps. Users want 0 W instead of unavailable |
| 13 | [core#104950](https://github.com/home-assistant/core/issues/104950) (2023) | ET | `today_energy_import` almost always 0 | `e_day_imp` | Register/firmware mapping |
| 14 | [HACS#482](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/482), [HACS#493](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/493) (2026) | ESA/EHA-G20 | `today_energy_export` reports PV generation | `e_day_exp` | Wrong register for the platform. Validation cannot fix this |
| 15 | [HACS#49](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/49) (2021) | GW6000-DT | `e_total` 240.8 kWh vs 13 348.1 kWh in SEMS; SEMS reported **SoC 200 %** | `e_total`, `battery_soc` | Wrong register (fixed). SoC 200 % is an out-of-range sentinel |

### Patterns we design against

1. **Transient garbage in a whole poll or block** (#1, #2, #3). Several counters jump at once by large, often byte-shifted amounts (multiples of 25.6 kWh / 256 raw), then return on the next poll. Power can be absurd (#3). → per-sensor spike limits derived from rated power × elapsed time, **plus poll-level quarantine** when several sensors fail at once, **plus confirmation** (the value must repeat N polls before it is accepted).
2. **Dips** to 0, −0.1 or a lower value on lifetime counters (#6, #7, #5). → lifetime counters never decrease. A lower value is held, not shown.
3. **Daily counters resetting outside midnight** (#4, #5) and the morning "yesterday's value" on PV-only inverters. → resets are allowed only near local midnight or after a confirmed inverter restart, and a stale value from yesterday is suppressed.
4. **Sentinels** (0xFFFF, 0x7FFF, −1, 32767, 200 % SoC) and register overflow (#8, #9, #15). → sentinel tables and physical ranges.
5. **Communication errors and night sleep** (#12). → keep the last valid value during a grace period, then unavailable. Counters keep their last value. Never 0.
6. **Restarts** of HA or the inverter. → persist the last valid counter values. The first reading after a restart is validated against them.

Out of scope for validation: wrong register mappings (#13, #14). These are library bugs and are reported upstream.

## 5. Mitigations already in the wild

* HACS/core: `total_sensor_value` (0 → previous value), tolerance of fewer than 3 failed polls, forced midnight reset of `e_day`/`e_load_day` when the inverter is offline.
* User workarounds: template sensors with `availability` checks and max-delta filters ([HACS#328](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/328), [HACS#379](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/379)). The coordinator patch in [HACS#441](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/441#issuecomment-6838363402) (limit `max(2 kWh, 30 kWh/h × hours)`, confirmation after 3 identical polls, drop the whole poll) is reported to give "0 issues". This confirms the approach in `architecture.md`.
* ha-solarman: declarative `min`/`max` limits and `invalidate_all` (one bad register invalidates the whole group).
* The owner's StatisticsGuard repairs the statistics afterwards. Its rule is the same as ours: an increase larger than `max_power × hours` is physically impossible. This integration prevents such increases from being recorded in the first place.
