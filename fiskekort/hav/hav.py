"""Henter DMI's havmodel (DKSS) og bølgemodel (WAM) og skriver én lille fil til appen.

Kilde: https://registry.opendata.aws/dmi-opendata (CC BY 4.0, ingen nøgle).
Kun de felter, appen bruger, hentes: .index-filerne ved siden af hver GRIB-fil giver byte-placeringen.

    python hav.py --coast ../data/coast.geojson --out hav.json

Kysten samles i celler på ca. 2 x 2 km efter et punkt 1 km ude for hver strækning, og hver celle
får værdier fra det nærmeste modelpunkt med vand. app.js slår op med samme celleformel (havKey),
så DX, DY og OFFSET_KM skal være ens de to steder.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import math
import sys
import time
import urllib.error
import urllib.request

import eccodes as ec
import numpy as np

BASE = "https://dmi-opendata.s3.eu-north-1.amazonaws.com/forecastdata"
DX, DY, OFFSET_KM = 0.032, 0.018, 1.0
STEP, BACK, AHEAD = 3, 48, 120  # timer
FINE, COARSE = ["IF", "LB", "LF"], ["IDW", "WS", "NSBS"]  # fine modeller af fjorde og bælter vælges først
NEAR_KM = 3
SEA = {"DSLM": "v", "WTMP": "t", "ICEC": "i"}
SCALE = {"t": 10, "v": 100, "b": 100, "i": 100}  # 0,1 °C, cm, cm og procent
KM_LAT, KM_LON = 111.2, 62.2


def get(url, rng=None):
    headers = {"Range": f"bytes={rng[0]}-{rng[1]}"} if rng else {}
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                raise FileNotFoundError(url) from e
            err = e
        except OSError as e:
            err = e
        time.sleep(2 ** k)
    raise err


def url_of(model, run, valid):
    return f"{BASE}/{model}/{model}_{run:%Y-%m-%dT%H%M%S}Z_{valid:%Y-%m-%dT%H%M%S}Z.grib"


def decode(msg, grid=False):
    h = ec.codes_new_from_message(msg)
    try:
        x = ec.codes_get_values(h).astype(float)
        x[x == ec.codes_get(h, "missingValue")] = np.nan
        name = ec.codes_get(h, "shortName")
        if grid:
            return name, x, ec.codes_get_array(h, "latitudes"), ec.codes_get_array(h, "longitudes")
        return name, x
    finally:
        ec.codes_release(h)


def index(url):
    return [(int(p[1]), p[3], p[4]) for p in (l.split(":") for l in get(url + ".index").decode().splitlines())]


def message(url, idx, n):
    end = idx[n + 1][0] - 1 if n + 1 < len(idx) else ""
    return get(url, (idx[n][0], end))


def surface(url, names):
    idx = index(url)
    return {n: message(url, idx, next(i for i, x in enumerate(idx) if x[1] == n and x[2] == "sfc")) for n in names}


def wave(url):
    # Indekset bruger forkerte navne for bølgefelterne, så feltet kontrolleres efter afkodning.
    msg = message(url, index(url), 2)
    if decode(msg)[0] != "swh":
        raise ValueError(f"felt 3 er ikke bølgehøjde (swh) i {url}")
    return msg


def cells(coast):
    """Celler af strækninger: {nøgle: middelposition 1 km ude}."""
    acc = {}
    for f in coast["features"]:
        g = f["geometry"]
        pts = g["coordinates"] if g["type"] == "LineString" else g["coordinates"][0]
        lon, lat = pts[len(pts) // 2][:2]
        b = f["properties"].get("b", -1)
        if b is not None and b >= 0:
            lon += OFFSET_KM * math.sin(math.radians(b)) / KM_LON
            lat += OFFSET_KM * math.cos(math.radians(b)) / KM_LAT
        a = acc.setdefault((math.floor(lon / DX), math.floor(lat / DY)), [0, 0, 0])
        a[0] += lon; a[1] += lat; a[2] += 1
    keys = sorted(acc)
    return keys, np.array([[acc[k][0] / acc[k][2], acc[k][1] / acc[k][2]] for k in keys])


def nearest(pts, la, lo, ok):
    w = np.flatnonzero(ok)
    la, lo = la[w], lo[w]
    idx, dist = np.zeros(len(pts), int), np.zeros(len(pts))
    for i, (x, y) in enumerate(pts):
        d = np.hypot((la - y) * KM_LAT, (lo - x) * KM_LON)
        j = d.argmin()
        idx[i], dist[i] = w[j], d[j]
    return idx, dist


def latest_run(now):
    """Nyeste kørsel, hvor alle modeller er færdige."""
    run = now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)
    models = [f"DKSS_{a}_SF" for a in FINE + COARSE] + ["WAM_DW_SF"]
    for _ in range(8):
        try:
            for m in models:
                get(url_of(m, run, run + dt.timedelta(hours=AHEAD)) + ".index")
            return run
        except FileNotFoundError:
            run -= dt.timedelta(hours=6)
    raise SystemExit("Ingen færdig kørsel fundet hos DMI")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coast", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    t0 = time.time()
    with open(a.coast, encoding="utf-8") as fh:
        keys, pts = cells(json.load(fh))
    run = latest_run(dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))
    print(f"{len(keys)} celler, kørsel {run}")

    # Fortiden tages fra de tidligere kørslers første timer, fremtiden fra den nyeste.
    times = [run + dt.timedelta(hours=h) for h in range(-BACK, AHEAD + 1, STEP)]
    run_of = lambda v: run if v >= run else v.replace(hour=v.hour // 6 * 6)

    # Vælg modelpunkt for hver celle
    best, dist = np.full(len(pts), "", object), np.full(len(pts), np.inf)
    pick = {}
    for area in FINE + COARSE:
        u = url_of(f"DKSS_{area}_SF", run, run)
        msgs = surface(u, ["SALTY", "WTMP"])
        _, salt, la, lo = decode(msgs["SALTY"], True)
        ok = np.isfinite(salt) & (salt > 0.2) & np.isfinite(decode(msgs["WTMP"])[1])  # ikke åmundinger
        idx, d = nearest(pts, la, lo, ok)
        take = (d < dist) & ~((dist < NEAR_KM) & (area in COARSE))
        best[take], dist[take] = area, d[take]
        pick[area] = idx
    _, swh, la, lo = decode(wave(url_of("WAM_DW_SF", run, run)), True)
    widx, wdist = nearest(pts, la, lo, np.isfinite(swh))

    out = {k: np.full((len(pts), len(times)), np.nan) for k in SCALE}

    def job(area, ti):
        v = times[ti]
        if area == "WAM":
            out["b"][:, ti] = decode(wave(url_of("WAM_DW_SF", run_of(v), v)))[1][widx]
            return
        m = best == area
        for n, msg in surface(url_of(f"DKSS_{area}_SF", run_of(v), v), SEA).items():
            out[SEA[n]][m, ti] = decode(msg)[1][pick[area][m]]

    used = [x for x in FINE + COARSE if (best == x).any()] + ["WAM"]
    missing = 0
    with cf.ThreadPoolExecutor(24) as ex:
        jobs = {ex.submit(job, x, ti): (x, ti) for x in used for ti in range(len(times))}
        for f in cf.as_completed(jobs):
            try:
                f.result()
            except FileNotFoundError as e:
                if times[jobs[f][1]] >= run:
                    raise
                missing += 1  # gamle kørsler slettes efter ca. 3 døgn; appen klarer huller
                print("mangler", e)
    if missing > len(jobs) * 0.1:
        raise SystemExit(f"{missing} historiske filer mangler")
    print({k: (round(float(np.nanmin(x)), 2), round(float(np.nanmax(x)), 2), f"{np.isnan(x).mean():.1%} huller") for k, x in out.items()})
    # Vadeflader kan være tørre i modellen ved lavvande: udfyld korte huller over tid.
    holes = np.mean([np.isnan(x[:, BACK // STEP:]).mean() for x in out.values()])
    n = np.arange(len(times))
    for x in out.values():
        for r in x:
            ok = np.isfinite(r)
            if ok.any() and not ok.all():
                r[~ok] = np.interp(n[~ok], n[ok], r[ok])
    t = out["t"]
    if not (holes < 0.02 and np.isfinite(t).all() and t.min() > -3 and t.max() < 32 and np.nanmax(out["b"]) < 20 and np.nanmax(np.abs(out["v"])) < 7
            and np.nanmin(out["i"]) >= 0 and np.nanmax(out["i"]) <= 1):
        raise SystemExit("Værdier uden for det rimelige - filen skrives ikke")

    pack = lambda x, f: [[None if np.isnan(q) else int(round(q * f)) for q in r] for r in x]
    data = {
        "run": int(run.replace(tzinfo=dt.timezone.utc).timestamp()),
        "t0": int(times[0].replace(tzinfo=dt.timezone.utc).timestamp()), "step": STEP * 3600, "n": len(times),
        "scale": SCALE, "k": [list(k) for k in keys],
        "d": [[round(float(x), 1), round(float(y), 1)] for x, y in zip(dist, wdist)],
        # Is er næsten altid 0 overalt, så kun celler med is skrives.
        "i": {str(n): r for n, r in enumerate(pack(out["i"], SCALE["i"])) if any(r)},
        **{k: pack(out[k], SCALE[k]) for k in ("t", "v", "b")},
    }
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    print(f"Skrev {a.out} på {time.time() - t0:.0f} s. Inden for {NEAR_KM} km: havmodel {np.mean(dist < NEAR_KM):.0%}, bølger {np.mean(wdist < NEAR_KM):.0%}")


if __name__ == "__main__":
    sys.exit(main())
