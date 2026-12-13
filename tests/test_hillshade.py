"""Analytic checks for the hillshade, slope and their blend."""

from __future__ import annotations

import numpy as np

from valleespyr.render.hillshade import compose_relief, hillshade, slope, sun_vector


def test_sun_vector_bearings():
    # from due north, 0 deg altitude -> +y, on the horizon
    v = sun_vector(0.0, 0.0)
    assert np.allclose(v, [0.0, 1.0, 0.0], atol=1e-9)
    # from due east -> +x
    v = sun_vector(90.0, 0.0)
    assert np.allclose(v, [1.0, 0.0, 0.0], atol=1e-9)
    # straight overhead -> +z
    v = sun_vector(123.0, 90.0)
    assert np.allclose(v, [0.0, 0.0, 1.0], atol=1e-9)


def test_flat_dem_uniform_hillshade():
    dem = np.zeros((40, 50))
    sun = sun_vector(135.0, 30.0)
    hs = hillshade(dem, dx=30.0, dy=30.0, sun=sun)
    # flat ground: normal is +z, so shade == sin(altitude)
    assert np.allclose(hs, np.sin(np.radians(30.0)), atol=1e-9)
    assert np.allclose(slope(dem, 30.0, 30.0), 0.0, atol=1e-12)  # flat -> slope 0


def test_slope_is_directionless_and_zero_to_one():
    # a slope tilted the same amount up the east and up the north: slope must be
    # identical for both, since it ignores aspect.
    n = 30
    east = np.tile(np.arange(n) * 10.0, (n, 1))
    north = east.T
    se = slope(east, 20.0, 20.0)
    sn = slope(north, 20.0, 20.0)
    assert np.allclose(se[2:-2, 2:-2].mean(), sn[2:-2, 2:-2].mean(), rtol=1e-6)
    assert 0.0 <= np.nanmin(se) and np.nanmax(se) <= 1.0
    # a 10 m rise per 20 m cell -> arctan(0.5) / (pi/2)
    expect = np.arctan(0.5) / (np.pi / 2)
    assert np.isclose(se[n // 2, n // 2], expect, rtol=1e-6)


def test_shade_gain_steepens_shading_only():
    rows, cols = 20, 20
    dem = np.tile(np.arange(cols) * 4.0, (rows, 1))
    sun = sun_vector(90.0, 40.0)  # from the east -> east-up slope faces away

    faithful = hillshade(dem, 15.0, 15.0, sun, shade_gain=1.0)
    steep = hillshade(dem, 15.0, 15.0, sun, shade_gain=2.0)
    assert steep.mean() < faithful.mean()
    # slope field also steepens
    assert slope(dem, 15.0, 15.0, shade_gain=2.0).mean() > slope(
        dem, 15.0, 15.0, shade_gain=1.0
    ).mean()


def test_compose_relief_two_lights():
    # a steep uniform slope dropping to the east; sun raking from the west so
    # the east-facing slope is the anti-sun side and the hillshade there ~0.
    rows, cols = 24, 24
    dem = np.tile((cols - np.arange(cols)) * 30.0, (rows, 1))
    sun = sun_vector(270.0, 22.0)
    hs, sl = hillshade(dem, 20.0, 20.0, sun), slope(dem, 20.0, 20.0)
    interior = (slice(2, -2), slice(2, -2))

    single = compose_relief(hs, sl, zenith_weight=0.0)
    two = compose_relief(hs, sl, zenith_weight=0.5)

    # w=0 is the hillshade untouched
    assert np.array_equal(single, hs)
    # the raking-only shade is near black here; the zenithal blend lifts it well
    # off the floor (steep, so 1-slope is modest) without whiting it out
    assert np.nanmean(single[interior]) < 0.15
    assert np.nanmean(two[interior]) > np.nanmean(single[interior]) + 0.1
    assert np.nanmean(two[interior]) < 0.9

    # flat ground: slope 0, hillshade = sin(alt); blend is the plain average
    flat = np.zeros((10, 10))
    hf, slf = hillshade(flat, 20.0, 20.0, sun), slope(flat, 20.0, 20.0)
    b = compose_relief(hf, slf, zenith_weight=0.5)
    assert np.allclose(b, 0.5 * np.sin(np.radians(22.0)) + 0.5 * 1.0, atol=1e-9)


def test_nan_outside_is_preserved():
    dem = np.full((20, 20), 100.0)
    dem[:5, :] = np.nan
    sun = sun_vector(135.0, 40.0)
    hs = hillshade(dem, 30.0, 30.0, sun)
    assert np.isnan(hs[:5, :]).all()
    assert np.isfinite(hs[5:, :]).all()
    assert np.isnan(slope(dem, 30.0, 30.0)[:5, :]).all()
