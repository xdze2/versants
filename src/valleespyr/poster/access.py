"""Walking access between leaves: which ridges you can cross on foot, and how hard.

For every pair of leaves that share a ridge (their real polygons touch), look
for an OSM footpath crossing that shared ridge; its ``sac_scale`` (T1..T6)
grades the crossing. A named ``saddle`` / ``mountain_pass`` node near the
crossing names it. The same is done for ridges on the catchment's outer edge
(crossings *out* of the basin, e.g. into Spain), recorded as ``exits``.

The grade drives the poster layout: :data:`GAP_KM` maps each crossing class to
the target gap the spread solver keeps between the two valleys.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
from shapely.geometry import LineString, Point

from .leaves import LeafTree, osm_id
from .spread import _km

logger = logging.getLogger(__name__)

Bbox = tuple[float, float, float, float]

_SAC = {
    "hiking": 1,
    "mountain_hiking": 2,
    "demanding_mountain_hiking": 3,
    "alpine_hiking": 4,
    "demanding_alpine_hiking": 5,
    "difficult_alpine_hiking": 6,
}

# crossing class -> target gap between the two valleys (km)
GAP_KM = {"easy": 0.3, "hard": 1.0, "col": 2.0, "none": 3.0}


def _overpass(query: str, cache: Path) -> dict:
    if cache.exists() and cache.stat().st_size > 0:
        return json.loads(cache.read_text())
    req = urllib.request.Request(
        "https://overpass-api.de/api/interpreter",
        data=urllib.parse.urlencode({"data": query}).encode(),
        headers={"User-Agent": "valleespyr/0.1"},
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                payload = json.loads(resp.read())
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(payload))
            return payload
        except Exception as exc:  # noqa: BLE001 - Overpass is flaky
            logger.warning("overpass attempt %d failed: %s", attempt + 1, exc)
            time.sleep(15 * (attempt + 1))
    raise RuntimeError("Overpass query failed")


def fetch_access(bbox: Bbox, cache_dir: Path = Path("data/raw/osm")) -> dict[str, gpd.GeoDataFrame]:
    """Footpaths (with T-grade), cols, and the national border in ``bbox``."""
    w, s, e, n = (round(v, 4) for v in bbox)
    bb = f"{s},{w},{n},{e}"
    q = f"""[out:json][timeout:240];
(
  way["highway"~"^(path|footway|track|bridleway|steps)$"]({bb});
  node["natural"="saddle"]({bb});
  node["mountain_pass"="yes"]({bb});
  way["boundary"="administrative"]["admin_level"="2"]({bb});
);
out tags geom;"""
    payload = _overpass(q, cache_dir / f"access_{w}_{s}_{e}_{n}.json")
    paths, cols, border = [], [], []
    for el in payload.get("elements", []):
        tags = el.get("tags", {})
        if el["type"] == "node":
            ele = tags.get("ele")
            try:
                ele = float(str(ele).replace(",", ".").split()[0]) if ele else None
            except ValueError:
                ele = None
            cols.append({"osm": osm_id(el), "name": tags.get("name"), "ele": ele,
                         "geometry": Point(el["lon"], el["lat"])})
            continue
        pts = [(p["lon"], p["lat"]) for p in el.get("geometry", [])]
        if len(pts) < 2:
            continue
        if tags.get("boundary") == "administrative":
            border.append({"osm": osm_id(el), "geometry": LineString(pts)})
            continue
        hw = tags.get("highway")
        sac = _SAC.get(tags.get("sac_scale", ""))
        if sac is None:  # ungraded: a track/footway is easy, a mountain path ~T2
            sac = 1 if hw in ("track", "footway", "bridleway") else 2
        paths.append({"osm": osm_id(el), "highway": hw, "sac": sac, "name": tags.get("name"), "geometry": LineString(pts)})
    mk = lambda recs: gpd.GeoDataFrame(recs, geometry="geometry", crs=4326)  # noqa: E731
    out = {"paths": mk(paths), "cols": mk(cols), "border": mk(border)}
    logger.info("access: %d paths, %d cols, %d border ways", len(paths), len(cols), len(border))
    return out


@dataclass
class Crossing:
    a: str  # leaf key
    b: str | None  # leaf key, or None for an exit out of the catchment
    kind: str  # easy | hard | col | none
    sac: int | None
    point: tuple[float, float] | None  # km, Lambert-93 (real map)
    col_name: str | None = None
    col_ele: float | None = None
    abroad: bool = False  # exit crossing the national border
    col_point: tuple[float, float] | None = None  # km, the col node itself


def _classify(sac: int | None, has_col: bool) -> str:
    if sac is not None:
        return "easy" if sac <= 2 else "hard"
    return "col" if has_col else "none"


def find_crossings(tree: LeafTree, access: dict, *, ridge_km: float = 0.15, look_km: float = 0.4) -> list[Crossing]:
    """Crossings between touching leaves, plus exits out of the catchment."""
    keys = [f"L{lf.id}" for lf in tree.leaves]
    polys = {f"L{lf.id}": _km(lf.polygon) for lf in tree.leaves}
    paths = access["paths"].copy()
    paths["geometry"] = [_km(g) for g in paths.geometry]
    cols = access["cols"].copy()
    cols["geometry"] = [_km(g) for g in cols.geometry]
    border = shapely.union_all([_km(g) for g in access["border"].geometry]) if len(access["border"]) else None
    p_idx = shapely.STRtree(list(paths.geometry))
    c_idx = shapely.STRtree(list(cols.geometry))

    def best_on(strip, side_a, side_b) -> tuple[int | None, tuple | None]:
        """Easiest path crossing ``strip`` from side_a into side_b."""
        best, where = None, None
        for i in p_idx.query(strip, predicate="intersects"):
            g = paths.geometry.iloc[i]
            local = g.intersection(strip.buffer(look_km))
            if local.is_empty or not (local.intersects(side_a) and local.intersects(side_b)):
                continue
            sac = int(paths["sac"].iloc[i])
            if best is None or sac < best:
                c = g.intersection(strip)
                best, where = sac, (c.centroid.x, c.centroid.y) if not c.is_empty else None
        return best, where

    def col_near(strip, at) -> tuple[str | None, float | None, tuple | None]:
        cands = [(cols.geometry.iloc[i], i) for i in c_idx.query(strip.buffer(0.3), predicate="intersects")]
        if not cands:
            return None, None, None
        ref = Point(at) if at else strip.centroid
        def nm(i):
            v = cols["name"].iloc[i]
            return v if isinstance(v, str) and v.strip() else None

        named = [c for c in cands if nm(c[1])] or cands
        g, i = min(named, key=lambda c: c[0].distance(ref))
        ele = cols["ele"].iloc[i]
        return nm(i), (None if ele is None or np.isnan(ele) else float(ele)), (g.x, g.y)

    out: list[Crossing] = []
    fat = {k: polys[k].buffer(ridge_km) for k in keys}
    f_idx = shapely.STRtree([fat[k] for k in keys])
    for i, j in zip(*f_idx.query([fat[k] for k in keys], predicate="intersects")):
        if i >= j:
            continue
        a, b = keys[i], keys[j]
        strip = fat[a].intersection(fat[b])
        if strip.area < 0.05:  # touching at a corner only
            continue
        sac, at = best_on(strip, polys[a], polys[b])
        name, ele, cat = col_near(strip, at)
        at = at or cat or (strip.centroid.x, strip.centroid.y)
        out.append(Crossing(a, b, _classify(sac, name is not None or cat is not None), sac, at, name, ele,
                            col_point=cat if name else None))

    # exits: the leaf's share of the catchment's outer ridge
    outer = _km(tree.catchment).exterior.buffer(ridge_km)
    inside = _km(tree.catchment)
    for a in keys:
        strip = outer.intersection(fat[a])
        if strip.area < 0.05:
            continue
        sac, at = best_on(strip, polys[a], outer.difference(inside.buffer(-0.01)))
        if sac is None:
            continue
        name, ele, cat = col_near(strip, at)
        if name is None:  # an unnamed way out is noise on the poster
            continue
        abroad = border is not None and Point(at).distance(border) < 0.5
        out.append(Crossing(a, None, _classify(sac, True), sac, at, name, ele, abroad, col_point=cat))
    logger.info(
        "crossings: %s",
        {k: sum(1 for c in out if c.kind == k and c.b) for k in GAP_KM}
        | {"exits": sum(1 for c in out if c.b is None)},
    )
    return out


# ------------------------------------------------------------------------ summits


@dataclass
class Summit:
    name: str
    ele: float
    point: tuple[float, float]  # km, Lambert-93 (real map)
    leaves: list[str]  # leaves whose ridge carries it (1 = outer/side ridge)


def fetch_peaks(bbox: Bbox, cache_dir: Path = Path("data/raw/osm")) -> gpd.GeoDataFrame:
    w, s, e, n = (round(v, 4) for v in bbox)
    q = f'[out:json][timeout:120];node["natural"="peak"]({s},{w},{n},{e});out;'
    payload = _overpass(q, cache_dir / f"peaks_{w}_{s}_{e}_{n}.json")
    recs = []
    for el in payload.get("elements", []):
        tags = el.get("tags", {})
        try:
            ele = float(str(tags.get("ele", "")).replace(",", ".").split()[0])
        except (ValueError, IndexError):
            continue
        if tags.get("name"):
            recs.append({"osm": osm_id(el), "name": tags["name"], "ele": ele,
                         "geometry": Point(el["lon"], el["lat"])})
    return gpd.GeoDataFrame(recs, geometry="geometry", crs=4326)


def find_summits(tree: LeafTree, peaks: gpd.GeoDataFrame, *, on_ridge_km: float = 0.25,
                 per_leaf: int = 2) -> list[Summit]:
    """Named summits on the leaves' ridges: for each leaf its ``per_leaf`` highest
    summits within ``on_ridge_km`` of its outline; a summit shared by several
    leaves' ridges is kept once, listing all of them."""
    polys = {f"L{lf.id}": _km(lf.polygon) for lf in tree.leaves}
    rings = {k: p.exterior for k, p in polys.items()}
    pts = [(r.name, r.ele, _km(r.geometry)) for r in peaks.itertuples()]
    touching: dict[int, list[str]] = {}
    for i, (_n, _e, g) in enumerate(pts):
        ks = [k for k, ring in rings.items() if ring.distance(g) < on_ridge_km]
        if ks:
            touching[i] = ks
    keep: set[int] = set()
    for k in polys:
        mine = sorted((i for i, ks in touching.items() if k in ks), key=lambda i: -pts[i][1])
        keep.update(mine[:per_leaf])
    return [Summit(pts[i][0], pts[i][1], (pts[i][2].x, pts[i][2].y), touching[i]) for i in sorted(keep)]
