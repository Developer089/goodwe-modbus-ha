# GoodWe Modbus

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00.svg?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/developer089)

Local, read-only Home Assistant integration for GoodWe inverters. Reads measurements over UDP 8899 or Modbus TCP and checks them **before they reach entity states and statistics**. No SEMS account is needed.

**Early development version: not yet tested on real hardware. Requires Home Assistant 2026.1 or newer.**

- PV, battery, grid, load, temperature, daily energy and lifetime counters, depending on the inverter.
- Filtering of missing/sentinel values, implausible readings, counter dips and transient spikes; suspicious multi-sensor polls are discarded.
- Persistent counter baselines, configurable validation and diagnostics explaining rejected readings.
- ET/EH/BT/BH (including library-supported ESA/EHA variants), ES/EM/BP (UDP only) and DT/MS/D-NS/XS families through the `goodwe` library. Compatibility depends on model, firmware and communication module.

Install from `https://github.com/Developer089/goodwe-modbus-ha` using **Marketplace → Add from link** on Home Assistant 2026.11+, or as a **HACS custom repository → Integration** on older supported versions. Restart Home Assistant, then add **GoodWe Modbus** under **Settings → Devices & services**.

Full installation steps, options and limitations: [English README](https://github.com/Developer089/goodwe-modbus-ha/blob/main/README.md) · [Český návod](https://github.com/Developer089/goodwe-modbus-ha/blob/main/README.cs.md).

## Česky

Lokální integrace pro měniče GoodWe, která pouze čte data. Před předáním hodnot do Home Assistantu kontroluje chybné údaje, propady čítačů a krátké špičky, aby se nedostaly do statistik a panelu Energie. Účet SEMS není potřeba.

**Projekt je v rané fázi a zatím nebyl ověřen na skutečném měniči. Vyžaduje Home Assistant 2026.1 nebo novější.** Podporované řady vycházejí z knihovny `goodwe`; konkrétní možnosti závisejí na modelu a firmwaru. Podrobný postup instalace přes Marketplace i HACS najdete v [českém návodu](https://github.com/Developer089/goodwe-modbus-ha/blob/main/README.cs.md).
