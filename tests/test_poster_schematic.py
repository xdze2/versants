"""Road / river diagram: bridges are kept, and no crossing is added."""

import numpy as np
from shapely.geometry import LineString

from valleespyr.poster import schematic as sch


def _cross_count(a: list[np.ndarray], b: list[np.ndarray]) -> int:
    pts = set()
    for x in a:
        for y in b:
            g = LineString(x).intersection(LineString(y))
            for p in getattr(g, "geoms", [g]):
                if not p.is_empty:
                    pts.add(tuple(np.round(np.asarray(p.coords[0]), 6)))
    return len(pts)


def test_node_together_cuts_at_bridges_only():
    road = [np.array([[0.0, 0.0], [1.0, 0.0], [2.0, 0.0]])]
    river = [np.array([[1.5, -1.0], [1.5, 1.0]])]
    e, c, r, nb = sch.node_together(road, [2], river)
    assert nb == 1
    assert len(e) == 2 and len(r) == 2 and c == [2, 2]
    for x in e + r:
        assert (1.5, 0.0) in {tuple(x[0]), tuple(x[-1])}


def test_diagram_keeps_the_real_crossings():
    # a river meandering close along a road, crossing it twice for real:
    # simplified on their own, the two lines would cross more often
    t = np.linspace(0, 10, 400)
    road = np.column_stack([t, 0.15 * np.sin(3 * t)])
    river = np.column_stack([t, 0.25 * np.sin(0.63 * t) + 0.05 * np.sin(11 * t) + 0.02])
    real = _cross_count([road], [river])
    for mode in ("simplify", "octi", "bundle"):
        # strict: not even a touch next to a bridge
        dg = sch.diagram([road], [1], [river], mode=mode, km_per_mm=0.5, node_mm=0.0)
        assert dg["bridges"] == real
        assert _cross_count(dg["edges"], dg["rivers"]) == real
        # default: lines may touch within node_mm of a node they share, never cross elsewhere
        dg = sch.diagram([road], [1], [river], mode=mode, km_per_mm=0.5)
        geoms = [LineString(g) for g in dg["edges"] + dg["rivers"]]
        assert sch.crossings(geoms, 0.6 * 0.5) == []
        assert dg["bridges"] == real


def test_diagram_keeps_a_loop():
    # a river loop (around an island) whose two ends are the same bridge
    road = np.array([[-1.0, 0.0], [1.0, 0.0]])
    a = np.linspace(0, 2 * np.pi, 60)
    loop = np.column_stack([0.8 * np.sin(a), 0.5 - 0.5 * np.cos(a)])  # through (0, 0) only
    for mode in ("simplify", "octi", "bundle"):
        dg = sch.diagram([road], [1], [loop], mode=mode, km_per_mm=0.5)
        assert all(len(r) >= 2 for r in dg["rivers"] + dg["edges"])
