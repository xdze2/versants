"""Sun-lit relief for a heightmap. Pure numpy.

* :func:`hillshade`: ``max(0, n · L)``, how directly a face catches the raking light.
* :func:`slope`: steepness alone, ``arctan(‖∇z‖) / (π/2)`` in ``[0, 1]``, no direction.
* :func:`compose_relief`: IGN's "deux soleils" blend of the two (one raking light + one zenithal).

Conventions:

* the DEM is ``(rows, cols)``, **row 0 = north**, column 0 = west, cell size in metres;
* sun azimuth is a compass bearing in degrees — 0 = from the north, 90 = from
  the east, measured clockwise seen from above;
* sun altitude is degrees above the horizon.
"""

from __future__ import annotations

import numpy as np

__all__ = ["sun_vector", "hillshade", "slope", "compose_relief"]


def sun_vector(azimuth_deg: float, altitude_deg: float) -> np.ndarray:
    """Unit vector pointing *toward* the sun, in a Z-up world.

    ``x`` runs west→east (column direction), ``y`` runs south→north (opposite
    the DEM's row direction), ``z`` is up. Azimuth is a compass bearing.
    """
    az = np.radians(azimuth_deg)
    alt = np.radians(altitude_deg)
    ca = np.cos(alt)
    return np.array([np.sin(az) * ca, np.cos(az) * ca, np.sin(alt)], dtype=float)


def hillshade(
    dem: np.ndarray,
    dx: float,
    dy: float,
    sun: np.ndarray,
    *,
    shade_gain: float = 1.0,
) -> np.ndarray:
    """Directional Lambert shading of ``dem``: ``max(0, n · L)`` in ``[0, 1]``.

    ``dx`` / ``dy`` are the cell size in metres (east and north). ``shade_gain``
    multiplies the horizontal gradient before the normal is formed — a purely
    cartographic slope exaggeration for legibility (Swiss-style maps often shade
    as if slopes were ~1.3–1.5× steeper). It is **not** a vertical exaggeration
    of the terrain; leave it at 1.0 for
    a physically faithful shade.

    This is the raking light *only* — no zenithal component. For IGN's "deux
    soleils" estompage, blend this with :func:`slope` via :func:`compose_relief`.

    Returns a ``[0, 1]`` float array, NaN where ``dem`` is NaN. The surface
    normal is ``(-dz/dx, -dz/dy, 1)`` normalised; ``dz/dy`` uses the north-up
    sign (row 0 is north, so ``d/drow`` is ``-d/dnorth``).
    """
    z = dem.astype("float64")
    # np.gradient over a NaN-padded array spreads NaN one cell into the interior;
    # fill holes with a local mean first so the shading stays defined to the rim.
    filled = _fill_nan(z)
    return _hillshade_prefilled(filled, dx, dy, sun, np.isfinite(dem), shade_gain)


def _hillshade_prefilled(
    filled: np.ndarray,
    dx: float,
    dy: float,
    sun: np.ndarray,
    valid: np.ndarray,
    shade_gain: float = 1.0,
) -> np.ndarray:
    """``hillshade`` core, given the already-NaN-filled DEM."""
    nx, ny, nz = _surface_normal(filled, dx, dy, shade_gain)
    ndl = np.clip(nx * sun[0] + ny * sun[1] + nz * sun[2], 0.0, 1.0)
    return np.where(valid, ndl, np.nan)


def slope(
    dem: np.ndarray,
    dx: float,
    dy: float,
    *,
    shade_gain: float = 1.0,
) -> np.ndarray:
    """Steepness of ``dem`` as ``arctan(‖∇z‖) / (π/2)`` in ``[0, 1]``.

    Direction-free: 0 on level ground, → 1 approaching vertical. This is the
    ingredient for a zenithal light (``1 - slope`` = a straight-down "sun":
    bright flat, dark steep, aspect ignored) or a plain slope tint. ``shade_gain``
    steepens it the same way it steepens the hillshade. NaN where ``dem`` is NaN.
    """
    filled = _fill_nan(dem.astype("float64"))
    return _slope_prefilled(filled, dx, dy, np.isfinite(dem), shade_gain)


def _slope_prefilled(
    filled: np.ndarray,
    dx: float,
    dy: float,
    valid: np.ndarray,
    shade_gain: float = 1.0,
) -> np.ndarray:
    gr, gc = np.gradient(filled)
    grad = np.hypot(shade_gain * gc / dx, shade_gain * gr / dy)
    s = np.arctan(grad) / (np.pi / 2.0)
    return np.where(valid, np.clip(s, 0.0, 1.0), np.nan)


def _surface_normal(
    filled: np.ndarray, dx: float, dy: float, shade_gain: float = 1.0
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Unit surface normal components ``(nx, ny, nz)`` for a NaN-free grid.

    ``nz > 0`` everywhere. ``shade_gain`` steepens the apparent slope (shading
    only).
    """
    gr, gc = np.gradient(filled)
    dz_dx = shade_gain * gc / dx          # east
    dz_dy = shade_gain * -gr / dy         # north (row increases southward)
    nx, ny, nz = -dz_dx, -dz_dy, np.ones_like(filled)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz)
    return nx / norm, ny / norm, nz / norm


def compose_relief(
    hillshade_arr: np.ndarray,
    slope_arr: np.ndarray,
    *,
    zenith_weight: float = 0.0,
) -> np.ndarray:
    """Blend a raking hillshade with a zenithal light — IGN's "deux soleils".

    ``(1 - w) * hillshade + w * (1 - slope)``. The zenithal term ``1 - slope``
    is a straight-down light: bright on the flats, dark on the steeps, aspect
    ignored. Mixing it in keeps slopes facing away from the raking light from
    collapsing to solid black. ``w = 0`` returns the hillshade untouched;
    ``w ≈ 0.5`` is the usual estompage. NaN is preserved.
    """
    w = float(np.clip(zenith_weight, 0.0, 1.0))
    if w == 0.0:
        return hillshade_arr
    out = (1.0 - w) * hillshade_arr + w * (1.0 - slope_arr)
    return np.clip(out, 0.0, 1.0)


def _fill_nan(z: np.ndarray) -> np.ndarray:
    """Replace NaN with an iteratively grown neighbour mean; keeps gradients sane.

    Good enough for shading a thin apron around the divide — a few dilation
    passes, then anything still unset drops to the global min.
    """
    out = z.copy()
    nan = ~np.isfinite(out)
    if not nan.any():
        return out
    for _ in range(8):
        if not nan.any():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros_like(out)
        for sr, sc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            shifted = np.roll(out, (sr, sc), axis=(0, 1))
            good = np.roll(~nan, (sr, sc), axis=(0, 1))
            acc += np.where(good, shifted, 0.0)
            cnt += good
        fillable = nan & (cnt > 0)
        out[fillable] = acc[fillable] / cnt[fillable]
        nan = ~np.isfinite(out)
    out[~np.isfinite(out)] = np.nanmin(z)
    return out
