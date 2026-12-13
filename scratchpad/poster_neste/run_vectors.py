"""Build the poster's vector dataset (page mm) and draw a vector-only preview of it.

    uv run python scratchpad/poster_neste/run_vectors.py [map] [--schema bundle] [--dpi 150]

Writes ``<out>/poster.gpkg`` + ``poster.json`` and ``<out>/<map>_vectors.png``
(drawn from the gpkg alone: flat fills where the raster has relief). Labels
are placed with the hand patches of ``<out>/patches.yaml`` (see
:mod:`valleespyr.poster.labels`); ``<out>/labels_report.json`` lists the
hidden ones and stale patches.
"""

import argparse
import json
import logging
import sys
import time
from pathlib import Path

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pyogrio  # noqa: E402
from matplotlib.collections import LineCollection, PatchCollection  # noqa: E402
from matplotlib.patches import PathPatch  # noqa: E402
from matplotlib.path import Path as MPath  # noqa: E402

from valleespyr.poster import labels, vectors  # noqa: E402
from valleespyr.poster.layers import Layers  # noqa: E402
from valleespyr.poster.overlays import HALO, MM, ROAD_STYLE  # noqa: E402
from valleespyr.poster.sheet import Sheet  # noqa: E402
from valleespyr.poster.style import StyleParams, page_scale  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from maps import MAPS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
ap = argparse.ArgumentParser()
ap.add_argument("map", nargs="?", default="neste")
ap.add_argument("--schema", default="none")
ap.add_argument("--dpi", type=float, default=150)
a = ap.parse_args()
M = MAPS[a.map]
OUT = M["out"]

t0 = time.time()
sheet = Sheet.load(OUT)
p = StyleParams(schema=a.schema)
kpm = page_scale(sheet, M.get("page_mm", (841, 594)))
lay = Layers.load(M)
L, fr = vectors.build(sheet, lay, M, p, kpm)
patches = labels.load_patches(OUT / "patches.yaml")
L["labels"], rep = labels.place(L["labels"], L, patches)
(OUT / "labels_report.json").write_text(json.dumps(rep, indent=1))
vectors.write(L, fr, OUT / "poster", {"map": a.map, "title": M["title"], "params": p.__dict__})
print(f"build + write {time.time() - t0:.0f}s")

# ------------------------------------------------------------ preview, from the gpkg only
gpkg = OUT / "poster.gpkg"
meta = json.loads((OUT / "poster.json").read_text())
W, H = meta["frame"]["width_mm"], meta["frame"]["height_mm"]
G = {k: gpd.read_file(gpkg, layer=k) for k, _ in pyogrio.list_layers(gpkg)}


def polys(ax, gdf, **kw):
    paths = []
    for g in gdf.geometry:
        for poly in getattr(g, "geoms", [g]):
            if poly.is_empty or poly.geom_type != "Polygon":
                continue
            rings = [poly.exterior, *poly.interiors]
            v, c = [], []
            for r in rings:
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
lines(ax, G["grid"], colors=[(0.62, 0.58, 0.52)], linewidths=p.grid_line_mm * MM, zorder=0.5)
polys(ax, G["flat"], facecolor=(0.93, 0.945, 0.87), edgecolor="none", zorder=1)
lines(ax, G["flat_edge"], colors="#111", linewidths=p.outline_mm * MM, zorder=1.6)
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
png = OUT / f"{a.map}_vectors{'_' + a.schema if a.schema != 'none' else ''}.png"
fig.savefig(png, dpi=a.dpi)
print(f"wrote {png}, total {time.time() - t0:.0f}s")
