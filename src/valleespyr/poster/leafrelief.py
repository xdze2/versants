"""The leaves' relief as one raster in page mm, rendered by blocks: the print and web layer under the vectors.

The vector dataset (:mod:`.vectors`) carries everything flat, the drop shadows
of the lifted leaves included; what stays raster is the leaves' own relief:
the light of :func:`.style.leaf_light` (exaggerated hillshade, warm sun, cool
sky, the sheet's rim) and the shadows the leaves cast on themselves and on
each other. Its alpha is the coverage of the ``leaves`` polygons of the
GeoPackage, so raster and vectors share one outline.

The raster is computed block by block, each with a halo of ``halo_km`` around
it so the cast shadows and the smoothing see past the block's edge. A leaf
outside the halo casts no shadow into the block: the halo bounds the shadow
reach (the long drop shadows on the paper are vectors). Memory is per block,
whatever the map.

The pixel grid is the web tile grid of :mod:`.web` at zoom ``zoom``: the
GeoTIFF is georeferenced in that fake Web Mercator frame (page mm times
:data:`.web.M_PER_MM`), so the web tiles cut it without resampling, and a
print backend reads page mm as ``m / M_PER_MM``.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import rasterio
import rasterio.features
import rasterio.shutil
import shapely
from rasterio.enums import ColorInterp
from rasterio.transform import Affine
from rasterio.windows import Window
from scipy import ndimage

from .fracture import warp_raster
from .sheet import Sheet
from .style import StyleParams, _round_off, _Sun, leaf_light, source_texture
from .vectors import Frame
from .web import M_PER_MM, tile_res

logger = logging.getLogger(__name__)


def grid(fr: Frame, zoom: int) -> tuple[float, int, int]:
    """(mm per pixel, width, height): the page covered by whole web tiles of ``zoom``."""
    px_mm = tile_res(zoom) / M_PER_MM
    tiles = 256 * px_mm
    return px_mm, int(np.ceil(fr.width_mm / tiles)) * 256, int(np.ceil(fr.height_mm / tiles)) * 256


def _coverage(polys, tr_mm: Affine, shape: tuple[int, int], ss: int) -> np.ndarray:
    """Fraction of each pixel inside ``polys`` (page mm), by ``ss`` x ``ss`` supersampling."""
    H, W = shape
    fine = rasterio.features.rasterize(
        ((g, 1) for g in polys), out_shape=(H * ss, W * ss), transform=tr_mm @ Affine.scale(1 / ss),
        fill=0, dtype="uint8")
    return fine.reshape(H, ss, W, ss).mean(axis=(1, 3), dtype=np.float32)


def render_block(sheet: Sheet, bbox, leaves: gpd.GeoDataFrame, fr: Frame, p: StyleParams,
                 x_mm: float, y_mm: float, shape: tuple[int, int], px_mm: float, halo_km: float,
                 ss: int = 4, tri_box: np.ndarray | None = None) -> np.ndarray | None:
    """RGBA uint8 of the block of ``shape`` pixels whose top-left corner is page
    (``x_mm``, ``y_mm``); ``None`` where no leaf touches it."""
    H, W = shape
    PX = px_mm * fr.km_per_mm  # km per pixel
    hp = int(np.ceil(halo_km / PX))
    Hh, Wh = H + 2 * hp, W + 2 * hp
    mm0 = (x_mm - hp * px_mm, y_mm + hp * px_mm)  # halo window's top left, page mm
    win = (fr.x0 + mm0[0] * fr.km_per_mm, fr.y0 + mm0[1] * fr.km_per_mm - Hh * PX,
           fr.x0 + mm0[0] * fr.km_per_mm + Wh * PX, fr.y0 + mm0[1] * fr.km_per_mm)  # deformed km
    polys = leaves.geometry.values[leaves.sindex.query(
        shapely.box(mm0[0], mm0[1] - Hh * px_mm, mm0[0] + Wh * px_mm, mm0[1]))]
    inner = shapely.box(x_mm, y_mm - H * px_mm, x_mm + W * px_mm, y_mm)
    if not any(g.intersects(inner) for g in polys):
        return None

    # the leaf triangles that land in the window, warped alone (the junction land is vector)
    mesh = sheet.mesh
    tris = mesh.tris[sheet.is_leaf_tri]
    if tri_box is None:
        tri_box = _tri_boxes(sheet.x, tris)
    hit = ((tri_box[:, 2] >= win[0]) & (tri_box[:, 0] <= win[2])
           & (tri_box[:, 3] >= win[1]) & (tri_box[:, 1] <= win[3]))
    if not hit.any():
        return None
    sub = SimpleNamespace(tris=tris[hit], rest=mesh.rest)
    R = mesh.rest[sub.tris].reshape(-1, 2)
    src_b = (R[:, 0].min() - 1, R[:, 1].min() - 1, R[:, 0].max() + 1, R[:, 1].max() + 1)
    tex, tex_tr = source_texture(bbox, src_b, PX)
    img, tid = warp_raster(sub, sheet.x, tex, tex_tr, Affine(PX, 0, win[0], 0, -PX, win[3]), (Hh, Wh),
                           background=0.0)
    del tex
    on_mesh = tid >= 0
    del tid
    if not on_mesh.any():
        return None

    # outline: the polygons' coverage; the mesh's staircase rounded off as in
    # style.render_raster, and the colour carried out to the polygons' edge
    cover = _coverage(polys, Affine(px_mm, 0, mm0[0], 0, -px_mm, mm0[1]), (Hh, Wh), ss)
    leaf = (ndimage.gaussian_filter(on_mesh.astype(np.float32), p.soft_km / PX) > 0.5) | (cover > 0)
    _round_off(img, on_mesh, leaf)
    del on_mesh
    zw = img[..., 6].astype(np.float64)
    water = img[..., 7] > 0.5
    sun = _Sun(p, PX * 1000)

    # cast shadows of the leaves on themselves and on each other: each stands
    # LIFT above the paper plus its relief at scale VS; the paper casts nothing
    Hsh = np.where(leaf, p.lift + p.vs * zw, 0.0)
    reach = min(halo_km, (Hsh[leaf].max() - Hsh[leaf].min()) / 1000 / sun.t)
    lit = sun.soft_lit(sun.horizon(Hsh, reach), 1.5)
    del Hsh
    lit = ndimage.gaussian_filter(lit, p.blur_km / PX)
    rgb = leaf_light(img[..., 0:3], zw, water, leaf, lit, sun, p, 1 / px_mm, rim_src=cover)
    del img, zw, water, lit, leaf

    a = cover[hp : hp + H, hp : hp + W]
    out = np.empty((4, H, W), np.uint8)
    out[:3] = np.moveaxis(np.clip(rgb[hp : hp + H, hp : hp + W], 0, 1) * 255 + 0.5, 2, 0) * (a > 0)
    out[3] = a * 255 + 0.5
    return out


def _tri_boxes(x: np.ndarray, tris: np.ndarray) -> np.ndarray:
    P = x[tris]
    return np.column_stack([P[..., 0].min(1), P[..., 1].min(1), P[..., 0].max(1), P[..., 1].max(1)])


def render(sheet: Sheet, bbox, leaves: gpd.GeoDataFrame, fr: Frame, p: StyleParams, out: Path, *,
           zoom: int = 14, block: int = 2048, halo_km: float = 3.0, ss: int = 4) -> Path:
    """Write the leaf relief of the whole page to ``out`` (a COG, RGBA, in the
    web frame of :mod:`.web`) at the pixel size of web ``zoom``. ``leaves``:
    the ``leaves`` layer of the vector dataset, page mm."""
    px_mm, W, H = grid(fr, zoom)
    top_mm = H * px_mm
    tmp = out.with_suffix(".tmp.tif")
    prof = dict(driver="GTiff", width=W, height=H, count=4, dtype="uint8", crs="EPSG:3857",
                transform=Affine(tile_res(zoom), 0, 0, 0, -tile_res(zoom), top_mm * M_PER_MM),
                tiled=True, blockxsize=256, blockysize=256, compress="deflate", predictor=2,
                photometric="RGB", BIGTIFF="IF_SAFER", SPARSE_OK=True)
    tri_box = _tri_boxes(sheet.x, sheet.mesh.tris[sheet.is_leaf_tri])
    nb = int(np.ceil(H / block)) * int(np.ceil(W / block))
    logger.info("leaf relief: %d x %d px at %.3f mm/px (%.1f m on the ground), %d blocks of %d px, halo %.1f km",
                W, H, px_mm, px_mm * fr.km_per_mm * 1000, nb, block, halo_km)
    t0, done = time.time(), 0
    with rasterio.open(tmp, "w", **prof) as dst:
        dst.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
        for r0 in range(0, H, block):
            for c0 in range(0, W, block):
                shape = (min(block, H - r0), min(block, W - c0))
                t1 = time.time()
                rgba = render_block(sheet, bbox, leaves, fr, p, c0 * px_mm, top_mm - r0 * px_mm, shape, px_mm,
                                    halo_km, ss, tri_box)
                done += 1
                if rgba is None:
                    continue
                dst.write(rgba, window=Window(c0, r0, shape[1], shape[0]))
                logger.info("  block %d/%d (row %d, col %d): %.0f s", done, nb, r0, c0, time.time() - t1)
    rasterio.shutil.copy(tmp, out, driver="COG", compress="deflate", predictor=2, overview_resampling="average",
                         bigtiff="IF_SAFER")
    tmp.unlink()
    logger.info("wrote %s (%.1f MB) in %.0f s", out, out.stat().st_size / 1e6, time.time() - t0)
    return out
