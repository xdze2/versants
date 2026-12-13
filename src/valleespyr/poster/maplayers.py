"""Map-style layers for the fractured map: car map for the junction land, hiking map for the leaves.

* **Land cover**: ESA WorldCover 2021 (10 m, public COG on S3), cropped to
  the bbox once and cached. Classes: 10 tree, 20 shrub, 30 grass, 40 crop,
  50 built-up, 60 bare/rock, 70 snow/ice, 80 water, 90 wetland, 100 moss.
* **Features** (OSM): places (town / village / hamlet), mountain huts, named
  lakes. Roads, paths and peaks come from :mod:`.leaves` / :mod:`.access`.
* **Textures** on a Lambert-93 grid: :func:`hiking_texture` (vegetation x
  relief + contours) and :func:`carmap_texture` (flat, built-up areas,
  forest and water only).
"""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
from rasterio.transform import Affine
from scipy import ndimage
from shapely.geometry import Point

from .access import _overpass
from .leaves import osm_id

logger = logging.getLogger(__name__)

_WC_URL = ("https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
           "ESA_WorldCover_10m_2021_v200_{tile}_Map.tif")
WC_CLASSES = (10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100)


def fetch_worldcover(bbox, cache_dir: Path = Path("data/raw/worldcover")) -> Path:
    """WorldCover crop of ``bbox`` (WGS84), mosaicked from the 3° tiles it
    touches, cached as a GeoTIFF."""
    import math

    import rasterio
    from rasterio.merge import merge

    w, s, e, n = bbox
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / f"wc_{w}_{s}_{e}_{n}.tif"
    if dest.exists():
        return dest
    # tiles named by their SW corner; a north / east edge exactly on a 3° line
    # stays in the tile below
    lats = range(3 * math.floor(s / 3), 3 * (math.ceil(n / 3) - 1) + 1, 3)
    lons = range(3 * math.floor(w / 3), 3 * (math.ceil(e / 3) - 1) + 1, 3)
    tiles = [f"{'N' if la >= 0 else 'S'}{abs(la):02d}{'E' if lo >= 0 else 'W'}{abs(lo):03d}"
             for la in lats for lo in lons]
    srcs = [rasterio.open("/vsicurl/" + _WC_URL.format(tile=t)) for t in tiles]
    try:
        arr, tr = merge(srcs, bounds=(w, s, e, n), nodata=0)
        prof = srcs[0].profile | {"width": arr.shape[2], "height": arr.shape[1], "transform": tr, "nodata": 0,
                                  "tiled": False, "count": 1}
        for k in ("blockxsize", "blockysize"):
            prof.pop(k, None)
    finally:
        for src in srcs:
            src.close()
    with rasterio.open(dest, "w", **prof) as dst:
        dst.write(arr[0], 1)
    logger.info("worldcover %s -> %s %s", tiles, dest, arr.shape[1:])
    return dest


def fetch_features(bbox, cache_dir: Path = Path("data/raw/osm")) -> dict[str, gpd.GeoDataFrame]:
    """Places, mountain huts and named lakes (as points) in ``bbox``."""
    w, s, e, n = (round(v, 4) for v in bbox)
    bb = f"{s},{w},{n},{e}"
    q = f"""[out:json][timeout:240];
(
  node["place"~"^(town|village|hamlet)$"]["name"]({bb});
  node["tourism"~"^(alpine_hut|wilderness_hut)$"]({bb});
  way["tourism"~"^(alpine_hut|wilderness_hut)$"]({bb});
  way["natural"="water"]["name"]({bb});
  relation["natural"="water"]["name"]({bb});
);
out tags center;"""
    payload = _overpass(q, cache_dir / f"features_{w}_{s}_{e}_{n}.json")
    places, huts, lakes = [], [], []
    for el in payload.get("elements", []):
        tags = el.get("tags", {})
        if "lon" in el:
            lon, lat = el["lon"], el["lat"]
        elif "center" in el:
            lon, lat = el["center"]["lon"], el["center"]["lat"]
        else:
            continue
        g = Point(lon, lat)
        name = tags.get("name")
        if "place" in tags:
            places.append({"osm": osm_id(el), "name": name, "kind": tags["place"], "geometry": g})
        elif "tourism" in tags:
            ele = tags.get("ele")
            huts.append({"osm": osm_id(el), "name": name, "kind": tags["tourism"], "ele": ele, "geometry": g})
        elif tags.get("natural") == "water":
            lakes.append({"osm": osm_id(el), "name": name, "geometry": g})
    huts = _dedupe(huts, tol_deg=0.002)  # a hut mapped both as a node and as a building
    mk = lambda r: gpd.GeoDataFrame(r, geometry="geometry", crs=4326)  # noqa: E731
    out = {"places": mk(places), "huts": mk(huts), "lakes": mk(lakes)}
    logger.info("features: %s", {k: len(v) for k, v in out.items()})
    return out


def _dedupe(rows: list[dict], tol_deg: float) -> list[dict]:
    """Drop a row with the same name (or no name) as a kept one within ``tol_deg``."""
    kept: list[dict] = []
    for r in sorted(rows, key=lambda r: r["name"] is None):  # named ones first
        g = r["geometry"]
        if any((r["name"] is None or k["name"] == r["name"]) and k["geometry"].distance(g) <= tol_deg
               for k in kept):
            continue
        kept.append(r)
    return kept


# -------------------------------------------------------------------- rasters


def _grid(bounds_km, px_km):
    w, s, e, n = bounds_km
    Wd = int(np.ceil((e - w) / px_km))
    Hd = int(np.ceil((n - s) / px_km))
    tr_m = Affine(px_km * 1000, 0, w * 1000, 0, -px_km * 1000, n * 1000)
    return (Hd, Wd), tr_m, Affine(px_km, 0, w, 0, -px_km, n)


def relief(dem_path: Path, bounds_km, px_km: float = 0.025, shade: bool = True):
    """DEM on the L93 grid and a soft relief shade in [0, 1] (``None`` without
    ``shade``). Returns (z, shade, affine_km)."""
    import rasterio
    from rasterio.warp import Resampling, reproject

    from ..render.hillshade import compose_relief, hillshade, slope, sun_vector
    from .style import StyleParams  # style imports this module

    shape, tr_m, tr_km = _grid(bounds_km, px_km)
    z = np.full(shape, np.nan, np.float32)
    with rasterio.open(dem_path) as src:
        reproject(rasterio.band(src, 1), z, dst_transform=tr_m, dst_crs="EPSG:2154",
                  resampling=Resampling.bilinear, dst_nodata=np.nan)
    rel = None
    if shade:  # raking light + zenithal light, no shadow passes
        d = px_km * 1000
        hs = hillshade(z, d, d, sun_vector(StyleParams.az, 40), shade_gain=1.2)
        sl = slope(z, d, d, shade_gain=1.2)
        rel = np.nan_to_num(compose_relief(hs, sl, zenith_weight=0.45), nan=1.0).astype(np.float32)
        del hs, sl
    hole = ~np.isfinite(z)
    if hole.all():
        raise ValueError("DEM does not cover the grid")
    if hole.any():  # outside the DEM: nearest height, not 0 m (no pile of contours at its edge)
        _, (ir, ic) = ndimage.distance_transform_edt(hole, return_indices=True)
        z = z[ir, ic]
    return z, rel, tr_km


def landcover(wc_path: Path, bounds_km, px_km: float = 0.025, smooth_px: float = 1.0) -> np.ndarray:
    """WorldCover classes on the L93 grid, de-speckled (per-class blur + argmax)."""
    import rasterio
    from rasterio.warp import Resampling, reproject

    shape, tr_m, _ = _grid(bounds_km, px_km)
    lc = np.zeros(shape, np.uint8)
    with rasterio.open(wc_path) as src:
        reproject(rasterio.band(src, 1), lc, dst_transform=tr_m, dst_crs="EPSG:2154",
                  resampling=Resampling.mode, dst_nodata=0)
    if smooth_px:
        score = np.stack([ndimage.gaussian_filter((lc == c).astype(np.float32), smooth_px) for c in WC_CLASSES])
        lc = np.array(WC_CLASSES, np.uint8)[score.argmax(0)]
    return lc


def _contours(rgb, z, contour_m, index_m):
    zs = ndimage.gaussian_filter(z, 1.5)
    for step, dark, alpha in ((contour_m, (0.55, 0.38, 0.22), 0.40), (index_m, (0.48, 0.30, 0.15), 0.70)):
        lv = np.floor(zs / step)
        edge = np.zeros(lv.shape, bool)
        edge[:, 1:] |= lv[:, 1:] != lv[:, :-1]
        edge[1:] |= lv[1:] != lv[:-1]
        rgb[edge] = (1 - alpha) * rgb[edge] + alpha * np.array(dark, np.float32)
    return rgb


# hiking map: vegetation, shaded
HIKE = {
    10: (0.70, 0.84, 0.60),  # forest
    20: (0.83, 0.90, 0.70),  # shrub / heath
    30: (0.94, 0.95, 0.84),  # grassland, pasture
    40: (0.96, 0.94, 0.82),  # crops
    50: (0.86, 0.80, 0.78),  # built-up
    60: (0.89, 0.87, 0.84),  # rock, scree
    70: (0.97, 0.98, 1.00),  # snow, ice
    80: (0.60, 0.79, 0.93),  # water
    90: (0.78, 0.90, 0.88),  # wetland
    95: (0.70, 0.84, 0.60),
    100: (0.90, 0.92, 0.84),  # moss / lichen
}
# car map: flat, only towns, forest, water
CAR = {c: (0.975, 0.965, 0.935) for c in WC_CLASSES} | {
    10: (0.90, 0.94, 0.85), 50: (0.95, 0.83, 0.79), 80: (0.68, 0.84, 0.95), 70: (0.99, 0.99, 1.0),
}


def _paint(lc, pal):
    lut = np.ones((256, 3), np.float32)
    for c, col in pal.items():
        lut[c] = col
    return lut[lc]


def hiking_texture(z, rel, lc, *, contour_m=100.0, index_m=500.0, rock_hatch=True):
    rgb = _paint(lc, HIKE)
    shade = (0.50 + 0.60 * rel[..., None]).astype(np.float32)
    rgb = np.clip(rgb * shade, 0, 1)
    water = lc == 80
    if rock_hatch:  # fine grey stipple on rock / scree
        rr, cc = np.indices(lc.shape)
        dots = ((rr % 4 == 0) & (cc % 4 == (rr // 4) % 2 * 2)) & (lc == 60)
        rgb[dots] = rgb[dots] * 0.80
    rgb = _contours(rgb, z, contour_m, index_m)
    rgb[water] = HIKE[80]  # lakes stay flat, no relief or contours
    return rgb


def carmap_texture(lc):
    return _paint(lc, CAR)
