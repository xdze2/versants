"""The poster as a vector dataset, in paper millimetres: what every backend draws.

:func:`build` turns a solved :class:`~.sheet.Sheet` and its :class:`~.layers.Layers`
into GeoDataFrames in **page mm** (x east, y north, origin at the page's
lower left corner), each row with a stable ``id`` so hand patches can target it:

* ``leaves``, ``flat`` (the junction land, per corridor; ``flat_edge`` its
  outline), ``cracks`` and their ``grid``,
  ``shadows`` (each leaf, lifted, throws one on the paper);
* lines: ``rivers``, ``roads`` (or the road diagram on the junction land),
  ``streams``, ``paths``, ``border``, ``ties``;
* points: ``places``, ``peaks``, ``huts``, ``lakes``;
* ``labels``: one row per label, anchor point plus offset in pt, font and the
  id of what it names.

Ids: OSM elements ``n123`` / ``w456``, IGN tronçons ``ign:<cleabs>``, leaves
``leaf:<lon>,<lat>`` of their outlet, corridors and rivers by their tree edge.

:func:`write` stores them as one GeoPackage plus a JSON sidecar (page size,
scale, frame). The leaves' relief stays a raster, cut to ``leaves``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from pyproj import Transformer

from ..hydro.dem import fetch_dem_s3
from . import schematic as sch
from .layers import N_ROAD_CLASSES, Layers, rivers_km, road_class
from .overlays import short
from .sheet import Sheet, pts_km
from .spread import _km
from .style import StyleParams, full_window

logger = logging.getLogger(__name__)

_TO_LL = Transformer.from_crs(2154, 4326, always_xy=True)


@dataclass
class Frame:
    """Deformed km -> page mm."""

    x0: float  # deformed km at the page's left edge
    y0: float  # ... and bottom edge
    km_per_mm: float
    width_mm: float
    height_mm: float

    @classmethod
    def of(cls, sheet: Sheet, km_per_mm: float) -> Frame:
        w = full_window(sheet)
        return cls(w[0], w[1], km_per_mm, (w[2] - w[0]) / km_per_mm, (w[3] - w[1]) / km_per_mm)

    def mm(self, xy: np.ndarray) -> np.ndarray:
        return (np.asarray(xy) - (self.x0, self.y0)) / self.km_per_mm


# ------------------------------------------------------------------ outlines


def _boundary_edges(tris: np.ndarray, group: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Directed edges (a, b) of the triangles that no triangle of the same
    group shares (counter-clockwise triangles: an inner edge appears once each
    way), and the group of each."""
    a = tris.ravel()
    b = np.roll(tris, -1, axis=1).ravel()
    g = np.repeat(group, 3).astype(np.int64)
    key = (g * n + a) * n + b
    rev = (g * n + b) * n + a
    m = ~np.isin(key, rev)
    return np.column_stack([a[m], b[m]]), g[m]


def _chaikin(ring: np.ndarray, it: int) -> np.ndarray:
    """Corner cutting of a closed ring (first point not repeated)."""
    for _ in range(it):
        nxt = np.roll(ring, -1, axis=0)
        ring = np.column_stack([0.75 * ring + 0.25 * nxt, 0.25 * ring + 0.75 * nxt]).reshape(-1, 2)
    return ring


def smooth(geom, tol: float, it: int = 3):
    """Staircase of mesh cells -> soft outline: simplify by ``tol``, cut corners."""
    out = []
    for p in getattr(geom, "geoms", [geom]):
        p = p.simplify(tol)
        if p.is_empty or p.geom_type != "Polygon":
            continue
        shell = _chaikin(np.asarray(p.exterior.coords)[:-1], it)
        holes = [_chaikin(np.asarray(r.coords)[:-1], it) for r in p.interiors if len(r.coords) > 3]
        out.append(shapely.make_valid(shapely.Polygon(shell, holes)))
    return shapely.union_all(out) if out else shapely.Polygon()


def snap_grid(geom, step: float, offset=(0.0, 0.0)):
    """Outline on the lattice ``offset + step·k``: every edge along a grid line or
    a 45° diagonal between adjacent nodes. Rings are densified first so that
    consecutive vertices land on the same or neighbouring nodes; parts narrower
    than about a step collapse."""
    if geom.is_empty:
        return geom
    off = np.asarray(offset, float)
    g = shapely.transform(shapely.segmentize(geom, step / 2), lambda xy: xy - off)
    g = shapely.make_valid(shapely.set_precision(g, step))
    g = shapely.transform(g, lambda xy: xy + off)
    parts = [q for q in getattr(g, "geoms", [g]) if q.geom_type in ("Polygon", "MultiPolygon")]
    return shapely.simplify(shapely.union_all(parts), 0) if parts else shapely.Polygon()


def _partition(flat, polys: dict[int, object]) -> dict[int, object]:
    """``flat`` split among the regions ``polys``: each its own part of it, the
    rest (outside every region) to the nearest one."""
    keys = list(polys)
    geoms = [polys[k] for k in keys]
    out = {k: [shapely.intersection(flat, g)] for k, g in zip(keys, geoms, strict=True)}
    rest = shapely.difference(flat, shapely.union_all(geoms))
    pieces = [q for q in getattr(rest, "geoms", [rest]) if not q.is_empty]
    if pieces:
        near = shapely.STRtree(geoms).nearest(pieces)
        for q, i in zip(pieces, near, strict=True):
            out[keys[int(i)]].append(q)
    return {k: shapely.union_all(v) for k, v in out.items()}


def _areas(segs_mm: np.ndarray, group: np.ndarray) -> dict[int, object]:
    """Group -> polygon built from its boundary segments."""
    order = np.argsort(group, kind="stable")
    gs, start = np.unique(group[order], return_index=True)
    out = {}
    for g, a, b in zip(gs, start, np.r_[start[1:], len(order)], strict=True):
        lines = shapely.multilinestrings(shapely.linestrings(segs_mm[order[a:b]]))
        # noded first: where the solve folded a triangle the outline crosses itself
        out[int(g)] = shapely.make_valid(shapely.build_area(shapely.node(lines)))
    return out


# ------------------------------------------------------------------ shadows


def _vertex_height(sheet: Sheet, bbox, idx: np.ndarray) -> np.ndarray:
    """DEM height (m) at the rest position of mesh vertices ``idx``."""
    lon, lat = _TO_LL.transform(*(sheet.mesh.rest[idx] * 1000).T)
    with rasterio.open(fetch_dem_s3(bbox)) as src:
        z = src.read(1)
        r, c = rasterio.transform.rowcol(src.transform, lon, lat)
    r = np.clip(np.asarray(r), 0, z.shape[0] - 1)
    c = np.clip(np.asarray(c), 0, z.shape[1] - 1)
    return z[r, c].astype(float)


def _shadows(sheet, bbox, fr: Frame, edges, egroup, p: StyleParams) -> dict[int, object]:
    """Per leaf region: the sweep of its outline away from the sun. Each rim
    vertex stands ``lift`` plus ``vs`` times its height over the leaf's outlet
    above the paper, so summits on the rim throw long shadows and cols short
    ones (the raster's height field, read on the rim only)."""
    az, alt = np.radians(p.az), np.radians(p.alt)
    away = -np.array([np.sin(az), np.cos(az)])  # shadow direction, deformed frame (east, north)
    verts = np.unique(edges)
    z = dict(zip(verts.tolist(), _vertex_height(sheet, bbox, verts), strict=True))
    za = np.array([z[v] for v in edges[:, 0]])
    zb = np.array([z[v] for v in edges[:, 1]])
    z_out = np.array([sheet.tree.leaves[int(sheet.part.keys[g][1:])].z_outlet for g in egroup])

    def length_mm(zv):
        km = (p.lift + p.vs * np.maximum(zv - z_out, 0.0)) / 1000 / np.tan(alt)
        return np.minimum(km, 8.0) / fr.km_per_mm

    A, B = fr.mm(sheet.x[edges[:, 0]]), fr.mm(sheet.x[edges[:, 1]])
    da, db = length_mm(za)[:, None] * away, length_mm(zb)[:, None] * away
    quads = shapely.convex_hull(shapely.multipoints(np.stack([A, B, B + db, A + da], axis=1)))
    out = {}
    order = np.argsort(egroup, kind="stable")
    gs, start = np.unique(egroup[order], return_index=True)
    for g, a, b in zip(gs, start, np.r_[start[1:], len(order)], strict=True):
        out[int(g)] = shapely.union_all(quads[order[a:b]])
    return out


# ------------------------------------------------------------------ build


def _gdf(rows: list[dict]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=None) if rows else gpd.GeoDataFrame(
        {"id": [], "geometry": []}, geometry="geometry", crs=None)


def _lines(pieces, src, ids, fr: Frame, **cols) -> list[dict]:
    rows = []
    for ln, s in zip(pieces, src, strict=True):
        if len(ln) >= 2:
            rows.append({"id": ids[s], **{k: v[s] for k, v in cols.items()},
                         "geometry": shapely.LineString(fr.mm(ln))})
    return rows


def _flat_hues(rows: list[dict], flat, tree, p: StyleParams) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """The junction land per corridor, and its outline. With ``p.branch_share``,
    each corridor takes the hue of its branch of the tree (:mod:`.branches`):
    columns ``branch``, ``level``, ``river``, ``name``, ``fill``; the outline is
    cut per branch, in the same hue darker (column ``color``)."""
    edge = shapely.boundary(flat)
    if p.branch_share <= 0 or not rows:
        return _gdf(rows), _gdf([{"id": "flat_edge", "geometry": edge}])
    from .branches import PALETTE, branches, colour, hexrgb

    of, groups = branches(tree, p.branch_share)
    for r in rows:
        child, parent = r["key"][2:].split(">", 1)
        b = groups[of[(child, parent)]]
        r.update(branch=b.id, level=b.level, river=b.river, name=b.name)
    per = {}
    for r in rows:
        per.setdefault(r["branch"], []).append(r["geometry"])
    per = {g: shapely.union_all(v) for g, v in per.items()}
    hue = colour(per, {g: q.area for g, q in per.items()}, near=3.0)
    for r in rows:
        r["fill"] = hexrgb(PALETTE[hue[r["branch"]]])
    eps = 1e-3
    erows = []
    for g in sorted(per, key=lambda g: -per[g].area):  # larger branches own their shared edge
        e = shapely.intersection(edge, shapely.buffer(per[g], eps))
        edge = shapely.difference(edge, e)
        if not e.is_empty:
            erows.append({"id": f"flat_edge:{g}", "branch": g, "color": hexrgb(PALETTE[hue[g]], 0.55), "geometry": e})
    logger.info("junction land: %d branch groups (%d trunks)", len(per), sum(groups[g].level == 0 for g in per))
    return _gdf(rows), _gdf(erows)


def build(sheet: Sheet, lay: Layers, m: dict, p: StyleParams, km_per_mm: float) -> tuple[dict, Frame]:
    """Every layer of the poster in page mm (see the module docstring)."""
    fr = Frame.of(sheet, km_per_mm)
    mesh, part, tree = sheet.mesh, sheet.part, sheet.tree
    n = len(mesh.rest)
    tol = 0.5 * part.h / km_per_mm  # half a mesh cell, in mm
    is_leaf_reg = sheet.is_leaf_reg
    L: dict[str, gpd.GeoDataFrame] = {}

    # --- regions: leaves, junction land, cracks, grid, shadows
    e_reg, g_reg = _boundary_edges(mesh.tris, mesh.tri_region, n)
    seg = np.stack([fr.mm(sheet.x[e_reg[:, 0]]), fr.mm(sheet.x[e_reg[:, 1]])], axis=1)
    reg_poly = _areas(seg, g_reg)
    # where folds overlap, the outline misses some: those regions as the union of their triangles
    P = fr.mm(sheet.x)[mesh.tris]
    tri_a = 0.5 * np.abs((P[:, 1, 0] - P[:, 0, 0]) * (P[:, 2, 1] - P[:, 0, 1])
                         - (P[:, 2, 0] - P[:, 0, 0]) * (P[:, 1, 1] - P[:, 0, 1]))
    reg_a = np.bincount(mesh.tri_region, weights=tri_a, minlength=len(part.keys))
    for r in range(len(part.keys)):
        if reg_a[r] > 0 and abs(reg_poly.get(r, shapely.Polygon()).area - reg_a[r]) > 0.02 * reg_a[r]:
            reg_poly[r] = shapely.union_all(shapely.polygons(P[mesh.tri_region == r]), grid_size=1e-6)
            logger.info("region %s: outline from its triangles", part.keys[r])
    # the land: the regions together (their outlines overlap where a crack stays shut)
    land = smooth(shapely.union_all(list(reg_poly.values()), grid_size=1e-6), tol)

    rows = []
    for r, poly in reg_poly.items():
        if not is_leaf_reg[r]:
            continue
        lf = tree.leaves[int(part.keys[r][1:])]
        rows.append({"id": f"leaf:{lf.lon:.4f},{lf.lat:.4f}", "key": part.keys[r], "kind": lf.kind,
                     "name": lf.name, "river": lf.river, "z_outlet": lf.z_outlet, "area_km2": lf.area_km2,
                     "geometry": smooth(poly, tol)})
    L["leaves"] = _gdf(rows)
    leaves_u = shapely.union_all(L["leaves"].geometry.values)
    corr = {r: poly for r, poly in reg_poly.items() if not is_leaf_reg[r]}
    if p.flat_snap > 0:  # the junction land on the crack grid, against the smoothed leaves
        step = p.grid_mm / p.flat_snap
        off = (np.mod(-fr.x0 / km_per_mm, p.grid_mm), np.mod(-fr.y0 / km_per_mm, p.grid_mm))
        raw = shapely.union_all(list(corr.values()), grid_size=1e-6)
        # a step into the leaves first (never across a crack), so the snapped outline
        # does not pull back off their edge
        into = shapely.union_all([leaves_u, *(q for r, q in reg_poly.items() if is_leaf_reg[r])], grid_size=1e-6)
        raw = shapely.union(raw, shapely.intersection(shapely.buffer(raw, step), into))
        flat = shapely.difference(snap_grid(raw, step, off), leaves_u)
        land = shapely.union(flat, leaves_u)
    else:
        flat = shapely.difference(land, leaves_u)
    rows = []
    for r, g in _partition(flat, corr).items():
        if not g.is_empty:
            rows.append({"id": f"corr:{part.keys[r]}", "key": part.keys[r], "geometry": g})
    L["flat"], L["flat_edge"] = _flat_hues(rows, flat, tree, p)

    close = p.close_km / km_per_mm
    # the closing needs only a coarse land: on the smoothed one GEOS takes GBs
    coarse = shapely.simplify(land, tol)
    hull = shapely.union_all([shapely.buffer(shapely.buffer(coarse, close, quad_segs=4), -close, quad_segs=4),
                              land])
    cracks = shapely.difference(hull, land)
    L["cracks"] = _gdf([{"id": f"crack:{i}", "geometry": g} for i, g in enumerate(getattr(cracks, "geoms", [cracks]))
                        if g.area > tol * tol])
    # the grid: GRID_MM on the page, fixed to the deformed frame (as the raster's)
    g_mm = p.grid_mm
    x0, y0, x1, y1 = shapely.bounds(cracks)
    kx0 = np.floor((x0 * km_per_mm + fr.x0) / (g_mm * km_per_mm))
    xs = (np.arange(kx0, kx0 + (x1 - x0) / g_mm + 2) * g_mm * km_per_mm - fr.x0) / km_per_mm
    ky0 = np.floor((y0 * km_per_mm + fr.y0) / (g_mm * km_per_mm))
    ys = (np.arange(ky0, ky0 + (y1 - y0) / g_mm + 2) * g_mm * km_per_mm - fr.y0) / km_per_mm
    grid = shapely.multilinestrings([*([(x, y0), (x, y1)] for x in xs), *([(x0, y), (x1, y)] for y in ys)])
    L["grid"] = _gdf([{"id": "grid", "geometry": shapely.intersection(grid, cracks)}])

    leaf_tri = is_leaf_reg[g_reg]
    sh = _shadows(sheet, m["bbox"], fr, e_reg[leaf_tri], g_reg[leaf_tri], p)
    shadow = shapely.difference(shapely.union_all(list(sh.values())), leaves_u)
    shadow = smooth(shapely.intersection(shadow, hull.buffer(close)), tol)
    L["shadows"] = _gdf([{"id": f"shadow:{i}", "geometry": g} for i, g in enumerate(getattr(shadow, "geoms", [shadow]))
                         if g.area > tol * tol])
    logger.info("regions: %d leaves, %d corridors, %d cracks, %d shadow parts", len(L["leaves"]), len(L["flat"]),
                len(L["cracks"]), len(L["shadows"]))

    # --- lines
    rv = rivers_km(tree, part.h / 3)
    rv_ids = [f"river:{c}>{pa}" for c, pa in tree.paths]
    rv_river = [tree.river_of.get(c, "") for c, _ in tree.paths]
    diagram_edges: list[np.ndarray] = []  # deformed km
    rcls = road_class(lay.roads)
    road_km = sheet.geoms_km(lay.roads.geometry)  # one or more pieces per road
    road_of = np.repeat(np.arange(len(lay.roads)), [len(getattr(g, "geoms", [g])) for g in lay.roads.geometry])
    road_ids = lay.roads["osm"].values[road_of]
    road_k = rcls[road_of]
    road_ref = lay.roads["ref"].values[road_of]
    if p.schema == "none":
        pcs, src = sheet.lines(road_km, return_src=True)
        rows = _lines(pcs, src, road_ids, fr, cls=road_k, ref=road_ref)
        rpcs, rsrc = sheet.lines(rv, return_src=True)
        rrows = _lines(rpcs, rsrc, rv_ids, fr, river=rv_river)
    else:  # leaves: the real roads; junction land: the diagram
        pcs, src = sheet.lines(road_km, keep=sheet.in_leaf, return_src=True)
        rows = _lines(pcs, src, road_ids, fr, cls=road_k, ref=road_ref)
        top = N_ROAD_CLASSES if p.minor else N_ROAD_CLASSES - 1
        sel = np.nonzero(road_k < top)[0]
        pcs, src = sheet.lines([road_km[i] for i in sel], keep=sheet.not_leaf, return_src=True)
        dg = sch.diagram(pcs, [int(road_k[sel[s]]) for s in src], sheet.lines(rv, keep=sheet.not_leaf),
                         mode=p.schema, km_per_mm=km_per_mm, tol_mm=p.tol_mm, radius_mm=p.radius_mm,
                         max_turn_deg=p.max_turn, reach_mm=p.reach_mm, offset_mm=p.offset_mm)
        diagram_edges = dg["edges"]
        rows += [{"id": f"diagram:{i}", "cls": c, "ref": None, "geometry": shapely.LineString(fr.mm(e))}
                 for i, (e, c) in enumerate(zip(dg["edges"], dg["classes"], strict=True)) if len(e) >= 2]
        rpcs, rsrc = sheet.lines(rv, keep=sheet.in_leaf, return_src=True)
        rrows = _lines(rpcs, rsrc, rv_ids, fr, river=rv_river)
        rrows += [{"id": f"diagram-river:{i}", "river": "", "geometry": shapely.LineString(fr.mm(e))}
                  for i, e in enumerate(dg["rivers"]) if len(e) >= 2]
    L["roads"], L["rivers"] = _gdf(rows), _gdf(rrows)

    def layer_lines(gdf, id_col, keep=None, snap_km=0.0, **cols):
        km = sheet.geoms_km(gdf.geometry)
        of = np.repeat(np.arange(len(gdf)), [len(getattr(g, "geoms", [g])) for g in gdf.geometry])
        pcs, src = sheet.lines(km, keep=keep, snap_km=snap_km, return_src=True)
        return _gdf(_lines(pcs, of[src] if len(src) else src, gdf[id_col].values, fr,
                           **{k: np.asarray(v) for k, v in cols.items()}))

    L["streams"] = layer_lines(lay.streams, "src", keep=sheet.in_leaf)
    P = lay.paths
    kind = np.where(P["highway"] == "track", "track", np.where(P["sac"] <= 2, "easy", "hard"))
    L["paths"] = layer_lines(P, "osm", keep=sheet.in_leaf, kind=kind)
    L["border"] = layer_lines(lay.border, "osm", snap_km=1.0)
    rows = []
    for t in sheet.ties:
        a, b = mesh.cracks[t["crack"]]
        rows.append({"id": f"tie:{a}-{b}", "kind": t["pin"]["kind"],
                     "geometry": shapely.LineString(fr.mm(sheet.x[[a, b]]))})
    L["ties"] = _gdf(rows)

    # --- points and labels
    labels = []

    def label(id_, kind, at, text, size, dx=0.0, dy=0.0, ha="left", va="baseline", color="#222",
              weight="normal", style="normal", rank=5):
        labels.append({"id": f"label:{id_}", "of": id_, "kind": kind, "text": text, "size_pt": size, "dx_pt": dx, "dy_pt": dy,
                       "ha": ha, "va": va, "color": color, "weight": weight, "style": style, "rank": rank,
                       "geometry": shapely.Point(at)})

    from .overlays import PLACE_STYLE

    pl = lay.places
    rest = pts_km(pl)
    on_leaf = sheet.in_leaf(rest)
    rank = {"town": 1, "village": 2, "hamlet": 4}
    rows = []
    for q, o, kind_, name, leaf_ in zip(sheet.points(rest), pl["osm"], pl["kind"], pl["name"], on_leaf, strict=True):
        if not np.isfinite(q[0]):
            continue
        station = p.schema != "none" and not leaf_
        if station:  # onto the nearest diagram road
            q = sch.snap_to_vertex(np.array(q), diagram_edges, 3 * km_per_mm)
        at = fr.mm(q)
        rows.append({"id": o, "kind": kind_, "name": name, "station": station, "geometry": shapely.Point(at)})
        fs, fw, col, _ms = PLACE_STYLE[kind_]
        label(o, "station" if station else "place", at, name, fs, 2.9 if station else 2.3, 1.8 if station else 1.4, color=col, weight=fw,
              rank=rank[kind_])
    L["places"] = _gdf(rows)

    pk = lay.peaks
    xy = pts_km(pk)
    reg = sheet.region_at(xy)
    ele = np.nan_to_num(pk["ele"].values.astype(float), nan=-1)
    rows = []
    for r_ in np.unique(reg[reg >= 0]):
        if not is_leaf_reg[r_]:
            continue
        idx = np.nonzero(reg == r_)[0]
        idx = idx[np.argsort(-ele[idx])][:3]  # a leaf's three highest
        for q, i in zip(sheet.points(xy[idx], region=int(r_)), idx, strict=True):
            if not np.isfinite(q[0]):
                continue
            at = fr.mm(q)
            o = pk["osm"].iloc[i]
            rows.append({"id": o, "name": pk["name"].iloc[i], "ele": ele[i], "geometry": shapely.Point(at)})
            e_ = pk["ele"].iloc[i]
            label(o, "peak", at, pk["name"].iloc[i] + (f"\n{e_:.0f}" if np.isfinite(e_) else ""), 5.2, 0, -1.8,
                  ha="center", va="top", color="#3b2a1a", rank=3)
    L["peaks"] = _gdf(rows)

    for name_, kind_, gdf, col, italic, dy, rk in (("huts", "hut", lay.huts, "#c62828", False, 3.5, 5),
                                                  ("lakes", "lake", lay.lakes, "#1f5fa8", True, 0.0, 6)):
        xy = pts_km(gdf)
        sel = sheet.in_leaf(xy)
        rows = []
        for q, o, nm in zip(sheet.points(xy[sel]), gdf["osm"].values[sel], gdf["name"].values[sel], strict=True):
            if not np.isfinite(q[0]):
                continue
            at = fr.mm(q)
            rows.append({"id": o, "name": nm, "geometry": shapely.Point(at)})
            if isinstance(nm, str):
                label(o, kind_, at, nm, 4.8, 0, dy, ha="center", va="bottom" if dy else "center", color=col,
                      style="italic" if italic else "normal", rank=rk)
        L[name_] = _gdf(rows)

    for i, k in enumerate(part.keys):
        if not k.startswith("L"):
            continue
        lf = tree.leaves[int(k[1:])]
        if not lf.name:
            continue
        rp = _km(lf.polygon).representative_point()
        q = sheet.points(np.array([[rp.x, rp.y]]), region=i)[0]
        if np.isfinite(q[0]):
            label(f"leaf:{lf.lon:.4f},{lf.lat:.4f}", "leaf", fr.mm(q), short(lf.name).upper(), 6.0, ha="center",
                  va="center", color="#3d2a14", style="italic", rank=7)
    L["labels"] = _gdf(labels)
    for k, g in L.items():
        logger.info("  %-8s %6d", k, len(g))
    return L, fr


def write(L: dict, fr: Frame, out: Path, meta: dict) -> None:
    """``out``.gpkg (one table per layer) and ``out``.json (frame, scale, params)."""
    gpkg = out.with_suffix(".gpkg")
    gpkg.unlink(missing_ok=True)
    for k, g in L.items():
        if len(g):
            g.to_file(gpkg, layer=k, driver="GPKG")
    out.with_suffix(".json").write_text(json.dumps({"frame": asdict(fr), **meta}, indent=1, default=str))
    logger.info("wrote %s (%.1f MB)", gpkg, gpkg.stat().st_size / 1e6)
