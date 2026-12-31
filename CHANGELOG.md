# Changelog

## 0.2.8 — 2026-12-31

- **One wrong answer no longer blocks a control until a reload.** The goodwe library takes a single "illegal data address" answer as proof that the inverter does not have the setting and never asks for it again. A GW10K-ET gave that answer for the EMS mode twice in ten days. From then on the mode could not be read or changed for hours, until Home Assistant was restarted, and the EMS mode lease could not switch the forced mode back to auto either. What worked at setup is now remembered, put back and asked for again. The same applies to the blocks of meter, MPPT and second battery values.
- **Going back to auto does not depend on a read.** When the EMS mode cannot be read, auto is written anyway (at most three times until the mode can be read again). A forced mode is still written only after a successful read.
- When a setting cannot be read before a write, the error says that nothing was written. Before, it claimed the setting was written.

## 0.2.7 — 2026-12-19

Fixes from the first test on a GW10K-ET:

- **The EMS power goes back to 0 when a lease expires.** Before, only the mode went back to auto and the power limit kept the last value (for example 1000 W). A failed reset is tried again every 30 s; a caller that sets a new forced mode or power in the meantime cancels it.
- **A requested read always gives a new state.** Home Assistant serves an unchanged state with the `last_reported` of its first serialization, so `homeassistant.update_entity` (or setting the value the inverter already holds) left no trace a caller could check. Control entities now carry the attribute `read_at`, the time of the last read requested by `update_entity` or a write. The periodic refresh leaves it alone, so the recorder gets no extra rows.
- The manifest test checks the current version.

## 0.2.6 — 2026-12-19

EMS mode for an external energy manager (for example SolarML):

- **EMS mode lease** (new option, minutes, off by default): a forced EMS mode (anything but auto) that nobody sets again within the lease is switched back to auto, so the battery does not keep charging from or discharging to the grid after the controller stops. Setting the EMS mode or its power again renews the lease. A forced mode found at startup or set from another app gets one lease from the moment it is read; a failed switch back is tried again every 30 s. The select shows the end in the attribute `lease_expires`.
- EMS mode and EMS power limit are written only when the inverter holds another value: setting the same value reads the inverter and writes nothing (no needless write to its memory).
- `homeassistant.update_entity` on a control reads its setting from the inverter at once. Before, it only wrote the cached state again, which proved nothing. A failed read writes no new state.

## 0.2.5 — 2026-12-18

Cross-checks no longer discard valid polls. On a real GW10K-ET about one poll in six was discarded at night:

- **Frequencies:** the inverter measures each phase over a short window, so its phases scatter by tenths of a Hz (up to 0.6 Hz apart) while the meter holds 50 Hz within 0.06 Hz. Every inverter frequency must now be within 0.5 Hz of the meter frequency, before all within 0.2 Hz of their median. Without a meter the spread is limited to 1 Hz. A corrupted byte moves a frequency by 2.56 Hz.
- **Power factor:** |pf| × S = |P| now has an absolute tolerance of 100 W, before 5 W. Below 100–200 W the power factor is unstable: at a few hundred VA of mostly reactive load it jumps by hundredths, and while a load switches it lags the active power by up to ~100 W.
- **Power triangle:**
  - The apparent power of a phase may exceed √(P² + Q²) by its distortion power (seen: 340 VA against 140 VA), but never fall below it.
  - The meter's total apparent power may be anything between the vector sum and the sum of the phase apparent powers, which a GoodWe meter reports.
- The test simulator now produces these real meter and frequency patterns, so the fuzz test checks false rejections against them.

## 0.2.4 — 2026-12-18

- A written setting that the inverter still reports with its old value is read again (up to 4 times, 2 s apart) before the write counts as a mismatch. A GW10K-ET applies a new work mode a moment after acknowledging the write, so switching to general mode reported a false read-back error.
- Compatibility mode keeps the library unit (an empty string) on power factors, as the classic integration did, so their statistics continue without a "units changed" issue.

## 0.2.3 — 2026-12-18

- Meter apparent power may be negative: GoodWe meters sign it with the direction of the flow. Before, every such reading was rejected and the sensors stayed unavailable.
- The DC bus voltage may reach 1000 V (a GW10K-ET runs at about 790 V); before, it was limited to 500 V and rejected.
- Compatibility mode keeps the library unit (usually an empty string) on numeric status codes, as the classic integration did, so their long-term statistics continue without a "units changed" issue.

## 0.2.2 — 2026-12-18

- Operation mode keeps a selected eco charge or eco discharge option while the inverter reads it back as plain eco (eco mode power 0, which automations set to pause charging), and restores it after a restart, as the classic integration kept it. Before, such a write raised a read-back error and the option changed to eco, so automations with the condition "selected option is eco charge" stopped matching.

## 0.2.1 — 2026-12-18

- Inverter controls accept off-step values like the classic integration: the range is checked and the integer part is written (automations that set eco mode power to 0.1 to stop charging work again). Before, such a value was refused.

## 0.2.0 — 2026-12-18

- A poll that contains one provably corrupted value is now discarded as a whole: NaN or infinity, an impossible energy counter, a power factor outside −1 to 1, a negative frequency, a counter rise more than 1000 times the allowance, a lifetime counter falling to half or less, or an inverter clock that suddenly fails to decode. Before, a single bad value was held back but the rest of the corrupted frame was published.
- A register that stays broken (for example a missing meter reporting NaN) quarantines at most one poll, and its repeated out-of-range values no longer count toward the poll quarantine.
- Power factor is limited to −1 to 1 (every runtime power factor of goodwe 0.4.10 is decoded with scale 1000). A negative energy counter below −1 is rejected as out of range instead of being treated as a no-data marker.
- Regression tests with the exact glitches captured on a real GW10K-ET installation (meter export decoded as float from foreign bytes, five-byte response shift, Modbus exception bytes inside the data, PV counter drops) and with genuine events that must still be accepted.
- Documentation explains why the integration does not add a Modbus TCP frame check on top of the library.
- Cross-checks between values of one poll catch corrupted frames whose values each stay within range: string and battery power against voltage × current, phase sums, the DC/AC power balance, the grid power read in two register blocks, the meter power triangle and power factor, frequencies and voltages of one grid, the DC bus and battery voltage. A fresh failure discards the poll; a lasting one holds the contradicted values back until they become unavailable; a check that keeps failing on an installation is switched off and listed in diagnostics (`disabled_checks`).
- Energy counters are integrated against their power sensors: a rise that the measured power cannot explain (for example PV energy at night) is rejected and discards the poll. A counter jump above the rated-power allowance is never accepted by repetition.
- State of charge may not change faster than the measured battery power allows. Inverter clock: an impossible date or a jump of more than 300 s against Home Assistant discards the poll; a confirmed new offset (daylight-saving time, manual setting) is accepted.
- Tighter physical ranges: frequency 0 or 45–65 Hz, AC voltage bands, currents from the rated power, inverter and battery temperatures, state-of-health step. House load is limited by the grid connection instead of the inverter rating.
- New rejection reason `inconsistent`.
- A simulated GW10K-ET that produces real register frames decoded by the goodwe library: a full realistic day yields no false rejection, and fuzz tests with shifted, swapped, random and stale bytes check that no corrupted value reaches the published state or the counters.
- New option "Compatibility with the classic GoodWe integration" for migrations: sensor names, icons, entity categories and state classes follow the classic `goodwe` integration (operating hours and status codes stay measurements), so entities renamed to the old entity IDs keep their history and long-term statistics without "state class" or "mean type changed" issues. Validation is unchanged.
- Optional inverter controls (option "Inverter controls", off by default) with the numbers, selects, switches and buttons of the classic integration: same ranges, steps, options and library calls, so the same registers are written with the same encoding. Settings are written only on an explicit change, validated first, read back afterwards (the entity shows the value read back) and errors are reported to the caller. Nothing is written on setup, reload or restore.
- Takeover of the classic `goodwe` integration's entities: when it is set up for the same inverter, the config flow offers to move its entity registry entries and device to this integration, keeping entity IDs, registry IDs (used by device automations), history and statistics. Removing this integration gives them back.

## 0.1.0 — 2026-12-11

Initial pre-release. Not yet tested on real inverter hardware. Requires Home Assistant 2026.1 or newer; the test suite runs against Home Assistant 2026.2.3.

- Local, read-only GoodWe sensors using the `goodwe` library 0.4.10 over UDP 8899 or Modbus TCP.
- Guided setup with family auto-detection, connection reconfiguration, and polling and validation options. Saving the options reloads the integration.
- Validation before entity updates: sentinel and range checks, counter rate limits, confirmation of suspicious readings and rejection of corrupted polls.
- Unused inputs that permanently report a no-data value (such as `-1` or `65535`) are not counted as rejections.
- Lifetime counters never decrease in Home Assistant: a confirmed genuine reset continues from an offset and raises a repair notification.
- Daily counters: midnight rollover, also while the inverter is offline, and suppression of yesterday's total repeated in the morning until it drops or local noon.
- Counter values, offsets and rejection totals are restored after a Home Assistant restart. Setup retries while the inverter does not answer (for example a PV-only inverter at night).
- Rejected-readings and last-successful-poll diagnostic sensors, downloadable diagnostics with host and serial redaction, and repair notifications for unknown rated power, rebased counters and frequent rejections.
- English and Czech documentation and installation guides for Marketplace and HACS.
- Hassfest, HACS and Python 3.13 test workflows, plus release ZIP packaging.
