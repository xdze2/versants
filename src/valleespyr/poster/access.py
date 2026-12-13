"""OSM inputs over Overpass, cached in ``data/raw/osm/``: footpaths graded by ``sac_scale``,
named cols, the national border, and named peaks."""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString, Point

from .leaves import osm_id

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
        paths.append({"osm": osm_id(el), "highway": hw, "sac": sac, "name": tags.get("name"),
                      "geometry": LineString(pts)})
    mk = lambda recs: gpd.GeoDataFrame(recs, geometry="geometry", crs=4326)  # noqa: E731
    out = {"paths": mk(paths), "cols": mk(cols), "border": mk(border)}
    logger.info("access: %d paths, %d cols, %d border ways", len(paths), len(cols), len(border))
    return out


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

