#!/usr/bin/env python3
"""Fiskekort – beregner fiskepladser ud fra adgang.

Bygger data/pladser.geojson: steder, hvor man kan gå fra P-plads eller offentlig vej til vand,
der er dybt nok. Kilden er OpenStreetMap via Overture Maps (ODbL). Metoden finder adgang og
levested, ikke fangster. Håndkontrollerede rettelser ligger i pladser_overrides.json.

Kører efter build.py, fordi den bruger data/coast.geojson:
  python pladser.py --data ../data --cache ~/.cache/fiskekort
Fejler hentningen, beholdes de gamle pladser, men de kobles til de nye kyststrækninger.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from collections import defaultdict
from pathlib import Path

import numpy as np
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import shapely
from pyproj import Transformer
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree
from scipy.stats import rankdata

BBOX = (7.9, 54.45, 15.3, 57.85)
BUCKET, REGION = "overturemaps-us-west-2", "us-west-2"
TYPES = {
    "infrastructure": ("base", ["class", "source_tags", "names", "geometry"]),
    "land": ("base", ["class", "names", "geometry"]),
    "land_use": ("base", ["subtype", "class", "source_tags", "names", "geometry"]),
    "segment": ("transportation", ["subtype", "class", "access_restrictions", "names", "geometry"]),
    "division": ("divisions", ["names", "country", "geometry"]),
}
STEP = 40            # m mellem punkter i gangnettet
LINK = 80            # m: så langt fra sti til strand må man gå uden for stien
BEACH_COST = 1.3     # strand er tungere at gå på end sti
MAX_WALK = 1500      # m til fods
MIN_DEPTH = 2        # m dybde 400 m ude (eller mole/bro)
SPACING = 700        # m mellem to pladser
REACH = 900          # m kyst til hver side, som hører til pladsen
CAR = {"primary", "secondary", "tertiary", "unclassified", "residential", "living_street"}
NO_PUBLIC = {"private", "customers", "no", "permit", "residents", "delivery"}
GENERIC = re.compile(r"^(BB ?\d|bro \d|\d+$|(den |det )?(bade|båd|lille|store|gamle|nye)?-?\s?(bro|mole|strand|molen|broen|badebro|badestrand|stranden|hundestrand|høfde.*|pier|anløbsbro|bådebro)\s*\w?$)", re.I)
TO_UTM = Transformer.from_crs(4326, 25832, always_xy=True)
TO_WGS = Transformer.from_crs(25832, 4326, always_xy=True)


def utm(geoms):
    return shapely.transform(geoms, lambda a: np.column_stack(TO_UTM.transform(a[:, 0], a[:, 1])))


# ---------------------------------------------------------------- hentning
def filesystem():
    kw = {"anonymous": True, "region": REGION}
    if os.environ.get("HTTPS_PROXY"):
        kw["proxy_options"] = os.environ["HTTPS_PROXY"]
    if os.environ.get("SSL_CERT_FILE"):
        kw["tls_ca_file_path"] = os.environ["SSL_CERT_FILE"]
    return pafs.S3FileSystem(**kw)


def latest_release(fs):
    names = [f.base_name for f in fs.get_file_info(pafs.FileSelector(f"{BUCKET}/release/")) if f.base_name[:2] == "20"]
    return max(names)


def fetch(cache: Path) -> tuple[Path, str]:
    fs = filesystem()
    rel = latest_release(fs)
    out = cache / f"overture-{rel}"
    out.mkdir(parents=True, exist_ok=True)
    w, s, e, n = BBOX
    flt = ((pc.field("bbox", "xmin") < e) & (pc.field("bbox", "xmax") > w)
           & (pc.field("bbox", "ymin") < n) & (pc.field("bbox", "ymax") > s))
    for ty, (theme, cols) in TYPES.items():
        dest = out / f"{ty}.parquet"
        if dest.exists():
            continue
        tb = ds.dataset(f"{BUCKET}/release/{rel}/theme={theme}/type={ty}/", filesystem=fs, format="parquet").to_table(filter=flt, columns=cols)
        tmp = dest.with_suffix(".tmp")
        pq.write_table(tb, tmp)
        tmp.replace(dest)
        print(ty, tb.num_rows, flush=True)
    return out, rel


# ---------------------------------------------------------------- beregning
class Coast:
    def __init__(self, data: Path):
        feats = json.loads((data / "coast.geojson").read_text(encoding="utf-8"))["features"]
        self.props = [f["properties"] for f in feats]
        self.geom = utm(np.array([shapely.LineString(f["geometry"]["coordinates"]) for f in feats], dtype=object))
        self.mid = shapely.line_interpolate_point(self.geom, 0.5, normalized=True)
        self.xy = shapely.get_coordinates(self.mid)
        self.tree = shapely.STRtree(self.geom)
        self.cells = {(int(x // 1000), int(y // 1000)) for x, y in shapely.get_coordinates(self.geom)}
        r = range(-4, 5)
        self.cells = {(a + i, b + j) for a, b in self.cells for i in r for j in r}

    def near(self, geoms, dist):
        """For hver strækning: ligger der noget af geoms inden for dist?"""
        hit = np.zeros(len(self.geom), bool)
        if len(geoms):
            hit[np.unique(self.tree.query(geoms, predicate="dwithin", distance=dist)[1])] = True
        return hit


def load(src: Path, name: str, coast: Coast, keep=None):
    """Rækker nær kysten med geometri i UTM. keep = pyarrow-filter, der tages før geometrien læses."""
    tb = pq.read_table(src / f"{name}.parquet")
    if keep is not None:
        tb = tb.filter(keep)
    geoms = shapely.from_wkb(np.array(tb["geometry"].to_pylist(), dtype=object))
    b = shapely.bounds(geoms)
    x, y = TO_UTM.transform((b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2)
    ok = np.array([(int(a // 1000), int(b // 1000)) in coast.cells for a, b in zip(x, y)])
    return tb.drop(["geometry"]).filter(ok).to_pylist(), utm(geoms[ok])


def denied(rules, modes):
    """Adgang nægtet generelt og ikke udtrykkeligt tilladt for transportformen."""
    no = yes = False
    for r in rules or []:
        w = r.get("when") or {}
        mode = w.get("mode")
        if w.get("during"):
            continue
        special = w.get("recognized") or w.get("using")
        if r["access_type"] == "denied" and (not mode or set(mode) & modes) and not special:
            no = True
        if r["access_type"] in ("allowed", "designated") and mode and set(mode) & modes:
            yes = True
        if r["access_type"] == "allowed" and special:  # kun ærinde, kunder eller beboere
            no = True
    return no and not yes


def name_of(row):
    return (row.get("names") or {}).get("primary")


def compute(src: Path, data: Path):
    coast = Coast(data)
    n = len(coast.geom)
    f = pc.field
    roads, road_g = load(src, "segment", coast, f("subtype") == "road")
    land, land_g = load(src, "land", coast, f("class").isin(["beach", "sand", "shingle", "cliff", "wetland", "peninsula", "cape"]))
    use, use_g = load(src, "land_use", coast, f("class").isin(["industrial", "port", "harbour", "marina", "military", "danger_area", "range", "training_area", "barracks"]) | (f("subtype") == "military"))
    infra, infra_g = load(src, "infrastructure", coast, f("class").isin(["parking", "pier", "breakwater", "groyne"]))
    towns, town_g = load(src, "division", coast, f("country") == "DK")
    print("nær kysten:", len(roads), "veje,", len(infra), "anlæg", flush=True)
    pick = lambda rows, gs, cls: gs[np.array([r["class"] in cls for r in rows], bool)]  # noqa: E731
    military = np.array([r["subtype"] == "military" for r in use], bool)
    is_mil = coast.near(use_g[military], 0)
    kinds = {
        "strand": coast.near(pick(land, land_g, {"beach", "sand", "shingle"}), 40),
        "klint": coast.near(pick(land, land_g, {"cliff"}), 80),
        "eng/mose": coast.near(pick(land, land_g, {"wetland"}), 30),
        "mole/bro": coast.near(pick(infra, infra_g, {"pier", "breakwater", "groyne"}), 30),
    }
    closed = is_mil | coast.near(pick(use, use_g, {"marina"}), 30) | coast.near(pick(use, use_g, {"industrial", "port", "harbour"}), 30)

    # Gangnet: veje og stier, stranden selv, og korte spring mellem dem
    foot = np.array([r["class"] not in ("motorway", "trunk", "motorway_link") and not denied(r["access_restrictions"], {"foot"}) for r in roads], bool)
    car = foot & np.array([r["class"] in CAR and not denied(r["access_restrictions"], {"car", "motor_vehicle"}) for r in roads], bool)

    def chain(geoms, shift):
        g = shapely.segmentize(geoms, STEP)
        xy, idx = shapely.get_coordinates(g, return_index=True)
        return xy + [shift, 0], idx

    rxy, ridx = chain(road_g[foot], 0)
    cxy, cidx = chain(coast.geom, 0.03)  # holdes adskilt fra vejpunkter med samme koordinat
    _, node = np.unique(np.round(np.vstack([rxy, cxy]), 1) + np.r_[np.zeros(len(rxy)), np.full(len(cxy), 1e9)][:, None], axis=0, return_inverse=True)
    node = node.ravel()
    rn, cn = node[:len(rxy)], node[len(rxy):]
    total = node.max() + 1
    pos = np.zeros((total, 2))
    pos[rn], pos[cn] = rxy, cxy
    same = ridx[1:] == ridx[:-1]
    e = [np.column_stack([rn[:-1][same], rn[1:][same], np.hypot(*(rxy[1:] - rxy[:-1])[same].T)])]
    walkable = ~is_mil[cidx]
    same = (cidx[1:] == cidx[:-1]) & walkable[1:]
    e.append(np.column_stack([cn[:-1][same], cn[1:][same], BEACH_COST * np.hypot(*(cxy[1:] - cxy[:-1])[same].T)]))
    road_nodes = np.unique(rn)
    rtree = cKDTree(pos[road_nodes])
    shore = np.unique(cn[walkable])
    d, k = rtree.query(pos[shore], k=3, distance_upper_bound=LINK)
    ok = np.isfinite(d)
    e.append(np.column_stack([np.repeat(shore, 3)[ok.ravel()], road_nodes[k[ok]], 1.5 * d[ok] + 5]))
    e = np.vstack(e)
    e = e[np.lexsort((e[:, 2], e[:, 1], e[:, 0]))]
    first = np.r_[True, (e[1:, :2] != e[:-1, :2]).any(1)]  # korteste af dubletter
    e = e[first]
    graph = coo_matrix((np.maximum(e[:, 2], 0.1), (e[:, 0].astype(int), e[:, 1].astype(int))), shape=(total, total)).tocsr()

    parks = [g.centroid for r, g in zip(infra, infra_g) if r["class"] == "parking" and dict(r["source_tags"] or []).get("access") not in NO_PUBLIC]
    d, k = rtree.query(shapely.get_coordinates(parks))
    p_nodes = np.unique(road_nodes[k[d < 120]])
    car_nodes = np.unique(rn[car[foot][ridx]])

    def reach(sources):
        dist = dijkstra(graph, directed=False, indices=sources, min_only=True, limit=6000)
        out = np.full(n, np.inf)
        np.minimum.at(out, cidx, dist[cn])
        return out

    walk, road = reach(p_nodes), reach(car_nodes)

    # Udvælgelse
    d2 = np.array([p.get("d2", np.nan) for p in coast.props], float)
    hard = np.array([p.get("s") in (3, 4, 5) for p in coast.props], float)
    access = np.minimum(walk, road + 200)
    combo = rankdata(-np.minimum(access, 5000)) + rankdata(np.nan_to_num(d2)) + rankdata(hard)
    combo /= combo.max()
    zones = {z["properties"]["id"] for z in json.loads((data / "fredning.geojson").read_text(encoding="utf-8"))["features"]
             if z["properties"].get("t") == "hel" and not z["properties"].get("stang")}
    banned = np.array([any(z in zones for z in p.get("f", [])) for p in coast.props])
    eligible = ~closed & ~banned & (access <= MAX_WALK) & ((np.nan_to_num(d2) >= MIN_DEPTH) | kinds["mole/bro"])
    cand = np.where(eligible)[0]
    cand = cand[np.argsort((access - 300 * combo)[cand], kind="stable")]
    nb = cKDTree(coast.xy)
    taken = np.zeros(n, bool)
    chosen = []
    for i in cand:
        if not taken[i]:
            chosen.append(int(i))
            taken[nb.query_ball_point(coast.xy[i], SPACING)] = True

    # Navne: stednavn, ellers vej og by
    named = [(name_of(r), g, 1200) for r, g in zip(land, land_g) if r["class"] in ("beach", "peninsula", "cape", "cliff") and name_of(r)]
    named += [(name_of(r), g, 250) for r, g in zip(infra, infra_g) if r["class"] in ("pier", "breakwater") and name_of(r)]
    named = [x for x in named if not GENERIC.search(x[0]) and shapely.area(x[1]) < 3e6]  # ikke hele halvøer som Odsherred
    pairs = []
    ng = np.array([g for _, g, _ in named], dtype=object)
    tree = shapely.STRtree(ng)
    ci, gi = tree.query(coast.mid[chosen], predicate="dwithin", distance=1200)
    for c, g in zip(ci, gi):
        dist = coast.mid[chosen[c]].distance(ng[g])
        if dist <= named[g][2]:
            pairs.append((dist / named[g][2], c, named[g][0]))
    label, used = {}, defaultdict(list)
    for _, c, nm in sorted(pairs):
        xy = coast.xy[chosen[c]]
        if c in label or any(np.hypot(*(xy - o)) < 5000 for o in used[nm]):  # samme navn kun én gang på samme kyst
            continue
        label[c] = nm
        used[nm].append(xy)
    rnames = [i for i, r in enumerate(roads) if name_of(r)]
    rt, tt = shapely.STRtree(road_g[rnames]), shapely.STRtree(town_g)

    out = []
    for c, i in enumerate(chosen):
        m = coast.mid[i]
        town = name_of(towns[int(tt.nearest(m))])
        if c in label:
            nm, kind = label[c], "sted"
        else:
            r = rnames[int(rt.nearest(m))]
            nm, kind = (name_of(roads[r]) if name_of(roads[r]) == town else f"{name_of(roads[r])}, {town}", "vej") if m.distance(road_g[r]) < 500 else (f"Kysten ved {town}", "by")
        lon, lat = TO_WGS.transform(m.x, m.y)
        ks = [j for j in nb.query_ball_point(coast.xy[i], REACH) if access[j] <= access[i] + 1000 and not is_mil[j] and not banned[j]]
        out.append({"n": nm, "nk": kind, "by": town, "k": sorted(int(coast.props[j]["i"]) for j in ks),
                    "gp": int(walk[i]) if walk[i] <= MAX_WALK else None, "gv": int(road[i]) if np.isfinite(road[i]) else None,
                    "t": [t for t in kinds if kinds[t][i]], "src": "auto", "lon": round(lon, 5), "lat": round(lat, 5)})
    # Pladser på samme vej i samme by får et nummer, så de kan kendes fra hinanden i listen
    count = defaultdict(int)
    for o in sorted(out, key=lambda o: (-o["lat"], o["lon"])):
        count[o["n"]] += 1
        if count[o["n"]] > 1:
            o["n"] += f" ({count[o['n']]})"
    stats = {"coast": coast, "chosen": chosen, "access": access, "combo": combo, "eligible": eligible, "roads": roads, "road_g": road_g, "named": named}
    return out, stats


# ---------------------------------------------------------------- rettelser og skrivning
def meters(a, b):
    xa, ya = TO_UTM.transform(a["lon"], a["lat"])
    xb, yb = TO_UTM.transform(b["lon"], b["lat"])
    return float(np.hypot(xa - xb, ya - yb))


def nearest_k(places, coast: Coast):
    """Kobler pladser til kyststrækninger ud fra koordinater (rettelser, og når hentningen fejler)."""
    tree = cKDTree(coast.xy)
    for o in places:
        x, y = TO_UTM.transform(o["lon"], o["lat"])
        near = tree.query_ball_point([x, y], REACH) or [int(tree.query([x, y])[1])]
        o["k"] = sorted(int(coast.props[j]["i"]) for j in near)
    return places


def apply_overrides(places, path: Path, coast: Coast):
    rules = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for r in rules.get("skjul", []):
        places = [o for o in places if meters(o, r) > r["radius"]]
    for r in rules.get("ret", []):
        near = min(places, key=lambda o: meters(o, r))
        if meters(near, r) <= r["radius"]:
            near.update({k: v for k, v in r.items() if k in ("n", "note", "gp", "gv")}, src="kontrolleret")
        else:
            print("ADVARSEL: ingen plads at rette ved", r)
    new = [{"nk": "sted", "gp": None, "gv": None, "t": [], **r, "src": "kontrolleret"} for r in rules.get("tilfoej", [])]
    return places + nearest_k(new, coast)


def previous(path: Path):
    feats = json.loads(path.read_text(encoding="utf-8"))["features"]
    return [{**f["properties"], "lon": f["geometry"]["coordinates"][0], "lat": f["geometry"]["coordinates"][1]} for f in feats]


def main():
    ap = argparse.ArgumentParser()
    here = Path(__file__).resolve().parent
    ap.add_argument("--data", default=str(here.parent / "data"))
    ap.add_argument("--cache", default=str(Path.home() / ".cache" / "fiskekort"))
    ap.add_argument("--src", help="mappe med hentede parquet-filer (til test)")
    a = ap.parse_args()
    data, dest = Path(a.data), Path(a.data) / "pladser.geojson"
    coast = Coast(data)
    old = previous(dest) if dest.exists() else []
    release = None
    try:
        src, release = (Path(a.src), "lokal") if a.src else fetch(Path(a.cache))
        places = compute(src, data)[0]
        if len(places) < max(1000, 0.8 * len(old)):
            raise RuntimeError(f"kun {len(places)} pladser mod {len(old)} sidst")
    except Exception:  # noqa: BLE001
        print("ADVARSEL pladser (beholder de gamle):\n" + traceback.format_exc())
        if not old:
            return 1
        places, release = nearest_k([o for o in old if o["src"] == "auto"], coast), json.loads(dest.read_text(encoding="utf-8")).get("release")
    places = apply_overrides(places, here / "pladser_overrides.json", coast)
    keys = ("n", "nk", "k", "gp", "gv", "t", "note", "src")
    fc = {"type": "FeatureCollection", "release": release,
          "attribution": "© OpenStreetMap-bidragydere (ODbL) via Overture Maps",
          "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [o["lon"], o["lat"]]},
                        "properties": {k: o[k] for k in keys if k in o}} for o in sorted(places, key=lambda o: (o["lon"], o["lat"]))]}
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(fc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(dest)
    print(len(places), "pladser,", dest.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
