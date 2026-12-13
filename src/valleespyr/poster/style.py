"""Styled render of the fractured map: flat paper junction land, leaves as lit relief blocks.

The leaves are lifted off the sheet as relief blocks: exaggerated hillshade,
warm sun / cool sky light and cast shadows ray-marched over one height field:
the junction land a paper plane at its valley-floor height, each leaf
``lift`` above it plus its relief at scale ``vs``. Leaves shadow themselves,
each other, the paper and the cracks. The junction land is flat paper (pale
land cover and contours, or elevation bands) with the car map or a road /
river diagram (:mod:`.schematic`) on it; the cracks carry a fine grid.

:func:`render_raster` computes the image of a window of the deformed frame;
:func:`render` adds the vector overlays and writes a PNG.

Sizes: ground effects (outline rounding, shadow softness, smoothing) are in
km; ink (line widths, the crack grid) in print mm at ``km_per_mm``, the page
scale, so a window study shows the symbols at the size the poster prints
them, whatever ``px_km``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from pyproj import Transformer
from rasterio.transform import Affine
from scipy import ndimage

from ..hydro.dem import fetch_dem_s3
from . import schematic as sch
from .fracture import warp_raster
from .layers import N_ROAD_CLASSES, Layers, rivers_km, road_class
from .maplayers import CAR, _paint, fetch_worldcover, landcover, relief
from .overlays import (
    RIVER,
    RIVER_W,
    STREAM_W,
    draw,
    draw_border,
    draw_huts_lakes,
    draw_leaf_names,
    draw_paths,
    draw_peaks,
    draw_place,
    draw_roads,
    draw_ties,
    paper_figure,
)
from .sheet import Sheet, pts_km

logger = logging.getLogger(__name__)

Window = tuple[float, float, float, float]  # x0, y0, x1, y1 in the deformed frame, km


@dataclass
class StyleParams:
    px_km: float = 0.010  # km per output pixel
    # relief blocks and light
    ex: float = 1.3  # vertical exaggeration of the leaves (relief and shadows)
    lift: float = 120.0  # m: leaves stand this high above the paper
    vs: float = 0.6  # vertical scale of the relief for cast shadows (1 = true)
    alt: float = 35.0  # sun altitude, degrees
    az: float = 292.5  # sun azimuth (west-north-west), degrees clockwise from north
    soft_km: float = 0.07  # rounding of the leaf and land outlines off the mesh cells
    blur_km: float = 0.02  # softening of the cast shadows
    amb: float = 0.85  # sky light (in shadow, on open flat ground)
    sky_km: float = 2.0  # sky view: horizon scanned this far (0: local slope only)
    sky_ref: float = 0.72  # sky view of typical mountain ground (leaf median): neither darker nor lighter
    sky: float = 2.0  # sky fill ~ (sky view / sky_ref) ** sky: closed valleys get less of the cool fill
    ao: float = 0.6  # all light (sun too) scaled by 1 + ao * (sky view / sky_ref - 1): valleys dim, ridges lift
    gain: float = 0.40  # added by the sun on flat ground
    # junction land
    flat: str = "car"  # car (land cover + contours) | bands (elevation bands)
    contour_m: float = 50.0  # every 5th one bolder
    contour_mm: float = 0.2  # line widths, print mm (index contours 1.5x)
    outline_mm: float = 0.3
    rim_mm: float = 0.25  # light / dark rim along the leaf edge
    # cracks
    grid_mm: float = 2.0  # grid step, print mm
    grid_line_mm: float = 0.25
    close_km: float = 1.5  # cracks: gaps inside the closing of the land by this disk
    branch_share: float = 0.05  # junction land hued per main branch (see branches); 0: one flat fill
    flat_snap: int = 1  # junction land outline on the crack grid: 1 its nodes, 2 half-grid; 0 smoothed
    # road / river diagram on the junction land (see schematic.diagram)
    schema: str = "bundle"  # none (the real roads) | simplify | octi | bundle
    minor: bool = False  # keep the minor streets in the diagram
    tol_mm: float = 1.2
    radius_mm: float = 1.5
    max_turn: float = 110.0
    reach_mm: float = 3.0
    offset_mm: float = 0.9
    # window
    margin_km: float = 2.0  # computed around the view, so shadows of leaves outside fall in


# relief palette: saturated, read under light (the hiking palette is shaded already)
RELIEF = {
    10: (0.60, 0.72, 0.34),  # forest
    20: (0.74, 0.78, 0.42),  # shrub / heath
    30: (0.82, 0.84, 0.50),  # grassland
    40: (0.86, 0.84, 0.56),  # crops
    50: (0.80, 0.72, 0.66),  # built-up
    60: (0.90, 0.87, 0.82),  # rock, scree
    70: (0.98, 0.98, 1.00),  # snow
    80: (0.45, 0.66, 0.85),  # water
    90: (0.62, 0.76, 0.62),
    95: (0.47, 0.62, 0.30),
    100: (0.80, 0.80, 0.62),
}
# car map, with pale tints so open land is not blank paper
CAR_FLAT = CAR | {20: (0.925, 0.945, 0.865), 30: (0.945, 0.955, 0.885), 40: (0.965, 0.950, 0.880),
                  60: (0.935, 0.925, 0.905), 90: (0.900, 0.945, 0.920), 100: (0.935, 0.945, 0.885)}
BANDS = [(-1e9, (0.925, 0.950, 0.880)), (700, (0.950, 0.955, 0.885)), (1000, (0.960, 0.945, 0.880)),
         (1400, (0.955, 0.930, 0.885)), (1800, (0.945, 0.925, 0.905))]
SUN = np.array((1.00, 0.94, 0.80))  # warm direct light
SKY = np.array((0.66, 0.74, 0.90))  # cool fill
PAPER = np.array((0.965, 0.955, 0.93))
GRID_COL = np.array((0.62, 0.58, 0.52))
SHADE_COL = np.array((0.66, 0.68, 0.78))  # cool, transparent shadow on paper


def page_scale(sheet: Sheet, page_mm: tuple[float, float]) -> float:
    """km per print mm: the whole deformed map (1 km margin) fitted to the page."""
    ext_km = sheet.x.max(0) - sheet.x.min(0) + 2.0
    return max(ext_km[0] / page_mm[0], ext_km[1] / page_mm[1])


def full_window(sheet: Sheet) -> Window:
    return (*(sheet.x.min(0) - 1.0), *(sheet.x.max(0) + 1.0))


def grow(win: Window, d: float) -> Window:
    return (win[0] - d, win[1] - d, win[2] + d, win[3] + d)


def window_shape(win: Window, px: float) -> tuple[int, int]:
    return int(round((win[3] - win[1]) / px)), int(round((win[2] - win[0]) / px))


# ------------------------------------------------------------------ rasters


def source_bounds(sheet: Sheet, win: Window) -> tuple[float, float, float, float]:
    """Rest-frame bounds (km, 1 km margin) of the triangles that land in ``win``."""
    Pd = sheet.x[sheet.mesh.tris]
    hit = ((Pd[..., 0].max(1) >= win[0]) & (Pd[..., 0].min(1) <= win[2])
           & (Pd[..., 1].max(1) >= win[1]) & (Pd[..., 1].min(1) <= win[3]))
    R = sheet.mesh.rest[sheet.mesh.tris[hit]].reshape(-1, 2)
    return (R[:, 0].min() - 1, R[:, 1].min() - 1, R[:, 0].max() + 1, R[:, 1].max() + 1)


def source_texture(bbox, src_b, px: float) -> tuple[np.ndarray, Affine]:
    """Rest-frame texture, 8 channels: 0:3 relief albedo (with faint contours),
    3:6 flat car-map tints, 6 height (m), 7 water."""
    z, _, tex_tr = relief(fetch_dem_s3(bbox), src_b, px_km=px, shade=False)
    lc = landcover(fetch_worldcover(bbox), src_b, px_km=px, smooth_px=1.5)
    alb = _paint(lc, RELIEF)
    zs = ndimage.gaussian_filter(z, 1.2)
    for step, alpha in ((100.0, 0.10), (500.0, 0.22)):  # contours, faint: the light carries the relief
        lv = np.floor(zs / step)
        e = np.zeros(lv.shape, bool)
        e[:, 1:] |= lv[:, 1:] != lv[:, :-1]
        e[1:] |= lv[1:] != lv[:-1]
        alb[e] = (1 - alpha) * alb[e] + alpha * np.array((0.45, 0.33, 0.18), np.float32)
    car = _paint(lc, CAR_FLAT)
    water_src = (lc == 80).astype(np.float32)[..., None]
    return np.concatenate([alb, car, z[..., None].astype(np.float32), water_src], axis=2), tex_tr


def _round_off(img, mask, grown):
    """Pixels in ``grown`` but not ``mask`` take the colour of the nearest ``mask`` pixel."""
    _, (ir, ic) = ndimage.distance_transform_edt(~mask, return_indices=True)
    add = grown & ~mask
    img[add] = img[ir[add], ic[add]]


def _line_ink(f, level, width_px):
    """Anti-aliased ink of the iso-line ``f = level`` (f smooth, in any unit)."""
    gy, gx = np.gradient(f)
    d = np.abs(f - level) / np.maximum(np.hypot(gx, gy), 1e-9)  # px to the line
    return np.clip(width_px / 2 + 0.5 - d, 0, 1)


class _Sun:
    def __init__(self, p: StyleParams, d_m: float):
        az, self.alt = np.radians(p.az), np.radians(p.alt)
        self.sx, self.sy = np.sin(az), np.cos(az)  # toward the sun, (east, north)
        self.vec = np.array([self.sx * np.cos(self.alt), self.sy * np.cos(self.alt), np.sin(self.alt)])
        self.t = np.tan(self.alt)
        self.d_m = d_m

    def horizon(self, Hf, max_km):
        """Max tangent of the terrain toward the sun, per pixel (ray march on whole-pixel steps)."""
        cs, rs = self.sx, -self.sy
        k = 1.0 / max(abs(cs), abs(rs))
        cs, rs = cs * k, rs * k
        step = np.hypot(cs, rs) * self.d_m
        n = int(max_km * 1000 / step)
        best = np.full(Hf.shape, -np.inf)
        if n < 1:
            return best
        # every pixel steps by the same offset: slice a copy padded with the edge
        # values (= indices clipped to the array) instead of gathering
        H, W = Hf.shape
        pr, pc = int(np.ceil(n * abs(rs))) + 1, int(np.ceil(n * abs(cs))) + 1
        P = np.pad(Hf, ((pr, pr), (pc, pc)), mode="edge")
        for i in range(1, n + 1):
            dr, dc = pr + int(np.round(i * rs)), pc + int(np.round(i * cs))
            np.maximum(best, (P[dr : dr + H, dc : dc + W] - Hf) / (i * step), out=best)
        return best

    def soft_lit(self, hz, deg):
        """1 lit, 0 shadow; a sun disc of ``deg`` degrees softens the edge."""
        return np.clip((self.t - hz) / (np.tan(self.alt + np.radians(deg)) - self.t) * 0.5 + 0.5, 0, 1)


def sky_view(H: np.ndarray, d_m: float, radius_km: float, ndir: int = 16, cell_m: float = 40.0) -> np.ndarray:
    """Sky-view factor of the height field ``H`` (m, pixels of ``d_m`` m): the
    share of the sky hemisphere seen from each pixel, 1 on open flat ground,
    lower in valleys and on steep slopes. Horizon angles in ``ndir`` directions
    up to ``radius_km``, on a grid of about ``cell_m`` (the effect is broad, so
    it is computed coarse and interpolated back)."""
    f = max(1, int(round(cell_m / d_m)))
    C = ndimage.zoom(H, 1 / f, order=1, grid_mode=True, mode="nearest") if f > 1 else H
    step = d_m * H.shape[0] / C.shape[0]
    R = max(1, int(radius_km * 1000 / step))
    dists = np.unique(np.round(1.2 ** np.arange(0, np.log(R) / np.log(1.2) + 1)).astype(int))
    dists = dists[(dists >= 1) & (dists <= R)]
    P = np.pad(C, R, mode="edge")
    h, w = C.shape
    acc = np.zeros(C.shape)
    for a in np.arange(ndir) * 2 * np.pi / ndir:
        best = np.zeros(C.shape)  # tan of the horizon, >= 0 (no sky below the horizontal)
        for d in dists:
            dr, dc = int(round(d * np.sin(a))), int(round(d * np.cos(a)))
            if dr == 0 and dc == 0:
                continue
            np.maximum(best, (P[R + dr : R + dr + h, R + dc : R + dc + w] - C) / (np.hypot(dr, dc) * step),
                       out=best)
        acc += best / np.sqrt(1 + best * best)  # sin of the horizon elevation
    svf = 1 - acc / ndir
    if f > 1:
        svf = ndimage.zoom(svf, (H.shape[0] / C.shape[0], H.shape[1] / C.shape[1]), order=1, grid_mode=True,
                           mode="nearest")[: H.shape[0], : H.shape[1]]
    return svf


def leaf_light(alb, zw, water, leaf, lit, sun: _Sun, p: StyleParams, mm_px: float,
               rim_src: np.ndarray | None = None) -> np.ndarray:
    """The lit colour (H, W, 3) of the leaves: albedo ``alb`` under warm sun and
    cool sky on the exaggerated relief ``zw`` (m), times the cast-shadow light
    ``lit`` (1 lit, 0 shadow); lakes ``water`` stay flat. A fine rim lights the
    sheet's edge on the sun side and darkens it on the other, along ``rim_src``
    (the leaf mask, or a soft coverage of it). Pixels off ``leaf`` are garbage."""
    # relief shading: exaggerated terrain, extended past the rim with the
    # nearest leaf height (no fake cliff at the edge)
    _, (ir, ic) = ndimage.distance_transform_edt(~leaf, return_indices=True)
    Hs = ndimage.gaussian_filter(p.ex * zw[ir, ic], 0.8)
    del ir, ic
    gr, gc = np.gradient(Hs, sun.d_m)
    nx, ny, nz = -gc, gr, np.ones_like(Hs)  # row grows southward
    nn = np.sqrt(nx * nx + ny * ny + nz * nz)
    lam = np.clip((nx * sun.vec[0] + ny * sun.vec[1] + nz * sun.vec[2]) / nn, 0, 1)
    sky = (1 + nz / nn) / 2  # hemisphere light: flats bright, steeps darker
    del gr, gc, nx, ny, nz, nn
    # sky view: how much of the sky a pixel sees past the surrounding relief;
    # a deep valley sees less sky than a ridge, so it gets less fill and is
    # dimmed overall (the cue that tells a valley from a ridge whatever the sun)
    svf = sky_view(Hs, sun.d_m, p.sky_km) if p.sky_km > 0 else np.ones_like(Hs)
    if leaf.any():
        q = np.percentile(svf[leaf], [5, 50, 95])
        logger.debug("sky view on leaves: p5 %.2f, median %.2f, p95 %.2f", *q)
    del Hs
    r = np.clip(svf / p.sky_ref, 0.3, 1.4)  # a fixed reference, so that blocks agree
    fill = (0.6 + 0.4 * sky) * r**p.sky
    occl = (1 + p.ao * (r - 1))[..., None]
    del r

    albl = alb.astype(np.float64)
    # light relative to flat ground in full sun: 1 on the flat, >1 on sunward slopes
    sunlit = (lam / np.sin(sun.alt) * lit)[..., None]
    rgb = occl * albl * (p.amb * fill[..., None] * SKY / SKY.max() + p.gain * sunlit * SUN)
    rgb = np.where(water[..., None], albl * (0.8 + 0.2 * lit[..., None]), rgb)  # lakes: flat
    del albl, sunlit, lam, sky, svf, fill, occl
    # a fine dark rim on the shadow side and a light one on the sun side: the sheet's edge
    rim = ndimage.gaussian_filter((leaf if rim_src is None else rim_src).astype(float), p.rim_mm * mm_px)
    gry, grx = np.gradient(rim)
    edge = np.clip(-(grx * sun.sx - gry * sun.sy) * 4, -1, 1)  # >0 facing the sun
    return np.where((edge > 0)[..., None], rgb + (1 - rgb) * 0.5 * edge[..., None],
                    rgb * (1 + 0.45 * edge[..., None]))


def render_raster(sheet: Sheet, bbox, win: Window, p: StyleParams, km_per_mm: float) -> np.ndarray:
    """The styled image (H, W, 3) of window ``win`` (deformed km) at ``p.px_km``."""
    PX = p.px_km
    mm_px = km_per_mm / PX  # output pixels per print mm
    is_leaf_tri = sheet.is_leaf_tri
    tex, tex_tr = source_texture(bbox, source_bounds(sheet, win), PX)

    # ------------------------------------------------------------ warp to window
    out_tr = Affine(PX, 0, win[0], 0, -PX, win[3])
    shape = window_shape(win, PX)
    img, tid = warp_raster(sheet.mesh, sheet.x, tex, tex_tr, out_tr, shape,
                           order_key=is_leaf_tri.astype(float), background=0.0)
    del tex
    leaf = (tid >= 0) & is_leaf_tri[np.maximum(tid, 0)]
    flat = (tid >= 0) & ~leaf
    del tid

    # ------------------------------------------------------------ silhouettes
    # the mesh cuts leaves along its cells: round the staircase off; the junction
    # land rounded together with the leaves, so no sliver of crack opens between
    soft = p.soft_km / PX
    leaf_s = ndimage.gaussian_filter(leaf.astype(np.float32), soft) > 0.5
    _round_off(img, leaf, leaf_s)
    leaf = leaf_s
    land_s = ndimage.gaussian_filter((flat | leaf).astype(np.float32), soft) > 0.5
    flat_s = land_s & ~leaf
    _round_off(img, flat, flat_s)
    flat = flat_s
    zw = img[..., 6].astype(np.float64)
    water = img[..., 7] > 0.5
    sun = _Sun(p, PX * 1000)

    # one height field for every cast shadow, in leaves and on the paper. The
    #    paper lies at the junction land's own height, smoothed hard (a plane per
    #    valley); a leaf stands LIFT above it plus its relief at scale VS, so a
    #    summit on the rim throws a long shadow and a col a short one.
    sig = 1.0 / PX
    num = ndimage.gaussian_filter(np.where(flat, zw, 0.0), sig)
    den = ndimage.gaussian_filter(flat.astype(float), sig)
    paper = np.where(den > 1e-3, num / np.maximum(den, 1e-9), np.nan)
    if np.isnan(paper).all():
        paper[:] = np.nanmin(np.where(leaf, zw, np.nan))
    elif np.isnan(paper).any():
        _, (pr, pc) = ndimage.distance_transform_edt(np.isnan(paper), return_indices=True)
        paper = paper[pr, pc]
    # away from the junction land (under leaves, cracks, outside the map) the
    # nearest fill leaves steps where two valleys' fills meet, and every step
    # casts a shadow: blend into a broad smoothing of it there
    broad = ndimage.gaussian_filter(paper, 3.0 / PX)
    w_ = np.clip(den / 0.5, 0, 1)
    paper = w_ * paper + (1 - w_) * broad
    del broad, num, den, w_
    Hsh = p.vs * paper
    Hsh[leaf] = p.vs * paper[leaf] + p.lift + p.vs * np.maximum(zw[leaf] - paper[leaf], 0.0)
    reach = (Hsh - p.vs * paper).max() / 1000 / sun.t  # km: longest possible shadow
    lit = sun.soft_lit(sun.horizon(Hsh, min(reach, 8.0)), 1.5)
    del Hsh, paper
    lit = ndimage.gaussian_filter(lit, p.blur_km / PX)
    lit_drop = np.where(leaf, 1.0, lit)
    logger.info("leaf in cast shadow: %.0f%%, paper in shadow: %.0f%%, shadow reach <= %.1f km",
                100 * (lit[leaf] < 0.5).mean(), 100 * (lit[~leaf] < 0.5).mean(), reach)

    leaf_rgb = leaf_light(img[..., 0:3], zw, water, leaf, lit, sun, p, mm_px)

    # ------------------------------------------------------------ paper
    # flat, no relief, only the shadows the leaves throw on it
    if p.flat == "bands":  # elevation bands, flat tints, no land cover; water kept
        _, (ir, ic) = ndimage.distance_transform_edt(~flat, return_indices=True)
        zb = ndimage.gaussian_filter(zw[ir, ic], 0.25 / PX)  # band edges smoothed to diagram curves
        band_rgb = np.zeros(zb.shape + (3,))
        for lo_, col_ in BANDS:
            band_rgb[zb >= lo_] = col_
        img[..., 3:6] = np.where(water[..., None], img[..., 3:6], band_rgb)
        del zb, band_rgb
    paper_rgb = np.where(flat[..., None], img[..., 3:6], PAPER)
    # the cracks: gaps between pieces, inside the map's outline (closing of the
    # land by a disk, via two distance transforms), not the page around the map;
    # a fine square grid, GRID_MM on the printed page, fixed to the map frame
    land = leaf | flat
    r_close = p.close_km / PX
    pad = int(r_close) + 2  # the frame edge counts as outside
    hull = ndimage.distance_transform_edt(~np.pad(land, pad)) <= r_close
    hull = (ndimage.distance_transform_edt(hull) > r_close)[pad:-pad, pad:-pad]
    crack = hull & ~land
    del hull, land
    g = p.grid_mm * km_per_mm  # km
    cc_, rr_ = np.meshgrid(win[0] + (np.arange(shape[1]) + 0.5) * PX, win[3] - (np.arange(shape[0]) + 0.5) * PX)
    dx_ = np.abs((cc_ / g + 0.5) % 1 - 0.5) * g / PX  # px to the nearest grid line
    dy_ = np.abs((rr_ / g + 0.5) % 1 - 0.5) * g / PX
    del cc_, rr_
    ink = np.clip(p.grid_line_mm * mm_px / 2 + 0.5 - np.minimum(dx_, dy_), 0, 1)  # anti-aliased
    del dx_, dy_
    paper_rgb = np.where(crack[..., None], paper_rgb * (1 - ink[..., None]) + GRID_COL * ink[..., None], paper_rgb)
    logger.info("grid: %g mm = %.0f m on the ground (1 mm = %.0f m)", p.grid_mm, g * 1000, km_per_mm * 1000)
    paper_rgb = paper_rgb * (lit_drop[..., None] + (1 - lit_drop[..., None]) * SHADE_COL)
    rgb = np.clip(np.where(leaf[..., None], leaf_rgb, paper_rgb), 0, 1)
    del paper_rgb, leaf_rgb, lit_drop, lit

    # contours on the junction land: it stays flat (no light) but not blank
    if p.flat != "bands":
        _, (ir, ic) = ndimage.distance_transform_edt(~flat, return_indices=True)
        zf = ndimage.gaussian_filter(zw[ir, ic], 0.05 / PX)  # heights carried past the edge: no pile-up there
        for step, w_px, col, a in ((p.contour_m, p.contour_mm * mm_px, (0.60, 0.45, 0.30), 0.45),
                                   (5 * p.contour_m, 1.5 * p.contour_mm * mm_px, (0.55, 0.38, 0.22), 0.70)):
            frac = zf / step
            ink = _line_ink(frac, np.round(frac), w_px) * a * (flat & ~water)
            rgb = rgb * (1 - ink[..., None]) + np.array(col) * ink[..., None]
    # thin black outline around the junction land
    ink = _line_ink(ndimage.gaussian_filter(flat.astype(np.float64), 1.0), 0.5, p.outline_mm * mm_px)
    return np.clip(rgb * (1 - ink[..., None]), 0, 1)


# ------------------------------------------------------------------ overlays


def road_diagram(segs: list[np.ndarray], classes: list[int], rivers: list[np.ndarray], p: StyleParams,
                 km_per_mm: float) -> dict:
    """The road / river diagram of the junction land (:func:`.schematic.diagram`) with ``p``'s settings."""
    return sch.diagram(segs, classes, rivers, mode=p.schema, km_per_mm=km_per_mm, tol_mm=p.tol_mm,
                       radius_mm=p.radius_mm, max_turn_deg=p.max_turn, reach_mm=p.reach_mm,
                       offset_mm=p.offset_mm)


def draw_overlays(ax, sheet: Sheet, lay: Layers, p: StyleParams, km_per_mm: float, *, full: bool):
    """Streams, paths, roads (real or diagram), rivers, places and peaks;
    with ``full`` also the border, col springs, huts, lakes and leaf names."""
    part = sheet.part
    draw(ax, sheet.lines(sheet.geoms_km(lay.streams.geometry), keep=sheet.in_leaf),
         colors="#3f7fc0", linewidths=STREAM_W, alpha=0.85, zorder=2)
    draw_paths(ax, sheet, lay.path_sets(), track="#6b4420", easy="#c41a14")
    rcls = road_class(lay.roads)
    rivers = rivers_km(sheet.tree, part.h / 3)

    def roads(k, **kw):
        return sheet.lines(sheet.geoms_km(lay.roads[rcls == k].geometry), **kw)

    edges = []
    if p.schema == "none":
        road_lines = {k: roads(k) for k in range(N_ROAD_CLASSES)}
        river_lines = sheet.lines(rivers)
    else:
        # leaves: the real roads; junction land: the diagram
        road_lines = {k: roads(k, keep=sheet.in_leaf) for k in range(N_ROAD_CLASSES)}
        segs, cls = [], []
        for k in range(N_ROAD_CLASSES if p.minor else N_ROAD_CLASSES - 1):  # minor streets: not in it
            ls_ = roads(k, keep=sheet.not_leaf)
            segs += ls_
            cls += [k] * len(ls_)
        dg = road_diagram(segs, cls, sheet.lines(rivers, keep=sheet.not_leaf), p, km_per_mm)
        edges = dg["edges"]
        for e, c in zip(edges, dg["classes"], strict=True):
            road_lines[c].append(e)
        river_lines = sheet.lines(rivers, keep=sheet.in_leaf) + dg["rivers"]
    draw_roads(ax, road_lines, joinstyle="round")
    draw(ax, river_lines, colors=RIVER, linewidths=RIVER_W, capstyle="round", joinstyle="round", zorder=3.5)

    pl = lay.places
    pl_rest = pts_km(pl)
    pl_leaf = sheet.in_leaf(pl_rest)
    for (px, py), kind, name, on_leaf in zip(sheet.points(pl_rest), pl["kind"], pl["name"], pl_leaf,
                                             strict=True):
        if not np.isfinite(px):
            continue
        if p.schema != "none" and not on_leaf:  # a station: onto the nearest diagram road
            px, py = sch.snap_to_vertex(np.array([px, py]), edges, 3 * km_per_mm)
            draw_place(ax, px, py, kind, name, 2.9, 1.8, station=True)
        else:
            draw_place(ax, px, py, kind, name)
    draw_peaks(ax, sheet, lay.peaks)
    if full:
        draw_border(ax, sheet, lay.border)
        draw_ties(ax, sheet)
        draw_huts_lakes(ax, sheet, lay.huts, lay.lakes)
        draw_leaf_names(ax, sheet, color="#3d2a14", alpha=0.8)


def render(sheet: Sheet, m: dict, view: Window | None, p: StyleParams, fname: Path,
           km_per_mm: float | None = None) -> None:
    """Render ``view`` (``None``: the whole map, with title and every overlay) to ``fname``."""
    full = view is None
    if full:
        view = full_window(sheet)
    km_per_mm = km_per_mm or page_scale(sheet, m.get("page_mm", (841, 594)))
    win = grow(view, p.margin_km)
    rgb = render_raster(sheet, m["bbox"], win, p, km_per_mm)

    # vector layers cut to the source window's lon/lat box
    src_b = source_bounds(sheet, win)
    wb = Transformer.from_crs(2154, 4326, always_xy=True)
    lon, lat = wb.transform(np.array(src_b)[[0, 2]] * 1000, np.array(src_b)[[1, 3]] * 1000)
    lay = Layers.load(m).clip((lon[0], lat[0], lon[1], lat[1]), m["bbox"])

    vshape = window_shape(view, p.px_km)
    fig, ax, dpi = paper_figure(view, km_per_mm, vshape[1])
    ax.imshow(rgb, extent=(win[0], win[2], win[1], win[3]), interpolation="bilinear")
    del rgb
    draw_overlays(ax, sheet, lay, p, km_per_mm, full=full)
    if full:
        ax.text(view[0] + 0.8, view[3] - 0.8, m["title"], fontsize=18, va="top", color="#3b2f25")
    ax.set_xlim(view[0], view[2])
    ax.set_ylim(view[1], view[3])
    ax.axis("off")
    fig.savefig(fname, dpi=dpi)
    plt.close(fig)
    logger.info("wrote %s %s", fname, vshape)
