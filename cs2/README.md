# CS2 lineups

Smokes, mollies, flashes og HE til det map og den side, der spilles. Vises på https://<brugernavn>.github.io/cs2/.

- `index.html`: siden. T/CT vælges med knappen. Map kommer fra Faceit, når serveren er sat op, ellers vælges det manuelt.
- `lineups.json`: data. Lineup-billeder, video og radarkort hentes direkte fra csnades.gg, når siden vises. Intet af det ligger i repoet.
- `worker/`: lille server (Cloudflare Worker), der holder Faceit-nøglen skjult.

Intet kører på spille-PC'en.

## Format for `lineups.json`

Hvert map har `radar` (billede og størrelse, og `lower` hvis der er to etager) samt `t` og `ct` med:

- `spawnSets`: insta smokes med et lineup pr. spawnpunkt. Rækkefølgen er csnades' spawnnumre. `photo` er et billede af spawnpladserne set oppefra, og `at` er hvert nummers plads i promille af billedet.
- `insta`: øvrige smokes, der kastes fra spawnområdet.
- `other`: resten.

Felter pr. lineup:

- `slug`: sidste del af adressen på csnades.gg. `img`: mappen med lineup-billedet på assets.csnades.gg.
- `a` og `b`: hvor man står, og hvor den lander, i promille af radarbilledets bredde og højde. `lower: true`, hvis den lander på nederste etage.
- `type`: `smoke`, `molly`, `flash` eller `he`. `click`: `left`, `right`, `both`, `jump`, `jump-right`, `jump-both`. `move`: `stationary`, `running`, `walking`, `crouched`, `crouch-walking`.

## Opsætning af Faceit

1. **Faceit:** opret en app i App Studio på https://developers.faceit.com og lav en server-side API key.
2. **Cloudflare:** opret en gratis konto, vælg Workers og importér dette repo med rodmappen `cs2/worker`. Læg `FACEIT_API_KEY` og `WEBHOOK_SECRET` (et langt, tilfældigt kodeord) ind som secrets på workeren.
3. **Faceit igen:** lav et webhook i samme app med typen User / "My user", adressen `https://<worker>/faceit`, headeren `X-Webhook-Secret` med samme kodeord og alle events, der begynder med `match_object_created` og `match_status_`.
4. **Siden:** sæt `API` i `index.html` til workerens adresse.

Nøglen og kodeordet må aldrig ligge i repoet.
