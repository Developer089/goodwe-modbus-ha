**English** | [Čeština](README.cs.md)

# GoodWe Modbus for Home Assistant

Local integration for GoodWe inverters, **read-only by default**, with validation **before readings reach entity states, long-term statistics and the Energy dashboard**. Uses the `goodwe` library over **UDP 8899** or **Modbus TCP** (usually port **502**). No cloud or SEMS account is needed.

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Integration](https://img.shields.io/badge/type-local__polling-brightgreen.svg)](https://www.home-assistant.io/integrations/goodwe/)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00.svg?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/developer089)
[![SolarML pilot](https://img.shields.io/badge/SolarML-join%20the%20pilot-F7B500.svg)](https://solarml.cz/en/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)

GoodWe Modbus supports **ET, EH, BT and BH** inverters. Enable [Inverter controls](#inverter-controls) to control the battery through [EMS mode](#ems-mode-for-external-control) on compatible models.

> On a **GoodWe GW10K-ET**, we verified that the integration reads measurements and controls the battery by writing EMS modes. Other ET-family models remain untested. The [family list](#supported-families) reflects `goodwe` library support. Reports with diagnostics are welcome. Requires **Home Assistant 2026.1 or newer**.

This is a custom repository: add it by link using the steps below.

## Smarter control with SolarML (pilot program)

SolarML is an add-on for Home Assistant that plans and controls your battery, inverter, EV charger and water heating from the PV forecast, your household consumption and electricity prices. It works with this integration directly: for ET-family inverters (ET, EH, BT, BH) it reads the measurements from this integration's entities and drives the battery through [EMS mode](#ems-mode-for-external-control) — charging from the grid, holding the battery and selling from the battery to the grid (selling needs the `general` operation mode). This integration stays fully usable without SolarML.

We're looking for pilot testers with GoodWe inverters. **[Join the pilot →](https://solarml.cz/en/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)**

## Why another GoodWe integration?

A single bad reading can spoil months of energy statistics. If a lifetime counter briefly drops from 1,000 kWh to zero and returns, Home Assistant can interpret the drop as a meter reset and count the returning energy again. A huge upward spike can also enter the statistics before the next correct reading arrives.

Existing projects have reports of [extreme energy values (#379)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/379), [several counters jumping in one poll (#441)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/441), [daily production resetting during the day (#328)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/328), and [corrupted runtime data with absurd PV power (#147)](https://github.com/marcelblijleven/goodwe/issues/147). These reports motivate the filter; they do not mean every installation has these problems.

GoodWe Modbus keeps the last accepted value when a reading fails validation, checks how fast counters can rise, and rejects an entire poll when several readings look corrupt. Counter baselines survive a Home Assistant restart. The filter reduces known failure patterns; it cannot prove that every plausible reading is correct. See [data validation](docs/data-validation.md) for the rules and tradeoffs.

## Supported families

| Family selection | Inverter families covered by the library | Connection |
|---|---|---|
| `ET` | ET, EH, BT, BH; library-supported ESA/EHA variants | UDP 8899 or Modbus TCP, depending on module and firmware |
| `ES` | ES, EM, BP | **UDP 8899 only**, legacy AA55 protocol |
| `DT` | DT, MS, D-NS/NS, XS | UDP 8899 or Modbus TCP, depending on module and firmware |
| `auto` | Detect the family during setup | Start with UDP unless your module requires TCP |

You need the inverter's reachable local IP address or hostname and a compatible WiFi/LAN communication module. Direct serial/USB RS485 access is not provided. Available sensors depend on your model and firmware.

## Installation

### Home Assistant 2026.11 and newer — Marketplace

The built-in [Marketplace](https://www.home-assistant.io/integrations/marketplace/) supports installing a custom integration from its repository link.

1. Sign in as an administrator and open **Settings → Marketplace**. Accept the warning on your first visit.
2. Select **Add from link** in the upper-right corner. Connect your GitHub account if prompted.
3. Under **GitHub link**, enter `https://github.com/Developer089/goodwe-modbus-ha` and select **Add**. If a **Type** is requested, choose **Integration** and select **Add** again.
4. Open **GoodWe Modbus** and select **Install**.
5. **Restart Home Assistant.**
6. Open **Settings → Devices & services → Add integration**, search for **GoodWe Modbus**, and enter your inverter's connection details.

### Home Assistant 2026.1–2026.10 — HACS custom repository

If HACS is not installed yet, follow the [official HACS installation guide](https://www.hacs.dev/docs/use/download/download/) first.

1. Open **HACS** in Home Assistant.
2. Open the top-right **⋮** menu and select **Custom repositories**.
3. Enter `https://github.com/Developer089/goodwe-modbus-ha` as the repository URL.
4. Choose **Integration** as the type/category and select **Add**.
5. Find **GoodWe Modbus** in HACS, open its page and select **Download** (or **Download / Install**, depending on the HACS version). Confirm the version to download.
6. **Restart Home Assistant.**
7. Open **Settings → Devices & services → Add integration**, search for **GoodWe Modbus**, and complete setup.

### Manual installation

1. Copy `custom_components/goodwe_modbus` from this repository into your Home Assistant configuration directory, producing `/config/custom_components/goodwe_modbus/manifest.json`.
2. Alternatively, create `/config/custom_components/goodwe_modbus/` and extract the release asset `goodwe_modbus.zip` **into that folder**; the archive contains `manifest.json` at its root.
3. **Restart Home Assistant.**
4. Add **GoodWe Modbus** under **Settings → Devices & services → Add integration**.

Home Assistant installs the required `goodwe` library (0.4.10 or newer) automatically. Manual installations need manual updates.

## Configuration

### Connection

| Field | Default | Meaning |
|---|---|---|
| Host | Required | Local inverter IP address or hostname. Reserve its address in your router if possible. |
| Protocol | `udp` | UDP or Modbus TCP. ES/EM/BP require UDP. |
| Port | `8899` for UDP; `502` for TCP | UDP must use 8899. TCP may use another port, but not 8899: the library uses that port to select UDP. |
| Family | `auto` | Automatic detection, or ET, ES or DT from the family table above. |
| Communication address | `0` | Library default: 247 (`0xF7`) for ET/ES, 127 (`0x7F`) for DT. Override only if required by your installation. |

Setup tests the connection and identifies the inverter by serial number. Switching the form from UDP to TCP while leaving port 8899 selects port 502. Add each inverter separately; the same serial cannot be added twice. Use **Reconfigure** on the integration entry to change connection details; the inverter identity must remain the same.

### Options

Open the integration's **Configure** dialog. Saving options reloads it and preserves stored counter baselines.

| Option | Default | Range / effect |
|---|---|---|
| Polling interval | 10 s | 5–300 s. Longer intervals reduce traffic. |
| Request timeout | 2 s | 1–10 s per library request. |
| Retries | 3 | 0–10. |
| Filter invalid readings | On | Disabling removes range, rate, monotonicity and whole-poll checks. |
| Filter strictness | Normal | Relaxed, normal or strict. Start with normal. |
| Midnight window for daily resets | 30 min | 5–180 min on either side of local midnight for daily resets. |
| Rated power | 0 (automatic) | 0–200 kW. Override with the nameplate rating if detection is wrong. |
| Grid connection limit | 0 (automatic) | 0–500 kW. Automatic: greater of four times rated power and 50 kW. |
| Grace period when offline | 300 s | 30–3600 s and at least twice the polling interval. Instantaneous sensors retain their last valid value during this time. |
| Report 0 W when the inverter is offline | Off | After the grace period, PV/AC/UPS power can show 0 instead of unavailable. Does not zero battery/grid power or energy counters. |
| Compatibility with the classic GoodWe integration | Off | For a migration from the `goodwe` integration: English library names, icons, categories and state classes as there, so renamed entities keep their long-term statistics. Validation is unchanged. |
| Inverter controls | Off | Numbers, selects, switches and buttons of the classic integration that write inverter settings. See [Inverter controls](#inverter-controls). |
| EMS mode lease | 0 (off) | 0–1440 min. A forced EMS mode that nobody sets again within this time goes back to auto. See [EMS mode for external control](#ems-mode-for-external-control). |

Details and tuning examples: [Data validation](docs/data-validation.md).

## Entities and Energy dashboard

Depending on the inverter, sensors include PV strings, total PV power, battery charge/discharge and state of charge, grid import/export, load, per-phase readings, voltage, current, frequency, temperature, daily and lifetime energy, and operating hours. Inverter settings can be changed only with the optional [inverter controls](#inverter-controls).

Energy counters use `total_increasing`. Prefer appropriate **lifetime** import/export, generation or battery counters in the Energy dashboard. Select each energy flow once: selecting both daily and lifetime counters for the same flow, or the same flow from two integrations, double-counts energy. Entity IDs depend on your device name and entity registry.

Apparent/reactive power, BMS details and raw diagnostic codes are disabled by default where applicable. Enable the entities you need on the device's entity page.

Two diagnostic sensors explain data quality:

- **Rejected readings**: rejection count, with `rejected_polls`, `by_reason`, `by_sensor`, `last_rejected_at`, `rebased_counters` and `recent` attributes. One bad poll can reject several readings; this is not a network-failure count.
- **Last successful poll**: time of the last successful read; this does not mean every reading in that poll passed validation.

The domain `goodwe_modbus` is separate from core/HACS `goodwe`. Both can be installed, but simultaneous polling may overload a module. Disable other polling while diagnosing connection problems. Entity IDs of the classic `goodwe` integration can be taken over, see [Migrating](#migrating-from-the-classic-goodwe-integration).

## Inverter controls

The option **Inverter controls** (off by default) adds the controls of the classic GoodWe integration for ET-family inverters, where the inverter supports them: export limit and its switch, depth of discharge (on-grid and backup), SoC upper limit, eco mode power and SoC, fast charging with its power and SoC, EMS mode and power limit, battery SoC protection, load control, backup supply, DoD holding, operation mode and clock synchronization. Ranges, steps, units, options and library calls are the same as in the classic integration, so the same registers are written with the same encoding.

- A setting is written only when you or an automation change it. Setup, reload, restart and state restore only read.
- The value is checked against the entity's range before anything is sent; values outside it are refused with an error. As in the classic integration the integer part is written (eco mode power 0.1 means 0).
- After each write the setting is read back and the entity shows the value read back. A failed write, failed read-back or different value raises an error in the service call (and in the automation trace).
- Settings are re-read every 5 minutes (fast charging every 30 s while on). A failed read keeps the last value. Rejected sensor polls never change a control.
- Eco mode power and SoC are parameters, as in the classic integration: they are applied when an eco charge/discharge operation mode is selected, or at once while one is active.

### EMS mode for external control

An energy manager (for example SolarML) can drive the battery through **EMS mode** and **EMS power limit** without touching the operation mode or the eco schedules: `auto` (self-consumption), `import_ac` (charge from the grid with the power limit in W), `conserve` (do not discharge; PV may charge) and `export_ac` (discharge to the grid with the power limit). For such use:

- EMS mode and EMS power limit are written only when the inverter holds another value. Setting the same value again reads the inverter and writes nothing.
- `homeassistant.update_entity` on a control reads its setting from the inverter at once, so a caller gets proof of what the inverter holds. If the read fails, no new state is written.
- With the option **EMS mode lease** (minutes, off by default) a forced EMS mode (anything but `auto`) that nobody sets again within the lease is switched back to `auto` and its power limit to 0. Setting the EMS mode or its power again renews the lease without writing to the inverter. A forced mode found at startup or set from another app (SolarGo, SEMS) gets one lease from the moment it is read. The select shows the end of the lease in the attribute `lease_expires`.
- Every control carries the attribute `read_at`: the time of the last read requested by `homeassistant.update_entity` or by a write. A controller that refreshes the entity after a write sees a new state even when the value did not change (Home Assistant would otherwise keep the old `last_reported`). The lease lives in Home Assistant: if Home Assistant itself stops, the inverter keeps the last mode.
- Selecting an operation mode (general, eco, eco charge …) makes the library write EMS mode `auto` as well. Automations that change the operation mode therefore end an EMS mode set by an energy manager.

Controls are off by default because they change the inverter's behaviour (export to the grid, battery protection, operating mode). Turn them on only if you need them, and only one integration should write to an inverter.

## Migrating from the classic GoodWe integration

When the classic `goodwe` integration is set up for the same inverter, adding this integration offers to **take over its entities**. Disable the classic entry first (its menu → Disable). The takeover moves the existing entity registry entries and the device to this integration: entity IDs, names you set, areas, history, long-term statistics, the Energy dashboard and device automations stay as they were. It also turns on compatibility with the classic integration. Entities this integration does not provide stay with the classic entry.

Deleting this integration later gives the taken-over entities and the device back to the classic entry; enable it again to return.


- Missing values, known sentinels (such as `65535`/`0xFFFF`) and physically implausible readings are held back.
- Unused inputs that permanently report a no-data value (for example an unconnected PV string reporting `-1` or `65535`) are ignored silently. A missing or sentinel value counts as a rejection only when the same sensor had a valid value in the previous poll.
- Lifetime counters are checked for decreases and excessive increases; suspicious rises need repeated confirmation. Confirmed persistent resets (inverter replaced or counter cleared) continue from an offset, so the exposed lifetime total never decreases in Home Assistant.
- Daily counters allow normal midnight resets and require confirmation for persistent resets during the day. Offline daily rollover is handled separately from lifetime totals. If the inverter repeats yesterday's final daily value after waking up (equal or higher), it is held back until the value drops or local noon is reached.
- Several hard rejections discard the whole poll. Last accepted values remain visible, subject to availability rules.
- Instantaneous readings become unavailable after the grace period without a valid replacement. Established counters hold their last value; daily counters can still roll over at midnight.
- Counter values, offsets and rejection totals are restored before the first poll after a Home Assistant restart.

A plausible but consistently wrong value can pass, confirmed counter jumps can be accepted, and held measurements are stale. Read [the detailed rules](docs/data-validation.md) before changing strictness or power limits.

## Troubleshooting

- **Cannot connect:** check the host, transport, port, module and network access. ES/EM/BP require UDP 8899. Increase the polling interval and stop other pollers when testing unreliable connections.
- **"Retrying setup" at night:** setup needs an answer from the inverter. A PV-only inverter (without a battery) usually stops answering when there is no sun, so after a Home Assistant restart at night the entry keeps retrying and loads automatically in the morning. Stored counters are restored when it loads. Once loaded, a sleeping inverter does not unload the entry: counters keep their value and instantaneous sensors follow the grace period.
- **Integration missing after installation:** check `custom_components/goodwe_modbus`, restart Home Assistant and refresh the browser. Inspect logs for dependency or setup errors.
- **Unknown counters at first setup:** counters without a stored baseline need consistent initial readings; allow several polls.
- **Values freeze or become unavailable:** inspect **Rejected readings** and **Last successful poll** to distinguish filtering from communication loss. Counters holding steady during outages is intentional.
- **Too many rejections:** check reasons, firmware, connection, detected rated power and grid limit before trying relaxed strictness. See [tuning](docs/data-validation.md#tuning).
- **Repair notification:** unknown rated power asks for the nameplate rating; a rebased counter means a persistent raw reset was handled with an offset; frequent rejections call for checking diagnostics and the connection.
- **Statistics were already wrong:** existing statistics are not rewritten. The owner's [StatisticsGuard](https://github.com/Developer089/StatisticsGuard) addresses repairs after bad data was recorded.

Enable temporary debug logging in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.goodwe_modbus: debug
    goodwe: debug
```

To [report a bug](https://github.com/Developer089/goodwe-modbus-ha/issues/new/choose), include model, inverter/ARM firmware, module, UDP/TCP and port, integration/HA versions and timestamps. Download diagnostics via **Settings → Devices & services → GoodWe Modbus → ⋮ → Download diagnostics**. For data problems also copy the **Rejected readings** state and attributes from **Developer tools → States**. Diagnostics redact the host and serial; review logs and attachments for private information before posting.

## Known limitations

- The filter cannot guarantee accurate statistics.
- Incorrect register mappings cannot be fixed by plausibility checks. For example, [ESA export energy mapping (#482)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/482) may return the wrong measurement with a plausible value.
- The [16-bit `active_power` overflow above 32.768 kW (#502)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/502) is not corrected. Prefer `meter_active_power_total` on large installations where available.
- ES/EM/BP have no TCP support here.
- No repair of old statistics. Inverter settings are written only by the optional controls (ET family).

## Credits and license

Protocol support comes from [`goodwe`](https://github.com/marcelblijleven/goodwe), created by Marcel Blijleven and maintained by mletenay and contributors. Inspiration: [Home Assistant core GoodWe](https://www.home-assistant.io/integrations/goodwe/), [mletenay's GoodWe integration](https://github.com/mletenay/home-assistant-goodwe-inverter), [ha-solarman's validation](https://github.com/davidrapan/ha-solarman), and the owner's [Deye Modbus](https://github.com/Developer089/deye-modbus-ha), [Growatt MOD/MID](https://github.com/Developer089/Growatt_Modbus_MID-MOD) and [StatisticsGuard](https://github.com/Developer089/StatisticsGuard). The linked issue reports helped define the validation cases.

[MIT](LICENSE). Not affiliated with or endorsed by GoodWe.

## Support

Free and open source. If it helps you, you can [buy me a coffee](https://buymeacoffee.com/developer089) — entirely optional.
