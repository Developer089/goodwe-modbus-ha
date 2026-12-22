# GoodWe Modbus

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00.svg?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/developer089)
[![SolarML pilot](https://img.shields.io/badge/SolarML-join%20the%20pilot-F7B500.svg)](https://solarml.cz/en/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)

GoodWe Modbus connects GoodWe inverters to Home Assistant locally over UDP 8899 or Modbus TCP. It is **read-only by default** and checks measurements **before they reach entity states and statistics**. No SEMS account is needed.

GoodWe Modbus supports **ET, EH, BT and BH** inverters. Enable **Inverter controls** to control the battery through **EMS mode** on compatible models.

On a **GoodWe GW10K-ET**, we verified that the integration reads measurements and controls the battery by writing EMS modes. Other ET-family models remain untested.

Requires **Home Assistant 2026.1 or newer**.

- PV, battery, grid, load, temperature, daily energy and lifetime counters, depending on the inverter.
- Filtering of missing/sentinel values, implausible readings, counter dips and transient spikes; suspicious multi-sensor polls are discarded.
- Persistent counter baselines, configurable validation and diagnostics explaining rejected readings.
- The `goodwe` library also covers compatible ESA/EHA variants, ES/EM/BP (UDP 8899 only) and DT/MS/D-NS/NS/XS. Available features depend on the model, firmware and communication module.

Install from `https://github.com/Developer089/goodwe-modbus-ha` using **Marketplace → Add from link** on Home Assistant 2026.11+, or as a **HACS custom repository → Integration** on older supported versions. Restart Home Assistant, then add **GoodWe Modbus** under **Settings → Devices & services**.

Full installation steps, options and limitations: [English README](https://github.com/Developer089/goodwe-modbus-ha/blob/main/README.md) · [Český návod](https://github.com/Developer089/goodwe-modbus-ha/blob/main/README.cs.md).

## Smarter control with SolarML (pilot program)

SolarML is an add-on for Home Assistant that plans and controls your battery, inverter, EV charger and water heating from the PV forecast, your household consumption and electricity prices. For ET-family inverters it works directly with this integration's entities; see the README for details. This integration stays fully usable without SolarML.

We're looking for pilot testers with GoodWe inverters. **[Join the pilot →](https://solarml.cz/en/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)**

## Česky

GoodWe Modbus připojuje střídače GoodWe k Home Assistantu v místní síti přes UDP na portu 8899 nebo Modbus TCP. **Ve výchozím stavu pouze čte data** a před předáním hodnot do statistik a panelu Energie kontroluje chybné údaje, propady čítačů a krátké špičky. Účet SEMS není potřeba.

GoodWe Modbus podporuje střídače **ET, EH, BT a BH**. Po zapnutí volby **Ovládání střídače** můžete u kompatibilních modelů řídit baterii přes **EMS režim**.

Na střídači **GoodWe GW10K-ET** jsme ověřili čtení dat i řízení baterie zápisem EMS režimů. Ostatní modely řady ET zatím ověřené nejsou.

Knihovna `goodwe` podporuje také kompatibilní varianty ESA/EHA a řady ES/EM/BP (pouze UDP na portu 8899) a DT/MS/D-NS/NS/XS. Dostupné funkce závisejí na modelu, firmwaru a komunikačním modulu.

Integrace vyžaduje **Home Assistant 2026.1 nebo novější**. Podrobný postup instalace přes Marketplace i HACS najdete v [českém návodu](https://github.com/Developer089/goodwe-modbus-ha/blob/main/README.cs.md).

### Chytřejší řízení se SolarML (pilotní program)

SolarML je doplněk pro Home Assistant, který podle předpovědi výroby FVE, spotřeby domácnosti a cen elektřiny plánuje a řídí baterii, střídač, wallbox a ohřev vody. U měničů řady ET pracuje přímo s entitami této integrace; podrobnosti jsou v českém návodu. Integrace zůstává plně použitelná i bez SolarML.

Hledáme pilotní testery s měniči GoodWe. **[Přihlásit se do pilotu →](https://solarml.cz/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)**
