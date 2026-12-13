"""Branch groups of the river tree, their colouring, and the junction land snapped to the crack grid."""

import numpy as np
import shapely

from valleespyr.poster.branches import PALETTE, branches, colour, hexrgb, subtree_area
from valleespyr.poster.leaves import Leaf, LeafTree
from valleespyr.poster.vectors import snap_grid


def _tree() -> LeafTree:
    """root - J1 - J2 - L0 (50 km²)          trunk
                     \\ J3 - L1 (20), L4 (10) main branch, subtree inherits
                \\ L2 (15)                     main branch
                \\ L3 (3)                      under 5 %: the trunk's"""
    area = {0: 50.0, 1: 20.0, 2: 15.0, 3: 3.0, 4: 10.0}
    leaves = [Leaf(i, 0, 0, 0.0, 0.0, a, shapely.Point(0, 0), name=f"leaf{i}") for i, a in area.items()]
    kids = {"root": ["J1"], "J1": ["L3", "J2", "L2"], "J2": ["J3", "L0"], "J3": ["L4", "L1"]}
    nodes = {k: {"lon": 0, "lat": 0, "children": kids.get(k, [])} for k in [*kids, *(f"L{i}" for i in area)]}
    return LeafTree(leaves=leaves, nodes=nodes)


def test_subtree_area():
    a = subtree_area(_tree())
    assert a["J3"] == 30 and a["J2"] == 80 and a["J1"] == 98 and a["root"] == 98 and a["L2"] == 15


def test_branches_trunk_threshold_and_inheritance():
    of, groups = branches(_tree(), share=0.05)
    trunk = "trunk:river"
    # the trunk climbs the child draining the most
    assert of[("J1", "root")] == of[("J2", "J1")] == of[("L0", "J2")] == trunk
    # side branches over 5 % of the river get their own group, named after their largest leaf
    assert of[("L2", "J1")] == "branch:L2"
    assert of[("J3", "J2")] == "branch:J3" and groups["branch:J3"].name == "leaf1"
    # the whole subtree inherits
    assert of[("L1", "J3")] == of[("L4", "J3")] == "branch:J3"
    # under the threshold: the trunk's
    assert of[("L3", "J1")] == trunk
    assert set(groups) == {trunk, "branch:L2", "branch:J3"}
    assert groups[trunk].level == 0 and groups["branch:J3"].level == 1
    assert len(of) == sum(len(n["children"]) for n in _tree().nodes.values())
    # a higher threshold folds the smaller branch into the trunk
    of, groups = branches(_tree(), share=0.2)
    assert of[("L2", "J1")] == trunk and "branch:J3" in groups


def test_colour_neighbours_differ():
    sq = {f"g{i}": shapely.box(i, 0, i + 1, 1) for i in range(5)}  # a row of touching squares
    area = {g: 5 - i for i, g in enumerate(sq)}
    c = colour(sq, area, near=0.1)
    assert all(c[f"g{i}"] != c[f"g{i + 1}"] for i in range(4))
    assert all(0 <= v < len(PALETTE) for v in c.values())
    assert hexrgb((1.0, 0.5, 0.0)) == "#ff8000" and hexrgb((1.0, 0.5, 0.0), 0.5) == "#804000"


def test_snap_grid_nodes_and_diagonals():
    off = (0.3, 0.7)
    blob = shapely.Point(5, 5).buffer(4.2).union(shapely.box(5, 4, 14, 6.5))
    g = snap_grid(blob, 1.0, off)
    assert g.is_valid and abs(g.area - blob.area) < 0.1 * blob.area
    for poly in getattr(g, "geoms", [g]):
        xy = np.asarray(poly.exterior.coords)
        k = xy - off
        assert np.allclose(k, np.round(k), atol=1e-9)  # every vertex on a node
        d = np.abs(np.diff(xy, axis=0))
        assert np.all((d < 1e-9).any(1) | (np.abs(d[:, 0] - d[:, 1]) < 1e-9))  # axis or 45°
    # a sliver under a step collapses
    assert snap_grid(shapely.box(0.35, 0, 0.45, 10), 1.0).is_empty
