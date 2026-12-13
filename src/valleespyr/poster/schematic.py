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

import logging

import numpy as np
import shapely
from shapely.geometry import LineString, MultiLineString
from shapely.ops import nearest_points

logger = logging.getLogger(__name__)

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



def node_together(roads: list[np.ndarray], classes: list[int], rivers: list[np.ndarray], grid_km: float = 1e-4
                  ) -> tuple[list[np.ndarray], list[int], list[np.ndarray], int]:
    """Roads and rivers noded as one network: (road edges, their classes, river
    edges, number of bridges). Each edge runs between junctions, loose ends and
    bridges (a river meeting a road), so a bridge is an end of the road edges
    and of the river edges that meet there, and generalising an edge with its
    ends fixed never moves it."""
    rg = [LineString(ln) for ln in roads if len(ln) >= 2]
    rc = np.array([c for ln, c in zip(roads, classes, strict=True) if len(ln) >= 2], dtype=int)
    vg = [LineString(ln) for ln in rivers if len(ln) >= 2]
    if not rg and not vg:
        return [], [], [], 0
    noded = shapely.set_precision(shapely.unary_union(rg + vg), grid_km)
    pieces = [np.asarray(g.coords) for g in getattr(noded, "geoms", [noded]) if not g.is_empty]
    rtree = shapely.STRtree(rg) if rg else None
    mids = [LineString(p).interpolate(0.5, normalized=True) for p in pieces]
    is_road = np.array([bool(rtree is not None and len(rtree.query(m, predicate="dwithin", distance=10 * grid_km)))
                        for m in mids])
    ends = {}
    for p, r in zip(pieces, is_road, strict=True):
        for q in (tuple(p[0]), tuple(p[-1])):
            ends.setdefault(q, set()).add(bool(r))
    bridges = {q for q, k in ends.items() if len(k) == 2}
    road_e = _merge([p for p, r in zip(pieces, is_road, strict=True) if r], bridges)
    riv_e = _merge([p for p, r in zip(pieces, is_road, strict=True) if not r], bridges)
    cls = []
    for e in road_e:
        hit = rtree.query(LineString(e).interpolate(0.5, normalized=True), predicate="dwithin",
                          distance=10 * grid_km)
        cls.append(int(rc[hit].min()) if len(hit) else int(rc.max()))
    return road_e, cls, riv_e, len(bridges)


def _merge(pieces: list[np.ndarray], stop: set) -> list[np.ndarray]:
    """Join pieces end to end through the nodes where exactly two of them meet,
    except at the ``stop`` nodes."""
    at: dict[tuple, list[int]] = {}
    for i, p in enumerate(pieces):
        at.setdefault(tuple(p[0]), []).append(i)
        at.setdefault(tuple(p[-1]), []).append(i)

    def through(q):
        return len(at[q]) == 2 and q not in stop

    used = np.zeros(len(pieces), bool)
    out = []

    def walk(i, start):
        """Pieces from piece ``i`` leaving node ``start``, as one polyline."""
        line, q = [], start
        while True:
            used[i] = True
            p = pieces[i] if tuple(pieces[i][0]) == q else pieces[i][::-1]
            line.append(p if not line else p[1:])
            q = tuple(p[-1])
            if not through(q):
                return np.vstack(line)
            nxt = [k for k in at[q] if not used[k]]
            if not nxt:  # a closed loop
                return np.vstack(line)
            i = nxt[0]

    for i, p in enumerate(pieces):  # from every edge end first
        for q in (tuple(p[0]), tuple(p[-1])):
            if not used[i] and not through(q):
                out.append(walk(i, q))
    for i, p in enumerate(pieces):  # loops with no end
        if not used[i]:
            out.append(walk(i, tuple(p[0])))
    return out


def crossings(geoms: list[LineString], eps: float = 1e-6) -> list[tuple[int, int]]:
    """Pairs of lines that meet anywhere else than within ``eps`` of an end they
    share (two lines leaving a node along the same 45° leg touch there: that is
    not a crossing), or that run on top of each other for more than ``eps``."""
    tree = shapely.STRtree(geoms)
    a, b = tree.query(geoms, predicate="intersects")
    out = []
    for i, j in zip(a, b, strict=True):
        if i >= j:
            continue
        gi, gj = geoms[i], geoms[j]
        ei = {gi.coords[0], gi.coords[-1]}
        shared = [q for q in (gj.coords[0], gj.coords[-1]) if q in ei]
        inter = gi.intersection(gj)
        if inter.length > eps:
            out.append((int(i), int(j)))
            continue
        if shared:
            inter = inter.difference(shapely.MultiPoint(shared).buffer(eps))
        if not inter.is_empty:
            out.append((int(i), int(j)))
    return out


def diagram(segs: list[np.ndarray], classes: list[int], rivers: list[np.ndarray], *, mode: str,
            km_per_mm: float, tol_mm: float = 1.2, radius_mm: float = 1.5, max_turn_deg: float = 110.0,
            reach_mm: float = 3.0, offset_mm: float = 0.9, levels: int = 4, node_mm: float = 0.6) -> dict:
    """Roads and rivers as a diagram, sizes in print mm (``km_per_mm`` the page scale).

    ``mode``: ``simplify`` (Douglas-Peucker, switchbacks straightened, Chaikin
    smoothing), ``octi`` (then 45° legs and fillets) or ``bundle`` (octi, plus
    the rivers pulled alongside the class 0-3 roads).

    Roads and rivers are one noded network (:func:`node_together`): every
    bridge is an edge end on both lines, and generalisation keeps the ends.
    Two generalised edges that cross anywhere else (a crossing the ground does
    not have) both fall back a level: half the tolerance, down to the
    original line after ``levels`` halvings. The originals only meet at
    nodes, so the diagram ends with the real crossings, bridges included,
    and only those. Lines touching within ``node_mm`` of a node they share
    (leaving it along the same leg) are not a crossing.
    Returns ``{"edges", "classes", "originals", "rivers", "bridges"}``."""
    tol, rad = tol_mm * km_per_mm, radius_mm * km_per_mm
    edges, ecls, riv, n_bridges = node_together(segs, classes, rivers)
    n_r = len(edges)
    orig = edges + riv
    main = None

    def gen(k: int, lvl: int) -> np.ndarray:
        nonlocal main
        e = orig[k]
        if lvl >= levels:
            return e
        t = tol / 2**lvl
        g = despike(simplify_edges([e], t), max_turn_deg)
        if mode == "simplify":
            return smooth(g, 3)[0]
        g = fillet(octilinear(g, [e]), rad * min(1.0, 2.0 / 2**lvl))[0]
        if mode == "bundle" and k >= n_r and lvl == 0:
            if main is None:
                main = [cur[i] for i in range(n_r) if ecls[i] <= 3]
            b = bundle(g, main, reach_mm * km_per_mm, offset_mm * km_per_mm)
            b[0], b[-1] = g[0], g[-1]  # bridges and ends stay put
            g = fillet(octilinear(despike(simplify_edges([b], 0.3 * km_per_mm), max_turn_deg)), rad)[0]
        return g

    lvl = np.zeros(len(orig), int)
    cur = [None] * len(orig)
    for k in range(n_r):  # roads first: the bundled rivers follow them
        cur[k] = gen(k, 0)
    for k in range(n_r, len(orig)):
        cur[k] = gen(k, 0)
    rounds = 0
    while True:
        bad = crossings([LineString(g) for g in cur], node_mm * km_per_mm)
        # the less important line gives way: a river before a road, a minor
        # road before a major one; both when equal (or one cannot go further)
        rank = [ecls[k] if k < n_r else 99 for k in range(len(orig))]
        bump = set()
        for i, j in bad:
            yield_ = [k for k in (i, j) if lvl[k] < levels]
            if len(yield_) == 2 and rank[i] != rank[j]:
                yield_ = [i if rank[i] > rank[j] else j]
            bump.update(yield_)
        if not bump:
            break
        rounds += 1
        for k in bump:
            lvl[k] += 1
            cur[k] = gen(k, int(lvl[k]))
    logger.info("diagram %s: %d road and %d river edges, %d bridges; %d rounds, edges per level %s, "
                "%d crossings left", mode, n_r, len(riv), n_bridges, rounds,
                np.bincount(lvl, minlength=levels + 1).tolist(), len(bad))
    return {"edges": cur[:n_r], "classes": ecls, "originals": orig[:n_r], "rivers": cur[n_r:],
            "bridges": n_bridges}


def snap_to_vertex(xy: np.ndarray, edges: list[np.ndarray], max_km: float) -> np.ndarray:
    """The nearest vertex of ``edges`` within ``max_km`` of ``xy``, else ``xy``."""
    best, bd = xy, max_km
    for e in edges:
        dd = np.hypot(e[:, 0] - xy[0], e[:, 1] - xy[1])
        j = int(dd.argmin())
        if dd[j] < bd:
            best, bd = e[j], dd[j]
    return best
