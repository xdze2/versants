"""The first levels of the river tree, as colour groups for the junction land.

On a large sheet the tree's shape is lost among hundreds of corridors. Each
river's **trunk** (from its outlet, always up the child that drains the most)
and each **main branch** (a side branch off the trunk draining at least
``share`` of its river) gets its own pale hue; everything upstream of a main
branch takes the branch's hue, the small side branches take the trunk's.

:func:`branches` maps each tree edge to its group; :func:`colour` gives
neighbouring groups different hues (greedy, largest first).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import shapely

from .geo import to_km
from .leaves import LeafTree

# pale tints for the junction land, read as paper; the outline is the same hue, darker
PALETTE = [
    (0.900, 0.940, 0.830),  # green
    (0.850, 0.910, 0.965),  # blue
    (0.975, 0.910, 0.780),  # ochre
    (0.965, 0.860, 0.850),  # rose
    (0.900, 0.875, 0.965),  # lilac
    (0.820, 0.940, 0.905),  # teal
    (0.985, 0.880, 0.790),  # peach
    (0.925, 0.925, 0.780),  # olive
]


@dataclass
class Branch:
    id: str  # "trunk:<river>" or "branch:<node key where it joins the trunk>"
    level: int  # 0 trunk, 1 main branch
    river: str
    area_km2: float
    name: str | None = None


def subtree_area(tree: LeafTree) -> dict[str, float]:
    """km² drained by each node: its leaves and corridors upstream."""
    corr = {e: to_km(p).area for e, p in tree.corridors.items()}
    area: dict[str, float] = {}
    for root in (k for k in tree.nodes if k.startswith("root")):
        stack = [(root, False)]
        while stack:  # post-order, no recursion (deep trees)
            k, done = stack.pop()
            if not done:
                stack.append((k, True))
                stack += [(c, False) for c in tree.nodes[k]["children"]]
                continue
            a = tree.leaves[int(k[1:])].area_km2 if k.startswith("L") else 0.0
            area[k] = a + sum(area[c] + corr.get((c, k), 0.0) for c in tree.nodes[k]["children"])
    return area


def _name(tree: LeafTree, top: str, area: dict[str, float]) -> str | None:
    """A name for the branch from ``top``: the name of its largest named leaf."""
    best, stack = None, [top]
    while stack:
        k = stack.pop()
        if k.startswith("L"):
            lf = tree.leaves[int(k[1:])]
            if lf.name and (best is None or lf.area_km2 > best.area_km2):
                best = lf
        stack += tree.nodes[k]["children"]
    return best.name if best else None


def branches(tree: LeafTree, share: float = 0.05) -> tuple[dict[tuple[str, str], str], dict[str, Branch]]:
    """Tree edge (child, parent) -> group id, and the groups."""
    area = subtree_area(tree)
    of: dict[tuple[str, str], str] = {}
    groups: dict[str, Branch] = {}
    for root in (k for k in tree.nodes if k.startswith("root")):
        river = root.split(":", 1)[1] if ":" in root else "river"
        tot = max(area[root], 1e-9)
        trunk = f"trunk:{river}"
        groups[trunk] = Branch(trunk, 0, river, tot, river if ":" in root else None)
        k = root
        while tree.nodes[k]["children"]:
            ch = sorted(tree.nodes[k]["children"], key=lambda c: -area[c])
            for c in ch:
                if c is ch[0]:
                    g = trunk
                elif area[c] >= share * tot:
                    g = f"branch:{c}"
                    groups[g] = Branch(g, 1, river, area[c], _name(tree, c, area))
                else:
                    g = trunk
                of[(c, k)] = g
                if c is not ch[0]:  # the whole side branch takes its group
                    stack = [c]
                    while stack:
                        n = stack.pop()
                        for cc in tree.nodes[n]["children"]:
                            of[(cc, n)] = g
                            stack.append(cc)
            k = ch[0]
    return of, groups


def colour(polys: dict[str, object], area: dict[str, float], near: float) -> dict[str, int]:
    """Group -> palette index, groups closer than ``near`` (their polygons' units)
    getting different ones when the palette allows; largest groups first."""
    ids = sorted(polys, key=lambda g: -area.get(g, 0.0))
    geoms = [polys[g] for g in ids]
    tree = shapely.STRtree(geoms)
    out: dict[str, int] = {}
    for i, g in enumerate(ids):
        nb = tree.query(geoms[i], predicate="dwithin", distance=near)
        used = {out[ids[j]] for j in nb if ids[j] in out}
        free = [c for c in range(len(PALETTE)) if c not in used]
        # among the free hues, the least used so far: the colours spread over the sheet
        counts = np.bincount(list(out.values()), minlength=len(PALETTE)) if out else np.zeros(len(PALETTE))
        out[g] = min(free, key=lambda c: counts[c]) if free else int(np.argmin(counts))
    return out


def hexrgb(rgb, k: float = 1.0) -> str:
    return "#" + "".join(f"{round(255 * min(1.0, c * k)):02x}" for c in rgb)
