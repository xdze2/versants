"""Split a river's catchment into *leaves*: the road-free sub-catchments.

A leaf is a maximal sub-catchment with (almost) no drivable road inside it: the
part of a valley you walk into, upstream of its road head. They come straight
from the DEM:

1. condition the DEM, route D8 flow (:func:`valleespyr.hydro.dem.condition`);
2. rasterize OSM drivable roads onto the same grid, and accumulate them along
   the flow, so every cell knows how many road cells drain through it;
3. a **leaf outlet** is a cell whose upstream holds at most ``road_tol_cells``
   road cells while its downstream neighbour holds more, and whose
   upstream area is at least ``min_area_km2``. Such catchments are disjoint by
   construction (a leaf's downstream is already "roaded", so it cannot sit
   inside another leaf);
4. the **tree** comes from walking each leaf outlet downstream to the river's
   outlet: the cells where two of those paths meet are the junctions.

Two more pieces cover the rest of the catchment: *roaded leaves*, side valleys
a departmental road climbs that hold no walk leaf (otherwise they would have no
branch at all), and *corridors*, the land left in no leaf, split by the tree
edge it drains straight into (valley floors and faces along the branches). On
the poster corridors are the connections: morphed with the rivers, not moved.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio import features
from rasterio.transform import Affine
from scipy import ndimage
from shapely import union_all
from shapely.geometry import LineString, shape

from ..hydro.dem import ConditionedGrid

logger = logging.getLogger(__name__)

Bbox = tuple[float, float, float, float]  # west, south, east, north (WGS84)

# Public roads a car can follow. ``service`` (dam/ski/farm access) and ``track``
# are left out on purpose: they reach far into valleys we still call "walk-in".
DRIVABLE = (
    "motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street"
)

# pysheds default D8 dirmap: N, NE, E, SE, S, SW, W, NW -> (drow, dcol)
_D8 = {64: (-1, 0), 128: (-1, 1), 1: (0, 1), 2: (1, 1), 4: (1, 0), 8: (1, -1), 16: (0, -1), 32: (-1, -1)}


# ------------------------------------------------------------------------ roads


def osm_id(el: dict) -> str:
    """Stable id of an Overpass element: ``n123``, ``w456``, ``r789``."""
    return el["type"][0] + str(el["id"])


def fetch_roads(bbox: Bbox, cache_dir: Path = Path("data/raw/osm")) -> gpd.GeoDataFrame:
    """Drivable OSM roads in ``bbox``, cached as raw Overpass JSON."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    w, s, e, n = (round(v, 4) for v in bbox)
    cache = cache_dir / f"roads_{w}_{s}_{e}_{n}.json"
    if cache.exists() and cache.stat().st_size > 0:
        payload = json.loads(cache.read_text())
    else:
        q = (
            f'[out:json][timeout:120];way["highway"~"^({DRIVABLE})$"]({s},{w},{n},{e});'
            "out tags geom;"
        )
        req = urllib.request.Request(
            "https://overpass-api.de/api/interpreter",
            data=urllib.parse.urlencode({"data": q}).encode(),
            headers={"User-Agent": "valleespyr/0.1"},
        )
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    payload = json.loads(resp.read())
                break
            except Exception as exc:  # noqa: BLE001 - Overpass is flaky, retry
                logger.warning("overpass attempt %d failed: %s", attempt + 1, exc)
                time.sleep(10 * (attempt + 1))
        else:
            raise RuntimeError("Overpass roads query failed")
        cache.write_text(json.dumps(payload))
    recs = []
    for el in payload.get("elements", []):
        pts = [(p["lon"], p["lat"]) for p in el.get("geometry", [])]
        if len(pts) >= 2:
            tags = el.get("tags", {})
            recs.append(
                {"osm": osm_id(el), "highway": tags.get("highway"), "ref": tags.get("ref"),
                 "name": tags.get("name"), "geometry": LineString(pts)}
            )
    return gpd.GeoDataFrame(recs, geometry="geometry", crs="EPSG:4326")


_MAJOR_HW = {"motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link"}


def departmental(roads: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Departmental roads and up: a D/N/A ref (``D 929``, ``N 125``, ``A-138``)
    or a primary-or-larger class. Communal roads (``C``/no ref) are dropped."""
    ref = roads["ref"].fillna("").str.upper().str.strip()
    # French D/N/A refs; Spanish N-/A- and Catalan regional C- (hyphen only:
    # a French "C 3" is a communal road)
    by_ref = ref.str.match(r"^(R?D|R?N|A)[\s\-]?\d") | ref.str.match(r"^C-\d")
    return roads[by_ref | roads["highway"].isin(_MAJOR_HW)]


# ------------------------------------------------------------------------ model


@dataclass
class Leaf:
    id: int
    row: int
    col: int
    lon: float
    lat: float
    area_km2: float
    polygon: Any  # shapely, EPSG:4326
    name: str | None = None
    z_outlet: float | None = None
    contours: list = field(default_factory=list)  # [(level_m, geom 4326)]
    kind: str = "walk"  # walk: road-free · road: roaded side valley holding no walk leaf
    river: str | None = None  # which river's tree it belongs to (see merge_trees)


@dataclass
class LeafTree:
    """Leaves plus the junction tree linking them down to the river's outlet.

    ``nodes`` maps a node key to ``{"lon", "lat", "children": [...]}``; leaf
    nodes are keyed ``"L<id>"``, junctions ``"J<row>_<col>"``, the outlet
    ``"root"``. ``paths`` holds each tree edge's downstream cell path as
    (lon, lat) coordinates, keyed ``(child, parent)``.
    """

    leaves: list[Leaf]
    nodes: dict[str, dict]
    paths: dict[tuple[str, str], list[tuple[float, float]]] = field(default_factory=dict)
    catchment: Any = None  # whole-river polygon
    # land in no leaf, split by the tree edge it drains straight into: the
    # valley floors and faces the branches run through, keyed (child, parent)
    corridors: dict[tuple[str, str], Any] = field(default_factory=dict)
    # node key -> river name, for trees merged from several rivers (merge_trees);
    # empty for a single river
    river_of: dict[str, str] = field(default_factory=dict)


def merge_trees(trees: dict[str, LeafTree]) -> LeafTree:
    """Several rivers as one tree with one root per river (``root:<name>``).

    The trees must come from the same conditioned grid (junction keys are
    grid cells, so they stay unique). Leaves are renumbered; each leaf, node
    and corridor keeps its river in ``Leaf.river`` / ``river_of``."""
    from dataclasses import replace

    leaves, nodes, paths, corridors, river_of, cats = [], {}, {}, {}, {}, []
    for name, t in trees.items():
        ren = {}
        for lf in t.leaves:
            new = replace(lf, id=len(leaves), river=name)
            ren[f"L{lf.id}"] = f"L{new.id}"
            leaves.append(new)
        ren["root"] = f"root:{name}"

        def k(key, ren=ren):
            return ren.get(key, key)

        for key, nd in t.nodes.items():
            if k(key) in nodes:
                raise ValueError(f"node {key} of {name} already in another river")
            nd = dict(nd, children=[k(c) for c in nd["children"]])
            if "leaf" in nd:
                nd["leaf"] = int(k(key)[1:])
            nodes[k(key)] = nd
            river_of[k(key)] = name
        paths |= {(k(a), k(b)): pts for (a, b), pts in t.paths.items()}
        corridors |= {(k(a), k(b)): g for (a, b), g in t.corridors.items()}
        cats.append(t.catchment)
    return LeafTree(leaves=leaves, nodes=nodes, paths=paths, catchment=union_all(cats), corridors=corridors,
                    river_of=river_of)


# ------------------------------------------------------------------------ helpers


def _downstream_index(fdir: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Row/col of each cell's D8 downstream neighbour (-1 where none)."""
    h, w = fdir.shape
    rr, cc = np.indices(fdir.shape)
    dr = np.zeros_like(fdir, dtype=np.int64)
    dc = np.zeros_like(fdir, dtype=np.int64)
    valid = np.zeros(fdir.shape, bool)
    for code, (r, c) in _D8.items():
        m = fdir == code
        dr[m], dc[m], valid[m] = r, c, True
    nr, nc = rr + dr, cc + dc
    valid &= (nr >= 0) & (nr < h) & (nc >= 0) & (nc < w)
    nr[~valid] = -1
    nc[~valid] = -1
    return nr, nc


def _cell_area_km2(grid, shape_: tuple[int, int]) -> np.ndarray:
    """Per-cell area (km²) of a lat/lon grid, varying with latitude by row."""
    a = grid.affine
    lats = a.f + (np.arange(shape_[0]) + 0.5) * a.e
    dy = abs(a.e) * 111.32
    dx = a.a * 111.32 * np.cos(np.radians(lats))
    return np.repeat((dx * dy)[:, None], shape_[1], axis=1)


def _first_mark_downstream(mark: np.ndarray, nxt: np.ndarray, cells: np.ndarray) -> np.ndarray:
    """For each cell (flat index) in ``cells``: ``mark`` (>= 0) of the first
    marked cell on its D8 path downstream, itself included; -1 if none.
    ``nxt`` is each cell's downstream cell (-1 at a sink). Pointer jumping:
    marked cells are settled first, so a jump never skips one."""
    own = mark.copy()
    done = mark >= 0
    ptr = nxt.copy()
    todo = cells[~done[cells]]
    while len(todo):
        p = ptr[todo]
        end = p < 0
        hit = ~end & done[np.maximum(p, 0)]
        own[todo[hit]] = own[p[hit]]
        settled = end | hit
        done[todo[settled]] = True
        todo = todo[~settled]
        ptr[todo] = ptr[ptr[todo]]
    return own


def _leaf_labels(outlets: list[tuple[int, int, str]], nxt: np.ndarray, cells: np.ndarray,
                 shape_: tuple[int, int]) -> np.ndarray:
    """(H, W) index into ``outlets`` of the leaf each cell drains into, -1 in
    none. Leaf catchments never nest (a walk outlet's whole catchment is
    road-free; a roaded one holds no walk leaf), so one label per cell."""
    mark = np.full(shape_[0] * shape_[1], -1, np.int32)
    for i, (r, c, _k) in enumerate(outlets):
        mark[r * shape_[1] + c] = i
    return _first_mark_downstream(mark, nxt, cells).reshape(shape_)


def _mask_polygon(mask: np.ndarray, transform, simplify_deg: float) -> Any:
    shapes = features.shapes(mask.astype(np.uint8), mask=mask, transform=transform)
    polys = [shape(g) for g, v in shapes if v == 1]
    poly = max(polys, key=lambda p: p.area)
    return poly.buffer(0).simplify(simplify_deg)


def _river_window(cg: ConditionedGrid, river_mask: np.ndarray) -> tuple[ConditionedGrid, tuple[slice, slice]]:
    """The conditioned grid cut to the river's bounding box (plus one cell).
    A catchment takes no inflow from outside, so accumulation inside the
    window equals accumulation on the whole grid. Flow outside the catchment
    is blanked (nodata): edge cells would otherwise drain off the window,
    which pysheds cannot index."""
    from pysheds.grid import Grid
    from pysheds.sview import Raster, ViewFinder

    rows, cols = np.nonzero(river_mask.any(axis=1))[0], np.nonzero(river_mask.any(axis=0))[0]
    h, w = river_mask.shape
    win = (slice(max(rows[0] - 1, 0), min(rows[-1] + 2, h)), slice(max(cols[0] - 1, 0), min(cols[-1] + 2, w)))
    shape_ = (win[0].stop - win[0].start, win[1].stop - win[1].start)
    vf = ViewFinder(affine=cg.grid.affine * Affine.translation(win[1].start, win[0].start), shape=shape_,
                    nodata=cg.fdir.nodata, crs=cg.grid.crs)
    fd = np.array(np.asarray(cg.fdir)[win])
    fd[~river_mask[win]] = cg.fdir.nodata
    fdir = Raster(fd, viewfinder=vf)
    acc = np.asarray(cg.acc)[win]
    return ConditionedGrid(grid=Grid(viewfinder=vf), fdir=fdir, acc=acc, crs=cg.crs,
                           depression_fill_frac=cg.depression_fill_frac), win


# ------------------------------------------------------------------------ main


def extract_leaves(
    cg: ConditionedGrid,
    dem_path: Path,
    roads: gpd.GeoDataFrame,
    outlet_lonlat: tuple[float, float],
    *,
    min_area_km2: float = 3.0,
    road_tol_cells: int = 10,
    simplify_m: float = 100.0,
    roaded_min_km2: float | None = 4.0,
) -> LeafTree:
    """See the module docstring. With ``roaded_min_km2`` set, the land left
    over is also searched for **roaded leaves**: maximal side catchments of at
    least that area that hold no walk leaf and drain into the tree (a valley
    a departmental road climbs to its col). Without them those valleys have no
    branch at all and show up as holes."""
    grid = cg.grid
    acc_cells = np.asarray(cg.acc)
    transform = grid.affine
    simplify_deg = simplify_m / 111_320

    # 1. whole-river catchment (snap the outlet to the strongest channel nearby)
    # (numpy snap: the max-accumulation cell within ~300 m of the given point)
    c0, r0 = (~transform) * outlet_lonlat
    r0, c0, rad = int(r0), int(c0), 10
    near = acc_cells[r0 - rad : r0 + rad + 1, c0 - rad : c0 + rad + 1]
    dr, dc = np.unravel_index(int(np.argmax(near)), near.shape)
    o_row, o_col = r0 - rad + int(dr), c0 - rad + int(dc)
    x0, y0 = transform * (o_col + 0.5, o_row + 0.5)
    # index addressing: xytype="coordinate" rounds to a neighbouring cell
    river_mask = np.asarray(grid.catchment(x=o_col, y=o_row, fdir=cg.fdir, xytype="index")).astype(bool)

    # everything below runs on the river's own window; rows / cols / keys
    # handed out stay in whole-grid cells (R0, C0 offset), so rivers merge
    cg, win = _river_window(cg, river_mask)
    river_mask = np.ascontiguousarray(river_mask[win])
    R0, C0 = win[0].start, win[1].start
    o_row, o_col = o_row - R0, o_col - C0
    grid = cg.grid
    fdir = np.asarray(cg.fdir)
    h, w = fdir.shape
    transform = grid.affine
    cell_km2 = _cell_area_km2(grid, (h, w))
    logger.info("river window %dx%d cells", h, w)

    # 2. upstream area (km²) and upstream road cells, both via weighted accumulation
    from pysheds.sview import Raster

    def accumulate(weights: np.ndarray) -> np.ndarray:
        r = Raster(weights.astype(np.float64), viewfinder=grid.viewfinder)
        return np.asarray(grid.accumulation(cg.fdir, weights=r))

    area = accumulate(cell_km2)
    road_raster = features.rasterize(
        ((g, 1) for g in roads.geometry), out_shape=(h, w), transform=transform, all_touched=True, dtype=np.uint8
    )
    road_acc = accumulate(road_raster.astype(np.float64))
    logger.info("%d road cells in grid", int(road_raster.sum()))

    # 3. leaf outlets
    nr, nc = _downstream_index(fdir)
    has_down = nr >= 0
    down_road = np.full(fdir.shape, np.inf)
    down_road[has_down] = road_acc[nr[has_down], nc[has_down]]
    is_outlet = (
        river_mask
        & (road_acc <= road_tol_cells)
        & (down_road > road_tol_cells)
        & (area >= min_area_km2)
    )
    rows, cols = np.nonzero(is_outlet)
    logger.info("%d leaf outlets (min %.1f km², road tol %d cells)", len(rows), min_area_km2, road_tol_cells)
    outlets = [(int(r), int(c), "walk") for r, c in sorted(zip(rows, cols, strict=True), key=lambda rc: -area[rc])]

    # leaf catchments as one label raster (a mask per leaf would cost a grid each)
    nxt = np.where(has_down, nr * w + nc, -1).ravel()
    cells = np.flatnonzero(river_mask.ravel())
    lab = _leaf_labels(outlets, nxt, cells, (h, w))
    if roaded_min_km2:
        leaf_up = accumulate((lab >= 0).astype(np.float64))
        down_leaf = np.zeros(fdir.shape)
        down_leaf[has_down] = leaf_up[nr[has_down], nc[has_down]]
        is_road_outlet = river_mask & (leaf_up == 0) & (down_leaf > 0) & (area >= roaded_min_km2)
        rr, rc_ = np.nonzero(is_road_outlet)
        logger.info("%d roaded leaves (min %.1f km²)", len(rr), roaded_min_km2)
        for r, c in sorted(zip(rr, rc_, strict=True), key=lambda x: -area[x]):
            outlets.append((int(r), int(c), "road"))
        lab = _leaf_labels(outlets, nxt, cells, (h, w))
    boxes = ndimage.find_objects(lab + 1)  # leaf i: rows / cols of its bounding box

    with rasterio.open(dem_path) as src:
        dem = src.read(1, window=((win[0].start, win[0].stop), (win[1].start, win[1].stop)))

    leaves: list[Leaf] = []
    for i, (r, c, kind) in enumerate(outlets):
        lon, lat = transform * (c + 0.5, r + 0.5)
        br, bc = boxes[i]
        m = lab[br, bc] == i
        leaves.append(
            Leaf(
                id=i,
                row=int(r) + R0,
                col=int(c) + C0,
                lon=float(lon),
                lat=float(lat),
                area_km2=float(area[r, c]),
                polygon=_mask_polygon(m, transform * Affine.translation(bc.start, br.start), simplify_deg),
                z_outlet=float(dem[r, c]),
                kind=kind,
            )
        )

    # 4. junction tree: walk each leaf outlet downstream to the river outlet
    paths_cells: dict[int, list[tuple[int, int]]] = {}
    visits: dict[tuple[int, int], int] = {}
    for lf in leaves:
        r, c = lf.row - R0, lf.col - C0
        path = [(r, c)]
        while (r, c) != (o_row, o_col) and nr[r, c] >= 0 and river_mask[nr[r, c], nc[r, c]]:
            r, c = int(nr[r, c]), int(nc[r, c])
            path.append((r, c))
        paths_cells[lf.id] = path
        for cell in path[1:]:
            visits[cell] = visits.get(cell, 0) + 1

    # a junction is a cell reached from >=2 distinct upstream cells used by paths
    preds: dict[tuple[int, int], set] = {}
    for path in paths_cells.values():
        for a, b in zip(path[:-1], path[1:], strict=True):
            preds.setdefault(b, set()).add(a)
    junctions = {cell for cell, ps in preds.items() if len(ps) >= 2}
    root_cell = (o_row, o_col)

    def key(cell):
        return "root" if cell == root_cell else f"J{cell[0] + R0}_{cell[1] + C0}"

    def lonlat(cell):
        x, y = transform * (cell[1] + 0.5, cell[0] + 0.5)
        return (float(x), float(y))

    nodes: dict[str, dict] = {"root": {"lon": lonlat(root_cell)[0], "lat": lonlat(root_cell)[1], "children": []}}
    edge_paths: dict[tuple[str, str], list] = {}
    edge_cells: dict[tuple[str, str], list] = {}
    for lf in leaves:
        path = paths_cells[lf.id]
        child = f"L{lf.id}"
        nodes[child] = {"lon": lf.lon, "lat": lf.lat, "children": [], "leaf": lf.id}
        seg = [path[0]]
        for cell in path[1:]:
            seg.append(cell)
            if cell in junctions or cell == root_cell:
                parent = key(cell)
                if parent not in nodes:
                    ll = lonlat(cell)
                    nodes[parent] = {"lon": ll[0], "lat": ll[1], "children": [], "z": float(dem[cell])}
                if (child, parent) not in edge_paths:
                    nodes[parent]["children"].append(child)
                    edge_paths[(child, parent)] = [lonlat(x) for x in seg]
                    edge_cells[(child, parent)] = seg[:-1] if parent != "root" else seg
                child, seg = parent, [cell]
        if path[-1] != root_cell:
            logger.warning("leaf %d path stopped short of the outlet", lf.id)

    # 5. corridors: every cell in no leaf goes to the first tree-edge cell its
    # flow reaches (pointer doubling down the D8 graph)
    in_leaf = lab >= 0
    del lab
    edges = list(edge_cells)
    label = np.full(h * w, -1, np.int64)
    for i, e in enumerate(edges):
        for r, c in edge_cells[e]:
            label[r * w + c] = i
    nxt = np.where(nr >= 0, nr * w + nc, -1).ravel()
    todo = np.flatnonzero(river_mask.ravel() & ~in_leaf.ravel() & (label < 0))
    own = np.full(h * w, -1, np.int64)
    own[label >= 0] = label[label >= 0]
    jump = nxt.copy()
    for _ in range(40):
        if len(todo) == 0:
            break
        j = jump[todo]
        hit = (j >= 0) & (label[np.maximum(j, 0)] >= 0)
        own[todo[hit]] = label[j[hit]]
        rest = todo[~hit & (j >= 0)]  # j < 0: drains off the grid, never assigned
        jj = jump[jump[rest]]
        jump[rest] = np.where(jj >= 0, jj, jump[rest])
        todo = rest
    own = own.reshape(h, w)
    own[~river_mask | in_leaf] = -1
    corridors = {}
    for i, e in enumerate(edges):
        m = own == i
        if m.sum() < 20:
            continue
        shapes = features.shapes(m.astype(np.uint8), mask=m, transform=transform)
        polys = [shape(g).buffer(0) for g, v in shapes if v == 1]
        polys = [p for p in polys if p.area > 30 * abs(transform.a * transform.e)]
        if polys:
            corridors[e] = union_all(polys).simplify(simplify_deg)
    logger.info("corridors: %d edges, %.0f%% of the land in no leaf assigned",
                len(corridors), 100 * (own >= 0).sum() / max(1, (river_mask & ~in_leaf).sum()))

    catchment = _mask_polygon(river_mask, transform, simplify_deg)
    return LeafTree(leaves=leaves, nodes=nodes, paths=edge_paths, catchment=catchment, corridors=corridors)


def fetch_waterways(bbox: Bbox, cache_dir: Path = Path("data/raw/osm")) -> gpd.GeoDataFrame:
    """Named OSM rivers and streams in ``bbox`` (both sides of the border)."""
    from .access import _overpass

    w, s, e, n = (round(v, 4) for v in bbox)
    q = f'[out:json][timeout:180];way["waterway"~"^(river|stream)$"]["name"]({s},{w},{n},{e});out tags geom;'
    payload = _overpass(q, cache_dir / f"waterways_{w}_{s}_{e}_{n}.json")
    recs = [{"osm": osm_id(el), "name": el["tags"]["name"],
             "geometry": LineString([(p["lon"], p["lat"]) for p in el["geometry"]])}
            for el in payload.get("elements", []) if len(el.get("geometry", [])) >= 2]
    return gpd.GeoDataFrame(recs, geometry="geometry", crs=4326)


def name_leaves(tree: LeafTree, lines: gpd.GeoDataFrame, column: str = "cpx_toponyme_de_cours_d_eau") -> None:
    """Name each leaf after the named watercourse with most length inside it
    (IGN tronçons by default; pass ``fetch_waterways`` output and ``"name"``)."""
    t = lines[lines[column].notna()].to_crs(2154)
    t = t[t[column].astype(str).str.strip().ne("")]
    for lf in tree.leaves:
        poly = gpd.GeoSeries([lf.polygon], crs=4326).to_crs(2154).iloc[0]
        sub = t[t.intersects(poly)]
        if sub.empty:
            continue
        lens = sub.geometry.intersection(poly).length.groupby(sub[column]).sum()
        lf.name = str(lens.idxmax())


def leaf_contours(tree: LeafTree, dem_path: Path, *, interval: float = 100.0, smooth_cells: float = 1.5) -> None:
    """Fill each leaf's ``contours``: DEM isolines every ``interval`` m, clipped to the leaf."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from rasterio.windows import from_bounds
    from scipy.ndimage import gaussian_filter
    from shapely.geometry import MultiLineString

    with rasterio.open(dem_path) as src:
        for lf in tree.leaves:
            w, s, e, n = lf.polygon.buffer(0.002).bounds
            win = from_bounds(w, s, e, n, transform=src.transform).round_offsets().round_lengths()
            z = gaussian_filter(src.read(1, window=win).astype(float), smooth_cells)
            tr = src.window_transform(win)
            xs = tr.c + (np.arange(z.shape[1]) + 0.5) * tr.a
            ys = tr.f + (np.arange(z.shape[0]) + 0.5) * tr.e
            levels = np.arange(np.ceil(z.min() / interval) * interval, z.max(), interval)
            if len(levels) == 0:
                continue
            fig, ax = plt.subplots()
            cs = ax.contour(xs, ys, z, levels=levels)
            lf.contours = []
            for lev, segs in zip(cs.levels, cs.allsegs, strict=True):
                lines = [s for s in segs if len(s) >= 2]
                if not lines:
                    continue
                g = MultiLineString(lines).intersection(lf.polygon)
                if not g.is_empty:
                    lf.contours.append((float(lev), g))
            plt.close(fig)
