"""Fractured map: the catchment as one elastic sheet, cracked along its ridges.

Instead of moving leaves apart and drawing connections between them
(:mod:`valleespyr.poster.spread`), the whole map is kept as a continuous 2D
material and deformed:

1. **Partition.** The catchment is rasterised on a regular grid (Lambert-93
   km) into regions: the leaves (walk-in and roaded side valleys) and the
   corridors (valley floors and faces along each tree edge, the junction
   land). Each grid cell becomes two triangles.
2. **Fractures.** Every boundary between two regions is a drainage divide,
   except where water crosses it (leaf outlets, junctions: the tree nodes).
   A divide is cut open (*fractured*) unless it is **welded** near a tree
   node. Mesh nodes on a fracture are duplicated, one copy per side; at a
   crack tip they stay shared, so cracks open like wedges. Where a road or an
   easy path (T1-T2) crosses a divide and reaches well into both sides (a
   col), the crack gets a zero-length spring (:func:`find_ties`).
3. **Elastic solve.** As-rigid-as-possible energy (local/global iterations),
   with leaves stiff and rigid, corridors soft and allowed to scale
   (as-similar-as-possible). Springs push the two faces of every crack apart
   by a target gap. The map expands, the corridors stretch, the leaves rotate
   and translate but keep their shape.
4. **Render.** Any raster layer on the rest grid (see
   :mod:`valleespyr.poster.maplayers`) is warped triangle by triangle. Vector
   overlays are mapped through the same mesh and split where they cross a
   crack (:func:`split_at_cracks`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np
import scipy.sparse as sp
from rasterio import features
from rasterio.transform import Affine
from scipy import ndimage
from scipy.sparse.linalg import factorized
from scipy.spatial import cKDTree

from .geo import to_km
from .leaves import LeafTree

logger = logging.getLogger(__name__)

# corner offsets (x, y) of the 4 cells around a node, in cell units: NW, NE, SW, SE
_SLOT_OFF = np.array([(-0.5, 0.5), (0.5, 0.5), (-0.5, -0.5), (0.5, -0.5)])


# ------------------------------------------------------------------ partition


@dataclass
class Partition:
    h: float  # cell size, km
    x0: float  # west edge, km (Lambert-93)
    y1: float  # north edge, km
    lab: np.ndarray  # (H, W) region index, -1 outside
    keys: list[str]  # region index -> "L<id>" or "C:<child>><parent>"
    kinds: list[str]  # walk | road | corridor
    pins: list[dict] = field(default_factory=list)  # {"xy", "kind", "pair"}
    groups: list[int] = field(default_factory=list)  # region index -> river index (all 0 for one river)

    @property
    def region_side(self) -> np.ndarray:
        """Region index -> side of a divide: each leaf its own, the corridors
        of one river together (they never crack against each other)."""
        n = len(self.keys)
        grp = np.asarray(self.groups if self.groups else [0] * n)
        is_corr = np.array([k == "corridor" for k in self.kinds])
        return np.where(is_corr, n + grp, np.arange(n))

    @property
    def shape(self):
        return self.lab.shape

    @property
    def transform(self) -> Affine:
        return Affine(self.h, 0, self.x0, 0, -self.h, self.y1)

    def cell_of(self, xy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        c = np.floor((xy[:, 0] - self.x0) / self.h).astype(int)
        r = np.floor((self.y1 - xy[:, 1]) / self.h).astype(int)
        return r, c

    @cached_property
    def nearest_inside(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Per cell: distance (km) to the nearest cell inside, and its row, col."""
        d, (ir, ic) = ndimage.distance_transform_edt(self.lab < 0, return_indices=True)
        return d * self.h, ir, ic

    def __getstate__(self):  # do not pickle the cache
        state = self.__dict__.copy()
        state.pop("nearest_inside", None)
        state.pop("_near", None)
        return state


def build_partition(tree: LeafTree, *, cell_km: float = 0.15, min_island_cells: int = 12) -> Partition:
    """Label raster of leaves + corridors over the catchment."""
    cat = to_km(tree.catchment)
    minx, miny, maxx, maxy = cat.bounds
    h = cell_km
    x0, y1 = minx - 2 * h, maxy + 2 * h
    W = int(np.ceil((maxx - x0) / h)) + 2
    H = int(np.ceil((y1 - miny) / h)) + 2
    tr = Affine(h, 0, x0, 0, -h, y1)

    river_of = getattr(tree, "river_of", {})  # older pickles: one river
    rivers = sorted({r for r in river_of.values()})
    gid = {r: i for i, r in enumerate(rivers)}
    keys, kinds, shapes, groups = [], [], [], []
    for e, g in tree.corridors.items():
        keys.append(f"C:{e[0]}>{e[1]}")
        kinds.append("corridor")
        shapes.append(to_km(g))
        groups.append(gid.get(river_of.get(e[0]), 0))
    for lf in tree.leaves:
        keys.append(f"L{lf.id}")
        kinds.append(lf.kind)
        shapes.append(to_km(lf.polygon))
        groups.append(gid.get(getattr(lf, "river", None), 0))
    # corridors first, leaves drawn over them (last wins)
    lab = features.rasterize(((g, i + 1) for i, g in enumerate(shapes)), out_shape=(H, W), transform=tr,
                             fill=0, dtype=np.int32)
    inside = features.rasterize([(cat, 1)], out_shape=(H, W), transform=tr, fill=0, dtype=np.uint8).astype(bool)

    def fill_nearest(lab):
        hole = inside & (lab == 0)
        if hole.any():
            _, (ir, ic) = ndimage.distance_transform_edt(lab == 0, return_indices=True)
            lab[hole] = lab[ir[hole], ic[hole]]
        return lab

    lab = fill_nearest(lab)
    # drop small islands of a region (rasterisation / simplification noise)
    for k in range(1, len(keys) + 1):
        comp, n = ndimage.label(lab == k)
        if n <= 1:
            continue
        sizes = np.bincount(comp.ravel())[1:]
        keep = 1 + int(np.argmax(sizes))
        drop = (comp > 0) & (comp != keep) & (sizes[np.maximum(comp - 1, 0)] < min_island_cells)
        lab[drop] = 0
    lab = fill_nearest(lab)
    lab[~inside] = 0
    lab = lab - 1
    logger.info("partition: %d x %d cells of %.0f m, %d regions, %d cells inside",
                H, W, h * 1000, len(keys), int((lab >= 0).sum()))
    return Partition(h=h, x0=x0, y1=y1, lab=lab, keys=keys, kinds=kinds, groups=groups)


def _rasterize_lines(part: Partition, geoms_km) -> np.ndarray:
    geoms = [g for g in geoms_km if g is not None and not g.is_empty]
    if not geoms:
        return np.zeros(part.shape, bool)
    return features.rasterize(((g, 1) for g in geoms), out_shape=part.shape, transform=part.transform,
                              all_touched=True, dtype=np.uint8).astype(bool)


_STEPS = [(dr, dc, float(np.hypot(dr, dc))) for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc]


def _reaches(net: np.ndarray, side: np.ndarray, dist: np.ndarray, r0: int, c0: int,
             walk_cells: float, deep_km: float) -> bool:
    """From cell (r0, c0), walking at most ``walk_cells`` along the network
    ``net`` without leaving the cell's side, does one get ``deep_km`` away
    from the divides?"""
    import heapq

    H, W = net.shape
    s0 = side[r0, c0]
    best = {(r0, c0): 0.0}
    heap = [(0.0, r0, c0)]
    while heap:
        g, r, c = heapq.heappop(heap)
        if dist[r, c] >= deep_km:
            return True
        if g > best[(r, c)]:
            continue
        for dr, dc, w in _STEPS:
            rr, cc = r + dr, c + dc
            gn = g + w
            if (0 <= rr < H and 0 <= cc < W and gn <= walk_cells and net[rr, cc] and side[rr, cc] == s0
                    and gn < best.get((rr, cc), np.inf)):
                best[(rr, cc)] = gn
                heapq.heappush(heap, (gn, rr, cc))
    return False


def find_pins(part: Partition, tree: LeafTree, *, roads=None, paths=None, bond_sac: int = 2,
              deep_km: float = 0.35, walk_km: float = 1.0, cluster_km: float = 0.8) -> list[dict]:
    """Points where a divide is held together.

    * ``node``: every tree node (leaf outlets, junctions, root): water flows
      across the region boundary there.
    * ``road`` / ``path``: a departmental road or an easy path crossing from
      one side of a divide to the other where, walking at most ``walk_km``
      along the network from the crossing, one gets ``deep_km`` away from the
      divides on both sides. A crest trail zig-zagging on the divide is no
      crossing, except where trails go down both sides close together (a
      col). The catchment edge does not count as a divide, nor do
      corridor-corridor boundaries within one river (its junction land is
      one side, as it never cracks: see :func:`build_mesh`). Crossings of one region pair are
      clustered within ``cluster_km`` and one pin is kept per cluster.
    """
    from pyproj import Transformer

    to93 = Transformer.from_crs(4326, 2154, always_xy=True)
    pins = []
    for k, nd in tree.nodes.items():
        x, y = to93.transform(nd["lon"], nd["lat"])
        pins.append({"xy": (x / 1000, y / 1000), "kind": "node", "pair": None, "node": k})

    lab = part.lab
    H, W = lab.shape
    side = np.where(lab >= 0, part.region_side[np.maximum(lab, 0)], -1)
    bnd = np.zeros(lab.shape, bool)
    for ax in (0, 1):
        a, b = (side[:-1], side[1:]) if ax == 0 else (side[:, :-1], side[:, 1:])
        d = (a != b) & (a >= 0) & (b >= 0)  # divides only, not the catchment edge
        if ax == 0:
            bnd[1:] |= d
            bnd[:-1] |= d
        else:
            bnd[:, 1:] |= d
            bnd[:, :-1] |= d
    dist = ndimage.distance_transform_edt(~bnd) * part.h
    walk_cells = walk_km / part.h

    layers = []
    if roads is not None and len(roads):
        layers.append(("road", [to_km(g) for g in roads.geometry]))
    if paths is not None and len(paths):
        easy = paths[paths["sac"] <= bond_sac]
        layers.append(("path", [to_km(g) for g in easy.geometry]))
    for kind, geoms in layers:
        net = _rasterize_lines(part, geoms) & (lab >= 0)
        memo: dict[tuple[int, int], bool] = {}

        def deep(r, c, net=net, memo=memo):
            if (r, c) not in memo:
                memo[(r, c)] = _reaches(net, side, dist, r, c, walk_cells, deep_km)
            return memo[(r, c)]

        cand = []
        for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
            a = (slice(0, H - dr), slice(max(0, -dc), W - max(0, dc)))
            b = (slice(dr, H), slice(max(0, dc), W + min(0, dc)))
            sa, sb = side[a], side[b]
            m = net[a] & net[b] & (sa != sb) & (sa >= 0) & (sb >= 0)
            rr, cc = np.nonzero(m)
            ra, ca = rr + a[0].start, cc + a[1].start
            for r, c in zip(ra, ca, strict=True):
                if not (deep(r, c) and deep(r + dr, c + dc)):
                    continue
                A, B = lab[r, c], lab[r + dr, c + dc]
                cx = part.x0 + (c + 0.5 + dc / 2) * part.h
                cy = part.y1 - (r + 0.5 + dr / 2) * part.h
                cand.append((min(A, B), max(A, B), cx, cy))
        # cluster per region pair
        by_pair: dict[tuple[int, int], list] = {}
        for A, B, x, y in cand:
            by_pair.setdefault((int(A), int(B)), []).append((x, y))
        for pair, pts in by_pair.items():
            pts = np.array(pts)
            lab_c = _single_linkage(pts, cluster_km)
            for cl in np.unique(lab_c):
                q = pts[lab_c == cl]
                med = q[np.argmin(((q[:, None] - q[None]) ** 2).sum(-1).sum(1))]
                pins.append({"xy": (float(med[0]), float(med[1])), "kind": kind, "pair": pair})
    logger.info("pins: %s", {k: sum(p["kind"] == k for p in pins) for k in ("node", "road", "path")})
    return pins


def _single_linkage(pts: np.ndarray, eps: float) -> np.ndarray:
    parent = np.arange(len(pts))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in cKDTree(pts).query_pairs(eps):
        a, b = find(i), find(j)
        if a != b:
            parent[a] = b
    return np.array([find(i) for i in range(len(pts))])


# ----------------------------------------------------------------------- mesh


@dataclass
class Mesh:
    rest: np.ndarray  # (N, 2) km
    tris: np.ndarray  # (T, 3) vertex ids, counter-clockwise
    tri_region: np.ndarray  # (T,) region index
    tri_of_cell: np.ndarray  # (H, W, 2) triangle ids, -1 outside
    cracks: np.ndarray  # (S, 2) vertex pairs (a, b)
    crack_n: np.ndarray  # (S, 2) unit normal, from a's side toward b's side
    crack_lab: np.ndarray  # (S, 2) region index of a's side and b's side
    bonded_h: np.ndarray  # (H, W-1) cell (r,c)-(r,c+1) joined
    bonded_v: np.ndarray  # (H-1, W) cell (r,c)-(r+1,c) joined


def build_mesh(part: Partition, *, pin_node_km: float = 0.45, crack_corridors: bool = False) -> Mesh:
    """Divides stay welded within ``pin_node_km`` of a tree node. With
    ``crack_corridors`` False, corridor-corridor boundaries of one river
    never crack: its junction land is one continuous soft material, only
    divides touching a leaf or another river open. Road / path crossings do not weld: see :func:`find_ties`."""
    lab = part.lab
    is_corr = np.r_[np.array([k == "corridor" for k in part.kinds]), False]  # index -1 -> False
    grp = np.r_[np.asarray(part.groups if part.groups else [0] * len(part.keys)), -1]
    H, W = lab.shape
    h = part.h

    # --- which neighbouring cells stay joined
    node_xy = np.array([p["xy"] for p in part.pins if p["kind"] == "node"])
    node_tree = cKDTree(node_xy) if len(node_xy) else None

    def joined(la, lb, mx, my):
        same = (la == lb) & (la >= 0)
        diff = (la != lb) & (la >= 0) & (lb >= 0)
        out = same.copy()
        if not crack_corridors:
            cc_ = diff & is_corr[la] & is_corr[lb] & (grp[la] == grp[lb])
            out |= cc_
            diff = diff & ~cc_
        idx = np.nonzero(diff)
        if len(idx[0]) == 0:
            return out
        q = np.column_stack([mx[idx], my[idx]])
        ok = np.zeros(len(q), bool)
        if node_tree is not None:
            d, _ = node_tree.query(q)
            ok |= d <= pin_node_km
        out[idx] = ok
        return out

    cc, rr = np.meshgrid(np.arange(W), np.arange(H))
    cx = part.x0 + (cc + 0.5) * h
    cy = part.y1 - (rr + 0.5) * h
    bonded_h = joined(lab[:, :-1], lab[:, 1:], cx[:, :-1] + h / 2, cy[:, :-1])
    bonded_v = joined(lab[:-1], lab[1:], cx[:-1], cy[:-1] - h / 2)

    # --- node copies. Padded arrays: node (i, j) touches padded cells
    # NW (i, j), NE (i, j+1), SW (i+1, j), SE (i+1, j+1)
    labp = np.full((H + 2, W + 2), -1, np.int64)
    labp[1:-1, 1:-1] = lab
    bH = np.zeros((H + 2, W + 1), bool)
    bH[1:-1, 1:-1] = bonded_h
    bV = np.zeros((H + 1, W + 2), bool)
    bV[1:-1, 1:-1] = bonded_v
    R, C = np.meshgrid(np.arange(H + 1), np.arange(W + 1), indexing="ij")
    slots = np.stack([labp[R, C], labp[R, C + 1], labp[R + 1, C], labp[R + 1, C + 1]], -1)  # (H+1, W+1, 4)
    valid = slots >= 0
    # links between slots: (NW,NE) north, (NE,SE) east, (SE,SW) south, (SW,NW) west
    links = np.stack([bH[R, C], bV[R, C + 1], bH[R + 1, C], bV[R, C]], -1)
    link_pairs = [(0, 1), (1, 3), (3, 2), (2, 0)]
    nval = valid.sum(-1)
    # simple: every link between two valid slots holds
    need = np.zeros(valid.shape[:2], bool)
    for k, (a, b) in enumerate(link_pairs):
        need |= valid[..., a] & valid[..., b] & ~links[..., k]
    # diagonal-only pairs (NW+SE without NE/SW etc.) also need the slow path
    need |= (nval == 2) & ((valid[..., 0] & valid[..., 3]) | (valid[..., 1] & valid[..., 2]))
    copy = np.full(valid.shape, -1, np.int64)
    simple = (nval > 0) & ~need
    n_simple = int(simple.sum())
    sid = np.full(simple.shape, -1, np.int64)
    sid[simple] = np.arange(n_simple)
    for s in range(4):
        m = simple & valid[..., s]
        copy[..., s][m] = sid[m]
    rest = [np.column_stack([part.x0 + C[simple] * h, part.y1 - R[simple] * h])]
    nxt = n_simple
    crack_a, crack_b, crack_n, crack_lab, extra = [], [], [], [], []
    for i, j in zip(*np.nonzero(need & (nval > 0)), strict=True):
        par = list(range(4))

        def find(x, par=par):
            while par[x] != x:
                x = par[x]
            return x

        for k, (a, b) in enumerate(link_pairs):
            if valid[i, j, a] and valid[i, j, b] and links[i, j, k]:
                par[find(a)] = find(b)
        groups: dict[int, list[int]] = {}
        for s in range(4):
            if valid[i, j, s]:
                groups.setdefault(find(s), []).append(s)
        gids = []
        for g in groups.values():
            for s in g:
                copy[i, j, s] = nxt
            extra.append((part.x0 + j * h, part.y1 - i * h))
            gids.append((nxt, _SLOT_OFF[g].mean(0), slots[i, j, g[0]]))
            nxt += 1
        for u in range(len(gids)):
            for v in range(u + 1, len(gids)):
                d = gids[v][1] - gids[u][1]
                nrm = np.hypot(*d)
                if nrm > 1e-6:
                    crack_a.append(gids[u][0])
                    crack_b.append(gids[v][0])
                    crack_n.append(d / nrm)
                    crack_lab.append((gids[u][2], gids[v][2]))
    rest.append(np.array(extra).reshape(-1, 2))
    rest = np.vstack(rest)

    # --- triangles: cell (r, c) corners TL=node(r,c).SE, TR=node(r,c+1).SW,
    # BL=node(r+1,c).NE, BR=node(r+1,c+1).NW
    inside = lab >= 0
    r, c = np.nonzero(inside)
    TL, TR = copy[r, c, 3], copy[r, c + 1, 2]
    BL, BR = copy[r + 1, c, 1], copy[r + 1, c + 1, 0]
    # counter-clockwise in (x, y-up): TL, BL, BR and TL, BR, TR
    t1 = np.column_stack([TL, BL, BR])
    t2 = np.column_stack([TL, BR, TR])
    tris = np.empty((2 * len(r), 3), np.int64)
    tris[0::2], tris[1::2] = t1, t2
    tri_of_cell = np.full((H, W, 2), -1, np.int64)
    tri_of_cell[r, c, 0] = np.arange(0, 2 * len(r), 2)
    tri_of_cell[r, c, 1] = np.arange(1, 2 * len(r), 2)
    tri_region = np.repeat(lab[r, c], 2)
    assert (tris >= 0).all()
    m = Mesh(rest=rest, tris=tris, tri_region=tri_region, tri_of_cell=tri_of_cell,
             cracks=np.column_stack([crack_a, crack_b]).astype(np.int64).reshape(-1, 2),
             crack_n=np.array(crack_n).reshape(-1, 2),
             crack_lab=np.array(crack_lab, np.int64).reshape(-1, 2), bonded_h=bonded_h, bonded_v=bonded_v)
    logger.info("mesh: %d vertices (%d split copies), %d triangles, %d crack springs",
                len(rest), len(extra), len(tris), len(m.cracks))
    return m


# ---------------------------------------------------------------------- ties


def find_ties(mesh: Mesh, part: Partition, *, max_km: float = 0.6) -> list[dict]:
    """One tie per road/path crossing pin: the crack spring nearest the pin
    between the same two sides (the corridors of one river count as one
    side, as they do not crack against each other). Returns
    ``{"crack": index, "pin": pin}``; the crack's target gap becomes 0 and
    its stiffness ``tie_k``: the col opens like a spring."""
    if not len(mesh.cracks):
        return []
    rs = part.region_side

    def side(lbl):
        return rs[lbl]

    sa, sb = side(mesh.crack_lab[:, 0]), side(mesh.crack_lab[:, 1])
    lo, hi = np.minimum(sa, sb), np.maximum(sa, sb)
    pos = mesh.rest[mesh.cracks[:, 0]]
    ties, used = [], set()
    for p in part.pins:
        if p["kind"] == "node" or p["pair"] is None:
            continue
        A, B = side(np.array(p["pair"]))
        m = (lo == min(A, B)) & (hi == max(A, B))
        if not m.any():
            continue
        idx = np.nonzero(m)[0]
        d = np.hypot(*(pos[idx] - np.array(p["xy"])).T)
        free = (d <= max_km) & ~np.isin(idx, list(used))
        if not free.any():  # nearest crack taken by another pin: take the next free one
            continue
        k = int(idx[free][np.argmin(d[free])])
        used.add(k)
        ties.append({"crack": k, "pin": p})
    logger.info("ties: %d crossings held by a spring", len(ties))
    return ties


def crack_gaps(mesh: Mesh, part: Partition, gap_km: float, river_gap_km: float | None = None) -> np.ndarray:
    """Target gap per crack: ``gap_km``, or ``river_gap_km`` where the two
    faces belong to different rivers (top-level catchments)."""
    gaps = np.full(len(mesh.cracks), float(gap_km))
    if river_gap_km is not None and part.groups and len(mesh.cracks):
        grp = np.asarray(part.groups)
        gaps[grp[mesh.crack_lab[:, 0]] != grp[mesh.crack_lab[:, 1]]] = river_gap_km
    return gaps


# ---------------------------------------------------------------------- solve


def _grads(rest: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-triangle P1 basis gradients (T, 3, 2) and areas (T,)."""
    P = rest[tris]
    E = np.stack([P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]], axis=2)  # columns e1, e2
    Einv = np.linalg.inv(E)
    gb, gc = Einv[:, 0, :], Einv[:, 1, :]
    G = np.stack([-gb - gc, gb, gc], axis=1)
    area = 0.5 * np.abs(np.linalg.det(E))
    return G, area


def solve(mesh: Mesh, part: Partition, *, gap_km: float | np.ndarray = 0.8, stiff_leaf: float = 30.0,
          stiff_corridor: float = 1.0, crack_k: float = 3.0, scale_max: float = 3.0,
          leaf_rot: float = 1.0, iters: int = 60, anchor: float = 1e-4,
          ties: list[dict] | None = None, tie_k: float = 300.0) -> dict:
    """Deform the mesh: leaves ARAP, corridors ASAP, crack faces pushed ``gap_km`` apart.

    ``gap_km`` is one target for every crack, or one per crack (see
    :func:`crack_gaps`).

    ``leaf_rot`` < 1 damps leaf rotations toward north-up (0 = no rotation).
    ``ties`` (see :func:`find_ties`) turn some crack springs into col springs:
    rest length 0, stiffness ``tie_k`` (vs ``crack_k``), so a crossing keeps
    the two sides closer than the bare crack but still lets it open.
    Returns ``{"x": (N, 2) deformed km, "energy": [...], "flipped": int}``.
    """
    rest, tris = mesh.rest, mesh.tris
    N, T = len(rest), len(tris)
    G, area = _grads(rest, tris)
    kinds = np.array(part.kinds)[mesh.tri_region]
    is_leaf = kinds != "corridor"
    w = np.where(is_leaf, stiff_leaf, stiff_corridor) * area

    rows = (2 * np.arange(T)[:, None, None] + np.arange(2)[None, None, :]).repeat(3, 1)  # (T,3,2)
    cols = np.broadcast_to(tris[:, :, None], (T, 3, 2))
    Gs = sp.csr_matrix((G.ravel(), (rows.ravel(), cols.ravel())), shape=(2 * T, N))
    Wd = sp.diags(np.repeat(w, 2))
    S = len(mesh.cracks)
    C = sp.csr_matrix((np.r_[np.ones(S), -np.ones(S)], (np.r_[np.arange(S), np.arange(S)],
                                                        np.r_[mesh.cracks[:, 1], mesh.cracks[:, 0]])),
                      shape=(S, N))
    kvec = np.full(S, crack_k * part.h ** 2)
    tgt = np.broadcast_to(np.asarray(gap_km, float), (S,))[:, None] * mesh.crack_n  # (S, 2)
    for t in ties or []:
        kvec[t["crack"]] = tie_k * part.h ** 2
        tgt[t["crack"]] = 0.0
    Kc = sp.diags(kvec)
    A = (Gs.T @ Wd @ Gs + C.T @ Kc @ C + anchor * part.h ** 2 * sp.identity(N)).tocsc()
    lu = factorized(A)

    x = rest.copy()
    R = np.broadcast_to(np.eye(2), (T, 2, 2)).copy()
    energy = []
    for it in range(iters):
        # global step
        rhs_common = anchor * part.h ** 2 * rest
        xn = np.empty_like(x)
        for k in range(2):
            r_k = R[:, k, :].ravel()  # target gradient of coordinate k
            b = Gs.T @ (np.repeat(w, 2) * r_k) + C.T @ (kvec * tgt[:, k]) + rhs_common[:, k]
            xn[:, k] = lu(b)
        x = xn
        # local step
        Jt = np.einsum("tvi,tvk->tik", x[tris], G)
        U, s, Vt = np.linalg.svd(Jt)
        d = np.sign(np.linalg.det(U @ Vt))
        U[:, :, 1] *= d[:, None]
        s[:, 1] *= d
        Rn = U @ Vt
        if leaf_rot < 1.0:
            ang = np.arctan2(Rn[:, 1, 0], Rn[:, 0, 0])
            ang = np.where(is_leaf, ang * leaf_rot, ang)
            ca, sa = np.cos(ang), np.sin(ang)
            Rn = np.stack([np.stack([ca, -sa], -1), np.stack([sa, ca], -1)], -2)
        sc = np.clip(s.mean(1), 1.0, scale_max)
        Rn = np.where(is_leaf[:, None, None], Rn, Rn * sc[:, None, None])
        R = Rn
        e_el = float((w * ((Jt - R) ** 2).sum((1, 2))).sum())
        e_cr = float((kvec[:, None] * ((x[mesh.cracks[:, 1]] - x[mesh.cracks[:, 0]]) - tgt) ** 2).sum())
        energy.append(e_el + e_cr)
        if it > 5 and abs(energy[-2] - energy[-1]) < 1e-5 * energy[-1]:
            break

    # remove the global rigid motion (area-weighted Procrustes, rotation + translation)
    wa = np.zeros(N)
    np.add.at(wa, tris.ravel(), np.repeat(area, 3))
    mu_r = (wa[:, None] * rest).sum(0) / wa.sum()
    mu_x = (wa[:, None] * x).sum(0) / wa.sum()
    Hm = ((x - mu_x) * wa[:, None]).T @ (rest - mu_r)
    u, _, vt = np.linalg.svd(Hm)
    Rg = u @ vt
    if np.linalg.det(Rg) < 0:
        u[:, -1] *= -1
        Rg = u @ vt
    x = (x - mu_x) @ Rg + mu_r

    Jt = np.einsum("tvi,tvk->tik", x[tris], G)
    det = np.linalg.det(Jt)
    sv = np.linalg.svd(Jt, compute_uv=False)
    flipped = int((det <= 0).sum())
    logger.info("solve: %d iterations, energy %.3g -> %.3g, %d flipped triangles, corridor stretch "
                "p50 %.2f p95 %.2f, leaf stretch p95 %.2f", len(energy), energy[0], energy[-1], flipped,
                np.median(sv[~is_leaf, 0]), np.percentile(sv[~is_leaf, 0], 95), np.percentile(sv[is_leaf, 0], 95))
    return {"x": x, "energy": energy, "flipped": flipped, "stretch": sv, "det": det}


# -------------------------------------------------------------------- mapping


def _locate(xy: np.ndarray, part: Partition, region: int | None, snap_km: float):
    """Cell (r, c) used to map each rest point, and whether one was found."""
    r, c = part.cell_of(xy)
    H, W = part.shape
    lab = part.lab
    if snap_km > 0:
        d, ir, ic = part.nearest_inside
        rr, cc = np.clip(r, 0, H - 1), np.clip(c, 0, W - 1)
        out_ = (lab[rr, cc] < 0) | (r != rr) | (c != cc)
        dd = d[rr, cc] + np.hypot(r - rr, c - cc) * part.h
        snap = out_ & (dd <= snap_km)
        r = np.where(snap, ir[rr, cc], r)
        c = np.where(snap, ic[rr, cc], c)
    found = (r >= 0) & (r < H) & (c >= 0) & (c < W)
    r = np.clip(r, 0, H - 1)
    c = np.clip(c, 0, W - 1)
    if region is not None:
        bad = lab[r, c] != region
        if bad.any():
            ii = np.nonzero(bad)[0]
            best_r, best_c = r[ii].copy(), c[ii].copy()
            best_d = np.full(len(ii), np.inf)
            for dr in range(-3, 4):
                for dc in range(-3, 4):
                    rr = np.clip(r[ii] + dr, 0, H - 1)
                    cc = np.clip(c[ii] + dc, 0, W - 1)
                    ok = lab[rr, cc] == region
                    ccx = part.x0 + (cc + 0.5) * part.h
                    ccy = part.y1 - (rr + 0.5) * part.h
                    d = np.hypot(xy[ii, 0] - ccx, xy[ii, 1] - ccy)
                    upd = ok & (d < best_d)
                    best_r[upd], best_c[upd], best_d[upd] = rr[upd], cc[upd], d[upd]
            r[ii], c[ii] = best_r, best_c
            found[ii] &= np.isfinite(best_d)  # no cell of that region nearby: not on its copy
    return r, c, found


def map_points(xy: np.ndarray, part: Partition, mesh: Mesh, x: np.ndarray, region: int | None = None,
               snap_km: float = 0.0, return_cells: bool = False):
    """Map rest points (km) through the deformed mesh. With ``region`` set,
    points are mapped with that region's copy of the mesh (for outlines that
    run along a crack); points with no cell of that region within 3 cells
    come back NaN. Points outside the mesh come back NaN, unless within
    ``snap_km`` of it: those are moved with the nearest map cell (for lines
    along the catchment edge, such as the national border).
    With ``return_cells``, also returns the (r, c) cell each point was mapped with."""
    xy = np.asarray(xy, float).reshape(-1, 2)
    r, c, found = _locate(xy, part, region, snap_km)
    fx = np.clip((xy[:, 0] - part.x0) / part.h - c, 0, 1)
    fd = np.clip((part.y1 - xy[:, 1]) / part.h - r, 0, 1)
    # t1 = (TL, BL, BR): below the TL-BR diagonal (fd >= fx); t2 = (TL, BR, TR)
    k = np.where(fd >= fx, 0, 1)
    t = np.where(found, mesh.tri_of_cell[r, c, k], -1)
    out = np.full((len(xy), 2), np.nan)
    ok = t >= 0
    tv = mesh.tris[t[ok]]
    P = mesh.rest[tv]
    q = np.column_stack([part.x0 + (c[ok] + fx[ok]) * part.h, part.y1 - (r[ok] + fd[ok]) * part.h])
    lam = _bary(P, q)
    out[ok] = np.einsum("nv,nvi->ni", lam, x[tv])
    return (out, r, c) if return_cells else out


def cells_joined(part: Partition, mesh: Mesh, r1, c1, r2, c2) -> np.ndarray:
    """Whether a line can go from cell (r1, c1) to cell (r2, c2) without
    crossing a crack. Same or edge-adjacent cells: the bond between them;
    diagonal cells: either way round the shared corner; farther apart (only
    after snapping): same region."""
    H, W = part.shape
    bh, bv = mesh.bonded_h, mesh.bonded_v

    def h(r, ca, cb):  # (r, ca) - (r, cb), |ca - cb| = 1
        return bh[np.clip(r, 0, H - 1), np.clip(np.minimum(ca, cb), 0, W - 2)]

    def v(ra, rb, c):
        return bv[np.clip(np.minimum(ra, rb), 0, H - 2), np.clip(c, 0, W - 1)]

    dr, dc = np.abs(r2 - r1), np.abs(c2 - c1)
    out = part.lab[r1, c1] == part.lab[r2, c2]  # far jumps
    out = np.where((dr == 0) & (dc == 0), True, out)
    out = np.where((dr == 0) & (dc == 1), h(r1, c1, c2), out)
    out = np.where((dr == 1) & (dc == 0), v(r1, r2, c1), out)
    diag = (h(r1, c1, c2) & v(r1, r2, c2)) | (v(r1, r2, c1) & h(r2, c1, c2))
    return np.where((dr == 1) & (dc == 1), diag, out)


def map_lines(lines: list[np.ndarray], part: Partition, mesh: Mesh, x: np.ndarray, *,
              region: int | None = None, snap_km: float = 0.0,
              keep: Callable[[np.ndarray], np.ndarray] | None = None,
              max_jump_km: float | None = None, return_src: bool = False):
    """Map polylines (rest km, densified to well under a cell) through the
    mesh and split them where they cross a crack, however little it opened.
    ``keep(rest_xy) -> bool mask`` drops points (e.g. outside the leaves).
    ``max_jump_km`` (default 4 cells) also splits at folds. With
    ``return_src`` also the index of the input line each piece comes from."""
    if not lines:
        return ([], np.zeros(0, int)) if return_src else []
    n = np.array([len(ln) for ln in lines])
    allp = np.vstack(lines)
    lid = np.repeat(np.arange(len(lines)), n)
    q, r, c = map_points(allp, part, mesh, x, region=region, snap_km=snap_km, return_cells=True)
    ok = np.isfinite(q[:, 0])
    if keep is not None:
        ok &= keep(allp)
    d = np.hypot(*np.diff(q, axis=0).T)
    lim = 4 * part.h if max_jump_km is None else max_jump_km
    edge = (lid[1:] == lid[:-1]) & ok[1:] & ok[:-1] & (d < lim)
    edge &= cells_joined(part, mesh, r[:-1], c[:-1], r[1:], c[1:])
    # runs of consecutive kept edges
    e = np.r_[False, edge, False].astype(np.int8)
    starts = np.nonzero(np.diff(e) == 1)[0]
    ends = np.nonzero(np.diff(e) == -1)[0]
    pieces = [q[a : b + 1] for a, b in zip(starts, ends, strict=True)]
    return (pieces, lid[starts]) if return_src else pieces


def _bary(P: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Barycentric coordinates of q (n, 2) in triangles P (n, 3, 2)."""
    v0, v1, v2 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 0], q - P[:, 0]
    den = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
    l1 = (v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / den
    l2 = (v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / den
    return np.column_stack([1 - l1 - l2, l1, l2])


def warp_raster(mesh: Mesh, x: np.ndarray, src: np.ndarray, src_tr: Affine, out_tr: Affine,
                out_shape: tuple[int, int], order_key: np.ndarray | None = None,
                background=1.0) -> tuple[np.ndarray, np.ndarray]:
    """Render ``src`` (rows, cols, C) laid on the rest mesh into the deformed frame.

    Triangles are rasterised in ``order_key`` order (later wins). Returns the
    image and the per-pixel triangle id (-1 = background)."""
    Ho, Wo = out_shape
    tri_id = np.full(Ho * Wo, -1, np.int64)
    srcx = np.zeros(Ho * Wo)
    srcy = np.zeros(Ho * Wo)
    Pd = x[mesh.tris]  # deformed (T,3,2)
    col = (Pd[..., 0] - out_tr.c) / out_tr.a
    row = (Pd[..., 1] - out_tr.f) / out_tr.e
    pix = np.stack([col, row], -1)  # (T,3,2) in pixel coords
    lo = np.floor(pix.min(1)).astype(int)
    hi = np.ceil(pix.max(1)).astype(int)
    size = np.maximum(hi - lo, 1).max(1)
    keyv = np.zeros(len(mesh.tris)) if order_key is None else np.asarray(order_key)
    bins = 2 ** np.ceil(np.log2(size)).astype(int)
    for key, B in sorted({(k, b) for k, b in zip(keyv.tolist(), bins.tolist(), strict=True)}):
        sel_all = np.nonzero((keyv == key) & (bins == B))[0]
        chunk = max(1, int(4e6 // (B * B)))
        for s0 in range(0, len(sel_all), chunk):
            sel = sel_all[s0 : s0 + chunk]
            gx, gy = np.meshgrid(np.arange(B), np.arange(B))
            px = lo[sel, 0][:, None] + gx.ravel()[None] + 0.5  # pixel centres
            py = lo[sel, 1][:, None] + gy.ravel()[None] + 0.5
            P = pix[sel]  # (n,3,2)
            v0 = P[:, 1] - P[:, 0]
            v1 = P[:, 2] - P[:, 0]
            den = (v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1])[:, None]
            den = np.where(np.abs(den) < 1e-12, np.nan, den)
            qx, qy = px - P[:, 0, 0][:, None], py - P[:, 0, 1][:, None]
            l1 = (qx * v1[:, 1][:, None] - v1[:, 0][:, None] * qy) / den
            l2 = (v0[:, 0][:, None] * qy - qx * v0[:, 1][:, None]) / den
            l0 = 1 - l1 - l2
            eps = -1e-9
            m = (l0 >= eps) & (l1 >= eps) & (l2 >= eps)
            m &= (px >= 0) & (px < Wo) & (py >= 0) & (py < Ho)
            ti, kk = np.nonzero(m)
            if len(ti) == 0:
                continue
            flat = (py[ti, kk].astype(int)) * Wo + px[ti, kk].astype(int)
            R = mesh.rest[mesh.tris[sel[ti]]]
            lam = np.column_stack([l0[ti, kk], l1[ti, kk], l2[ti, kk]])
            sx = (lam * R[..., 0]).sum(1)
            sy = (lam * R[..., 1]).sum(1)
            # within one chunk later triangles in `order` overwrite earlier ones
            tri_id[flat] = sel[ti]
            srcx[flat] = sx
            srcy[flat] = sy
    sc = (srcx - src_tr.c) / src_tr.a - 0.5
    sr = (srcy - src_tr.f) / src_tr.e - 0.5
    del srcx, srcy
    img = np.empty((Ho * Wo, src.shape[2]), src.dtype)
    for ch in range(src.shape[2]):
        img[:, ch] = ndimage.map_coordinates(src[..., ch], [sr, sc], order=1, mode="nearest", output=src.dtype)
    img[tri_id < 0] = background
    return img.reshape(Ho, Wo, -1), tri_id.reshape(Ho, Wo)
