# Data validation / Kontrola dat

[English README](../README.md) · [Český návod](../README.cs.md) · [Česky níže](#česky)

GoodWe Modbus checks each reading before updating Home Assistant entities. A rejected reading is replaced by the last accepted value, or remains unknown if no valid value exists. The original reading is retained in diagnostics, not exposed as the measurement state.

**This is an early implementation without real-hardware verification.** Filtering targets known glitches; it cannot detect every wrong reading or repair statistics recorded previously. The implementation contract is in [architecture.md](architecture.md), with source reports in [research.md](research.md).

## What is checked

| Check | What happens |
|---|---|
| Missing or nonnumeric data | Numeric sensors retain their previous accepted value. NaN, infinity and booleans are not valid measurements. |
| Sentinel values | Known error values such as `65535` (`0xFFFF`), their scaled forms, `32767`, negative energy and invalid state-of-charge values are rejected. Zero is **not** universally invalid: 0 W at night and 0 kWh after a daily reset can be correct. A missing or sentinel value is counted as a rejection only if the sensor had a valid value in the previous poll, so unused inputs that always report `-1` or `65535` (for example an unconnected PV string) do not inflate the rejection count. |
| Physical range | Power depends on the inverter/grid limit; state of charge must be 0–100%, temperature −40–120 °C, frequency 0 or 40–70 Hz, power factor −1 to 1, voltage within the applicable range. Out-of-range values are never accepted merely because they repeat. |
| Abrupt changes | Large temperature and state-of-charge steps need confirmation. Normal mode does not reject a real power swing just because it happened quickly. Strict mode adds a power-step check. |
| Counter growth | A rise is compared with plausible energy over the elapsed time since the last accepted reading, with a rounding allowance. A suspicious rise waits for consistent repeated readings. |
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
- a counter rise more than 1000 times the allowed rise (500 kWh between two polls a few seconds apart);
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

Initial lifetime counters without a saved baseline also require confirmation; normal mode needs two consistent initial readings. A sudden within-range counter jump can be accepted after the configured confirmation period. Repetition is evidence of a stable reading, **not proof it is correct**. Repeated corrupted values or plausible wrong register mappings can therefore still affect statistics.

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

Reasons include `not_numeric`, `sentinel`, `out_of_range`, `spike`, `decrease`, `unexpected_reset`, `stale_daily` and `poll_quarantine`. The detail of a `poll_quarantine` caused by one impossible value starts with `corrupted frame` and names the sensor. `spike` also describes a value waiting for confirmation. A growing count does not automatically mean a faulty filter: it can mean the filter is catching faulty data.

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

Wrong registers, plausible persistent corruption and known register overflow remain limitations. Existing damaged statistics need separate repair, for example with [StatisticsGuard](https://github.com/Developer089/StatisticsGuard).

## Česky

Filtr kontroluje data ještě před předáním entitám. Odmítnutou hodnotu nahradí posledním přijatým údajem; pokud žádný nemá, zůstane stav neznámý. Původní údaj je k dispozici v diagnostice. Projekt zatím nebyl ověřen na skutečném měniči a filtr nezaručuje bezchybné statistiky.

### Co filtr odmítá

Chybějící údaje, nečíselné hodnoty a známé chybové kódy, například `65535` (`0xFFFF`), se neberou jako měření. Jako odmítnutí se započítají jen tehdy, když měl senzor v předchozím čtení platnou hodnotu; nepoužité vstupy trvale hlásící `-1` nebo `65535` (například nezapojený FV string) proto počet odmítnutí nezvyšují. Kontrolují se i fyzikální rozsahy: nabití baterie musí být mezi 0 a 100 %, výkon odpovídat výkonu měniče nebo síťovému limitu. Nula sama o sobě není chyba — v noci může být správný výkon 0 W a po půlnoci denní energie 0 kWh.

Růst čítače se porovnává s energií, která mohla přibýt od poslední **přijaté** hodnoty. Podezřelý nárůst musí potvrdit několik dalších čtení. Pokud selžou alespoň dvě závažné kontroly v jednom čtení, odmítne se celé čtení. Samotné chybějící údaje a chybové kódy toto odmítnutí nespouštějí. Během odmítnutého čtení nepřibývají ani potvrzení kandidátních hodnot.

Například celkový čítač `1000 → 0 → 1000` zůstane na `1000`, krátká špička `1,5 → 4454,4 → 1,5` se nezobrazí. Běžné vynulování denního čítače kolem půlnoci se naopak přijme.

Frekvence musí být 0 nebo 40–70 Hz a účiník mezi −1 a 1.

### Poškozené rámce

Poškozená odpověď Modbus nepostihne jen jeden registr: bajty celého bloku jsou posunuté nebo cizí a knihovna je dekóduje jako platné. Hodnota, která vůbec nemůže být měřením, je proto důkazem, že je poškozené **celé čtení**, a to se zahodí, i když obsahuje jedinou takovou hodnotu:

- NaN nebo nekonečno (vznikne jen dekódováním floatu z cizích bajtů);
- čítač energie nad 10 000 000 kWh nebo pod −1 kWh, účiník mimo −1 až 1, záporná frekvence nebo jiná hodnota víc než desetinásobně mimo svůj rozsah;
- nárůst čítače víc než tisícinásobně nad povolený přírůstek (500 kWh mezi dvěma čteními po několika sekundách);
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

### Výkon a přísnost

Výkon se určí nejprve z ručně zadané možnosti, potom z údajů měniče a nakonec z jeho názvu. Pokud se ho nepodaří zjistit, použije se **30 kW** a v Opravách se objeví výzva k zadání správné hodnoty. V možnostech zadávejte **kW**, nikoli W.

V normálním režimu je mez FV a bateriového výkonu 1,5násobek jmenovitého výkonu, mez AC/UPS 1,2násobek. Pro síť se použije nastavená hodnota, automaticky nejméně 50 kW nebo čtyřnásobek výkonu měniče, podle toho, co je vyšší. Záporný výkon může být správný, pokud vyjadřuje opačný směr toku.

Povolený přírůstek energie je vyšší z hodnot **0,5 kWh** a **příslušný výkonový limit × uplynulé hodiny × rezerva**. Delší výpadek tedy dovolí větší skutečný přírůstek než desetisekundové čtení.

| Přísnost | Počet potvrzujících čtení pro podezřelou změnu | Rezerva pro energii | Výkonové meze |
|---|---|---|---|
| Mírná | 2 | 2,0 | 1,5násobek normální meze |
| Normální | 3 | 1,5 | Normální mez |
| Přísná | 5 | 1,2 | Normální mez a navíc kontrola skoku výkonu |

Bez uloženého stavu se potvrzuje i první hodnota celkového čítače; v normálním režimu potřebuje dvě konzistentní čtení. Opakování podezřelé hodnoty je důkazem stálosti, nikoli správnosti: trvale chybná, ale věrohodná hodnota může projít. Hodnota mimo fyzikální rozsah neprojde ani po opakování.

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

Diagnostiku stáhnete v nabídce záznamu integrace. Obsahuje i poslední surová data a nastavené meze; adresa a sériové číslo jsou skryté. Při hlášení chyby přiložte diagnostiku a atributy odmítnutých hodnot. Nesprávné mapování registrů, uvěřitelné trvale chybné údaje a přetečení registrů filtr nemusí odhalit. Dříve poškozené statistiky lze řešit samostatně, například pomocí [StatisticsGuard](https://github.com/Developer089/StatisticsGuard).
