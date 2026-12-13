"""Tests for :mod:`valleespyr.hydro.dem`: the Copernicus S3 tile grid, URLs and mosaic cache."""

from __future__ import annotations

from pathlib import Path

import pytest

rasterio = pytest.importorskip("rasterio")


def test_s3_tile_grid_single_cell():
    from valleespyr.hydro.dem import _s3_tile_grid

    assert _s3_tile_grid((0.30, 42.75, 0.35, 42.78)) == [(42, 0)]


def test_s3_tile_grid_spans_a_degree_boundary():
    from valleespyr.hydro.dem import _s3_tile_grid

    cells = _s3_tile_grid((0.30, 42.95, 0.35, 43.05))
    assert set(cells) == {(42, 0), (43, 0)}


def test_s3_tile_url_handles_negative_lat_lon():
    from valleespyr.hydro.dem import _s3_tile_url

    assert _s3_tile_url(42, 0) == (
        "https://copernicus-dem-30m.s3.amazonaws.com/"
        "Copernicus_DSM_COG_10_N42_00_E000_00_DEM/"
        "Copernicus_DSM_COG_10_N42_00_E000_00_DEM.tif"
    )
    assert _s3_tile_url(-1, -2) == (
        "https://copernicus-dem-30m.s3.amazonaws.com/"
        "Copernicus_DSM_COG_10_S01_00_W002_00_DEM/"
        "Copernicus_DSM_COG_10_S01_00_W002_00_DEM.tif"
    )


def _write_fake_tile(path: Path, *, west: float, south: float, size: int = 40) -> None:
    """A tiny 1x1 degree fake DEM tile — plausible elevations, real georeferencing."""
    import numpy as np
    from rasterio.transform import from_origin

    data = (np.random.default_rng(0).random((size, size)) * 1000 + 500).astype("float32")
    transform = from_origin(west, south + 1, 1.0 / size, 1.0 / size)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=size,
        width=size,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
    ) as dst:
        dst.write(data, 1)


def test_fetch_dem_s3_caches_and_mosaics_across_a_tile_boundary(monkeypatch, tmp_path):
    """A bbox spanning two S3 grid cells must mosaic both into one cropped
    GeoTIFF, and a repeat call for the same bbox must be served from cache
    without any further download."""
    from valleespyr.hydro import dem as dem_mod

    fetch_calls: list[tuple[int, int]] = []

    def fake_fetch_s3_tile(lat, lon, dem_dir):
        fetch_calls.append((lat, lon))
        path = dem_dir / f"COP30_S3_N{lat:02d}_E{lon:03d}.tif"
        if not path.exists():
            _write_fake_tile(path, west=float(lon), south=float(lat))
        return path

    monkeypatch.setattr(dem_mod, "_fetch_s3_tile", fake_fetch_s3_tile)

    bbox = (0.3, 42.9, 0.4, 43.1)  # spans lat cells 42 and 43
    tif = dem_mod.fetch_dem_s3(bbox, dem_dir=tmp_path)

    assert tif.exists()
    assert sorted(fetch_calls) == [(42, 0), (43, 0)]
    with rasterio.open(tif) as src:
        assert src.crs.to_string() == "EPSG:4326"
        b = src.bounds
        assert b.left == pytest.approx(bbox[0], abs=0.02)
        assert b.right == pytest.approx(bbox[2], abs=0.02)

    # second call: same dest already cached -> no new tile fetches
    fetch_calls.clear()
    tif2 = dem_mod.fetch_dem_s3(bbox, dem_dir=tmp_path)
    assert tif2 == tif
    assert fetch_calls == []
