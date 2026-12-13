"""Schematic generalisation of line networks, between a road map and a metro map.

Works on polylines already in the output frame (km). The steps, each optional:

1. :func:`network` — node the lines together (crossings become junctions),
   merge them between junctions and ends into edges, so that simplifying an
   edge never moves a junction or a loose end (where a road enters a leaf).
2. :func:`simplify_edges` — Douglas-Peucker per edge, ends fixed;
   :func:`despike` straightens switchbacks.
3. :func:`octilinear` — every segment becomes at most two legs, one along an
   axis and one diagonal (0/45/90°), ends fixed; the bend goes on the side
   closer to the original line.
4. :func:`fillet` — round every corner with a constant radius (a quadratic
   Bezier between the two cut points).
5. :func:`bundle` — pull a line (a river) to run parallel to a network (the
   roads) at a fixed offset wherever it is close to it.
"""

from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import LineString, MultiLineString
from shapely.ops import nearest_points

_DIRS = np.array([[np.cos(a), np.sin(a)] for a in np.radians(np.arange(0, 360, 45))])


def network(lines: list[np.ndarray], classes: list[int] | None = None, grid_km: float = 1e-4
            ) -> tuple[list[np.ndarray], list[int]]:
    """Node and merge polylines into junction-to-junction edges.

    ``classes`` (lower = more important) is carried to each edge from the
    original line it overlaps, the most important one winning."""
    geoms = [LineString(ln) for ln in lines if len(ln) >= 2]
    if not geoms:
        return [], []
    merged = shapely.line_merge(shapely.set_precision(shapely.unary_union(geoms), grid_km))
    edges = [np.asarray(g.coords) for g in getattr(merged, "geoms", [merged])]
    if classes is None:
        return edges, [0] * len(edges)
    cls = np.array([c for ln, c in zip(lines, classes, strict=True) if len(ln) >= 2])
    tree = shapely.STRtree(geoms)
    out = []
    for e in edges:
        mid = LineString(e).interpolate(0.5, normalized=True)
        hit = tree.query(mid, predicate="dwithin", distance=10 * grid_km)
        out.append(int(cls[hit].min()) if len(hit) else int(cls.max()))
    return edges, out


def simplify_edges(edges: list[np.ndarray], tol_km: float) -> list[np.ndarray]:
    """Douglas-Peucker per edge (ends are always kept)."""
    return [np.asarray(LineString(e).simplify(tol_km, preserve_topology=False).coords)
            for e in edges]


def despike(edges: list[np.ndarray], max_turn_deg: float = 110.0) -> list[np.ndarray]:
    """Straighten switchbacks: drop, sharpest first, every inner vertex where
    the line turns by more than ``max_turn_deg`` (ends kept). A run of hairpins
    becomes the line up the slope."""
    out = []
    lim = np.radians(max_turn_deg)
    for e in edges:
        p = [np.asarray(v) for v in e]
        while len(p) > 2:
            P = np.array(p)
            u, v = P[1:-1] - P[:-2], P[2:] - P[1:-1]
            cos = (u * v).sum(1) / np.maximum(np.hypot(*u.T) * np.hypot(*v.T), 1e-12)
            turn = np.arccos(np.clip(cos, -1, 1))
            j = int(turn.argmax())
            if turn[j] <= lim:
                break
            del p[j + 1]
        out.append(np.array(p))
    return out


def _two_legs(a: np.ndarray, b: np.ndarray, ref: LineString | None) -> list[np.ndarray]:
    d = b - a
    L = np.hypot(*d)
    if L < 1e-9:
        return [a]
    ang = np.degrees(np.arctan2(d[1], d[0])) % 360
    i = int(ang // 45) % 8
    u1, u2 = _DIRS[i], _DIRS[(i + 1) % 8]
    # d = s*u1 + t*u2, s, t >= 0
    M = np.column_stack([u1, u2])
    s, t = np.linalg.solve(M, d)
    if min(s, t) < 1e-3 * L:  # already octilinear
        return [a]
    p1, p2 = a + s * u1, a + t * u2
    if ref is not None:
        p = p1 if ref.distance(shapely.Point(p1)) <= ref.distance(shapely.Point(p2)) else p2
    else:
        p = p1 if s >= t else p2  # the longer leg first
    return [a, p]


def octilinear(edges: list[np.ndarray],
               originals: list[np.ndarray] | None = None) -> list[np.ndarray]:
    """Each segment as one axis leg and one diagonal leg, ends fixed."""
    out = []
    for k, e in enumerate(edges):
        ref = None
        if originals is not None and len(originals[k]) >= 2:
            ref = LineString(originals[k])
        pts: list[np.ndarray] = []
        for a, b in zip(e[:-1], e[1:], strict=True):
            pts.extend(_two_legs(a, b, ref))
        pts.append(e[-1])
        out.append(_collinear(np.array(pts)))
    return out


def _collinear(p: np.ndarray, eps: float = 1e-6) -> np.ndarray:
    """Drop repeated points and middle points of straight runs."""
    if len(p) < 3:
        return p
    keep = [p[0]]
    for i in range(1, len(p) - 1):
        a, b, c = keep[-1], p[i], p[i + 1]
        if np.hypot(*(b - a)) < eps:
            continue
        cr = (b - a)[0] * (c - b)[1] - (b - a)[1] * (c - b)[0]
        if abs(cr) > eps * max(np.hypot(*(b - a)), 1e-9) or np.dot(b - a, c - b) < 0:
            keep.append(b)
    keep.append(p[-1])
    return np.array(keep)


def fillet(edges: list[np.ndarray], radius_km: float, n: int = 8) -> list[np.ndarray]:
    """Round each corner: cut back along both legs (at most half of each) and
    join the cut points with a quadratic Bezier through the corner."""
    out = []
    for e in edges:
        if len(e) < 3:
            out.append(e)
            continue
        pts = [e[0]]
        for i in range(1, len(e) - 1):
            a, b, c = e[i - 1], e[i], e[i + 1]
            u, v = a - b, c - b
            lu, lv = np.hypot(*u), np.hypot(*v)
            if lu < 1e-9 or lv < 1e-9:
                continue
            turn = np.pi - np.arccos(np.clip(np.dot(u, v) / (lu * lv), -1, 1))
            cut = min(radius_km * np.tan(turn / 2), lu / 2, lv / 2)
            p, q = b + u / lu * cut, b + v / lv * cut
            tt = np.linspace(0, 1, n)[:, None]
            pts.extend((1 - tt) ** 2 * p + 2 * (1 - tt) * tt * b + tt**2 * q)
        pts.append(e[-1])
        out.append(np.array(pts))
    return out


def smooth(edges: list[np.ndarray], rounds: int = 2) -> list[np.ndarray]:
    """Chaikin corner cutting, ends fixed (for the non-octilinear variant)."""
    out = []
    for e in edges:
        p = e
        for _ in range(rounds):
            if len(p) < 3:
                break
            q = np.empty((2 * (len(p) - 1), 2))
            q[0::2] = 0.75 * p[:-1] + 0.25 * p[1:]
            q[1::2] = 0.25 * p[:-1] + 0.75 * p[1:]
            p = np.vstack([p[0], q[1:-1], p[-1]])
        out.append(p)
    return out


def bundle(line: np.ndarray, net: list[np.ndarray], reach_km: float, offset_km: float,
           step_km: float = 0.02) -> np.ndarray:
    """Pull ``line`` onto ``net`` at ``offset_km`` to the side it lies on,
    wherever it is within ``reach_km`` of it; blend in and out over ``reach_km``."""
    if len(line) < 2 or not net:
        return line
    ml = MultiLineString([e for e in net if len(e) >= 2])
    ls = LineString(line).segmentize(step_km)
    p = np.asarray(ls.coords)
    out = p.copy()
    for i, q in enumerate(p):
        pt = shapely.Point(q)
        d = ml.distance(pt)
        if d >= reach_km or d < 1e-9:
            continue
        near = np.asarray(nearest_points(ml, pt)[0].coords[0])
        n = (q - near) / d
        w = np.clip((reach_km - d) / (0.5 * reach_km), 0, 1)  # full pull when close
        out[i] = (1 - w) * q + w * (near + n * offset_km)
    return out



def diagram(segs: list[np.ndarray], classes: list[int], rivers: list[np.ndarray], *, mode: str,
            km_per_mm: float, tol_mm: float = 1.2, radius_mm: float = 1.5, max_turn_deg: float = 110.0,
            reach_mm: float = 3.0, offset_mm: float = 0.9) -> dict:
    """Roads and rivers as a diagram, sizes in print mm (``km_per_mm`` the page scale).

    ``mode``: ``simplify`` (Douglas-Peucker, switchbacks straightened, Chaikin
    smoothing), ``octi`` (then 45° legs and fillets) or ``bundle`` (octi, plus
    the rivers pulled alongside the class 0-3 roads). The roads are one
    network, every class together, so junctions stay joined.
    Returns ``{"edges", "classes", "originals", "rivers"}``."""
    tol, rad = tol_mm * km_per_mm, radius_mm * km_per_mm
    edges, ecls = network(segs, classes)
    orig = edges
    edges = despike(simplify_edges(edges, tol), max_turn_deg)
    riv = despike(simplify_edges(rivers, tol), max_turn_deg)
    if mode == "simplify":
        edges, riv = smooth(edges, 3), smooth(riv, 3)
    else:
        edges = fillet(octilinear(edges, orig), rad)
        riv = fillet(octilinear(riv), rad)
        if mode == "bundle":
            main = [e for e, c in zip(edges, ecls, strict=True) if c <= 3]
            riv = [bundle(r, main, reach_mm * km_per_mm, offset_mm * km_per_mm) for r in riv]
            # the pull leaves a jitter along the roads' corners: generalise again
            riv = fillet(octilinear(despike(simplify_edges(riv, 0.3 * km_per_mm), max_turn_deg)), rad)
    return {"edges": edges, "classes": ecls, "originals": orig, "rivers": riv}


def snap_to_vertex(xy: np.ndarray, edges: list[np.ndarray], max_km: float) -> np.ndarray:
    """The nearest vertex of ``edges`` within ``max_km`` of ``xy``, else ``xy``."""
    best, bd = xy, max_km
    for e in edges:
        dd = np.hypot(e[:, 0] - xy[0], e[:, 1] - xy[1])
        j = int(dd.argmin())
        if dd[j] < bd:
            best, bd = e[j], dd[j]
    return best
