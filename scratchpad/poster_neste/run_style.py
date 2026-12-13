"""Style study on a window of the fractured map: flat paper land, 3D leaves.

    uv run python scratchpad/poster_neste/run_style.py [map] [--win=x0,y0,x1,y1 | --full] [--px=km]
        [--ex=1.3] [--lift=120] [--vs=0.6] [--alt=35] [--az=315] [--soft=0.07] [--blur=0.02]
        [--schema=none|simplify|octi|bundle] [--flat=car|bands] [--tol-mm=1.2]
        [--radius-mm=1.5] [--max-turn=110] [--minor] [--offset-mm=0.9] [--reach-mm=3] [--contour=50] [--outline-px=1.2] [--grid-mm=2] [--grid-px=1] [--km-per-mm=auto from page_mm] [--tag=name]

Reads tree.pkl and fracture.pkl (run_fracture.py, no new solve). The window
is in the deformed frame (km, Lambert-93-like). The leaves are lifted off the
sheet as relief blocks: exaggerated hillshade, warm sun / cool sky light and
cast shadows ray-marched over one height field: the junction land a paper
plane at its valley-floor height, each leaf LIFT above it plus its relief at
scale VS. Leaves shadow themselves, each other, the paper and the cracks.
Writes <map>_style[_tag].png.
"""

import pickle
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import shapely  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from pyproj import Transformer  # noqa: E402
from rasterio.transform import Affine  # noqa: E402
from scipy import ndimage  # noqa: E402

from valleespyr.hydro.dem import fetch_dem_s3  # noqa: E402
from valleespyr.poster.access import fetch_access, fetch_peaks  # noqa: E402
from valleespyr.poster.fracture import map_lines, map_points, warp_raster  # noqa: E402
from valleespyr.poster.leaves import fetch_roads, fetch_waterways  # noqa: E402
from valleespyr.poster.maplayers import CAR, _paint, fetch_features, fetch_worldcover, landcover, relief  # noqa: E402
from valleespyr.poster.spread import _km  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from maps import MAPS  # noqa: E402


def opt(name, default, conv=float):
    v = next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{name}=")), None)
    return default if v is None else conv(v)


ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
KEY = ARGS[0] if ARGS else "neste"
M = MAPS[KEY]
OUT, BBOX = M["out"], M["bbox"]
WIN = opt("win", (476.0, 6199.0, 490.0, 6209.0), lambda s: tuple(float(v) for v in s.split(",")))
PX = opt("px", 0.010)  # km per output pixel
EX = opt("ex", 1.3)  # vertical exaggeration of the leaves (relief and shadows)
LIFT = opt("lift", 120.0)  # m: leaves stand this high above the paper
VS = opt("vs", 0.6)  # vertical scale of the relief for cast shadows (1 = true)
ALT = opt("alt", 35.0)  # sun altitude, degrees
AZ = opt("az", 315.0)  # sun azimuth, degrees clockwise from north
TAG = opt("tag", "", str)
FULL = "--full" in sys.argv  # the whole map, at the map's own resolution

with open(OUT / "tree.pkl", "rb") as f:
    tree = pickle.load(f)
with open(OUT / "fracture.pkl", "rb") as f:
    st = pickle.load(f)
part, mesh, x = st["part"], st["mesh"], st["res"]["x"]
ties = st.get("ties", [])
if FULL:
    WIN = (*(x.min(0) - 1.0), *(x.max(0) + 1.0))
    PX = opt("px", M.get("px_km", 0.025))
ext_km = x.max(0) - x.min(0) + 2.0  # whole deformed map, as run_fracture frames it
page = M.get("page_mm", (841, 594))
KM_PER_MM = opt("km-per-mm", max(ext_km[0] / page[0], ext_km[1] / page[1]))  # print scale
# junction land drawn as a diagram: none | simplify | octi (45° legs) | bundle (+ rivers along roads)
SCHEMA = opt("schema", "none", str)
FLAT = opt("flat", "car" if SCHEMA == "none" else "bands", str)  # car (land cover + contours) | bands
VIEW = WIN  # what is drawn; computed on a margin around it, so shadows of leaves outside fall in
MARGIN = opt("margin", 0.0 if FULL else 2.0)
WIN = (VIEW[0] - MARGIN, VIEW[1] - MARGIN, VIEW[2] + MARGIN, VIEW[3] + MARGIN)
is_leaf_reg = np.array([k != "corridor" for k in part.kinds])
is_leaf_tri = is_leaf_reg[mesh.tri_region]

# ---------------------------------------------------------------- source window
# rest-frame bounds of the triangles that land in the window (plus a margin)
Pd = x[mesh.tris]
hit = ((Pd[..., 0].max(1) >= WIN[0]) & (Pd[..., 0].min(1) <= WIN[2])
       & (Pd[..., 1].max(1) >= WIN[1]) & (Pd[..., 1].min(1) <= WIN[3]))
R = mesh.rest[mesh.tris[hit]].reshape(-1, 2)
src_b = (R[:, 0].min() - 1, R[:, 1].min() - 1, R[:, 0].max() + 1, R[:, 1].max() + 1)
SPX = PX
z, _rel, tex_tr = relief(fetch_dem_s3(BBOX), src_b, px_km=SPX)
lc = landcover(fetch_worldcover(BBOX), src_b, px_km=SPX, smooth_px=1.5)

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
alb = _paint(lc, RELIEF)
zs = ndimage.gaussian_filter(z, 1.2)
for step, alpha in ((100.0, 0.10), (500.0, 0.22)):  # contours, faint: the light carries the relief
    lv = np.floor(zs / step)
    e = np.zeros(lv.shape, bool)
    e[:, 1:] |= lv[:, 1:] != lv[:, :-1]
    e[1:] |= lv[1:] != lv[:-1]
    alb[e] = (1 - alpha) * alb[e] + alpha * np.array((0.45, 0.33, 0.18), np.float32)
# car map, with pale tints so open land is not blank paper
CAR_FLAT = CAR | {20: (0.925, 0.945, 0.865), 30: (0.945, 0.955, 0.885), 40: (0.965, 0.950, 0.880),
                  60: (0.935, 0.925, 0.905), 90: (0.900, 0.945, 0.920), 100: (0.935, 0.945, 0.885)}
car = _paint(lc, CAR_FLAT)
water_src = (lc == 80).astype(np.float32)[..., None]
tex = np.concatenate([alb, car, z[..., None].astype(np.float32), water_src], axis=2)
del alb, car, zs

# ---------------------------------------------------------------- warp to window
out_tr = Affine(PX, 0, WIN[0], 0, -PX, WIN[3])
shape = (int(round((WIN[3] - WIN[1]) / PX)), int(round((WIN[2] - WIN[0]) / PX)))
img, tid = warp_raster(mesh, x, tex, tex_tr, out_tr, shape, order_key=is_leaf_tri.astype(float), background=0.0)
leaf = (tid >= 0) & is_leaf_tri[np.maximum(tid, 0)]
flat = (tid >= 0) & ~leaf
zw = img[..., 6].astype(np.float64)
water = img[..., 7] > 0.5

# ---------------------------------------------------------------- leaf silhouette
# the mesh cuts leaves along 150 m cells: round the staircase off, and give the
# pixels added that way the colour of the nearest leaf pixel
SOFT = opt("soft", 0.07) / PX  # km -> px
leaf_s = ndimage.gaussian_filter(leaf.astype(np.float32), SOFT) > 0.5
_, (ir, ic) = ndimage.distance_transform_edt(~leaf, return_indices=True)
add = leaf_s & ~leaf
img[add] = img[ir[add], ic[add]]
zw = img[..., 6].astype(np.float64)
water = img[..., 7] > 0.5
leaf = leaf_s
# the same for the junction land (rounded together with the leaves, so no
# sliver of crack opens where the two meet)
land_s = ndimage.gaussian_filter((flat | leaf).astype(np.float32), SOFT) > 0.5
flat_s = land_s & ~leaf
_, (ir, ic) = ndimage.distance_transform_edt(~flat, return_indices=True)
add = flat_s & ~flat
img[add] = img[ir[add], ic[add]]
zw = img[..., 6].astype(np.float64)
water = img[..., 7] > 0.5
flat = flat_s
d_m = PX * 1000

# sun: direction toward the sun in (east, north)
az = np.radians(AZ)
sx, sy = np.sin(az), np.cos(az)
alt = np.radians(ALT)
sun = np.array([sx * np.cos(alt), sy * np.cos(alt), np.sin(alt)])
t = np.tan(alt)


def horizon(Hf, max_km):
    """Max tangent of the terrain toward the sun, per pixel (ray march on whole-pixel steps)."""
    cs, rs = sx, -sy
    k = 1.0 / max(abs(cs), abs(rs))
    cs, rs = cs * k, rs * k
    step = np.hypot(cs, rs) * d_m
    best = np.full(Hf.shape, -np.inf)
    rr, cc = np.indices(Hf.shape)
    for i in range(1, int(max_km * 1000 / step) + 1):
        r2 = np.clip(np.round(rr + i * rs).astype(int), 0, Hf.shape[0] - 1)
        c2 = np.clip(np.round(cc + i * cs).astype(int), 0, Hf.shape[1] - 1)
        np.maximum(best, (Hf[r2, c2] - Hf) / (i * step), out=best)
    return best


def soft_lit(hz, deg):
    """1 lit, 0 shadow; a sun disc of ``deg`` degrees softens the edge."""
    return np.clip((t - hz) / (np.tan(alt + np.radians(deg)) - t) * 0.5 + 0.5, 0, 1)


# 1. relief shading inside the leaves: exaggerated terrain, extended past the
#    rim with the nearest leaf height (no fake cliff at the edge)
_, (ir, ic) = ndimage.distance_transform_edt(~leaf, return_indices=True)
Hl = EX * zw[ir, ic]
Hs = ndimage.gaussian_filter(Hl, 0.8)
gr, gc = np.gradient(Hs, d_m)
nx, ny, nz = -gc, gr, np.ones_like(Hs)  # row grows southward
nn = np.sqrt(nx * nx + ny * ny + nz * nz)
lam = np.clip((nx * sun[0] + ny * sun[1] + nz * sun[2]) / nn, 0, 1)
sky = (1 + nz / nn) / 2  # hemisphere light: flats bright, steeps darker

# 2. one height field for every cast shadow, in leaves and on the paper. The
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
del broad
Hsh = VS * paper
Hsh[leaf] = VS * paper[leaf] + LIFT + VS * np.maximum(zw[leaf] - paper[leaf], 0.0)
reach = (Hsh - VS * paper).max() / 1000 / t  # km: longest possible shadow (tallest leaf over its paper)
lit = soft_lit(horizon(Hsh, min(reach, 8.0)), 1.5)
lit = ndimage.gaussian_filter(lit, opt("blur", 0.02) / PX)
lit_in = lit
lit_drop = np.where(leaf, 1.0, lit)
print(f"leaf in cast shadow: {(lit[leaf] < 0.5).mean():.0%}, paper in shadow: {(lit[~leaf] < 0.5).mean():.0%},"
      f" shadow reach <= {reach:.1f} km")

# ---------------------------------------------------------------- light
SUN = np.array((1.00, 0.94, 0.80))  # warm direct light
SKY = np.array((0.66, 0.74, 0.90))  # cool fill
albl = img[..., 0:3].astype(np.float64)
# light relative to flat ground in full sun: 1 on the flat, >1 on sunward slopes
sunlit = (lam / np.sin(alt) * lit_in)[..., None]
AMB, GAIN = opt("amb", 0.62), opt("gain", 0.48)  # shadow ~AMB, flat in sun ~AMB+GAIN
leaf_rgb = albl * (AMB * (0.6 + 0.4 * sky)[..., None] * SKY / SKY.max() + GAIN * sunlit * SUN)
leaf_rgb = np.where(water[..., None], albl * (0.8 + 0.2 * lit_in[..., None]), leaf_rgb)  # lakes: flat
# a fine dark rim on the shadow side and a light one on the sun side: the sheet's edge
rim = ndimage.gaussian_filter(leaf.astype(float), 1.0)
gry, grx = np.gradient(rim)
edge = np.clip(-(grx * sx - gry * sy) * 4, -1, 1)  # >0 facing the sun
leaf_rgb = np.where((edge > 0)[..., None], leaf_rgb + (1 - leaf_rgb) * 0.5 * edge[..., None],
                    leaf_rgb * (1 + 0.45 * edge[..., None]))
# paper: flat, no relief, only the shadows the leaves throw on it
PAPER = np.array((0.965, 0.955, 0.93))
if FLAT == "bands":  # elevation bands, flat tints, no land cover; water kept
    _, (ir, ic) = ndimage.distance_transform_edt(~flat, return_indices=True)
    zb = ndimage.gaussian_filter(zw[ir, ic], 0.25 / PX)  # band edges smoothed to diagram curves
    BANDS = [(-1e9, (0.925, 0.950, 0.880)), (700, (0.950, 0.955, 0.885)), (1000, (0.960, 0.945, 0.880)),
             (1400, (0.955, 0.930, 0.885)), (1800, (0.945, 0.925, 0.905))]
    band_rgb = np.zeros(zb.shape + (3,))
    for lo_, col_ in BANDS:
        band_rgb[zb >= lo_] = col_
    img[..., 3:6] = np.where(water[..., None], img[..., 3:6], band_rgb)
paper_rgb = np.where(flat[..., None], img[..., 3:6], PAPER)
# fracture zone (the cracks): a fine square grid, GRID_MM on the printed page,
# fixed to the map frame (the ground the pieces drifted over)
# the cracks: gaps between pieces, inside the map's outline (closing of the
# land by a disk, via two distance transforms), not the page around the map
land = leaf | flat
R_CLOSE = opt("close", 1.5) / PX
pad = int(R_CLOSE) + 2  # the frame edge counts as outside
hull = ndimage.distance_transform_edt(~np.pad(land, pad)) <= R_CLOSE
hull = (ndimage.distance_transform_edt(hull) > R_CLOSE)[pad:-pad, pad:-pad]
crack = hull & ~land
GRID_MM = opt("grid-mm", 2.0)
g = GRID_MM * KM_PER_MM  # km
LINE_PX = opt("grid-px", 1.0)  # line width, output pixels
cc_, rr_ = np.meshgrid(WIN[0] + (np.arange(shape[1]) + 0.5) * PX, WIN[3] - (np.arange(shape[0]) + 0.5) * PX)
dx_ = np.abs((cc_ / g + 0.5) % 1 - 0.5) * g / PX  # px to the nearest grid line
dy_ = np.abs((rr_ / g + 0.5) % 1 - 0.5) * g / PX
ink = np.clip(LINE_PX / 2 + 0.5 - np.minimum(dx_, dy_), 0, 1)  # anti-aliased
GRID_COL = np.array((0.62, 0.58, 0.52))
paper_rgb = np.where(crack[..., None], paper_rgb * (1 - ink[..., None]) + GRID_COL * ink[..., None], paper_rgb)
print(f"grid: {GRID_MM:g} mm = {g * 1000:.0f} m on the ground (1 mm = {KM_PER_MM * 1000:.0f} m)")
shade_col = np.array((0.66, 0.68, 0.78))  # cool, transparent shadow on paper
paper_rgb = paper_rgb * (lit_drop[..., None] + (1 - lit_drop[..., None]) * shade_col)
rgb = np.clip(np.where(leaf[..., None], leaf_rgb, paper_rgb), 0, 1)


def line_ink(f, level, width_px):
    """Anti-aliased ink of the iso-line ``f = level`` (f smooth, in any unit)."""
    gy, gx = np.gradient(f)
    d = np.abs(f - level) / np.maximum(np.hypot(gx, gy), 1e-9)  # px to the line
    return np.clip(width_px / 2 + 0.5 - d, 0, 1)


# contours on the junction land: it stays flat (no light) but not blank
_, (ir, ic) = ndimage.distance_transform_edt(~flat, return_indices=True)
zf = ndimage.gaussian_filter(zw[ir, ic], 2.0)  # heights carried past the edge: no pile-up of lines there
for step, w_px, col, a in () if FLAT == "bands" else ((opt("contour", 50.0), 0.8, (0.60, 0.45, 0.30), 0.45),
                           (5 * opt("contour", 50.0), 1.2, (0.55, 0.38, 0.22), 0.70)):
    frac = zf / step
    ink = line_ink(frac, np.round(frac), w_px) * a * (flat & ~water)
    rgb = rgb * (1 - ink[..., None]) + np.array(col) * ink[..., None]
# thin black outline around the junction land
ink = line_ink(ndimage.gaussian_filter(flat.astype(np.float64), 1.0), 0.5, opt("outline-px", 1.2))
rgb = np.clip(rgb * (1 - ink[..., None]), 0, 1)

# ---------------------------------------------------------------- overlays
HALO = [pe.withStroke(linewidth=0.8, foreground=(1, 1, 1, 0.75))]
wb = Transformer.from_crs(2154, 4326, always_xy=True)
lon, lat = wb.transform(np.array(src_b)[[0, 2]] * 1000, np.array(src_b)[[1, 3]] * 1000)
SB = (lon[0], lat[0], lon[1], lat[1])


def in_bbox(gdf):
    return gdf.cx[max(SB[0], BBOX[0]) : SB[2], max(SB[1], BBOX[1]) : SB[3]]


def region_at(xy):
    r, c = part.cell_of(xy)
    H_, W_ = part.shape
    ok = (r >= 0) & (r < H_) & (c >= 0) & (c < W_)
    o = np.full(len(xy), -1)
    o[ok] = part.lab[r[ok], c[ok]]
    return o


def in_leaf(xy):
    reg = region_at(xy)
    return (reg >= 0) & is_leaf_reg[np.maximum(reg, 0)]


def geoms_km(geoms):
    o = []
    for g in geoms:
        g = _km(g)
        for ln in getattr(g, "geoms", [g]):
            o.append(np.asarray(ln.segmentize(part.h / 3).coords))
    return o


def pts_km(gdf):
    return np.array([[_km(g).x, _km(g).y] for g in gdf.geometry]).reshape(-1, 2)


def draw(ax, segs, **kw):
    if segs:
        ax.add_collection(LineCollection(segs, **kw))


import geopandas as gpd  # noqa: E402

all_roads = in_bbox(fetch_roads(BBOX))
access = fetch_access(BBOX)
P = in_bbox(access["paths"])
if M["names"] in ("ign", "mixed"):  # every stream, local file (France, west of 0.676°E)
    import pandas as pd

    streams = in_bbox(gpd.read_parquet("data/raw/troncon_hydrographique_pyrenees.parquet").cx[
        BBOX[0] : BBOX[2], BBOX[1] : BBOX[3]].to_crs(4326))
    if M["names"] == "mixed":  # OSM streams where IGN has none
        osm = in_bbox(fetch_waterways(BBOX)).to_crs(2154)
        ign_tree = shapely.STRtree(streams.to_crs(2154).geometry.values)
        pts_ = shapely.segmentize(osm.geometry.values, 100.0)
        coords, idx_ = shapely.get_coordinates(pts_, return_index=True)
        near = np.zeros(len(coords), bool)
        near[np.unique(ign_tree.query(shapely.points(coords), predicate="dwithin", distance=150.0)[0])] = True
        share = np.bincount(idx_, weights=near, minlength=len(osm)) / np.bincount(idx_, minlength=len(osm))
        streams = pd.concat([streams[["geometry"]], osm[share < 0.5].to_crs(4326)[["geometry"]]], ignore_index=True)
else:
    streams = in_bbox(fetch_waterways(BBOX))
feats = fetch_features(BBOX)
peaks = in_bbox(fetch_peaks(BBOX))
to93 = Transformer.from_crs(4326, 2154, always_xy=True)
rivers = []
for pts in tree.paths.values():
    xx, yy = to93.transform(*np.asarray(pts).T)
    rivers.append(np.asarray(shapely.LineString(np.column_stack([xx, yy]) / 1000).segmentize(part.h / 3).coords))

ROAD_CLASS = {"motorway": 0, "trunk": 0, "motorway_link": 0, "trunk_link": 0, "primary": 1, "primary_link": 1,
              "secondary": 2, "secondary_link": 2, "tertiary": 3, "tertiary_link": 3}
ROAD_STYLE = [("#7a1414", 2.4, "#d7301f", 1.7), ("#8a2a14", 2.0, "#ef5a32", 1.35),
              ("#9a5a10", 1.7, "#fdb042", 1.15), ("#8c7a50", 1.35, "#ffe98a", 0.85),
              ("#a0a0a0", 0.9, "#ffffff", 0.5)]

dpi = 200
vshape = (int(round((VIEW[3] - VIEW[1]) / PX)), int(round((VIEW[2] - VIEW[0]) / PX)))
fig = plt.figure(figsize=(vshape[1] / dpi, vshape[0] / dpi), dpi=dpi)
ax = fig.add_axes([0, 0, 1, 1])
ext = (WIN[0], WIN[2], WIN[1], WIN[3])
ax.imshow(rgb, extent=ext, interpolation="bilinear")

leaf_l = lambda ls: map_lines(ls, part, mesh, x, keep=in_leaf)  # noqa: E731
draw(ax, leaf_l(geoms_km(streams.geometry)), colors="#3f7fc0", linewidths=0.4, alpha=0.85, zorder=2)
draw(ax, leaf_l(geoms_km(P[P["highway"] == "track"].geometry)), colors="#6b4420", linewidths=0.45, zorder=3)
draw(ax, leaf_l(geoms_km(P[(P["highway"] != "track") & (P["sac"] <= 2)].geometry)), colors="#c41a14",
     linewidths=0.6, linestyles=[(0, (3.0, 1.6))], zorder=3)
draw(ax, leaf_l(geoms_km(P[(P["highway"] != "track") & (P["sac"] >= 3)].geometry)), colors="#111111",
     linewidths=0.55, linestyles=[(0, (0.8, 1.3))], zorder=3)
road_cls = all_roads["highway"].map(lambda h: ROAD_CLASS.get(h, 4)).values
not_leaf = lambda xy: ~in_leaf(xy)  # noqa: E731
if SCHEMA == "none":
    road_lines = {k: map_lines(geoms_km(all_roads[road_cls == k].geometry), part, mesh, x) for k in range(5)}
    river_lines = map_lines(rivers, part, mesh, x)
else:
    from valleespyr.poster import schematic as sch

    TOL = opt("tol-mm", 1.2) * KM_PER_MM
    RAD = opt("radius-mm", 1.5) * KM_PER_MM
    # leaves: the real roads
    road_lines = {k: map_lines(geoms_km(all_roads[road_cls == k].geometry), part, mesh, x, keep=in_leaf)
                  for k in range(5)}
    # junction land: one network, every class together (junctions stay joined)
    segs, cls = [], []
    for k in range(5 if "--minor" in sys.argv else 4):  # minor streets: not in the diagram
        ls_ = map_lines(geoms_km(all_roads[road_cls == k].geometry), part, mesh, x, keep=not_leaf)
        segs += ls_
        cls += [k] * len(ls_)
    edges, ecls = sch.network(segs, cls)
    orig = edges
    TURN = opt("max-turn", 110.0)
    edges = sch.despike(sch.simplify_edges(edges, TOL), TURN)
    riv = sch.despike(sch.simplify_edges(map_lines(rivers, part, mesh, x, keep=not_leaf), TOL), TURN)
    if SCHEMA == "simplify":
        edges, riv = sch.smooth(edges, 3), sch.smooth(riv, 3)
    else:
        edges = sch.fillet(sch.octilinear(edges, orig), RAD)
        riv = sch.fillet(sch.octilinear(riv), RAD)
        if SCHEMA == "bundle":
            main = [e for e, c in zip(edges, ecls) if c <= 3]
            riv = [sch.bundle(r, main, opt("reach-mm", 3.0) * KM_PER_MM, opt("offset-mm", 0.9) * KM_PER_MM)
                   for r in riv]
            # the pull leaves a jitter along the roads' corners: generalise again
            riv = sch.fillet(sch.octilinear(sch.despike(sch.simplify_edges(riv, 0.3 * KM_PER_MM), TURN)), RAD)
    if "--dump" in sys.argv:
        with open(OUT / "schema_dump.pkl", "wb") as f:
            pickle.dump({"segs": segs, "cls": cls, "orig": orig, "edges": edges, "riv": riv}, f)
    for e, c in zip(edges, ecls):
        road_lines[c].append(e)
    river_lines = map_lines(rivers, part, mesh, x, keep=in_leaf) + riv
    print(f"schema {SCHEMA}: {len(segs)} road pieces -> {len(edges)} edges, tol {TOL * 1000:.0f} m")
for k in (4, 3, 2, 1, 0):
    segs = road_lines[k]
    c_col, c_w, f_col, f_w = ROAD_STYLE[k]
    draw(ax, segs, colors=c_col, linewidths=c_w, capstyle="round", joinstyle="round", zorder=4 + (4 - k) * 0.1)
    draw(ax, segs, colors=f_col, linewidths=f_w, capstyle="round", joinstyle="round",
         zorder=4.05 + (4 - k) * 0.1)
draw(ax, river_lines, colors="#3d7fc4", linewidths=0.9, capstyle="round", joinstyle="round", zorder=3.5)

pl = in_bbox(feats["places"])
pl_rest = pts_km(pl)
q = map_points(pl_rest, part, mesh, x)
pl_leaf = in_leaf(pl_rest)
style = {"town": (6.0, "bold", "#222", 2.4), "village": (4.0, "normal", "#333", 1.6),
         "hamlet": (2.6, "normal", "#555", 0.9)}
for (px_, py_), kind, name, on_leaf in zip(q, pl["kind"], pl["name"], pl_leaf):
    if not np.isfinite(px_):
        continue
    fs, fw, col, ms = style[kind]
    if SCHEMA != "none" and not on_leaf:
        # a station: onto the nearest diagram road, white dot ringed black
        best, bd = None, 3 * KM_PER_MM
        for e in edges:
            dd = np.hypot(e[:, 0] - px_, e[:, 1] - py_)
            j = int(dd.argmin())
            if dd[j] < bd:
                best, bd = e[j], dd[j]
        if best is not None:
            px_, py_ = best
        ax.plot(px_, py_, "o", ms=ms * 1.6, mfc="white", mec="#111", mew=0.6, zorder=8)
        ax.text(px_ + 0.10, py_ + 0.06, name, fontsize=fs, fontweight=fw, color=col, zorder=8, path_effects=HALO)
        continue
    ax.plot(px_, py_, "o", ms=ms, color="#222", mfc="white" if kind == "hamlet" else "#222", mew=0.3, zorder=8)
    ax.text(px_ + 0.08, py_ + 0.05, name, fontsize=fs, fontweight=fw, color=col, zorder=8, path_effects=HALO)
xy = pts_km(peaks)
reg = region_at(xy)
for r_ in np.unique(reg[reg >= 0]):
    if not is_leaf_reg[r_]:
        continue
    idx = np.nonzero(reg == r_)[0]
    idx = idx[np.argsort(-np.nan_to_num(peaks["ele"].values[idx].astype(float), nan=-1))][:3]
    for (px_, py_), i in zip(map_points(xy[idx], part, mesh, x, region=int(r_)), idx):
        if not np.isfinite(px_):
            continue
        ax.plot(px_, py_, "^", ms=2.0, color="#3b2a1a", zorder=8)
        ele = peaks["ele"].iloc[i]
        ax.text(px_, py_ - 0.06, peaks["name"].iloc[i] + (f"\n{ele:.0f}" if np.isfinite(ele) else ""),
                fontsize=2.6, ha="center", va="top", color="#3b2a1a", zorder=8, path_effects=HALO)
if FULL:  # what the window study leaves out: border, col springs, huts, lakes, leaf names, title
    border = map_lines(geoms_km(access["border"].geometry), part, mesh, x, snap_km=1.0)
    draw(ax, border, colors=(0.55, 0.25, 0.70, 0.45), linewidths=4.0, capstyle="round", zorder=4.8)
    draw(ax, border, colors="#6a2c8c", linewidths=0.5, linestyles=[(0, (4, 1.5, 1, 1.5))], zorder=4.9)
    for t_ in ties:
        a_, b_ = mesh.cracks[t_["crack"]]
        seg = np.array([x[a_], x[b_]])
        road = t_["pin"]["kind"] == "road"
        colr = "#d7301f" if road else "#d0201a"
        ax.plot(seg[:, 0], seg[:, 1], color=colr, lw=0.9, ls="-" if road else (0, (2, 1)), zorder=6)
        ax.plot(seg[:, 0], seg[:, 1], "o", ms=1.3, color=colr, zorder=6)
    for gdf, mk, col, italic in ((feats["huts"], "s", "#c62828", False), (feats["lakes"], None, "#1f5fa8", True)):
        xy = pts_km(gdf)
        sel = in_leaf(xy)
        for (px_, py_), name in zip(map_points(xy[sel], part, mesh, x), gdf["name"].values[sel]):
            if not np.isfinite(px_):
                continue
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
        q_ = map_points(np.array([[rp.x, rp.y]]), part, mesh, x, region=i)[0]
        if np.isfinite(q_[0]):
            name = lf.name.replace("Ruisseau d", "R. d").replace("Ruisseau", "R.").replace("Neste d", "N. d")
            ax.text(q_[0], q_[1], name.upper(), fontsize=3.0, ha="center", va="center", color="#3d2a14",
                    alpha=0.8, style="italic", zorder=7, path_effects=HALO)
    ax.text(VIEW[0] + 0.8, VIEW[3] - 0.8, M["title"], fontsize=9, va="top", color="#3b2f25")
ax.set_xlim(VIEW[0], VIEW[2])
ax.set_ylim(VIEW[1], VIEW[3])
ax.axis("off")
fname = OUT / f"{KEY}_style{'_full' if FULL else ''}{'_' + SCHEMA if SCHEMA != 'none' else ''}{'_' + TAG if TAG else ''}.png"
fig.savefig(fname, dpi=dpi)
plt.close(fig)
print("wrote", fname, vshape)
