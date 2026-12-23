# Fiskekort

Kort over den danske kyst (ingen søer), hvor hver kyststrækning på ca. 500 m farves grøn, gul eller rød efter, hvor gode forholdene er på et valgt tidspunkt. Fredningsbælter vises lilla.

Siden: https://<brugernavn>.github.io/fiskekort/

## Sådan virker det

- **Kysten** (OpenStreetMap) er delt op i stykker. Hvert stykke kender sin retning ud mod vandet (tjekkes mod Miljøstyrelsens vandpolygoner ved hvert build).
- **Vind** hentes i browseren fra Open-Meteo (DMI HARMONIE de første ~2,5 døgn, derefter ECMWF): 2 døgn bagud og 12 frem. Gemmes 45 min i browseren.
- **Havdata** (temperatur, bølger, vandstand, is) fra DMI's modeller DKSS og WAM. `hav/hav.py` kører fire gange i døgnet i `.github/workflows/fiskekort-hav.yml` og lægger `hav.json` på grenen `fiskekort-hav` (ét commit, overskrives). Rækker 5 døgn; derefter holdes temperaturen fast. Mangler filen, bruges Open-Meteo Marine og vindreglen.
- **Stopgrænser** (`limits()` i `app.js`): én faktor kan alene give rød eller højst gul. Temperaturgrænserne `stop` og `koldt` står i `SPECIES`.
- **Uklart vand:** mindst 8 timer med bølger ≥ 0,6 m. Uden bølgedata: kraftig pålandsvind (≥ 9 m/s) eller hård vind (≥ 13 m/s) de seneste 36 timer → højst gul for havørred og hornfisk.
- **Havtemperatur**, **lys** (sol op/ned beregnes lokalt), **dybde** (EMODnet Bathymetry) og **bundtype** (EMODnet Geology) giver plus eller minus pr. art.
- **Sæson** pr. art, farvand og måned står i `arter.json` (0 ikke ventet, 1 få, 2 almindelig, 3 højsæson). Scoren er halvt sted (sæson ± bund, dybde og ørredvandløb) og halvt forhold (vind, temperatur, lys).
- **Arter** har hver deres grænser (se `SPECIES` øverst i `app.js`). "Generelt" har skydeknapper.
- **Fredningsbælter** hentes fra Fiskeristyrelsens ArcGIS-lag. Zoner, hvor lagets periode er forkert eller uklar, er håndkontrolleret mod bekendtgørelserne i `pipeline/fredning_overrides.json`.
- **Fiskepladser** beregnes af `pipeline/pladser.py` ud fra gangafstand i OpenStreetMap (via Overture Maps) og dybde. "Nær mig" sorterer dem efter farve, derefter score og lidt efter adgang.
- **Torskeforbud** står i `artsregler.json`: datoer og kilder pr. farvand. Hvor torsk er forbudt eller reglen er ukendt, er kysten lilla for torsk. Fredning af havørred i Vadehavet og de vestjyske fjorde står samme sted. Skal kontrolleres hvert år i december.

Scoren er en hypotese, der endnu ikke er kalibreret mod rigtige fangster.

## Filer

| Fil | Indhold |
|---|---|
| `index.html`, `app.js` | Selve kortet (MapLibre GL) |
| `artsregler.json` | Håndkontrollerede regler pr. art (torsk og havørred) |
| `arter.json` | Sæson pr. art og farvand (skøn) |
| `data/coast.geojson` | Kyststrækninger. `i` = id, `b` = retning ud mod vandet i grader (-1 = uklar), `g` = vindpunkt, `f` = fredningszoner, `w` = kystvand, `d1`/`d2` = dybde 150/400 m ude, `s` = bundtype, `oh`/`om` = ørredstationer inden for 10 km med god-høj/moderat yngeltæthed |
| `data/fredning.geojson` | Fredningszoner. `t` = `hel` / `per` (perioder i `p`) / `omr` (særlige regler) / `ukendt`; `stang` = stangfiskeri tilladt; `v` = kontrolleret |
| `data/windpoints.json` | Punkter `[lon, lat]`, som vinden hentes for |
| `data/meta.json` | Byggetidspunkt og antal |
| `data/_build_log.json` | Log og fund fra datakilderne (til fejlfinding) |
| `data/vand.geojson` | Økologisk tilstand pr. kystvand (VP3) |
| `data/pladser.geojson` | Fiskepladser (ODbL). `n` = navn, `k` = kyststrækninger man kan nå, `gp`/`gv` = meter til fods fra P-plads/vej (`gp` null = ikke kortlagt), `t` = kysttype |
| `hav/hav.py` | Henter DMI's havdata |
| `pipeline/build.py` | Bygger data-filerne |
| `pipeline/pladser.py` | Beregner fiskepladser, kører efter build.py |
| `pipeline/pladser_overrides.json` | Håndkontrollerede rettelser til pladser |
| `pipeline/fredning_overrides.json` | Håndkontrollerede rettelser til fredningszoner |

## Opdatering af data

Data bygges af GitHub Actions (`.github/workflows/fiskekort-data.yml`), fordi kilderne skal hentes fra internettet:

- automatisk, når `pipeline/` ændres,
- den 1. i hver måned,
- manuelt: GitHub → Actions → "Fiskekort data" → "Run workflow".

Builden skriver alt eller intet: fejler en kilde, eller falder antallet af zoner/strækninger markant, bliver data ikke opdateret, og kun `data/_build_log.json` committes med fejlen.

## Næste trin

1. Gennemgå de resterende ukontrollerede zoner over 1 km² (fx Hjarbæk Fjord, Vejle Amt-særfredninger).
2. Iltsvind (DCE-rapporter).
