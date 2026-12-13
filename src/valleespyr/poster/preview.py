"""Quick PNG previews of the pipeline's stages (matplotlib, Agg).

* :func:`fracture_png`: the solved sheet, raster-textured (hiking map on the
  leaves, car map on the junction land), with every overlay;
* :func:`vectors_png`: the vector dataset drawn from ``poster.gpkg`` alone
  (flat fills where the web map and the print have the relief raster).
"""

from __future__ import annotations

import logging
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from rasterio.transform import Affine  # noqa: E402

logger = logging.getLogger(__name__)


def fracture_png(sheet, lay, m: dict, x: np.ndarray, fname: Path, title: str, bg: float = 1.0) -> None:
    """The sheet with nodes at ``x`` (the solve, or ``mesh.rest`` for the map at rest)."""
    from ..hydro.dem import fetch_dem_s3
    from .fracture import warp_raster
    from .geo import to_km
    from .layers import N_ROAD_CLASSES, rivers_km, road_class
    from .maplayers import carmap_texture, fetch_worldcover, hiking_texture, landcover, relief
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
    from .sheet import pts_km
    from .style import page_scale

    part, mesh, tree = sheet.part, sheet.mesh, sheet.tree
    px = m.get("px_km", 0.025)
    km_per_mm = page_scale(sheet, m.get("page_mm", (841, 594)))
    H, W = part.shape
    bounds = (part.x0, part.y1 - H * part.h, part.x0 + W * part.h, part.y1)
    z, rel, tex_tr = relief(fetch_dem_s3(m["bbox"]), bounds, px_km=px)
    lc = landcover(fetch_worldcover(m["bbox"]), bounds, px_km=px)
    tex = np.concatenate([hiking_texture(z, rel, lc), carmap_texture(lc)], axis=2)  # 0:3 hike, 3:6 car
    del z, rel, lc

    lo = np.nanmin(x, 0) - 1.0
    hi = np.nanmax(x, 0) + 1.0
    out_tr = Affine(px, 0, lo[0], 0, -px, hi[1])
    shape = (int((hi[1] - lo[1]) / px), int((hi[0] - lo[0]) / px))
    img6, tid = warp_raster(mesh, x, tex, tex_tr, out_tr, shape, order_key=sheet.is_leaf_tri.astype(float),
                            background=bg)
    del tex
    leafpx = (tid >= 0) & sheet.is_leaf_tri[np.maximum(tid, 0)]
    img = np.where(leafpx[..., None], img6[..., :3], img6[..., 3:])
    del img6
    ext = (lo[0], lo[0] + shape[1] * px, hi[1] - shape[0] * px, hi[1])
    fig, ax, dpi = paper_figure((ext[0], ext[2], ext[1], ext[3]), km_per_mm, shape[1])
    ax.imshow(img, extent=ext, interpolation="bilinear")

    # leaves: hiking map
    for i, k in enumerate(part.keys):
        if k.startswith("L"):
            poly = to_km(tree.leaves[int(k[1:])].polygon)
            poly = max(getattr(poly, "geoms", [poly]), key=lambda p: p.area)
            pts = np.asarray(poly.exterior.segmentize(part.h / 3).coords)
            draw(ax, sheet.lines([pts], x, region=i), colors="#6b5a48", linewidths=0.8, zorder=2)
    draw(ax, sheet.lines(sheet.geoms_km(lay.streams.geometry), x, keep=sheet.in_leaf), colors="#4a90d9",
         linewidths=STREAM_W, zorder=2)
    draw_paths(ax, sheet, lay.path_sets(), x)
    # junction land: car map (roads drawn everywhere they go, minor first)
    rcls = road_class(lay.roads)
    draw_roads(ax, {k: sheet.lines(sheet.geoms_km(lay.roads[rcls == k].geometry), x) for k in range(N_ROAD_CLASSES)})
    draw(ax, sheet.lines(rivers_km(tree, part.h / 3), x), colors=RIVER, linewidths=RIVER_W, zorder=3.5)
    draw_border(ax, sheet, lay.border, x)
    draw_ties(ax, sheet, x)
    for (px_, py_), kind, name in zip(sheet.points(pts_km(lay.places), x), lay.places["kind"], lay.places["name"],
                                      strict=True):
        if np.isfinite(px_):
            draw_place(ax, px_, py_, kind, name)
    draw_peaks(ax, sheet, lay.peaks, x)
    draw_huts_lakes(ax, sheet, lay.huts, lay.lakes, x)
    draw_leaf_names(ax, sheet, x)
    ax.text(lo[0] + 0.8, hi[1] - 0.8, title, fontsize=18, va="top", color="#3b2f25")
    ax.set_xlim(ext[0], ext[1])
    ax.set_ylim(ext[2], ext[3])
    ax.axis("off")
    fig.savefig(fname, dpi=dpi)
    plt.close(fig)
    logger.info("wrote %s %s", fname, shape)


def vectors_png(gpkg: Path, meta: dict, fname: Path, dpi: float = 150) -> None:
    """``gpkg`` drawn as the page, from the vectors only."""
    import geopandas as gpd
    import pyogrio
    from matplotlib.collections import LineCollection, PatchCollection
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MPath

    from .overlays import HALO, MM, ROAD_STYLE

    prm = meta["params"]
    W, H = meta["frame"]["width_mm"], meta["frame"]["height_mm"]
    G = {k: gpd.read_file(gpkg, layer=k) for k, _ in pyogrio.list_layers(gpkg)}

    def polys(ax, gdf, **kw):
        paths = []
        for g in gdf.geometry:
            for poly in getattr(g, "geoms", [g]):
                if poly.is_empty or poly.geom_type != "Polygon":
                    continue
                v, c = [], []
                for r in (poly.exterior, *poly.interiors):
                    xy = list(r.coords)
                    v += xy
                    c += [MPath.MOVETO] + [MPath.LINETO] * (len(xy) - 2) + [MPath.CLOSEPOLY]
                paths.append(PathPatch(MPath(v, c)))
        ax.add_collection(PatchCollection(paths, **kw))

    def lines(ax, gdf, **kw):
        segs = [list(ln.coords) for g in gdf.geometry for ln in getattr(g, "geoms", [g]) if not ln.is_empty]
        ax.add_collection(LineCollection(segs, **kw))

    fig = plt.figure(figsize=(W / 25.4, H / 25.4))
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_xlim(0, W)
    ax.set_ylim(0, H)
    ax.set_aspect("equal")
    ax.axis("off")
    fig.patch.set_facecolor((0.965, 0.955, 0.93))
    polys(ax, G["cracks"], facecolor=(0.94, 0.93, 0.90), edgecolor="none", zorder=0)
    lines(ax, G["grid"], colors=[(0.62, 0.58, 0.52)], linewidths=prm["grid_line_mm"] * MM, zorder=0.5)
    flat_fill = G["flat"]["fill"].tolist() if "fill" in G["flat"] else (0.93, 0.945, 0.87)
    polys(ax, G["flat"], facecolor=flat_fill, edgecolor="none", zorder=1)
    edge_col = G["flat_edge"]["color"].tolist() if "color" in G["flat_edge"] else "#111"
    lines(ax, G["flat_edge"], colors=edge_col, linewidths=prm["outline_mm"] * MM, zorder=1.6)
    polys(ax, G["shadows"], facecolor=(0.30, 0.32, 0.45), alpha=0.28, edgecolor="none", zorder=1.5)
    polys(ax, G["leaves"], facecolor=(0.62, 0.72, 0.52), edgecolor=(0.35, 0.42, 0.28), linewidths=0.3, zorder=2)
    lines(ax, G["streams"], colors="#3f7fc0", linewidths=0.85, alpha=0.85, zorder=3)
    for kind, col, lw, ls in (("track", "#6b4420", 0.9, "-"), ("easy", "#c41a14", 1.2, (0, (3.0, 1.6))),
                              ("hard", "#111111", 1.1, (0, (0.8, 1.3)))):
        lines(ax, G["paths"][G["paths"]["kind"] == kind], colors=col, linewidths=lw, linestyles=[ls], zorder=3.2)
    R = G["roads"]
    for k in sorted(R["cls"].unique(), reverse=True):
        c_col, c_w, f_col, f_w = ROAD_STYLE[int(k)]
        lines(ax, R[R["cls"] == k], colors=c_col, linewidths=c_w, capstyle="round", zorder=4 + (4 - k) * 0.1)
        lines(ax, R[R["cls"] == k], colors=f_col, linewidths=f_w, capstyle="round", zorder=4.05 + (4 - k) * 0.1)
    lines(ax, G["rivers"], colors="#3d7fc4", linewidths=1.8, capstyle="round", zorder=3.5)
    if "border" in G:
        lines(ax, G["border"], colors=[(0.55, 0.25, 0.70, 0.45)], linewidths=8.0, zorder=4.8)
    pl = G["places"]
    ax.scatter(pl.geometry.x, pl.geometry.y, s=6, c="#222", zorder=8, linewidths=0)
    pk = G["peaks"]
    ax.scatter(pk.geometry.x, pk.geometry.y, s=8, marker="^", c="#3b2a1a", zorder=8, linewidths=0)
    for r in G["labels"][G["labels"]["shown"]].itertuples():
        ax.annotate(r.text, (r.geometry.x, r.geometry.y), xytext=(r.dx_pt, r.dy_pt), textcoords="offset points",
                    fontsize=r.size_pt, ha=r.ha, va=r.va, color=r.color, fontweight=r.weight, fontstyle=r.style,
                    path_effects=HALO, zorder=9)
    ax.text(8, H - 8, meta["title"], fontsize=18, va="top", color="#3b2f25")
    fig.savefig(fname, dpi=dpi)
    plt.close(fig)
    logger.info("wrote %s", fname)
