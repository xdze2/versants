"""Fractured map: the catchment as an elastic sheet cracked along its ridges.

    uv run python scratchpad/poster_neste/run_fracture.py [map] [gap_km] [tie_k]

tie_k: stiffness of the col springs (crack springs are 3).

Reads tree.pkl (run_leaves.py). Writes <map>_fracture_rest.png (mesh at rest,
cracks drawn) and <map>_fracture.png (deformed).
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
import shapely  # noqa: E402
from rasterio.transform import Affine  # noqa: E402

from valleespyr.hydro.dem import fetch_dem_s3  # noqa: E402
from valleespyr.poster.access import fetch_access  # noqa: E402
from valleespyr.poster.fracture import (  # noqa: E402
    build_mesh,
    build_partition,
    find_pins,
    find_ties,
    map_points,
    solve,
    warp_raster,
)
from valleespyr.poster.access import fetch_peaks  # noqa: E402
from valleespyr.poster.leaves import departmental, fetch_roads, fetch_waterways  # noqa: E402
from valleespyr.poster.maplayers import (  # noqa: E402
    carmap_texture,
    fetch_features,
    fetch_worldcover,
    hiking_texture,
    landcover,
    relief,
)
from matplotlib.collections import LineCollection  # noqa: E402
from valleespyr.poster.spread import _km  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from maps import MAPS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
KEY = ARGS[0] if ARGS else "neste"
GAP = float(ARGS[1]) if len(ARGS) > 1 else 0.8
TIE_K = float(ARGS[2]) if len(ARGS) > 2 else 5.0
M = MAPS[KEY]
OUT, BBOX = M["out"], M["bbox"]
PX = 0.025  # km per output pixel

tree = pickle.load(open(OUT / "tree.pkl", "rb"))
all_roads = fetch_roads(BBOX)
roads = departmental(all_roads)
access = fetch_access(BBOX)
t0 = time.time()
part = build_partition(tree, cell_km=0.15)
part.pins = find_pins(part, tree, roads=roads, paths=access["paths"])
mesh = build_mesh(part)
ties = find_ties(mesh, part)
res = solve(mesh, part, gap_km=GAP, ties=ties, tie_k=TIE_K)
L = np.array([np.hypot(*(res["x"][mesh.cracks[t["crack"], 1]] - res["x"][mesh.cracks[t["crack"], 0]])) for t in ties])
print(f"col springs: {len(ties)}, length p50 {np.median(L):.2f} km, max {L.max():.2f} km")
print(f"solve done in {time.time() - t0:.1f}s")

H, W = part.shape
bounds = (part.x0, part.y1 - H * part.h, part.x0 + W * part.h, part.y1)
z, rel, tex_tr = relief(fetch_dem_s3(BBOX), bounds, px_km=PX)
lc = landcover(fetch_worldcover(BBOX), bounds, px_km=PX)
tex = np.concatenate([hiking_texture(z, rel, lc), carmap_texture(lc)], axis=2)  # 0:3 hike, 3:6 car
del z, rel, lc
is_leaf_reg = np.array([k != "corridor" for k in part.kinds])
is_leaf_tri = is_leaf_reg[mesh.tri_region]
feats = fetch_features(BBOX)
peaks = fetch_peaks(BBOX)
if M["names"] == "ign":  # every stream, local file
    import geopandas as gpd  # noqa: E402

    streams = gpd.read_parquet("data/raw/troncon_hydrographique_pyrenees.parquet").cx[
        BBOX[0] : BBOX[2], BBOX[1] : BBOX[3]].to_crs(4326)
else:
    try:
        streams = fetch_waterways(BBOX)
    except RuntimeError as exc:
        print("no streams:", exc)
        streams = all_roads.iloc[:0]


def geoms_km(geoms):
    out = []
    for g in geoms:
        g = _km(g)
        for ln in getattr(g, "geoms", [g]):
            out.append(np.asarray(ln.segmentize(part.h / 3).coords))
    return out


def pts_km(gdf):
    return np.array([[_km(g).x, _km(g).y] for g in gdf.geometry]).reshape(-1, 2)


def region_at(xy):
    r, c = part.cell_of(xy)
    ok = (r >= 0) & (r < H) & (c >= 0) & (c < W)
    out = np.full(len(xy), -1)
    out[ok] = part.lab[r[ok], c[ok]]
    return out


def in_leaf(xy):
    reg = region_at(xy)
    return (reg >= 0) & is_leaf_reg[np.maximum(reg, 0)]


from pyproj import Transformer  # noqa: E402

to93 = Transformer.from_crs(4326, 2154, always_xy=True)
rivers = []
for pts in tree.paths.values():
    xx, yy = to93.transform(*np.asarray(pts).T)
    rivers.append(np.asarray(shapely.LineString(np.column_stack([xx, yy]) / 1000).segmentize(part.h / 3).coords))

ROAD_CLASS = {"motorway": 0, "trunk": 0, "motorway_link": 0, "trunk_link": 0, "primary": 1, "primary_link": 1,
              "secondary": 2, "secondary_link": 2, "tertiary": 3, "tertiary_link": 3}
# (casing colour, casing width, fill colour, fill width), major first
ROAD_STYLE = [("#7a1414", 2.4, "#d7301f", 1.7), ("#8a2a14", 2.0, "#ef5a32", 1.35),
              ("#9a5a10", 1.7, "#fdb042", 1.15), ("#8c7a50", 1.35, "#ffe98a", 0.85),
              ("#a0a0a0", 0.9, "#ffffff", 0.5)]
road_sets = {k: geoms_km(all_roads[all_roads["highway"].map(lambda h: ROAD_CLASS.get(h, 4)) == k].geometry)
             for k in range(5)}
P = access["paths"]
path_sets = {
    "track": geoms_km(P[P["highway"] == "track"].geometry),
    "easy": geoms_km(P[(P["highway"] != "track") & (P["sac"] <= 2)].geometry),
    "hard": geoms_km(P[(P["highway"] != "track") & (P["sac"] >= 3)].geometry),
}
stream_lines = geoms_km(streams.geometry)
border_lines = geoms_km(access["border"].geometry)
leaf_outlines = {}
for i, k in enumerate(part.keys):
    if k.startswith("L"):
        poly = _km(tree.leaves[int(k[1:])].polygon)
        poly = max(getattr(poly, "geoms", [poly]), key=lambda p: p.area)
        leaf_outlines[i] = np.asarray(poly.exterior.segmentize(part.h / 3).coords)


def map_lines(lines, x, where=None, region=None, snap_km=0.0):
    """Map polylines (rest km) through the mesh in one call; split at cracks and,
    with ``where`` = "leaf" / "corridor", keep only the parts on that land."""
    if not lines:
        return []
    n = np.array([len(l) for l in lines])
    allp = np.vstack(lines)
    lid = np.repeat(np.arange(len(lines)), n)
    q = map_points(allp, part, mesh, x, region=region)
    keep = np.isfinite(q[:, 0])
    if snap_km:
        q = map_points(allp, part, mesh, x, region=region, snap_km=snap_km)
        keep = np.isfinite(q[:, 0])
    if where is not None:
        lf = in_leaf(allp)
        keep &= lf if where == "leaf" else ~lf & (region_at(allp) >= 0)
    d = np.hypot(*np.diff(q, axis=0).T)
    edge = (lid[1:] == lid[:-1]) & keep[1:] & keep[:-1] & (d < 4 * part.h)
    out, start = [], None
    for i, e in enumerate(edge):
        if e and start is None:
            start = i
        elif not e and start is not None:
            out.append(q[start : i + 1])
            start = None
    if start is not None:
        out.append(q[start:])
    return out


def draw(ax, segs, **kw):
    if segs:
        ax.add_collection(LineCollection(segs, **kw))


def short(name):
    return (name.replace("Ruisseau d", "R. d").replace("Ruisseau", "R.").replace("Neste d", "N. d"))


def render(x, fname, title):
    lo = np.nanmin(x, 0) - 1.0
    hi = np.nanmax(x, 0) + 1.0
    out_tr = Affine(PX, 0, lo[0], 0, -PX, hi[1])
    shape = (int((hi[1] - lo[1]) / PX), int((hi[0] - lo[0]) / PX))
    img6, tid = warp_raster(mesh, x, tex, tex_tr, out_tr, shape, order_key=is_leaf_tri.astype(float),
                            background=1.0)
    leafpx = (tid >= 0) & is_leaf_tri[np.maximum(tid, 0)]
    img = np.where(leafpx[..., None], img6[..., :3], img6[..., 3:])
    del img6
    dpi = 200
    fig = plt.figure(figsize=(shape[1] / dpi, shape[0] / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ext = (lo[0], lo[0] + shape[1] * PX, hi[1] - shape[0] * PX, hi[1])
    ax.imshow(img, extent=ext, interpolation="bilinear")

    # --- leaves: hiking map
    for reg, pts in leaf_outlines.items():
        draw(ax, map_lines([pts], x, region=reg), colors="#6b5a48", linewidths=0.4, zorder=2)
    draw(ax, map_lines(stream_lines, x, where="leaf"), colors="#4a90d9", linewidths=0.45, zorder=2)
    draw(ax, map_lines(path_sets["track"], x, where="leaf"), colors="#8b5a2b", linewidths=0.45, zorder=3)
    draw(ax, map_lines(path_sets["easy"], x, where="leaf"), colors="#d0201a", linewidths=0.6,
         linestyles=[(0, (3.0, 1.6))], zorder=3)
    draw(ax, map_lines(path_sets["hard"], x, where="leaf"), colors="#111111", linewidths=0.55,
         linestyles=[(0, (0.8, 1.3))], zorder=3)

    # --- junction land: car map (roads drawn everywhere they go, minor first)
    for k in (4, 3, 2, 1, 0):
        segs = map_lines(road_sets[k], x)
        c_col, c_w, f_col, f_w = ROAD_STYLE[k]
        draw(ax, segs, colors=c_col, linewidths=c_w, capstyle="round", zorder=4 + (4 - k) * 0.1)
        draw(ax, segs, colors=f_col, linewidths=f_w, capstyle="round", zorder=4.05 + (4 - k) * 0.1)
    draw(ax, map_lines(rivers, x), colors="#3d7fc4", linewidths=0.9, zorder=3.5)

    # --- France / Spain border: wide translucent violet band
    draw(ax, map_lines(border_lines, x, snap_km=1.0), colors=(0.55, 0.25, 0.70, 0.45), linewidths=4.0,
         capstyle="round", zorder=4.8)
    draw(ax, map_lines(border_lines, x, snap_km=1.0), colors="#6a2c8c", linewidths=0.5,
         linestyles=[(0, (4, 1.5, 1, 1.5))], zorder=4.9)

    # --- col springs
    for t in ties:
        a, b = mesh.cracks[t["crack"]]
        seg = np.array([x[a], x[b]])
        road = t["pin"]["kind"] == "road"
        colr = "#d7301f" if road else "#d0201a"
        ax.plot(seg[:, 0], seg[:, 1], color=colr, lw=0.9, ls="-" if road else (0, (2, 1)), zorder=6)
        ax.plot(seg[:, 0], seg[:, 1], "o", ms=1.3, color=colr, zorder=6)

    # --- labels
    pl = feats["places"]
    xy = pts_km(pl)
    q = map_points(xy, part, mesh, x)
    style = {"town": (6.0, "bold", "#222", 2.4), "village": (4.0, "normal", "#333", 1.6),
             "hamlet": (2.6, "normal", "#555", 0.9)}
    for (px_, py_), kind, name in zip(q, pl["kind"], pl["name"]):
        if not np.isfinite(px_):
            continue
        fs, fw, col, ms = style[kind]
        ax.plot(px_, py_, "o", ms=ms, color="#222", mfc="white" if kind == "hamlet" else "#222", mew=0.3, zorder=8)
        ax.text(px_ + 0.15, py_ + 0.1, name, fontsize=fs, fontweight=fw, color=col, zorder=8,
                path_effects=HALO)
    # summits: per leaf its 3 highest named peaks
    xy = pts_km(peaks)
    reg = region_at(xy)
    for r_ in np.unique(reg[(reg >= 0)]):
        if not is_leaf_reg[r_]:
            continue
        idx = np.nonzero(reg == r_)[0]
        idx = idx[np.argsort(-peaks["ele"].values[idx])][:3]
        q = map_points(xy[idx], part, mesh, x, region=int(r_))
        for (px_, py_), i in zip(q, idx):
            ax.plot(px_, py_, "^", ms=2.0, color="#3b2a1a", zorder=8)
            ax.text(px_, py_ - 0.12, f"{peaks['name'].iloc[i]}\n{peaks['ele'].iloc[i]:.0f}", fontsize=2.4,
                    ha="center", va="top", color="#3b2a1a", zorder=8, path_effects=HALO)
    for gdf, mk, col, italic in ((feats["huts"], "s", "#c62828", False), (feats["lakes"], None, "#1f5fa8", True)):
        xy = pts_km(gdf)
        sel = in_leaf(xy)
        q = map_points(xy[sel], part, mesh, x)
        for (px_, py_), name in zip(q, gdf["name"].values[sel]):
            if mk:
                ax.plot(px_, py_, mk, ms=1.8, color=col, zorder=8)
            if isinstance(name, str):
                ax.text(px_, py_ + (0.12 if mk else 0), name, fontsize=2.4, color=col, ha="center",
                        va="bottom" if mk else "center", style="italic" if italic else "normal", zorder=8,
                        path_effects=HALO)
    for i, k in enumerate(part.keys):
        if not k.startswith("L"):
            continue
        lf = tree.leaves[int(k[1:])]
        if not lf.name:
            continue
        rp = _km(lf.polygon).representative_point()
        q = map_points(np.array([[rp.x, rp.y]]), part, mesh, x, region=i)[0]
        ax.text(q[0], q[1], short(lf.name).upper(), fontsize=3.0, ha="center", va="center", color="#5a3d22",
                alpha=0.75, style="italic", zorder=7, path_effects=HALO)
    ax.text(lo[0] + 0.8, hi[1] - 0.8, title, fontsize=9, va="top", color="#3b2f25")
    ax.set_xlim(ext[0], ext[1])
    ax.set_ylim(ext[2], ext[3])
    ax.axis("off")
    fig.savefig(OUT / fname, dpi=dpi)
    plt.close(fig)
    print("wrote", OUT / fname, shape)


import matplotlib.patheffects as pe  # noqa: E402

HALO = [pe.withStroke(linewidth=0.8, foreground=(1, 1, 1, 0.75))]
if "--rest" in sys.argv:
    render(mesh.rest, f"{KEY}_fracture_rest.png", f"{M['title']} · carte réelle")
render(res["x"], f"{KEY}_fracture.png", f"{M['title']} · carte fracturée (écart {GAP:g} km)")
pickle.dump({"part": part, "mesh": mesh, "res": res}, open(OUT / "fracture.pkl", "wb"))
