"""Fractured map: the catchment as an elastic sheet cracked along its ridges.

    uv run python scratchpad/poster_neste/run_fracture.py [map] [gap_km] [tie_k] [--rest] [--docs] [--river-gap=km] [--bg=grey]

tie_k: stiffness of the col springs (crack springs are 3).

Reads tree.pkl (run_leaves.py). Writes <map>_fracture.png (deformed), with
--rest also <map>_fracture_rest.png (mesh at rest), and with --docs the JPEG
docs/images/<map>_fracture_map.jpg. The Neste map reads the IGN streams from
data/raw/troncon_hydrographique_pyrenees.parquet.
"""

import logging
import pickle
import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from rasterio.transform import Affine  # noqa: E402

from valleespyr.hydro.dem import fetch_dem_s3  # noqa: E402
from valleespyr.poster.fracture import (  # noqa: E402
    build_mesh,
    build_partition,
    crack_gaps,
    find_pins,
    find_ties,
    solve,
    warp_raster,
)
from valleespyr.poster.layers import N_ROAD_CLASSES, Layers, rivers_km, road_class  # noqa: E402
from valleespyr.poster.leaves import departmental  # noqa: E402
from valleespyr.poster.maplayers import (  # noqa: E402
    carmap_texture,
    fetch_worldcover,
    hiking_texture,
    landcover,
    relief,
)
from valleespyr.poster.maps import MAPS  # noqa: E402
from valleespyr.poster.overlays import (  # noqa: E402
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
from valleespyr.poster.sheet import Sheet, pts_km  # noqa: E402
from valleespyr.poster.spread import _km  # noqa: E402
from valleespyr.poster.style import page_scale  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
KEY = ARGS[0] if ARGS else "neste"
GAP = float(ARGS[1]) if len(ARGS) > 1 else 0.8
TIE_K = float(ARGS[2]) if len(ARGS) > 2 else 5.0
# --river-gap=<km>: wider target gap between top-level river catchments
RIVER_GAP = next((float(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--river-gap=")), None)
# --bg=<grey 0-1>: background (and crack) colour, default white
BG = next((float(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--bg=")), 1.0)
M = MAPS[KEY]
OUT, BBOX = M["out"], M["bbox"]
PX = M.get("px_km", 0.025)  # km per output pixel
CELL = M.get("cell_km", 0.15)  # mesh cell

with open(OUT / "tree.pkl", "rb") as f:
    tree = pickle.load(f)
lay = Layers.load(M)
t0 = time.time()
part = build_partition(tree, cell_km=CELL)
part.pins = find_pins(part, tree, roads=departmental(lay.roads), paths=lay.paths)
mesh = build_mesh(part)
ties = find_ties(mesh, part)
res = solve(mesh, part, gap_km=crack_gaps(mesh, part, GAP, RIVER_GAP), ties=ties, tie_k=TIE_K)
sheet = Sheet(tree, part, mesh, res["x"], ties, res)
KM_PER_MM = page_scale(sheet, M.get("page_mm", (841, 594)))  # print scale, for the symbol sizes
L = np.array([np.hypot(*(res["x"][mesh.cracks[t["crack"], 1]] - res["x"][mesh.cracks[t["crack"], 0]])) for t in ties])
print(f"col springs: {len(ties)}, length p50 {np.median(L):.2f} km, max {L.max():.2f} km")
print(f"solve done in {time.time() - t0:.1f}s")

H, W = part.shape
bounds = (part.x0, part.y1 - H * part.h, part.x0 + W * part.h, part.y1)
z, rel, tex_tr = relief(fetch_dem_s3(BBOX), bounds, px_km=PX)
lc = landcover(fetch_worldcover(BBOX), bounds, px_km=PX)
tex = np.concatenate([hiking_texture(z, rel, lc), carmap_texture(lc)], axis=2)  # 0:3 hike, 3:6 car
del z, rel, lc

rcls = road_class(lay.roads)
road_sets = {k: sheet.geoms_km(lay.roads[rcls == k].geometry) for k in range(N_ROAD_CLASSES)}
stream_lines = sheet.geoms_km(lay.streams.geometry)
rivers = rivers_km(tree, part.h / 3)
leaf_outlines = {}
for i, k in enumerate(part.keys):
    if k.startswith("L"):
        poly = _km(tree.leaves[int(k[1:])].polygon)
        poly = max(getattr(poly, "geoms", [poly]), key=lambda p: p.area)
        leaf_outlines[i] = np.asarray(poly.exterior.segmentize(part.h / 3).coords)


def render(x, fname, title):
    lo = np.nanmin(x, 0) - 1.0
    hi = np.nanmax(x, 0) + 1.0
    out_tr = Affine(PX, 0, lo[0], 0, -PX, hi[1])
    shape = (int((hi[1] - lo[1]) / PX), int((hi[0] - lo[0]) / PX))
    img6, tid = warp_raster(mesh, x, tex, tex_tr, out_tr, shape, order_key=sheet.is_leaf_tri.astype(float),
                            background=BG)
    leafpx = (tid >= 0) & sheet.is_leaf_tri[np.maximum(tid, 0)]
    img = np.where(leafpx[..., None], img6[..., :3], img6[..., 3:])
    del img6
    ext = (lo[0], lo[0] + shape[1] * PX, hi[1] - shape[0] * PX, hi[1])
    fig, ax, dpi = paper_figure((ext[0], ext[2], ext[1], ext[3]), KM_PER_MM, shape[1])
    ax.imshow(img, extent=ext, interpolation="bilinear")

    # --- leaves: hiking map
    for reg, pts in leaf_outlines.items():
        draw(ax, sheet.lines([pts], x, region=reg), colors="#6b5a48", linewidths=0.8, zorder=2)
    draw(ax, sheet.lines(stream_lines, x, keep=sheet.in_leaf), colors="#4a90d9", linewidths=STREAM_W, zorder=2)
    draw_paths(ax, sheet, lay.path_sets(), x)
    # --- junction land: car map (roads drawn everywhere they go, minor first)
    draw_roads(ax, {k: sheet.lines(v, x) for k, v in road_sets.items()})
    draw(ax, sheet.lines(rivers, x), colors=RIVER, linewidths=RIVER_W, zorder=3.5)
    draw_border(ax, sheet, lay.border, x)
    draw_ties(ax, sheet, x)
    # --- labels
    for (px_, py_), kind, name in zip(sheet.points(pts_km(lay.places), x), lay.places["kind"],
                                      lay.places["name"], strict=True):
        if np.isfinite(px_):
            draw_place(ax, px_, py_, kind, name)
    draw_peaks(ax, sheet, lay.peaks, x)
    draw_huts_lakes(ax, sheet, lay.huts, lay.lakes, x)
    draw_leaf_names(ax, sheet, x)
    ax.text(lo[0] + 0.8, hi[1] - 0.8, title, fontsize=18, va="top", color="#3b2f25")
    ax.set_xlim(ext[0], ext[1])
    ax.set_ylim(ext[2], ext[3])
    ax.axis("off")
    fig.savefig(OUT / fname, dpi=dpi)
    plt.close(fig)
    print("wrote", OUT / fname, shape)


if "--rest" in sys.argv:
    render(mesh.rest, f"{KEY}_fracture_rest.png", f"{M['title']} · carte réelle")
gap_txt = f"écart {GAP:g} km" + (f", {RIVER_GAP:g} km entre rivières" if RIVER_GAP is not None else "")
suffix = (f"_rg{RIVER_GAP:g}" if RIVER_GAP is not None else "") + (f"_bg{BG:g}" if BG != 1.0 else "")
render(res["x"], f"{KEY}_fracture{suffix}.png", f"{M['title']} · carte fracturée ({gap_txt})")
sheet.save(OUT)
if "--docs" in sys.argv:
    from PIL import Image

    dest = Path("docs/images") / f"{KEY}_fracture_map.jpg"
    Image.open(OUT / f"{KEY}_fracture{suffix}.png").convert("RGB").save(dest, quality=85)
    print("wrote", dest)
