"""Spread-map layout: real geography, valleys pushed apart, in-between land morphed.

* **Leaves** keep their true shape, scale, north-up orientation *and* start at
  their real position. A force solver only separates them: every pair whose
  ``gap_km`` halos overlap is pushed apart along the centroid-to-centroid
  vector, a weak spring pulls each leaf back toward where it really is. Net
  effect: margins open up between valleys, nothing is packed or rotated.
* **In-between land** (the dropped area: valley floors, roads, trunk rivers)
  is not drawn as land but its *lines* are kept and warped by a smooth
  displacement field: a point gets the inverse-distance-weighted mean of the
  leaf translations (weight ``1 / dist_to_leaf^p``). On a leaf's boundary the
  weight diverges, so lines stay glued to the leaves they touch and stretch
  across the new gaps.
"""

from __future__ import annotations

import math
from html import escape

import geopandas as gpd
import numpy as np
import shapely
from pyproj import Transformer
from shapely import affinity
from shapely.geometry import LineString
from shapely.strtree import STRtree

from .fan import _darken, _elev_color, _leaf_keys
from .leaves import LeafTree

_TO_L93 = Transformer.from_crs(4326, 2154, always_xy=True)


def _km(geom_4326):
    """WGS84 geometry -> Lambert-93 kilometres."""
    return shapely.transform(geom_4326, lambda xy: np.column_stack(_TO_L93.transform(xy[:, 0], xy[:, 1])) / 1000)


# ------------------------------------------------------------------------ solve


def spread(tree: LeafTree, *, pair_gap: dict[tuple[str, str], float] | None = None,
           gap_min_km: float = 0.3, spring: float = 0.01, iters: int = 4000, cleanup: int = 500) -> dict:
    """Separate leaves. ``pair_gap[(a, b)]`` is a target gap (km) for two valleys
    that share a ridge: a two-way spring pulls them to it (see
    :mod:`valleespyr.poster.access` — the harder the walk across, the wider the
    gap). Every other pair is only kept ``gap_min_km`` apart. ``iters=0`` gives
    the undisplaced map."""
    leaves = {f"L{lf.id}": lf for lf in tree.leaves}
    keys = list(leaves)
    polys = {k: _km(leaves[k].polygon) for k in keys}
    cent = {k: np.array(polys[k].centroid.coords[0]) for k in keys}
    area = {k: polys[k].area for k in keys}
    halo = {k: polys[k].buffer(gap_min_km / 2, resolution=4).simplify(0.1) for k in keys}
    pair_gap = pair_gap or {}
    pairs = {tuple(sorted(p)): g for p, g in pair_gap.items()}
    t = {k: np.zeros(2) for k in keys}

    def unit(a, b):
        v = (cent[a] + t[a]) - (cent[b] + t[b])
        return v / (np.linalg.norm(v) or 1.0)

    def move(a, b, m):  # the smaller leaf moves more
        wa = area[b] / (area[a] + area[b])
        push[a] += wa * m
        push[b] -= (1 - wa) * m

    n_over, it = -1, -1
    for it in range(iters):
        moved = {k: affinity.translate(polys[k], *t[k]) for k in keys}
        push = {k: np.zeros(2) for k in keys}
        # ridge pairs: spring to their target gap (negative d = overlap depth)
        err_max = 0.0
        for (a, b), g in pairs.items():
            d = moved[a].distance(moved[b])
            if d == 0:
                d = -math.sqrt(moved[a].intersection(moved[b]).area)
            err = g - d
            err_max = max(err_max, abs(err))
            # overlap is worse than a too-wide gap: push out of it harder
            move(a, b, (0.6 if d < 0 else 0.25) * err * unit(a, b))
        # everyone else: minimum gap only
        geoms = [affinity.translate(halo[k], *t[k]) for k in keys]
        n_over = 0
        for i, j in zip(*STRtree(geoms).query(geoms, predicate="intersects")):
            if i >= j or tuple(sorted((keys[i], keys[j]))) in pairs:
                continue
            ov = geoms[i].intersection(geoms[j]).area
            if ov <= 1e-3:
                continue
            n_over += 1
            move(keys[i], keys[j], 0.3 * math.sqrt(ov) * unit(keys[i], keys[j]))
        for k in keys:
            t[k] += push[k] - spring * t[k]
        if n_over == 0 and err_max < 0.05:
            break

    # cleanup: pair springs can lock three interleaved valleys into a standoff;
    # finish with the minimum-gap repulsion alone, on every pair
    for _ in range(cleanup if iters else 0):
        push = {k: np.zeros(2) for k in keys}
        geoms = [affinity.translate(halo[k], *t[k]) for k in keys]
        n_over = 0
        for i, j in zip(*STRtree(geoms).query(geoms, predicate="intersects")):
            if i >= j:
                continue
            ov = geoms[i].intersection(geoms[j]).area
            if ov <= 1e-3:
                continue
            n_over += 1
            move(keys[i], keys[j], 0.3 * math.sqrt(ov) * unit(keys[i], keys[j]))
        if n_over == 0:
            break
        for k in keys:
            t[k] += push[k]

    return {
        "leaves": leaves,
        "polys_real": polys,
        "polys": {k: affinity.translate(polys[k], *t[k]) for k in keys},
        "shift": t,
        "iterations": it + 1,
        "overlaps_left": n_over,
        "up_area": {k: sum(leaves[x].area_km2 for x in _leaf_keys(tree.nodes, k)) for k in tree.nodes},
    }


def tree_pair_gaps(tree: LeafTree, *, near_km: float = 1.5, g_min: float = 0.15, per_hop: float = 0.12,
                   g_max: float = 2.5, merge_km: float = 0.5,
                   ) -> tuple[dict[tuple[str, str], float], dict[tuple[str, str], int]]:
    """Target gap for each pair of leaves within ``near_km`` on the real map.

    The gap grows with the pair's *topological* distance: the number of tree
    edges from leaf A up to the confluence where their waters meet and back to
    leaf B. Two side combes on the same junction (2 hops) get ``g_min``, a thin
    white line; every further junction between them adds ``per_hop`` km.
    Junction-to-junction edges shorter than ``merge_km`` along the river do not
    count: D8 splits one confluence zone of a valley floor into several
    junctions a few cells apart, which are one confluence on the ground.
    Returns ``(gaps, hops)``.
    """
    parent = {c: p for (c, p) in tree.paths}
    step = {}
    for (c, p), pts in tree.paths.items():
        short = _km(LineString(pts)).length < merge_km if len(pts) > 1 else True
        step[c] = 0 if (short and not c.startswith("L")) else 1

    def chain(k):  # {node: hops from k} from k to root
        out, h = {k: 0}, 0
        while k in parent:
            k, h = parent[k], h + step[k]
            out[k] = h
        return out

    keys = [f"L{lf.id}" for lf in tree.leaves]
    chains = {k: chain(k) for k in keys}
    polys = {f"L{lf.id}": _km(lf.polygon) for lf in tree.leaves}
    geoms = [polys[k] for k in keys]
    gaps, hops = {}, {}
    for i, j in zip(*STRtree(geoms).query(geoms, predicate="dwithin", distance=near_km)):
        if i >= j:
            continue
        a, b = keys[i], keys[j]
        ca, cb = chains[a], chains[b]
        h = min(ca[n] + cb[n] for n in ca if n in cb)  # through the lowest common confluence
        hops[(a, b)] = h
        gaps[(a, b)] = min(g_max, g_min + per_hop * max(0, h - 2))
    return gaps, hops


# ------------------------------------------------------------------------ warp


def make_warp(lay: dict, *, power: float = 2.0, eps_km: float = 0.05):
    """Displacement field (km -> km) interpolating the rigid leaf moves."""
    keys = list(lay["polys_real"])
    polys = [lay["polys_real"][k] for k in keys]
    T = np.array([lay["shift"][k] for k in keys])  # (L, 2)

    def warp_xy(xy: np.ndarray) -> np.ndarray:
        if len(xy) == 0:
            return xy
        pts = shapely.points(xy)
        D = np.stack([shapely.distance(pts, p) for p in polys], axis=1)  # (N, L)
        W = 1.0 / np.maximum(D, eps_km) ** power
        return xy + (W @ T) / W.sum(axis=1, keepdims=True)

    def warp(geom_km, seg_km: float = 0.25):
        g = shapely.segmentize(geom_km, seg_km)
        return shapely.transform(g, warp_xy)

    return warp


def _push_out(geom, polys: list, pad_km: float = 0.04):
    """Move line vertices that the warp dragged inside a (moved) leaf onto that
    leaf's outline, ``pad_km`` outside. On the real map no branch or road
    crosses a leaf it does not belong to; the blended warp can make one."""
    if geom.is_empty or not polys:
        return geom
    rings = [p.exterior for p in polys]

    def fix(xy):
        xy = xy.copy()
        for poly, ring in zip(polys, rings):
            inside = shapely.contains_xy(poly, xy[:, 0], xy[:, 1])
            for i in np.flatnonzero(inside):
                q = ring.interpolate(ring.project(shapely.Point(xy[i])))
                v = np.array(q.coords[0]) - xy[i]
                n = np.linalg.norm(v)
                xy[i] = np.array(q.coords[0]) + (v / n * pad_km if n > 0 else 0)
        return xy

    return shapely.transform(geom, fix)


def _chaikin(coords: np.ndarray, n: int = 2) -> np.ndarray:
    for _ in range(n):
        if len(coords) < 3:
            break
        q = 0.75 * coords[:-1] + 0.25 * coords[1:]
        r = 0.25 * coords[:-1] + 0.75 * coords[1:]
        mid = np.empty((2 * len(q), 2))
        mid[0::2], mid[1::2] = q, r
        coords = np.vstack([coords[:1], mid, coords[-1:]])
    return coords


# ------------------------------------------------------------------------ SVG


def _d(geom, P) -> str:
    gs = geom.geoms if hasattr(geom, "geoms") else [geom]
    parts = []
    for g in gs:
        if g.is_empty or not isinstance(g, LineString):
            continue
        c = np.asarray(g.coords)[:, :2]
        parts.append("M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in (P(*p) for p in c)))
    return " ".join(parts)


def _polys_d(geoms, P) -> str:
    parts = []
    for geom in geoms:
        for g in getattr(geom, "geoms", [geom]):
            if g.geom_type != "Polygon" or g.is_empty:
                continue
            for ring in [g.exterior, *g.interiors]:
                parts.append("M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in (P(*p) for p in ring.coords)) + " Z")
    return " ".join(parts)


_CROSS_STYLE = {  # kind -> (stroke, width, dasharray)
    "easy": ("#5b3a1e", 0.55, "0.6 0.9"),
    "hard": ("#b3261e", 0.65, "0.6 0.9"),
    "col": ("#8a8275", 0.4, "2 1.2"),
}
BORDER = ("#7b5a8c", 2.6, 0.55)
ROAD_LEAF = "#b8b2a8"  # roaded side valley
CORRIDOR = "#efe9dd"  # land in no leaf: valley floors along the branches  # stroke, width, opacity
SUMMIT = "#4a3f35"


def _peak_icon(x: float, y: float, r: float = 1.3) -> str:
    h = r * 1.7
    return (f'<path d="M{x - r:.2f},{y + h / 2:.2f} L{x:.2f},{y - h / 2:.2f} L{x + r:.2f},{y + h / 2:.2f} Z" '
            f'fill="{SUMMIT}" stroke="#faf7f0" stroke-width="0.25"/>')


def _col_icon(x: float, y: float, ang: float, color: str, r: float = 1.1) -> str:
    """Topographic col symbol ``)(`` centred at (x, y); ``ang`` = direction of travel."""
    deg = math.degrees(ang)
    return (f'<g transform="translate({x:.2f},{y:.2f}) rotate({deg:.1f})">'
            f'<circle r="{r * 1.15:.2f}" fill="#faf7f0"/>'
            f'<path d="M{-r:.2f},{-r:.2f} Q{-r * 0.25:.2f},0 {-r:.2f},{r:.2f} '
            f'M{r:.2f},{-r:.2f} Q{r * 0.25:.2f},0 {r:.2f},{r:.2f}" '
            f'fill="none" stroke="{color}" stroke-width="0.4" stroke-linecap="round"/></g>')


def render_spread_svg(tree: LeafTree, lay: dict, roads: gpd.GeoDataFrame,
                      *, crossings: list | None = None, summits: list | None = None, border=None,
                      gap_note: bool = True, root_label: str = "",
                      title: str, subtitle: str = "", page_mm=(841, 594)) -> str:
    warp = make_warp(lay)
    leaves, polys = lay["leaves"], lay["polys"]
    up = lay["up_area"]

    # in-between layers, in km, warped -----------------------------------
    trunks = []  # (geom, up_area)
    for (c, _p), pts in tree.paths.items():
        line = _km(LineString(pts)).simplify(0.08)
        line = LineString(_chaikin(np.asarray(line.coords), 3))
        g = warp(line)
        if c in lay["shift"]:
            # two leaves sharing an outlet get an averaged shift there: glue the
            # branch end onto its own leaf, fading the fix out over fade_km
            # (fade ends exactly at the junction at the latest, so a leaf whose
            # outlet sits right on its junction gets a connector, not a gap)
            xy = np.asarray(shapely.segmentize(g, 0.1).coords)
            fix = (np.asarray(line.coords[0]) + lay["shift"][c]) - xy[0]
            s = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))])
            fade_km = min(3.0, s[-1]) or 1.0
            xy = xy + fix * (np.clip(1 - s / fade_km, 0, 1) ** 2)[:, None]
            g = LineString(xy)
        others = [p for k, p in polys.items() if k != c]
        g = _push_out(g, [p for p in others if p.intersects(g)])
        trunks.append((g, up[c]))

    corridors = [warp(_km(g).simplify(0.05), seg_km=0.3) for g in getattr(tree, "corridors", {}).values()]
    catch = _km(tree.catchment)
    # roads are hidden inside walk leaves only; in a roaded leaf they are the point
    leaf_union = shapely.union_all([p for k, p in lay["polys_real"].items()
                                    if leaves[k].kind == "walk"]).buffer(0.05)
    road_km = _km(shapely.union_all(list(roads.geometry))).intersection(catch.buffer(1.0)).difference(leaf_union)
    road_w = warp(road_km.simplify(0.03))
    walk_moved = [p for k, p in polys.items() if leaves[k].kind == "walk"]
    road_w = _push_out(road_w, [p for p in walk_moved if p.intersects(road_w)])
    catch_w = warp(catch.exterior.simplify(0.1), seg_km=0.5)
    border_w = None
    if border is not None and not border.is_empty:
        # keep only long merged runs: short admin_level=2 scraps inland are mis-tagged ways
        merged = shapely.line_merge(shapely.union_all(_km(border)))
        runs = [g for g in getattr(merged, "geoms", [merged]) if g.length > 5.0]
        b_km = shapely.MultiLineString(runs).intersection(catch.envelope.buffer(4.0))
        if not b_km.is_empty:
            border_w = warp(b_km.simplify(0.05), seg_km=0.5)

    # walking crossings: ridge pairs -> segment between the two moved copies of
    # the crossing point; exits -> stub pointing out of the leaf
    cross_segs, exits = [], []
    for c in crossings or []:
        p = np.array(c.col_point or c.point)
        if c.b is not None:
            if c.kind == "none":
                continue
            cross_segs.append((c, p + lay["shift"][c.a], p + lay["shift"][c.b]))
        else:
            ctr = np.array(lay["polys_real"][c.a].centroid.coords[0])
            v = p - ctr
            v = v / (np.linalg.norm(v) or 1.0)
            a = p + lay["shift"][c.a]
            exits.append((c, a, a + 2.5 * v, v))

    # page fit -------------------------------------------------------------
    W, H = page_mm
    margin, top = 22, 52
    b = np.array([p.bounds for p in polys.values()] + [g.bounds for g, _ in trunks]
                 + [(*e[2], *e[2]) for e in exits])
    x0, y0, x1, y1 = b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()
    scale = min((W - 2 * margin) / (x1 - x0), (H - top - margin) / (y1 - y0))
    ox = margin + ((W - 2 * margin) - scale * (x1 - x0)) / 2
    oy = top + ((H - top - margin) - scale * (y1 - y0)) / 2

    def P(x, y):
        return ox + scale * (x - x0), oy + scale * (y1 - y)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}" '
        'font-family="Georgia, serif">',
        f'<rect width="{W}" height="{H}" fill="#faf7f0"/>',
        f'<path d="{_d(catch_w, P)}" fill="none" stroke="#b9b0a0" stroke-width="0.4" stroke-dasharray="2 1.5"/>',
        f'<path d="{_polys_d(corridors, P)}" fill="{CORRIDOR}" fill-rule="evenodd" stroke="none"/>',
        f'<path d="{_d(road_w, P)}" fill="none" stroke="#c0623f" stroke-opacity="0.55" stroke-width="0.35"/>',
    ]
    if border_w is not None:
        out.append(f'<path d="{_d(border_w, P)}" fill="none" stroke="{BORDER[0]}" stroke-width="{BORDER[1]}" '
                   f'stroke-opacity="{BORDER[2]}" stroke-linecap="round" stroke-linejoin="round"/>')
    max_a = up["root"]
    out.append('<g fill="none" stroke="#2f6f9f" stroke-linecap="round" stroke-linejoin="round">')
    for g, a in sorted(trunks, key=lambda x: x[1]):
        out.append(f'<path d="{_d(g, P)}" stroke-width="{0.4 + 3.5 * math.sqrt(a / max_a):.2f}"/>')
    out.append("</g>")

    # leaves: pale fill + contours (every 100 m, index every 500 m) + name ----
    for k, lf in leaves.items():
        poly = polys[k]
        if poly.geom_type != "Polygon":
            poly = max(poly.geoms, key=lambda g: g.area)
        road = lf.kind == "road"
        fill = ROAD_LEAF if road else _elev_color(lf.z_outlet or 1000)
        ink = _darken(fill, 0.55)
        ring = " L".join(f"{x:.1f},{y:.1f}" for x, y in (P(*c) for c in poly.exterior.coords))
        out.append(f'<path d="M{ring} Z" fill="{fill}" fill-opacity="{0.25 if road else 0.35}" stroke="none"/>')
        sx, sy = lay["shift"][k]
        minor, major = [], []
        for lev, g in lf.contours:
            gk = affinity.translate(_km(g), sx, sy)
            (major if lev % 500 == 0 else minor).append(_d(gk, P))
        if minor:
            out.append(f'<path d="{" ".join(minor)}" fill="none" stroke="{ink}" stroke-opacity="0.45" '
                       'stroke-width="0.18"/>')
        if major:
            out.append(f'<path d="{" ".join(major)}" fill="none" stroke="{ink}" stroke-opacity="0.75" '
                       'stroke-width="0.4"/>')
        dash = ' stroke-dasharray="1.6 0.8"' if road else ""
        out.append(f'<path d="M{ring} Z" fill="none" stroke="{ink}" stroke-width="{0.45 if road else 0.6}" '
                   f'stroke-linejoin="round"{dash}/>')
        c = poly.representative_point()
        lx, ly = P(c.x, c.y)
        fs = max(2.4, min(6.0, 1.3 * math.sqrt(lf.area_km2)))
        if not lf.name:  # unnamed valley: shape and contours only
            continue
        name = escape(lf.name.split("/")[0])
        italic = ' font-style="italic"' if road else ""
        out.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="{fs:.1f}" text-anchor="middle" '
            f'fill="{"#666" if road else "#222"}"{italic} '
            f'stroke="#faf7f0" stroke-width="{fs * 0.18:.2f}" stroke-opacity="0.8" paint-order="stroke">'
            f"{name}</text>"
        )

    # crossings on top of the leaves ------------------------------------------
    def col_label(c):
        if not c.col_name:
            return None
        return escape(c.col_name.split(" / ")[-1]) + (f" {c.col_ele:.0f}" if c.col_ele else "")

    for c, a, b in cross_segs:
        col, w_, dash = _CROSS_STYLE[c.kind]
        (x0_, y0_), (x1_, y1_) = P(*a), P(*b)
        out.append(f'<line x1="{x0_:.1f}" y1="{y0_:.1f}" x2="{x1_:.1f}" y2="{y1_:.1f}" stroke="{col}" '
                   f'stroke-width="{w_}" stroke-dasharray="{dash}" stroke-linecap="round"/>')
        out.append(f'<circle cx="{x0_:.1f}" cy="{y0_:.1f}" r="0.55" fill="{col}"/>'
                   f'<circle cx="{x1_:.1f}" cy="{y1_:.1f}" r="0.55" fill="{col}"/>')
        lab = col_label(c)
        if lab:
            mx, my = (x0_ + x1_) / 2, (y0_ + y1_) / 2
            out.append(_col_icon(mx, my, math.atan2(y1_ - y0_, x1_ - x0_), col))
            out.append(f'<text x="{mx:.1f}" y="{my - 1.8:.1f}" font-size="2.1" font-style="italic" '
                       f'text-anchor="middle" fill="{col}" stroke="#faf7f0" stroke-width="0.5" '
                       f'paint-order="stroke">{lab}</text>')
    for c, a, b, v in exits:
        col, w_, dash = _CROSS_STYLE[c.kind if c.kind in _CROSS_STYLE else "easy"]
        (x0_, y0_), (x1_, y1_) = P(*a), P(*b)
        out.append(f'<line x1="{x0_:.1f}" y1="{y0_:.1f}" x2="{x1_:.1f}" y2="{y1_:.1f}" stroke="{col}" '
                   f'stroke-width="{w_}" stroke-dasharray="{dash}" stroke-linecap="round"/>')
        ang = math.atan2(-(v[1]), v[0])  # page y is down
        ah = [(x1_ + 1.6 * math.cos(ang + s_ * 2.6), y1_ + 1.6 * math.sin(ang + s_ * 2.6)) for s_ in (-1, 1)]
        out.append(f'<path d="M{ah[0][0]:.1f},{ah[0][1]:.1f} L{x1_:.1f},{y1_:.1f} L{ah[1][0]:.1f},{ah[1][1]:.1f}" '
                   f'fill="none" stroke="{col}" stroke-width="{w_}"/>')
        out.append(_col_icon(x0_, y0_, ang, col))
        lab = (col_label(c) or "") + (" · España" if c.abroad else "")
        anchor = "start" if v[0] >= 0 else "end"
        dx = 1.5 if v[0] >= 0 else -1.5
        out.append(f'<text x="{x1_ + dx:.1f}" y="{y1_ + (2.5 if v[1] < 0 else -1):.1f}" font-size="2.3" '
                   f'font-style="italic" text-anchor="{anchor}" fill="{col}">{lab}</text>')

    # summits: one copy per leaf whose ridge carries it, joined to their mean
    for sm in summits or []:
        p = np.array(sm.point)
        copies = [P(*(p + lay["shift"][k])) for k in sm.leaves]
        cx_, cy_ = float(np.mean([q[0] for q in copies])), float(np.mean([q[1] for q in copies]))
        for qx, qy in copies:
            if math.hypot(qx - cx_, qy - cy_) > 0.3:
                out.append(f'<line x1="{qx:.1f}" y1="{qy:.1f}" x2="{cx_:.1f}" y2="{cy_:.1f}" stroke="{SUMMIT}" '
                           'stroke-width="0.35"/>'
                           f'<circle cx="{qx:.1f}" cy="{qy:.1f}" r="0.45" fill="{SUMMIT}"/>')
        out.append(_peak_icon(cx_, cy_))
        out.append(f'<text x="{cx_ + 1.6:.1f}" y="{cy_ + 0.8:.1f}" font-size="2.1" fill="{SUMMIT}" '
                   f'stroke="#faf7f0" stroke-width="0.5" paint-order="stroke">{escape(sm.name)} {sm.ele:.0f}</text>')

    root = tree.nodes["root"]
    rx, ry = P(*warp(_km(shapely.Point(root["lon"], root["lat"]))).coords[0])
    out.append(f'<circle cx="{rx:.1f}" cy="{ry:.1f}" r="2.2" fill="#2f6f9f"/>')
    out.append(f'<text x="{rx + 4:.1f}" y="{ry + 1.5:.1f}" font-size="5" fill="#333">{escape(root_label)}</text>')
    out.append(f'<text x="{margin}" y="{margin + 12}" font-size="16" fill="#222">{escape(title)}</text>')
    if subtitle:
        out.append(f'<text x="{margin}" y="{margin + 21}" font-size="5.5" fill="#666">{escape(subtitle)}</text>')
    out.append(_legend(margin, margin + 40, scale, gap_note))
    bx, by = W - margin - 5 * scale, H - margin + 8
    out.append(
        f'<line x1="{bx:.1f}" y1="{by}" x2="{bx + 5 * scale:.1f}" y2="{by}" stroke="#333" stroke-width="0.6"/>'
        f'<text x="{bx + 2.5 * scale:.1f}" y="{by - 2}" font-size="4" text-anchor="middle" fill="#333">'
        "5 km (vallons)</text>"
    )
    out.append("</svg>")
    return "\n".join(out)


def _legend(x: float, y: float, scale: float, gap_note: bool) -> str:
    """Legend block, top-left corner at (x, y), page mm."""
    from .fan import _elev_color

    o = [f'<g font-size="3.2" fill="#333"><text x="{x}" y="{y}" font-size="4.2" fill="#222">Légende</text>']
    row = y + 7

    def line(label, stroke, width, dash="", opacity=1.0):
        nonlocal row
        da = f' stroke-dasharray="{dash}"' if dash else ""
        o.append(f'<line x1="{x}" y1="{row - 1}" x2="{x + 12}" y2="{row - 1}" stroke="{stroke}" '
                 f'stroke-width="{width}" stroke-opacity="{opacity}"{da} stroke-linecap="round"/>'
                 f'<text x="{x + 16}" y="{row}">{label}</text>')
        row += 5.5

    # leaf swatch ramp
    for i, z in enumerate((500, 1000, 1500, 2000)):
        o.append(f'<rect x="{x + i * 3}" y="{row - 3.5}" width="3" height="4" fill="{_elev_color(z)}" '
                 f'fill-opacity="0.6" stroke="#6b5a40" stroke-width="0.2"/>')
    o.append(f'<text x="{x + 16}" y="{row}">vallon au-delà des routes départementales '
             '— teinte : altitude de l\'exutoire, 500 → 2000 m</text>')
    row += 5.5
    o.append(f'<rect x="{x}" y="{row - 3.5}" width="12" height="4" fill="{ROAD_LEAF}" fill-opacity="0.4" '
             f'stroke="#6b665e" stroke-width="0.3" stroke-dasharray="1.6 0.8"/>'
             f'<text x="{x + 16}" y="{row}">vallon desservi par une route départementale</text>')
    row += 5.5
    o.append(f'<rect x="{x}" y="{row - 3.5}" width="12" height="4" fill="{CORRIDOR}"/>'
             f'<text x="{x + 16}" y="{row}">fond de vallée et versants drainés directement par la rivière (étirés)</text>')
    row += 5.5
    line("courbes de niveau, 100 m (500 m en gras)", "#5b4a33", 0.3)
    line("rivière, épaisseur selon la surface des vallons en amont", "#2f6f9f", 2.0)
    line("route départementale (ou plus grande)", "#c0623f", 0.5, opacity=0.7)
    line("passage à pied facile (T1–T2) · nom du col", _CROSS_STYLE["easy"][0], 0.6, "0.6 0.9")
    line("passage à pied difficile (T3 et plus)", _CROSS_STYLE["hard"][0], 0.7, "0.6 0.9")
    line("col sans sentier balisé", _CROSS_STYLE["col"][0], 0.5, "2 1.2")
    o.append(_col_icon(x + 6, row - 1, 0.0, _CROSS_STYLE["easy"][0])
             + f'<text x="{x + 16}" y="{row}">col (nom et altitude)</text>')
    row += 5.5
    o.append(_peak_icon(x + 6, row - 1)
             + f'<line x1="{x + 1}" y1="{row - 1}" x2="{x + 4.6}" y2="{row - 1}" stroke="{SUMMIT}" stroke-width="0.35"/>'
             + f'<line x1="{x + 7.4}" y1="{row - 1}" x2="{x + 11}" y2="{row - 1}" stroke="{SUMMIT}" stroke-width="0.35"/>'
             + f'<text x="{x + 16}" y="{row}">sommet sur une crête, relié à ses copies dans chaque vallon voisin</text>')
    row += 5.5
    line("limite du bassin versant", "#b9b0a0", 0.5, "2 1.5")
    line("frontière France / Espagne", BORDER[0], BORDER[1], opacity=BORDER[2])
    if gap_note:
        o.append(f'<text x="{x}" y="{row + 1}" font-size="3" font-style="italic" fill="#555">'
                 "L'écart entre deux vallons voisins croît avec le nombre de confluences entre eux dans l'arbre : "
                 "presque collés s'ils se rejoignent à la même confluence, écartés s'ils ne se rejoignent que loin en aval."
                 "</text>")
    o.append("</g>")
    return "".join(o)
