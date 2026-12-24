# Data validation / Kontrola dat

[English README](../README.md) · [Český návod](../README.cs.md) · [Česky níže](#česky)

GoodWe Modbus checks each reading before updating Home Assistant entities. A rejected reading is replaced by the last accepted value, or remains unknown if no valid value exists. The original reading is retained in diagnostics, not exposed as the measurement state.

**This is an early implementation without real-hardware verification.** Filtering targets known glitches; it cannot detect every wrong reading or repair statistics recorded previously. The implementation contract is in [architecture.md](architecture.md), with source reports in [research.md](research.md).

## What is checked

| Check | What happens |
|---|---|
| Missing or nonnumeric data | Numeric sensors retain their previous accepted value. NaN, infinity and booleans are not valid measurements. |
| Sentinel values | Known error values such as `65535` (`0xFFFF`), their scaled forms, `32767`, negative energy and invalid state-of-charge values are rejected. Zero is **not** universally invalid: 0 W at night and 0 kWh after a daily reset can be correct. A missing or sentinel value is counted as a rejection only if the sensor had a valid value in the previous poll, so unused inputs that always report `-1` or `65535` (for example an unconnected PV string) do not inflate the rejection count. |
| Physical range | Power depends on the inverter/grid limit (house load on the grid limit); state of charge and health 0–100 %; inverter temperature −40–110 °C, battery −30–80 °C; frequency 0 (grid lost) or 45–65 Hz; power factor −1 to 1; AC phase voltage 0–10, 90–140 or 180–270 V, line voltage 0–10, 160–240 or 310–480 V; battery cell 0–5 V; currents from the rated power (PV string 50 A, battery 1.5 × P / 40 V, AC phase 1.5 × P / 200 V). Out-of-range values are never accepted, not even when they repeat. |
| Cross-checks | Values that describe the same physics in one poll must agree (see [Cross-checks](#cross-checks)). |
| Abrupt changes | Temperature (10 °C), state of health (3 %), battery voltage (10 %), BMS current limits and frequency steps (2 Hz) need confirmation; state of charge may not rise or fall faster than the measured battery power allows. A power or current swing larger than its whole range that no cross-check confirms waits for one more poll. Normal mode does not reject a real power swing (cloud, wallbox, heat pump) just because it happened quickly. Strict mode adds a power-step check. |
| Counter growth | A rise must fit both the rated power over the time since the last accepted reading and the energy the paired power sensor measured since the counter last changed (see [Counters against power](#counters-against-power)). |
| Counter decrease | Lifetime totals hold their value. Daily counters distinguish midnight rollover from a persistent reset during the day. |
| Whole-poll quarantine | Two or more hard rejections discard the entire poll, including otherwise plausible values. **One provably corrupted value is enough** (see below). Missing data and sentinel values do not by themselves trigger quarantine. Confirmation candidates do not advance during a quarantined poll. |

For example, after a baseline has been established:

| Input | Exposed result |
|---|---|
| Lifetime energy `1000 → 0 → 1000` | `1000 → 1000 → 1000` |
| Battery energy `1.5 → 4454.4 → 1.5` | `1.5 → 1.5 → 1.5` |
| Several counters spike in the same poll | All readings from that poll are held back. |
| Daily energy `20 → 0` across local midnight | The genuine daily reset is accepted. |
| PV power `187895908 W` on a 10 kW inverter | Out of range; keep the last valid value until its availability expires. |

## Corrupted frames

A corrupted Modbus response does not damage just one register: the bytes of the whole block are shifted or replaced, and the library decodes them as if they were valid. Values that cannot be a measurement at all are therefore treated as proof that the **whole poll** is corrupted, and the poll is discarded even when it contains only one such value:

- NaN or infinity (only a float register decoded from wrong bytes produces it);
- an energy counter above 10 000 000 kWh or below −1 kWh, a power factor outside −1 to 1, a negative frequency, or any other value more than ten times beyond its range;
- a counter rise beyond what the rated power or the measured power can explain;
- a fresh break of a cross-check, or an inverter clock with an impossible date or a sudden jump;
- a lifetime counter that falls to half its value or less (by more than 1 kWh) between two consecutive polls;
- an inverter clock that decoded in the previous poll and cannot be decoded now.

This only applies to a sensor that was valid in the previous poll. A register that stays broken (for example a missing meter that always reports NaN) is held back, but quarantines at most one poll, so it cannot make the integration unavailable. A genuine lifetime-counter reset costs one discarded poll; it is then handled by the rebase rule below.

These are the readings captured on a real GW10K-ET installation (LAN dongle, Modbus TCP, unit 247, goodwe 0.4.10, 8-second polling). Each lasted one poll. Each is a regression test in `tests/validation/test_real_gw10k_et.py`:

| Captured reading | Why it is wrong | Result |
|---|---|---|
| Meter export 10,574.28 → 36,873,826,680,491,200 kWh, same poll meter frequency −28.16 Hz and power factor L1 4.607 | float32 decoded from foreign bytes; the whole meter block is shifted | Poll discarded, export stays 10,574.28 |
| Meter export 10,574.61 → 1.51 × 10²⁰ kWh | same | Poll discarded |
| Total load 16,385.5 → 1,622,093.0 kWh | raw bytes `00 F7 83 02`: unit 247 and Modbus exception "illegal data address" inside the data | Poll discarded |
| Total load 16,385.7 → 159,462.4, battery charge 7,163.3 → 4,194,739.2, discharge 4,259.1 → 1,833,804.8, clock with hour 247 | response shifted by five bytes: each counter shows its neighbour × 256 | Poll discarded |
| Total PV generation 23,161.1 → 25.6 and 23,161.1 → 0 | a lifetime counter cannot fall | Poll discarded, counter held |
| Older hourly statistics +116,326.9 / +3,942,374.5 / +1,766,528.3 / +327,155,712 kWh | the same glitches counted by `total_increasing` as a meter reset | Hourly growth equals the real energy |

In every case the next correct poll is accepted without any further rejection, and the exposed lifetime counters never decrease, so Home Assistant statistics see neither a false reset nor a huge increase.

**Why there is no Modbus frame check.** goodwe 0.4.10 does not compare the transaction ID, protocol ID or unit ID of a Modbus TCP response with the request, and it tolerates extra bytes. The integration does not patch the library: the read commands are private, family-specific attributes, the library deliberately disabled its frame-length check because of firmware bugs in some dongles, and a stricter check could not be verified without captured frames from the affected dongle. It could break communication for working installations. A response that *is* a Modbus exception already raises an error in the library and is handled as a failed read (no value changes). Exception bytes hidden *inside* the data are caught by the value checks above.

## Cross-checks

A corrupted frame often keeps every single value within its range: a register swapped with a neighbour, a block shifted by two to four bytes, a few random bytes. The integration therefore checks values that describe the same physics against each other (`consistency.py`). A check runs only when all of its sensors are in the poll and within range.

| Check | Relation | Tolerance |
|---|---|---|
| PV string, battery | power = voltage × current; no current without voltage (< 20 V) | 10 % + 80 W |
| AC phase, backup phase | \|power\| ≤ 1.1 × V × I; V × I ≤ 4 × \|P\| + \|Q\| + 300 VA | 100 W |
| Phase sums | inverter, load, backup and both meter registers: total = sum of phases | 5 % + 100 W |
| DC/AC balance | PV + battery between inverter output and inverter output + backup load | 25 % + 5 % of P + 150 W |
| Grid power read twice | `active_power` (running block) = meter total (meter block); 16-bit = 32-bit meter registers | 10 % + 300 W (100 W) |
| Meter power triangle | phase: √(active² + reactive²) ≤ apparent ≤ that + distortion; total: between the vector sum and the sum of the phase apparent powers; \|pf\| × apparent = \|active\| | −(5 % + 60 VA), +(25 % + 360 VA); 3 % + 100 W |
| Frequency | 0 Hz only without voltage (< 180 V); a frequency needs a voltage; every inverter frequency within 0.5 Hz of the meter frequency (without a meter: all within 1 Hz of each other) | — |
| Voltages | the three phases within 25 V of each other; backup output within 10 V of the grid while the grid is there; DC bus charged (≥ 50 V) while ≥ 200 W flows; battery voltage present at SoC ≥ 1 % | — |
| Other | inverter apparent power not below its reactive or active power; backup load in % matches backup power | 15 % |

A failure is proof of a corrupted frame only when the relation held in the previous poll: the **whole poll is discarded**. A relation that has not held in the previous poll (the first poll after a start, a lasting fault) holds back the values it contradicts: they are not published and become unavailable after the grace period. A relation that keeps failing is a property of the installation (a register with another meaning, a disconnected phase or string), not corruption: it is switched off after 25 fresh failures in 500 evaluations, or after 40 polls in a row, and the decision is saved. Switched-off checks are listed in the downloadable diagnostics under `disabled_checks`, with a warning in the log.

### Counters against power

Every energy counter is integrated against its power sensor: PV generation against PV power, load against house consumption, battery charge and discharge against battery power, grid import/export against grid power. The integral uses the larger of the two samples of each interval (an upper bound), and the full power limit where a sample is missing; intervals over 120 s and communication gaps are not used. A rise above margin × integral + 0.2 kWh is rejected and discards the poll; for example, 0.3 kWh of PV generation at night with 0 W of PV power. The relation is counted like the cross-checks, so a counter that does not match its power sensor on a given inverter is switched off instead of being rejected forever.

A rise above the rated-power allowance (`max(0.5 kWh, limit × elapsed × margin)`, so +100 kWh in 8 s on a 10 kW inverter) is **never published by repetition**. If it lasts, it is accepted after 300 s only when the rated power could have produced it since the last accepted value; a lifetime counter that stays above is rebased after one hour so that its exposed value continues without the jump.

### Inverter clock

A date before 2015 or after next year is impossible. The offset between the inverter clock and the Home Assistant clock is followed: a jump by more than 300 s discards the poll. A new offset that the next two polls confirm (within 60 s) is a clock change (daylight-saving time, the owner setting the clock) and is accepted.

## Power limits and strictness

Rated power is resolved from the configured override first, then inverter device information, then the model name. If none works, the fallback is **30 kW** and a repair notification asks you to set the actual rating. Options use **kW**, not W.

With rated power `P`, normal limits are 1.5 × P for PV and battery power, 1.2 × P for AC/UPS power, and the configured grid limit for grid/unclassified power. The automatic grid limit is `max(4 × P, 50 kW)`. Bidirectional power may be negative; a negative sign alone does not make it an error.

For energy, the normal allowance is:

```text
maximum accepted increase = max(0.5 kWh, applicable power limit in kW × elapsed hours × margin)
```

The allowance uses the last **accepted** reading's time, so a communication gap permits more legitimate accumulated energy than a normal ten-second interval. Operating hours have an analogous limit of one hour per elapsed hour, with a 1 h minimum step allowance (the library reports whole hours).

| Strictness | Confirmation polls for suspicious changes | Energy margin | Power range |
|---|---|---|---|
| Relaxed | 2 | 2.0 | 1.5 times the normal limit |
| Normal | 3 | 1.5 | Normal limit |
| Strict | 5 | 1.2 | Normal limit, plus power-step confirmation |

At 10 kW rated power, a normal PV energy limit is 15 kW. Over ten seconds, `15 × 10/3600 × 1.5 = 0.0625 kWh`, so the 0.5 kWh minimum allowance applies. Over two hours, the allowance becomes 45 kWh. This tolerance handles counter resolution and gaps; it is not an accuracy guarantee.

Initial lifetime counters without a saved baseline also require confirmation; normal mode needs two consistent initial readings. A counter jump is never accepted merely because it repeats: it must fit the rated power since the last accepted value (see above). Plausible wrong register mappings can still affect statistics.

## Daily resets and lifetime resets

Daily counters use the **Home Assistant local time zone**, including daylight-saving changes. The default midnight window is ±30 minutes. A sufficiently low daily reading near midnight or on a new day is treated as a reset. If an offline inverter has not supplied a fresh daily value, its daily counter rolls to zero on the new day. Yesterday's exact value on wake-up is held back until it drops or local noon is reached; a value still unchanged at noon may be accepted.

A lower daily value outside the normal window is initially held. If lower readings persist and rise plausibly for **300 seconds**, the integration may accept a genuine mid-day reset. This also handles a reset after the inverter was offline. Daily counters are therefore not permanently monotonic: they must support actual resets. Lifetime counters are preferable for the Energy dashboard when available.

A persistent lower **lifetime** reading needs **one hour** of plausible, nondecreasing readings before rebasing. The integration adds an offset to continue from the last exposed total, records it in `rebased_counters`, and raises a repair notification. For example, an exposed total of 1,000 kWh can continue from 1,000 kWh after the inverter's raw counter has reset to 5 kWh. The offset is saved across restarts, so the exposed lifetime value never decreases in Home Assistant, not even across a genuine reset. A return to a much higher raw value is still subject to the rate/confirmation checks.

The 300-second daily confirmation, one-hour lifetime rebase, 0.5 kWh minimum allowance and two-rejection quarantine threshold are internal defaults, **not additional fields in the options dialog**.

## Outages, stale readings and restarts

Instantaneous readings hold their last valid value for the grace period (default **300 seconds**), then become unavailable. Repeated invalid readings do not refresh this timer. Counters with an accepted or stored baseline retain their value through outages; daily rollover remains a separate rule.

The optional **Report 0 W when the inverter is offline** setting makes PV/AC/UPS power read zero after the grace period instead of unavailable. This is an assumption suited to a sleeping inverter, not a measured zero. It does not zero grid/battery power or energy counters.

Counter values, accepted timestamps, offsets and rejection totals are stored locally and loaded **before the first refresh** after a Home Assistant restart. Instantaneous readings are not restored as fresh measurements. Candidate confirmations are not saved. Removing the integration entry removes its validator storage; there is no automatic baseline import from another GoodWe integration. A normal shutdown saves immediately; an abrupt power loss can lose recent changes not yet written by the delayed save.

Setup requires an answer from the inverter. If it does not answer (for example a PV-only inverter asleep at night), Home Assistant keeps retrying the setup and loads the entry once the inverter wakes up; the stored counters are restored at that point. After a successful setup, a sleeping inverter is handled by the outage rules above and does not unload the entry.

## Reading the diagnostics

In **Developer tools → States**, find the integration's **Rejected readings** diagnostic sensor. Its count covers rejected readings, not just polls. The recent list contains up to ten entries; downloadable diagnostics contain more context.

| Attribute | Meaning |
|---|---|
| `rejected_polls` | Number of whole polls discarded by quarantine. |
| `by_reason` | Counts by rejection reason. |
| `by_sensor` | Counts by library sensor key, such as `e_total`. |
| `last_rejected_at` | Time of the most recent rejection. |
| `rebased_counters` | Lifetime counters with an applied offset. |
| `recent` | Recent rejected readings: sensor, raw value, kept value, reason, time and detail. |

Reasons include `not_numeric`, `sentinel`, `out_of_range`, `spike`, `decrease`, `unexpected_reset`, `stale_daily`, `inconsistent` (a cross-check or the inverter clock) and `poll_quarantine`. The detail of a `poll_quarantine` caused by one impossible value starts with `corrupted frame` and names the sensor. `spike` also describes a value waiting for confirmation. A growing count does not automatically mean a faulty filter: it can mean the filter is catching faulty data.

**Last successful poll** distinguishes a successful network read from an outage; the read can still contain rejected values. Download diagnostics from the integration entry's three-dot menu. They include connection configuration, model/firmware, resolved rated power and its source, limits, rejection statistics, validated values and the last raw poll. Host and serial are redacted; review attachments and debug logs before sharing.

## Tuning

1. Keep validation enabled and use **normal** strictness initially.
2. Inspect `recent` and `by_reason`. Compare timestamps with the inverter's display or another trustworthy reading. Distinguish stale values, transport errors and real counter resets.
3. Check rated power against the nameplate. Set the override if the detected rating or fallback is wrong.
4. If genuine import/export is being rejected, set **Grid connection limit** to a realistic limit for your installation. Grid flow can exceed inverter output when other loads or generators are present.
5. If communication fails, verify firmware/module compatibility, stop competing pollers and increase the polling interval or timeout. Changing strictness does not fix a broken connection.
6. Try **relaxed** only when legitimate readings are being rejected after the limits are corrected. Use **strict** when you can tolerate longer holds and have evidence normal mode is too permissive.
7. Adjust the midnight window only for an observed reset-time mismatch; first verify Home Assistant's time zone and the inverter clock.
8. Keep the grace period at least twice the polling interval. Increasing it shows old measurements for longer; it does not improve data quality.

Disabling validation leaves missing/sentinel handling and persistence but removes range, rate, monotonicity and quarantine protection. It can allow counter resets or spikes into statistics and can save an incorrect baseline. Avoid using it as a routine workaround for rejections.

Wrong registers, plausible persistent corruption and known register overflow remain limitations. So does a corrupted frame that replaces a value with another *possible* state that no other value contradicts, such as 0 V on the DC bus of an idle inverter or 0 V on a PV string at dusk. Existing damaged statistics need separate repair, for example with [StatisticsGuard](https://github.com/Developer089/StatisticsGuard).

## Česky

Filtr kontroluje data ještě před předáním entitám. Odmítnutou hodnotu nahradí posledním přijatým údajem; pokud žádný nemá, zůstane stav neznámý. Původní údaj je k dispozici v diagnostice. Projekt zatím nebyl ověřen na skutečném měniči a filtr nezaručuje bezchybné statistiky.

### Co filtr odmítá

Chybějící údaje, nečíselné hodnoty a známé chybové kódy, například `65535` (`0xFFFF`), se neberou jako měření. Jako odmítnutí se započítají jen tehdy, když měl senzor v předchozím čtení platnou hodnotu; nepoužité vstupy trvale hlásící `-1` nebo `65535` (například nezapojený FV string) proto počet odmítnutí nezvyšují. Kontrolují se i fyzikální rozsahy: nabití baterie musí být mezi 0 a 100 %, výkon odpovídat výkonu měniče nebo síťovému limitu. Nula sama o sobě není chyba — v noci může být správný výkon 0 W a po půlnoci denní energie 0 kWh.

Růst čítače se porovnává s energií, která mohla přibýt od poslední **přijaté** hodnoty. Podezřelý nárůst musí potvrdit několik dalších čtení. Pokud selžou alespoň dvě závažné kontroly v jednom čtení, odmítne se celé čtení. Samotné chybějící údaje a chybové kódy toto odmítnutí nespouštějí. Během odmítnutého čtení nepřibývají ani potvrzení kandidátních hodnot.

Například celkový čítač `1000 → 0 → 1000` zůstane na `1000`, krátká špička `1,5 → 4454,4 → 1,5` se nezobrazí. Běžné vynulování denního čítače kolem půlnoci se naopak přijme.

Frekvence musí být 0 (výpadek sítě) nebo 45–65 Hz, účiník mezi −1 a 1, fázové napětí 0–10, 90–140 nebo 180–270 V, sdružené 0–10, 160–240 nebo 310–480 V, teplota měniče −40–110 °C a baterie −30–80 °C. Proudy se odvozují z jmenovitého výkonu. Domácí spotřeba se porovnává se síťovým limitem, protože ji kryje i síť.

### Poškozené rámce

Poškozená odpověď Modbus nepostihne jen jeden registr: bajty celého bloku jsou posunuté nebo cizí a knihovna je dekóduje jako platné. Hodnota, která vůbec nemůže být měřením, je proto důkazem, že je poškozené **celé čtení**, a to se zahodí, i když obsahuje jedinou takovou hodnotu:

- NaN nebo nekonečno (vznikne jen dekódováním floatu z cizích bajtů);
- čítač energie nad 10 000 000 kWh nebo pod −1 kWh, účiník mimo −1 až 1, záporná frekvence nebo jiná hodnota víc než desetinásobně mimo svůj rozsah;
- nárůst čítače, který nevysvětlí jmenovitý ani naměřený výkon;
- nové porušení křížové kontroly nebo hodiny střídače s nemožným datem či náhlým skokem;
- celoživotní čítač, který mezi dvěma po sobě jdoucími čteními klesne na polovinu nebo méně (o víc než 1 kWh);
- hodiny střídače, které v předchozím čtení šly dekódovat a teď ne.

Platí to jen pro senzor, který byl v předchozím čtení platný. Trvale vadný registr (například chybějící elektroměr hlásící stále NaN) se odmítá, ale zahodí nejvýš jedno čtení, takže integraci nemůže vyřadit. Skutečný reset celoživotního čítače stojí jedno zahozené čtení; dál ho řeší pravidlo posunu níže.

Tyto hodnoty byly zachyceny na reálné instalaci GW10K-ET (LAN dongle, Modbus TCP, unit 247, goodwe 0.4.10, čtení po 8 s). Každá trvala jedno čtení a každá má regresní test v `tests/validation/test_real_gw10k_et.py`:

| Zachycený údaj | Proč je chybný | Výsledek |
|---|---|---|
| Export elektroměru 10 574,28 → 36 873 826 680 491 200 kWh, ve stejném čtení frekvence −28,16 Hz a účiník L1 4,607 | float32 z cizích bajtů, posunutý celý blok elektroměru | Čtení zahozeno, export zůstává 10 574,28 |
| Export elektroměru 10 574,61 → 1,51 × 10²⁰ kWh | totéž | Čtení zahozeno |
| Celková spotřeba 16 385,5 → 1 622 093,0 kWh | bajty `00 F7 83 02`: adresa 247 a výjimka Modbus „ILLEGAL DATA ADDRESS“ uvnitř dat | Čtení zahozeno |
| Spotřeba 16 385,7 → 159 462,4, nabíjení 7 163,3 → 4 194 739,2, vybíjení 4 259,1 → 1 833 804,8, hodiny s hodinou 247 | odpověď posunutá o pět bajtů: každý čítač ukazuje souseda × 256 | Čtení zahozeno |
| Celková výroba FV 23 161,1 → 25,6 a 23 161,1 → 0 | celoživotní čítač nemůže klesnout | Čtení zahozeno, čítač drží hodnotu |
| Starší hodinové statistiky +116 326,9 / +3 942 374,5 / +1 766 528,3 / +327 155 712 kWh | tytéž chyby, které `total_increasing` započetl jako reset čítače | Hodinový přírůstek odpovídá skutečné energii |

Ve všech případech se následující správné čtení přijme bez dalšího odmítnutí a zobrazené celoživotní čítače nikdy neklesnou, takže statistiky Home Assistantu nevidí falešný reset ani obří přírůstek.

**Proč integrace nekontroluje rámec Modbus.** Knihovna goodwe 0.4.10 u odpovědi Modbus TCP neporovnává transaction ID, protocol ID ani unit ID s požadavkem a toleruje přebytečné bajty. Integrace knihovnu neupravuje: příkazy čtení jsou soukromé atributy, různé pro každou rodinu střídačů, knihovna kontrolu délky rámce záměrně vypnula kvůli chybám firmwaru některých donglů a přísnější kontrolu nešlo ověřit bez zachycených rámců z dotčeného donglu. Mohla by rozbít komunikaci fungujícím instalacím. Odpověď, která *je* výjimkou Modbus, knihovna už sama odmítne a integrace ji bere jako neúspěšné čtení (žádná hodnota se nezmění). Bajty výjimky schované *uvnitř* dat zachytí výše popsané kontroly hodnot.

### Křížové kontroly

Poškozený rámec často nechá každou hodnotu v jejím rozsahu: registr prohozený se sousedem, blok posunutý o dva až čtyři bajty, pár náhodných bajtů. Integrace proto porovnává hodnoty, které popisují stejnou fyziku (`consistency.py`). Kontrola proběhne, jen když jsou všechny její hodnoty ve čtení a v rozsahu.

| Kontrola | Vztah | Tolerance |
|---|---|---|
| FV string, baterie | výkon = napětí × proud; bez napětí (< 20 V) neteče proud | 10 % + 80 W |
| AC fáze, záložní fáze | \|výkon\| ≤ 1,1 × U × I; U × I ≤ 4 × \|P\| + \|Q\| + 300 VA | 100 W |
| Součty fází | měnič, spotřeba, záloha a oba registry elektroměru: celkem = součet fází | 5 % + 100 W |
| Bilance DC/AC | FV + baterie mezi výstupem měniče a výstupem + zálohou | 25 % + 5 % P + 150 W |
| Síťový výkon dvakrát | `active_power` (provozní blok) = elektroměr (blok elektroměru); 16bitové = 32bitové registry | 10 % + 300 W (100 W) |
| Trojúhelník výkonů | fáze: √(činný² + jalový²) ≤ zdánlivý ≤ totéž + deformační výkon; celkem: mezi vektorovým součtem a součtem zdánlivých výkonů fází; \|účiník\| × zdánlivý = \|činný\| | −(5 % + 60 VA), +(25 % + 360 VA); 3 % + 100 W |
| Frekvence | 0 Hz jen bez napětí (< 180 V); frekvence potřebuje napětí; každá frekvence střídače do 0,5 Hz od frekvence elektroměru (bez elektroměru všechny do 1 Hz od sebe) | — |
| Napětí | tři fáze do 25 V od sebe; záložní výstup do 10 V od sítě, když síť je; DC sběrnice nabitá (≥ 50 V), když teče ≥ 200 W; baterie s SoC ≥ 1 % má napětí | — |
| Ostatní | zdánlivý výkon měniče ne menší než jalový či činný; zatížení zálohy v % odpovídá jejímu výkonu | 15 % |

Porušení je důkazem poškozeného rámce, jen pokud vztah v předchozím čtení platil: **zahodí se celé čtení**. Vztah, který v předchozím čtení neplatil (první čtení po startu, trvalá porucha), podrží hodnoty, kterým odporuje: nezveřejní se a po době tolerance jsou nedostupné. Vztah, který selhává opakovaně, je vlastnost instalace (registr s jiným významem, odpojená fáze nebo string), ne poškození: vypne se po 25 nových selháních z 500 vyhodnocení nebo po 40 čteních v řadě a rozhodnutí se uloží. Vypnuté kontroly uvádí stažená diagnostika v `disabled_checks` a v logu je varování.

**Čítače proti výkonu.** Každý čítač energie se integruje proti svému výkonu: výroba FV proti výkonu FV, spotřeba proti spotřebě domu, nabíjení a vybíjení proti výkonu baterie, odběr a dodávka proti výkonu sítě. Integrál bere větší ze dvou vzorků každého intervalu (horní mez), chybějící vzorek plnou mezí; intervaly přes 120 s a výpadky komunikace se nepoužijí. Nárůst nad rezerva × integrál + 0,2 kWh se odmítne a zahodí čtení, například 0,3 kWh výroby FV v noci při výkonu 0 W. Nárůst nad mez jmenovitého výkonu (například +100 kWh za 8 s u 10kW měniče) se **opakováním nikdy nezveřejní**; pokud trvá, přijme se po 300 s jen tehdy, když ho jmenovitý výkon od poslední přijaté hodnoty mohl vyrobit, a celoživotní čítač se jinak po hodině posune, aby zobrazená hodnota pokračovala bez skoku.

**Hodiny střídače.** Datum před rokem 2015 nebo po příštím roce je nemožné. Sleduje se posun hodin střídače proti hodinám Home Assistantu: skok o víc než 300 s zahodí čtení. Nový posun, který potvrdí dvě další čtení (do 60 s), je změna času (letní čas, ruční nastavení) a přijme se.

### Výkon a přísnost

Výkon se určí nejprve z ručně zadané možnosti, potom z údajů měniče a nakonec z jeho názvu. Pokud se ho nepodaří zjistit, použije se **30 kW** a v Opravách se objeví výzva k zadání správné hodnoty. V možnostech zadávejte **kW**, nikoli W.

V normálním režimu je mez FV a bateriového výkonu 1,5násobek jmenovitého výkonu, mez AC/UPS 1,2násobek. Pro síť se použije nastavená hodnota, automaticky nejméně 50 kW nebo čtyřnásobek výkonu měniče, podle toho, co je vyšší. Záporný výkon může být správný, pokud vyjadřuje opačný směr toku.

Povolený přírůstek energie je vyšší z hodnot **0,5 kWh** a **příslušný výkonový limit × uplynulé hodiny × rezerva**. Delší výpadek tedy dovolí větší skutečný přírůstek než desetisekundové čtení.

| Přísnost | Počet potvrzujících čtení pro podezřelou změnu | Rezerva pro energii | Výkonové meze |
|---|---|---|---|
| Mírná | 2 | 2,0 | 1,5násobek normální meze |
| Normální | 3 | 1,5 | Normální mez |
| Přísná | 5 | 1,2 | Normální mez a navíc kontrola skoku výkonu |

Bez uloženého stavu se potvrzuje i první hodnota celkového čítače; v normálním režimu potřebuje dvě konzistentní čtení. Skok čítače se nepřijme jen proto, že se opakuje: musí odpovídat jmenovitému výkonu od poslední přijaté hodnoty. Hodnota mimo fyzikální rozsah neprojde ani po opakování.

### Půlnoc, reset a výpadek

Denní čítače se řídí místním časovým pásmem Home Assistantu. Výchozí okno je **30 minut před půlnocí a po ní**. Při dlouhodobě nedostupném měniči přejde denní čítač na nový den s nulou. Pokud měnič ráno opakuje včerejší údaj, filtr ho podrží; čeká na pokles nebo místní poledne, kdy už může nezměněný údaj přijmout.

Nižší denní hodnota během dne se nejprve odmítá. Pokud nižší údaje přetrvají a rostou věrohodně alespoň **300 sekund**, lze pokles přijmout jako skutečný reset měniče. Denní čítače proto nejsou bezvýhradně rostoucí. Pro panel Energie upřednostněte celkové čítače, pokud je měnič nabízí.

U celkového čítače musí nižší údaje přetrvat s věrohodným růstem **jednu hodinu**, než se použije posun. Výstup pak naváže na poslední zobrazený stav a v Home Assistantu nikdy neklesne, ani při skutečném resetu. Posun se uloží do `rebased_counters` a zobrazí se upozornění v Opravách. Návrat původní vysoké hodnoty stále podléhá kontrole růstu a potvrzování.

Okamžité hodnoty se při chybách drží po dobu **300 sekund**, poté jsou nedostupné. Další chybná hodnota tuto dobu neprodlužuje. Čítače s platným základem si poslední stav ponechají; půlnoční přechod denních čítačů má samostatná pravidla. Volba **Hlásit 0 W, když je střídač offline** může po této době zobrazit 0 pro FV/AC/UPS, ale jde o předpoklad, nikoli změřenou nulu. Na výkon baterie, sítě ani čítače energie se nevztahuje.

Stavy čítačů, čas přijetí a posuny se ukládají a načítají před prvním čtením po restartu. Při odstranění záznamu integrace se její uložený základ smaže; automatický převod z jiné integrace není k dispozici. Běžné ukončení stav uloží, náhlý výpadek napájení ale může přijít před odloženým zápisem. Nastavení integrace vyžaduje odpověď měniče: pokud neodpovídá (například měnič bez baterie v noci), Home Assistant nastavení opakuje a záznam načte, jakmile se měnič probudí; uložené čítače se obnoví právě tehdy. Časy potvrzování resetů a mez pro odmítnutí celého čtení jsou vnitřní výchozí hodnoty, nikoli další položky formuláře.

### Diagnostika a doporučený postup

Ve **Vývojářské nástroje → Stavy** najděte senzor **Odmítnuté hodnoty / Rejected readings**. `by_reason` ukazuje důvody odmítnutí, `by_sensor` příslušné senzory, `rejected_polls` celá odmítnutá čtení, `last_rejected_at` čas posledního odmítnutí, `rebased_counters` posuny čítačů a `recent` posledních deset případů s původní a ponechanou hodnotou. Počet odmítnutí není počet výpadků komunikace.

| Důvod | Význam |
|---|---|
| `not_numeric`, `sentinel` | Chybějící nebo nečíselný údaj, případně známá chybová hodnota |
| `out_of_range` | Hodnota mimo přípustný rozsah |
| `spike` | Podezřelý skok, případně čekání na potvrzení |
| `decrease` | Pokles celkového čítače |
| `unexpected_reset` | Neočekávaný pokles denního čítače |
| `stale_daily` | Opakování včerejší denní hodnoty |
| `inconsistent` | Porušená křížová kontrola nebo skok hodin střídače |
| `poll_quarantine` | Odmítnutí celého čtení; při jediné nemožné hodnotě začíná popis textem `corrupted frame` a jménem senzoru |

1. Začněte se zapnutou kontrolou a **normální** přísností.
2. Prohlédněte `recent` a porovnejte údaje i časy s displejem měniče nebo jiným spolehlivým zdrojem.
3. Ověřte jmenovitý výkon podle štítku. Pokud je rozpoznán špatně, zadejte ho ručně.
4. Při odmítání skutečného odběru či dodávky nastavte realistický **Limit připojení k síti**. Ten může být vyšší než výkon měniče.
5. U výpadků ověřte spojení a firmware, zastavte ostatní čtení a prodlužte interval nebo časový limit. Přísnost filtru spojení neopraví.
6. Teprve pokud se i se správnými mezemi odmítají platné údaje, zkuste **mírnou** přísnost. Přísná může hodnoty držet déle.
7. Okno kolem půlnoci upravujte podle skutečného času nulování, až po ověření časového pásma a hodin měniče.
8. Doba tolerance výpadku musí být alespoň dvojnásobkem intervalu čtení. Její prodloužení pouze déle zobrazuje stará data.

**Vypnutí kontroly** ponechá zpracování chybějících údajů a chybových kódů, ale zruší kontrolu rozsahů, růstu, poklesů a celého čtení. Chybná hodnota pak může poškodit statistiky i uložený základ čítače. Nepoužívejte ho jako běžné řešení odmítaných hodnot.

Diagnostiku stáhnete v nabídce záznamu integrace. Obsahuje i poslední surová data a nastavené meze; adresa a sériové číslo jsou skryté. Při hlášení chyby přiložte diagnostiku a atributy odmítnutých hodnot. Nesprávné mapování registrů, uvěřitelné trvale chybné údaje a přetečení registrů filtr nemusí odhalit. Stejně tak poškozený rámec, který hodnotu nahradí jiným *možným* stavem, jemuž nic neodporuje, například 0 V na DC sběrnici nečinného měniče nebo 0 V na FV stringu za soumraku. Dříve poškozené statistiky lze řešit samostatně, například pomocí [StatisticsGuard](https://github.com/Developer089/StatisticsGuard).
