"""Label placement: collisions, candidate fallback, hand patches."""

import geopandas as gpd
import shapely

from valleespyr.poster.labels import box_mm, place


def _labels(rows):
    base = {"size_pt": 8.0, "dx_pt": 2.3, "dy_pt": 1.4, "ha": "left", "va": "baseline", "color": "#222",
            "weight": "normal", "style": "normal", "rank": 2, "kind": "place"}
    return gpd.GeoDataFrame([{**base, "id": f"label:{r['of']}", **r} for r in rows], geometry="geometry")


def _symbols(L):
    return {"places": gpd.GeoDataFrame({"id": L["of"]}, geometry=list(L.geometry))}


def test_box_follows_alignment():
    left = box_mm(10, 10, "Arreau", 8, "normal", "normal", 2.3, 1.4, "left", "baseline")
    right = box_mm(10, 10, "Arreau", 8, "normal", "normal", -2.3, 1.4, "right", "baseline")
    assert left[0] > 10 and right[2] < 10
    assert abs((left[2] - left[0]) - (right[2] - right[0])) < 1e-9
    top = box_mm(10, 10, "Pic\n2500", 5.2, "normal", "normal", 0, -1.8, "center", "top")
    assert top[3] < 10 and top[0] < 10 < top[2]  # under the anchor, centred
    assert top[3] - top[1] > 2 * 5.2 / (72 / 25.4)  # two lines


def test_second_label_moves_then_hides():
    L = _labels([{"of": "a", "text": "Bordères-Louron", "geometry": shapely.Point(10, 10)},
                 {"of": "b", "text": "Ris", "rank": 3, "geometry": shapely.Point(12, 8)}])
    out, rep = place(L, _symbols(L), {})
    assert out["shown"].all()
    assert out.loc[0, "pos"] == "NE" and out.loc[1, "pos"] != "NE"
    # twelve labels on one spot: a few fit around it, never overlapping, the rest hidden
    many = _labels([{"of": f"p{i}", "text": "Saint-Lary-Soulan", "geometry": shapely.Point(10, 10)}
                    for i in range(12)])
    out, rep = place(many, {}, {})
    shown = out[out["shown"]]
    assert 1 < len(shown) < 12 and len(rep["hidden"]) == 12 - len(shown)
    boxes = [shapely.box(*box_mm(r.geometry.x, r.geometry.y, r.text, r.size_pt, r.weight, r.style, r.dx_pt,
                                 r.dy_pt, r.ha, r.va)) for r in shown.itertuples()]
    assert all(not a.intersects(b) or a.intersection(b).area < 1e-9
               for i, a in enumerate(boxes) for b in boxes[i + 1:])


def test_patches_win_and_stale_ones_are_reported():
    L = _labels([{"of": "a", "text": "Arreau", "geometry": shapely.Point(10, 10)},
                 {"of": "b", "text": "Médas", "geometry": shapely.Point(30, 10)},
                 {"of": "c", "text": "Cadéac", "geometry": shapely.Point(50, 10)}])
    patches = {"a": {"pos": "SW", "text": "ARREAU"}, "b": {"hide": True},
               "c": {"dx": -3, "dy": 0, "ha": "right", "va": "center"}, "gone": {"hide": True}}
    out, rep = place(L, _symbols(L), patches)
    a, b, c = (out[out["of"] == k].iloc[0] for k in "abc")
    assert a.pos == "SW" and a.text == "ARREAU" and a.ha == "right" and a.shown
    assert not b.shown and b.pos == "hidden"
    assert (c.dx_pt, c.ha, c.va, c.pos) == (-3, "right", "center", "patch")
    assert rep["stale"] == ["gone"] and rep["patched"] == 3 and rep["hidden"] == []
