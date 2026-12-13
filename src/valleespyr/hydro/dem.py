"""The Copernicus GLO-30 elevation model: download and hydrological conditioning.

1. :func:`fetch_dem_s3` assembles a GeoTIFF for a bbox from the public S3 tiles (no key), cached in
   ``data/raw/dem/``.
2. :func:`condition` fills pits and depressions, resolves flats and routes D8 flow direction and
   accumulation for the whole tile: what :mod:`valleespyr.poster.leaves` cuts the catchments from.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import requests

# pysheds 0.5 (latest release) still calls np.in1d, removed in NumPy 2.0. It is
# an exact alias of np.isin for the 1-D flow-direction arrays it is used on.
# Restore it before importing pysheds anywhere below.
if not hasattr(np, "in1d"):
    np.in1d = np.isin  # type: ignore[attr-defined]

logger = logging.getLogger(__name__)


_S3_TILE_URL = (
    "https://copernicus-dem-30m.s3.amazonaws.com/"
    "Copernicus_DSM_COG_10_{ns}{lat:02d}_00_{ew}{lon:03d}_00_DEM/"
    "Copernicus_DSM_COG_10_{ns}{lat:02d}_00_{ew}{lon:03d}_00_DEM.tif"
)


def _s3_tile_grid(bbox: tuple[float, float, float, float]) -> list[tuple[int, int]]:
    """Every ``(lat, lon)`` 1x1 degree grid cell (SW corner, WGS84) overlapping ``bbox``.

    The Copernicus DEM S3 layout tiles the globe on integer-degree boundaries,
    each file named after its bottom-left corner — e.g. the cell
    ``[0, 42) x [42, 43)`` is ``lat=42, lon=0``. ``bbox`` is
    ``(west, south, east, north)``.
    """
    import math

    west, south, east, north = bbox
    lats = range(math.floor(south), math.ceil(north))
    lons = range(math.floor(west), math.ceil(east))
    return [(lat, lon) for lat in lats for lon in lons]


def _s3_tile_url(lat: int, lon: int) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return _S3_TILE_URL.format(ns=ns, lat=abs(lat), ew=ew, lon=abs(lon))


def _fetch_s3_tile(lat: int, lon: int, dem_dir: Path) -> Path:
    """Download one 1x1 degree Copernicus DEM tile from S3, cached by its cell."""
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    dest = dem_dir / f"COP30_S3_{ns}{abs(lat):02d}_{ew}{abs(lon):03d}.tif"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        logger.info("cached %s (%.1f MB)", dest, dest.stat().st_size / 1e6)
        return dest

    url = _s3_tile_url(lat, lon)
    logger.info("fetching S3 tile %s -> %s", url, dest)
    with requests.get(url, stream=True, timeout=120) as resp:
        try:
            resp.raise_for_status()
        except requests.exceptions.HTTPError as exc:
            body = resp.text[:500]
            raise requests.exceptions.HTTPError(
                f"{exc} (tile {ns}{abs(lat):02d}/{ew}{abs(lon):03d} not published "
                f"in GLO-30's public S3 subset?) — response body: {body}",
                response=resp,
            ) from exc
        tmp = dest.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
        tmp.replace(dest)
    logger.info("wrote %s (%.1f MB)", dest, dest.stat().st_size / 1e6)
    return dest


def fetch_dem_s3(
    bbox: tuple[float, float, float, float],
    dest: Path | None = None,
    *,
    dem_dir: Path | None = None,
) -> Path:
    """Assemble a DEM GeoTIFF for ``bbox`` from public Copernicus S3 tiles.

    ``bbox`` is ``(west, south, east, north)`` in WGS84. Downloads (and caches
    under ``dem_dir``, default ``data/raw/dem``) every 1x1 degree S3 tile
    overlapping ``bbox``, and — when more than one is needed — mosaics them
    with :func:`rasterio.merge.merge` into a single GeoTIFF cropped to
    ``bbox``, cached at ``dest`` (default:
    ``data/raw/dem/COP30_S3_<west>_<south>_<east>_<north>.tif``, coordinates
    rounded to 4 decimals).
    """
    from rasterio.merge import merge
    from rasterio.windows import from_bounds

    dem_dir = Path(dem_dir) if dem_dir else Path("data/raw/dem")
    if dest is None:
        west, south, east, north = bbox
        name = (
            f"COP30_S3_{round(west, 4)}_{round(south, 4)}_"
            f"{round(east, 4)}_{round(north, 4)}.tif"
        )
        dest = dem_dir / name
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists() and dest.stat().st_size > 0:
        logger.info("cached %s (%.1f MB)", dest, dest.stat().st_size / 1e6)
        return dest

    cells = _s3_tile_grid(bbox)
    if not cells:
        raise RuntimeError(f"[fetch_dem_s3] empty tile grid for bbox {bbox!r}")
    tiles = [_fetch_s3_tile(lat, lon, dem_dir) for lat, lon in cells]

    if len(tiles) == 1:
        src_path = tiles[0]
        with rasterio.open(src_path) as src:
            window = from_bounds(*bbox, transform=src.transform)
            data = src.read(1, window=window)
            transform = src.window_transform(window)
            profile = src.profile
    else:
        srcs = [rasterio.open(t) for t in tiles]
        try:
            mosaic, transform = merge(srcs, bounds=bbox)
        finally:
            for s in srcs:
                s.close()
        data = mosaic[0]
        profile = rasterio.open(tiles[0]).profile

    profile.update(height=data.shape[0], width=data.shape[1], transform=transform, count=1)
    tmp = dest.with_suffix(".tmp")
    with rasterio.open(tmp, "w", **profile) as out:
        out.write(data, 1)
    tmp.replace(dest)
    logger.info(
        "assembled %s from %d S3 tile(s) (%.1f MB)",
        dest,
        len(tiles),
        dest.stat().st_size / 1e6,
    )
    return dest


@dataclass
class ConditionedGrid:
    """A DEM tile after pit-fill / depression-fill / resolve-flats / flow routing: the pysheds
    ``Grid`` (carries the affine transform), its D8 flow direction and accumulation rasters, the
    tile's CRS, and ``depression_fill_frac`` (the fraction of cells raised by depression filling)."""

    grid: Any
    fdir: Any
    acc: Any
    crs: Any
    depression_fill_frac: float


def condition(tif: Path) -> ConditionedGrid:
    """Condition a DEM tile and route D8 flow.

    ``tif`` is a DEM GeoTIFF (as written by :func:`fetch_dem_s3`). Fills pits,
    fills depressions, resolves flats, then computes flow direction and flow
    accumulation for the whole tile. Logs the tile shape, cell size, elevation
    range, and warns when depression filling alters more than 5% of the tile
    (a sign the fill may be swallowing a real glacial cirque/tarn).
    """
    from pysheds.grid import Grid

    grid = Grid.from_raster(str(tif))
    dem = grid.read_raster(str(tif))
    logger.info(
        "dem shape %s, cell ~%.0f m, z %.0f-%.0f m",
        dem.shape,
        grid.affine.a * 111320,
        float(np.nanmin(dem)),
        float(np.nanmax(dem)),
    )

    # 1. condition ------------------------------------------------------------
    pit_filled = grid.fill_pits(dem)
    flooded = grid.fill_depressions(pit_filled)
    inflated = grid.resolve_flats(flooded)

    altered = int(np.sum(np.asarray(flooded) - np.asarray(dem) > 0.5))
    frac = altered / dem.size
    logger.info(
        "conditioning raised %d cells >0.5 m by depression fill (%.2f%% of tile)",
        altered,
        frac * 100,
    )
    if frac > 0.05:
        logger.warning(
            ">5%% of tile altered by depression fill - check glacial cirques, "
            "the fill may be swallowing real tarns"
        )

    # 2. flow direction + accumulation -------------------------------------
    fdir = grid.flowdir(inflated)
    acc = grid.accumulation(fdir)
    logger.info("D8 flow routing; max accumulation %d cells", int(np.asarray(acc).max()))

    with rasterio.open(tif) as src:
        crs = src.crs

    return ConditionedGrid(
        grid=grid, fdir=fdir, acc=acc, crs=crs, depression_fill_frac=frac
    )
