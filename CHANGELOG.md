# Changelog

## 0.1.0 — Unreleased

Initial development version. Not yet tested on real inverter hardware.

- Local, read-only GoodWe sensors using the `goodwe` library over UDP 8899 or Modbus TCP.
- Guided setup, connection reconfiguration, and polling and validation options.
- Validation before entity updates: sentinel and range checks, counter rate limits, confirmation of suspicious readings and rejection of corrupted polls.
- Persistent counter baselines, daily rollover handling, and offsets for confirmed lifetime counter resets.
- Rejected-readings and last-successful-poll diagnostics, downloadable diagnostics with host and serial redaction, and repair notifications.
- English and Czech documentation and installation guides for Marketplace and HACS.
- Hassfest, HACS and Python 3.13 test workflows, plus release ZIP packaging.
