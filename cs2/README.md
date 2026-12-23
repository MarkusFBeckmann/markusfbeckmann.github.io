# CS2 lineups

Smokes og mollies til det map og den side, der spilles. Vises på https://<brugernavn>.github.io/cs2/.

- `index.html`: siden. T/CT vælges med knappen. Map kommer fra Faceit, når serveren er sat op, ellers vælges det manuelt.
- `lineups.json`: data. Siden viser lineuppets egen side hos csnades.gg i en iframe. Billeder og video kopieres ikke.
- `worker/`: lille server (Cloudflare Worker), der holder Faceit-nøglen skjult.

Intet kører på spille-PC'en.

## Format for `lineups.json`

Hvert map har `t` og `ct` med:

- `spawnSets`: insta smokes med et lineup pr. spawnpunkt. `x`/`y` er spawnets koordinater i spillet, `yaw` er kasteretningen (udelades, hvis den ikke kendes). Rækkefølgen er csnades' spawnnumre.
- `insta`: øvrige smokes, der kastes fra spawnområdet.
- `groups`: resten, delt op i A, B, Mid osv.

`slug` er sidste del af adressen på csnades.gg. `type` er `smoke` eller `molly`. `click` (`left`, `jump`, `jump-both`) og `move` (`stationary`, `running`, `walking`, `crouched`, `crouch-walking`) er kastet, som csnades angiver det.

## Opsætning af Faceit

1. **Faceit:** opret en app i App Studio på https://developers.faceit.com og lav en server-side API key.
2. **Cloudflare:** opret en gratis konto, vælg Workers og importér dette repo med rodmappen `cs2/worker`. Læg `FACEIT_API_KEY` og `WEBHOOK_SECRET` (et langt, tilfældigt kodeord) ind som secrets på workeren.
3. **Faceit igen:** lav et webhook i samme app med typen User / "My user", adressen `https://<worker>/faceit`, headeren `X-Webhook-Secret` med samme kodeord og alle events, der begynder med `match_object_created` og `match_status_`.
4. **Siden:** sæt `API` i `index.html` til workerens adresse.

Nøglen og kodeordet må aldrig ligge i repoet.
