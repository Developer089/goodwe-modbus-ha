[English](README.md) | **Čeština**

# GoodWe Modbus pro Home Assistant

Lokální integrace pro měniče GoodWe, která **ve výchozím stavu pouze čte data** a kontroluje je **ještě před předáním do stavů entit, dlouhodobých statistik a panelu Energie**. Komunikuje pomocí knihovny `goodwe` přes **UDP na portu 8899** nebo **Modbus TCP** (obvykle port **502**). Nepotřebuje cloud ani účet SEMS.

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Integration](https://img.shields.io/badge/type-local__polling-brightgreen.svg)](https://www.home-assistant.io/integrations/goodwe/)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00.svg?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/developer089)
[![SolarML pilot](https://img.shields.io/badge/SolarML-pilotn%C3%AD%20program-F7B500.svg)](https://solarml.cz/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)

GoodWe Modbus podporuje střídače **ET, EH, BT a BH**. Po zapnutí volby [Ovládání střídače](#ovládání-střídače) můžete u kompatibilních modelů řídit baterii přes [EMS režim](#ems-režim-pro-externí-řízení).

> Na střídači **GoodWe GW10K-ET** jsme ověřili čtení dat i řízení baterie zápisem EMS režimů. Ostatní modely řady ET zatím ověřené nejsou. [Seznam řad](#podporované-řady) vychází z podpory v knihovně `goodwe`. Hlášení s diagnostikou jsou vítána. Vyžaduje **Home Assistant 2026.1 nebo novější**.

Jde o vlastní repozitář, který přidáte odkazem podle návodu níže.

## Chytřejší řízení se SolarML (pilotní program)

SolarML je doplněk pro Home Assistant, který podle předpovědi výroby FVE, spotřeby domácnosti a cen elektřiny plánuje a řídí baterii, měnič, wallbox a ohřev. S touto integrací funguje přímo: u měničů řady ET (ET, EH, BT, BH) čte měření z jejích entit a baterii řídí přes [EMS režim](#ems-režim-pro-externí-řízení) – nabíjení ze sítě, držení baterie a prodej z baterie do sítě (prodej vyžaduje provozní režim `general`). Integrace zůstává plně použitelná i bez SolarML.

Hledáme pilotní testery s měniči GoodWe. **[Přihlásit se do pilotu →](https://solarml.cz/pilot?utm_source=github&utm_medium=readme&utm_campaign=goodwe)**

## Proč další integrace GoodWe?

Jediná chybná hodnota může poškodit statistiky výroby nebo spotřeby. Když celkový čítač energie na okamžik klesne z 1 000 kWh na nulu a pak se vrátí, Home Assistant může pokles vyhodnotit jako vynulování elektroměru a návrat hodnoty znovu započítat. Podobný problém způsobí i nesmyslná špička směrem nahoru.

Uživatelé existujících projektů popsali [extrémní hodnoty energie (#379)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/379), [skok několika čítačů během jednoho čtení (#441)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/441), [vynulování denní výroby uprostřed dne (#328)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/328) nebo [poškozená data s nesmyslným FV výkonem (#147)](https://github.com/marcelblijleven/goodwe/issues/147). Neznamená to, že se tyto potíže týkají každého měniče.

GoodWe Modbus při odmítnutí hodnoty ponechá poslední přijatý údaj, kontroluje rychlost růstu čítačů a při více podezřelých hodnotách zahodí celé čtení. Poslední přijaté stavy čítačů uchovává i přes restart Home Assistantu. Filtr omezuje známé typy chyb, ale nedokáže zaručit správnost každé věrohodně vypadající hodnoty. Podrobnosti najdete v [popisu kontroly dat](docs/data-validation.md#česky).

## Podporované řady

| Volba řady | Měniče podporované knihovnou | Připojení |
|---|---|---|
| `ET` | ET, EH, BT, BH; varianty ESA/EHA podporované knihovnou | UDP 8899 nebo Modbus TCP podle modulu a firmwaru |
| `ES` | ES, EM, BP | **Pouze UDP 8899**, starší protokol AA55 |
| `DT` | DT, MS, D-NS/NS, XS | UDP 8899 nebo Modbus TCP podle modulu a firmwaru |
| `auto` | Automatické rozpoznání při nastavení | Začněte s UDP, pokud váš modul nevyžaduje TCP |

Potřebujete místní IP adresu nebo název měniče a kompatibilní WiFi/LAN modul dostupný z Home Assistantu. Přímé připojení přes sériový port ani USB převodník RS485 není podporováno. Dostupné senzory závisejí na modelu a firmwaru.

## Instalace

### Home Assistant 2026.11 a novější — Marketplace

Vestavěný [Marketplace](https://www.home-assistant.io/integrations/marketplace/) umožňuje přidat vlastní integraci odkazem na její repozitář.

1. Přihlaste se jako správce a otevřete **Nastavení → Marketplace**. Při první návštěvě potvrďte upozornění.
2. Vpravo nahoře vyberte **Add from link** (přidání z odkazu). Pokud vás Marketplace vyzve, propojte účet GitHub.
3. Do pole **GitHub link** vložte `https://github.com/Developer089/goodwe-modbus-ha` a zvolte **Add**. Pokud se zobrazí pole **Type**, vyberte **Integration** a znovu potvrďte **Add**.
4. Otevřete stránku **GoodWe Modbus** a vyberte **Install**.
5. **Restartujte Home Assistant.**
6. Otevřete **Nastavení → Zařízení a služby → Přidat integraci**, vyhledejte **GoodWe Modbus** a vyplňte připojení k měniči.

### Home Assistant 2026.1–2026.10 — vlastní repozitář v HACS

Pokud HACS ještě nemáte, nejprve ho nainstalujte podle [oficiálního návodu HACS](https://www.hacs.dev/docs/use/download/download/).

1. V Home Assistantu otevřete **HACS**.
2. Vpravo nahoře otevřete nabídku **⋮** a zvolte **Custom repositories** (vlastní repozitáře).
3. Jako adresu repozitáře vložte `https://github.com/Developer089/goodwe-modbus-ha`.
4. V poli typu nebo kategorie vyberte **Integration** (integrace) a klikněte na **Add** (přidat).
5. V HACS vyhledejte **GoodWe Modbus**, otevřete jeho stránku a zvolte **Download** (stáhnout), případně **Download / Install** podle verze HACS. Potvrďte verzi ke stažení.
6. **Restartujte Home Assistant.**
7. Otevřete **Nastavení → Zařízení a služby → Přidat integraci**, vyhledejte **GoodWe Modbus** a dokončete nastavení.

### Ruční instalace

1. Zkopírujte složku `custom_components/goodwe_modbus` z repozitáře do konfiguračního adresáře Home Assistantu. Výsledkem musí být `/config/custom_components/goodwe_modbus/manifest.json`.
2. Nebo vytvořte `/config/custom_components/goodwe_modbus/` a archiv vydání `goodwe_modbus.zip` rozbalte **přímo do této složky**. Soubor `manifest.json` je v kořeni archivu.
3. **Restartujte Home Assistant.**
4. Přidejte **GoodWe Modbus** přes **Nastavení → Zařízení a služby → Přidat integraci**.

Potřebnou verzi knihovny `goodwe` nainstaluje Home Assistant automaticky. Při ruční instalaci je nutné ručně provádět i aktualizace.

## Nastavení

### Připojení

| Pole | Výchozí hodnota | Význam |
|---|---|---|
| Adresa | Povinná | Místní IP adresa nebo název měniče. Pokud můžete, rezervujte mu adresu v routeru. |
| Protokol | `udp` | UDP nebo Modbus TCP. Řady ES/EM/BP vyžadují UDP. |
| Port | `8899` pro UDP, `502` pro TCP | UDP musí používat port 8899. TCP může používat jiný port, ale ne 8899: podle něj knihovna volí UDP. |
| Řada | `auto` | Automatické rozpoznání, případně ET, ES nebo DT podle tabulky výše. |
| Komunikační adresa | `0` | Výchozí adresa knihovny: 247 (`0xF7`) pro ET/ES, 127 (`0x7F`) pro DT. Jinou nastavte jen tehdy, pokud ji vaše instalace vyžaduje. |

Průvodce ověří spojení a rozpozná měnič podle sériového čísla. Pokud přepnete z UDP na TCP a ponecháte port 8899, formulář ho změní na 502. Každý měnič přidejte samostatně; stejné sériové číslo nelze přidat dvakrát. Připojení upravíte volbou **Změnit konfiguraci / Reconfigure** u záznamu integrace. Musí přitom zůstat zachována identita měniče.

### Možnosti

U integrace otevřete **Konfigurovat / Configure**. Po uložení se integrace znovu načte a zachová uložené stavy čítačů.

| Možnost | Výchozí hodnota | Rozsah a účinek |
|---|---|---|
| Interval čtení | 10 s | 5–300 s. Delší interval snižuje zátěž komunikace. |
| Časový limit požadavku | 2 s | 1–10 s na jednotlivý požadavek knihovny. |
| Počet opakování | 3 | 0–10. |
| Filtrovat neplatné hodnoty | Zapnuto | Vypnutím se zruší kontrola rozsahů, rychlosti růstu, poklesů čítačů i odmítání celého čtení. |
| Přísnost filtru | Normální | Mírná, normální nebo přísná. Začněte s normální. |
| Okno kolem půlnoci pro denní nulování | 30 min | 5–180 min před místní půlnocí a po ní pro nulování denních čítačů. |
| Jmenovitý výkon | 0 (automaticky) | 0–200 kW. Při nesprávném rozpoznání zadejte výkon ze štítku. |
| Limit připojení k síti | 0 (automaticky) | 0–500 kW. Automaticky vyšší z hodnot: čtyřnásobek výkonu měniče a 50 kW. |
| Doba tolerance výpadku | 300 s | 30–3600 s, nejméně dvojnásobek intervalu čtení. Po tuto dobu zůstávají okamžité údaje dostupné s poslední platnou hodnotou. |
| Hlásit 0 W, když je střídač offline | Vypnuto | Po uplynutí doby tolerance může výkon FV/AC/UPS ukazovat 0 místo nedostupnosti. Nemění výkon baterie či sítě ani čítače energie. |
| Kompatibilita s klasickou integrací GoodWe | Vypnuto | Pro přechod z integrace `goodwe`: anglické názvy z knihovny, ikony, kategorie a třídy stavu jako tam, takže přejmenované entity zachovají dlouhodobé statistiky. Ověřování hodnot se nemění. |
| Ovládání střídače | Vypnuto | Čísla, výběry, přepínače a tlačítka klasické integrace, která zapisují nastavení měniče. Viz [Ovládání střídače](#ovládání-střídače). |
| Pronájem EMS režimu | 0 (vypnuto) | 0–1440 min. Vynucený EMS režim, který v této době nikdo znovu nenastaví, se vrátí na auto. Viz [EMS režim pro externí řízení](#ems-režim-pro-externí-řízení). |

Podrobnosti a doporučený postup najdete v [návodu ke kontrole dat](docs/data-validation.md#česky).

## Entity a panel Energie

Podle modelu jsou dostupné FV stringy, celkový FV výkon, nabíjení a vybíjení baterie, stav nabití, odběr a dodávka do sítě, spotřeba, údaje po fázích, napětí, proudy, frekvence, teploty, denní i celková energie a provozní hodiny. Nastavení měniče lze měnit jen volitelným [ovládáním střídače](#ovládání-střídače).

Čítače energie mají třídu `total_increasing`. V panelu Energie upřednostněte odpovídající **celkové** čítače odběru, dodávky, výroby nebo energie baterie. Každý tok energie přidejte jen jednou: použití denního i celkového čítače téhož toku nebo dvou integrací současně by energii započítalo dvakrát. Konkrétní ID entit závisejí na názvu zařízení a registru entit.

Zdánlivý a jalový výkon, podrobnosti BMS a nezpracované diagnostické kódy jsou podle dostupnosti ve výchozím stavu vypnuté. Potřebné entity zapněte na stránce zařízení.

Kvalitu dat pomáhají sledovat dva diagnostické senzory:

- **Odmítnuté hodnoty / Rejected readings**: počet odmítnutých údajů a atributy `rejected_polls`, `by_reason`, `by_sensor`, `last_rejected_at`, `rebased_counters` a `recent`. Jedno chybné čtení může zvýšit počet několikrát; nejde o počítadlo výpadků sítě.
- **Poslední úspěšné čtení / Last successful poll**: čas posledního úspěšného načtení dat. Neznamená, že všechny jeho hodnoty prošly kontrolou.

Doména `goodwe_modbus` se liší od `goodwe` používané vestavěnou integrací a integrací z HACS. Mohou být nainstalované vedle sebe, ale současné dotazování může přetěžovat komunikační modul. Při hledání příčiny výpadků ostatní čtení vypněte. ID entit klasické integrace `goodwe` lze převzít, viz [Přechod](#přechod-z-klasické-integrace-goodwe).

## Ovládání střídače

Volba **Ovládání střídače** (ve výchozím stavu vypnutá) přidá ovládací prvky klasické integrace GoodWe pro řadu ET, pokud je měnič podporuje: limit dodávky do sítě a jeho přepínač, maximum vybití (v síti i backup), horní mez nabití, výkon a stav nabití v ekonomickém režimu, rychlé nabíjení s výkonem a stavem baterie, režim EMS a jeho výkonový limit, ochranu SoC baterie, řízení zátěže, zálohu, udržování DOD, provozní režim a synchronizaci hodin. Rozsahy, kroky, jednotky, volby i volání knihovny jsou stejné jako v klasické integraci, takže se zapisují stejné registry se stejným kódováním.

- Nastavení se zapíše jen tehdy, když ho změníte vy nebo automatizace. Načtení, opětovné načtení, restart ani obnova stavu nic nezapisují.
- Hodnota se před odesláním zkontroluje proti rozsahu entity; hodnotu mimo rozsah integrace odmítne s chybou. Stejně jako v klasické integraci se zapíše celá část čísla (výkon v ekonomickém režimu 0,1 znamená 0).
- Po každém zápisu se nastavení přečte zpět a entita ukáže přečtenou hodnotu. Neúspěšný zápis, neúspěšné zpětné čtení nebo jiná hodnota skončí chybou volání služby (i v záznamu automatizace).
- Nastavení se znovu čte každých 5 minut (rychlé nabíjení každých 30 s, dokud je zapnuté). Neúspěšné čtení ponechá poslední hodnotu. Odmítnuté čtení senzorů ovládání nikdy nezmění.
- Výkon a stav nabití v ekonomickém režimu jsou parametry jako v klasické integraci: použijí se při výběru režimu ekonomického nabíjení nebo vybíjení, případně hned, pokud je takový režim aktivní.

### EMS režim pro externí řízení

Správce energie (např. SolarML) může řídit baterii přes **EMS režim** a **výkonový limit EMS**, aniž by měnil provozní režim nebo ekonomické sloty: `auto` (vlastní spotřeba), `import_ac` (nabíjení ze sítě výkonem z limitu ve W), `conserve` (baterie se nevybíjí, FVE ji smí nabíjet) a `export_ac` (vybíjení do sítě výkonem z limitu). Pro takové řízení platí:

- EMS režim a výkonový limit EMS se zapíšou jen tehdy, když má měnič jinou hodnotu. Nové nastavení stejné hodnoty měnič jen přečte a nic nezapíše.
- `homeassistant.update_entity` na ovládací entitě hned přečte nastavení z měniče, takže volající má doklad, co měnič skutečně drží. Když čtení selže, nový stav se nezapíše.
- S volbou **Pronájem EMS režimu** (minuty, ve výchozím stavu vypnuto) se vynucený EMS režim (cokoli kromě `auto`), který v této době nikdo znovu nenastaví, vrátí na `auto` a jeho výkon na 0. Nové nastavení EMS režimu nebo jeho výkonu pronájem obnoví a do měniče nic nezapíše. Vynucený režim nalezený po startu nebo nastavený z jiné aplikace (SolarGo, SEMS) dostane jeden pronájem od chvíle, kdy se přečte. Konec pronájmu ukazuje atribut `lease_expires` výběru EMS režimu.
- Každé ovládání má atribut `read_at`: čas posledního čtení vyžádaného přes `homeassistant.update_entity` nebo zápisem. Řídicí systém, který po zápisu entitu obnoví, tak vidí nový stav i při stejné hodnotě (Home Assistant by jinak nechal staré `last_reported`). Pronájem běží v Home Assistantu: když se zastaví samotný Home Assistant, měnič zůstane v posledním režimu.
- Výběr provozního režimu (obecný, eko, eko nabíjení …) nechá knihovnu zapsat také EMS režim `auto`. Automatizace, které mění provozní režim, proto ukončí EMS režim nastavený správcem energie.

Ovládání je ve výchozím stavu vypnuté, protože mění chování měniče (dodávku do sítě, ochranu baterie, provozní režim). Zapněte ho jen tehdy, když ho potřebujete, a do jednoho měniče ať zapisuje jen jedna integrace.

## Přechod z klasické integrace GoodWe

Pokud je pro stejný měnič nastavená klasická integrace `goodwe`, nabídne přidání této integrace **převzetí jejích entit**. Klasickou položku nejdřív vypněte (její nabídka → Zakázat). Převzetí přesune stávající záznamy entit i zařízení do této integrace: ID entit, vámi nastavené názvy, oblasti, historie, dlouhodobé statistiky, panel Energie i automatizace zařízení zůstanou zachované. Zároveň se zapne kompatibilita s klasickou integrací. Entity, které tato integrace neposkytuje, zůstanou u klasické položky.

Pozdější odebrání této integrace převzaté entity i zařízení vrátí klasické položce; pro návrat ji stačí znovu povolit.


- Chybějící údaje, známé chybové hodnoty jako `65535`/`0xFFFF` a fyzikálně nepravděpodobné hodnoty se nepředají entitám.
- Nepoužité vstupy, které trvale hlásí hodnotu „bez dat“ (například nezapojený FV string s `-1` nebo `65535`), se tiše ignorují. Chybějící nebo chybová hodnota se započítá jako odmítnutí jen tehdy, když měl stejný senzor v předchozím čtení platnou hodnotu.
- U celkových čítačů se kontrolují poklesy a příliš rychlý růst. Podezřelý nárůst musí potvrdit další čtení. Při potvrzeném trvalém vynulování (výměna měniče nebo smazání čítače) se použije posun, takže zobrazený celkový čítač v Home Assistantu nikdy neklesne.
- Denní čítače mohou začít od nuly kolem půlnoci. Trvající pokles během dne se přijme až po potvrzení. Půlnoční přechod při vypnutém měniči má vlastní pravidla. Pokud měnič po probuzení hlásí včerejší konečnou denní hodnotu (stejnou nebo vyšší), filtr ji podrží, dokud neklesne nebo nenastane místní poledne.
- Více závažných chyb vede k odmítnutí celého čtení. Zůstanou poslední přijaté hodnoty podle pravidel dostupnosti.
- Okamžité údaje se po uplynutí doby podržení bez nové platné hodnoty stanou nedostupnými. Čítače si poslední stav ponechají; denní čítače přesto mohou přejít na nový den.
- Stavy čítačů, posuny a počty odmítnutí se po restartu Home Assistantu obnoví ještě před prvním čtením.

Opakovaná chybná hodnota, která působí věrohodně, může projít. Potvrzený skok čítače se může přijmout a podržené hodnoty nejsou aktuálním měřením. Před změnou přísnosti nebo výkonových mezí si přečtěte [podrobná pravidla a ladění](docs/data-validation.md#česky).

## Řešení potíží

- **Nelze se připojit:** zkontrolujte adresu, protokol, port, modul a dostupnost z Home Assistantu. ES/EM/BP vyžadují UDP 8899. U nestabilního spojení prodlužte interval a při zkoušení vypněte ostatní čtení měniče.
- **V noci se zobrazuje „Opakování nastavení“ (Retrying setup):** nastavení potřebuje odpověď měniče. Měnič bez baterie obvykle bez slunce přestane odpovídat, takže po restartu Home Assistantu v noci se záznam opakovaně pokouší o připojení a ráno se načte sám. Uložené čítače se při načtení obnoví. Jakmile je integrace načtená, uspaný měnič ji neodpojí: čítače si drží hodnotu a okamžité údaje se řídí dobou tolerance výpadku.
- **Integraci nelze najít:** ověřte umístění `custom_components/goodwe_modbus`, restartujte Home Assistant a obnovte stránku prohlížeče. V logu hledejte chybu instalace knihovny nebo načtení integrace.
- **Čítače po prvním spuštění nemají hodnotu:** bez uloženého stavu potřebují několik konzistentních čtení.
- **Hodnoty se nemění nebo jsou nedostupné:** podle senzorů **Odmítnuté hodnoty** a **Poslední úspěšné čtení** zjistíte, zda zasahuje filtr, nebo vypadlo spojení. Neměnný čítač během výpadku je záměr.
- **Filtr odmítá příliš mnoho hodnot:** zkontrolujte důvody odmítnutí, firmware, spojení, jmenovitý výkon a mez výkonu sítě. Teprve poté případně zvolte mírnou přísnost.
- **Upozornění v Opravách:** nerozpoznaný výkon vyřešíte zadáním hodnoty ze štítku; posunutý čítač znamená vyrovnání trvalého resetu měniče; časté odmítání vyžaduje kontrolu diagnostiky a spojení.
- **Statistiky už obsahují chyby:** tato integrace historii nepřepisuje. K opravě dříve uložených chybných statistik slouží autorův [StatisticsGuard](https://github.com/Developer089/StatisticsGuard).

Dočasné ladicí logování v `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.goodwe_modbus: debug
    goodwe: debug
```

Do [hlášení chyby](https://github.com/Developer089/goodwe-modbus-ha/issues/new/choose) uveďte model, firmware měniče i ARM, modul, UDP/TCP a port, verze integrace a Home Assistantu a časy problémů. Diagnostiku stáhnete přes **Nastavení → Zařízení a služby → GoodWe Modbus → ⋮ → Stáhnout diagnostiku**. Při potížích s daty přiložte i stav a atributy senzoru **Odmítnuté hodnoty** z **Vývojářské nástroje → Stavy**. Diagnostika skrývá adresu a sériové číslo; před zveřejněním přesto zkontrolujte přílohy a logy, zda neobsahují soukromé údaje.

## Známá omezení

- Filtr nezaručuje bezchybné statistiky.
- Nesprávné mapování registrů nelze opravit kontrolou věrohodnosti. Například [energie dodaná do sítě u ESA (#482)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/482) může mít uvěřitelnou hodnotu, ale měřit něco jiného.
- [Přetečení 16bitového `active_power` nad 32,768 kW (#502)](https://github.com/mletenay/home-assistant-goodwe-inverter/issues/502) se neopravuje. U větších instalací upřednostněte `meter_active_power_total`, pokud je dostupný.
- ES/EM/BP zde nepodporují TCP.
- Integrace neopravuje staré statistiky. Nastavení měniče zapisuje jen volitelné ovládání (řada ET).

## Poděkování a licence

Komunikaci zajišťuje knihovna [`goodwe`](https://github.com/marcelblijleven/goodwe), kterou založil Marcel Blijleven a udržují mletenay a další přispěvatelé. Inspirací byly [vestavěná integrace GoodWe](https://www.home-assistant.io/integrations/goodwe/), [integrace od mletenay](https://github.com/mletenay/home-assistant-goodwe-inverter), [kontroly dat v ha-solarman](https://github.com/davidrapan/ha-solarman) a autorovy projekty [Deye Modbus](https://github.com/Developer089/deye-modbus-ha), [Growatt MOD/MID](https://github.com/Developer089/Growatt_Modbus_MID-MOD) a [StatisticsGuard](https://github.com/Developer089/StatisticsGuard). Hlášení uživatelů pomohla určit, jaké chyby má filtr zachytit.

[MIT](LICENSE). Projekt není spojen se společností GoodWe ani jí není podporován.

## Podpora

Integrace je zdarma a s otevřeným kódem. Pokud vám pomohla, můžete mi [koupit kávu](https://buymeacoffee.com/developer089) — je to zcela dobrovolné.
