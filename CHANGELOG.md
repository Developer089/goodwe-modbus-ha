# Changelog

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
