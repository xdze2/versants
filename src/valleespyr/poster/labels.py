"""Label placement on the page, with hand patches.

Every label (a row of the ``labels`` layer of :mod:`.vectors`) has an anchor
in page mm and, by its ``kind``, a list of candidate positions around it.
:func:`place` puts them greedily by ``rank`` (towns first): each takes its
first position whose box (true text extents, in mm) overlaps neither a label
already placed nor a point symbol; one that fits nowhere is hidden.

Patches come first. ``patches.yaml`` next to the map, keyed by the id of what
the label names (an OSM id, ``leaf:<lon>,<lat>`` ...)::

    labels:
      n26694473: {pos: SW}            # one of the candidate names below
      n1234: {dx: -3, dy: 2, ha: right, va: center}   # pt, any position
      n5678: {text: "St-Lary", size: 7}
      w999: {hide: true}

A patched label is placed first and kept even where it collides. A patch
whose id is in no label is reported as stale.
"""

from __future__ import annotations

import logging
from functools import cache
from pathlib import Path

import geopandas as gpd
import yaml
from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath

logger = logging.getLogger(__name__)

MM = 72 / 25.4  # pt per mm
LINE = 1.15  # line height, in font sizes
SYMBOL_MM = {"places": 1.2, "peaks": 1.4, "huts": 1.3}  # point symbols as obstacles (box side)

# position -> (dx, dy) as multiples of the gap, ha, va
_POS = {
    "NE": (1, 0.6, "left", "baseline"), "E": (1, 0, "left", "center"), "SE": (1, -0.6, "left", "top"),
    "NW": (-1, 0.6, "right", "baseline"), "W": (-1, 0, "right", "center"), "SW": (-1, -0.6, "right", "top"),
    "N": (0, 1, "center", "bottom"), "S": (0, -1, "center", "top"), "C": (0, 0, "center", "center"),
}
# candidates by kind of label (first = the default look); gap in pt
_CANDIDATES = {
    "place": (["NE", "SE", "NW", "SW", "E", "W", "N", "S"], 2.3),
    "station": (["NE", "SE", "NW", "SW", "E", "W", "N", "S"], 2.9),
    "peak": (["S", "N", "E", "W", "SE", "NE", "SW", "NW"], 1.8),
    "hut": (["N", "S", "E", "W"], 3.5),
    "lake": (["C", "N", "S"], 2.0),
    "leaf": (["C", "N", "S"], 5.0),
}


@cache
def _extent_pt(text: str, size: float, weight: str, style: str) -> tuple[float, float, float]:
    """Width, height above the baseline and depth below it of ``text`` (pt)."""
    prop = FontProperties(weight=weight, style=style)
    lines = text.split("\n")
    w = 0.0
    for ln in lines:
        if ln:
            ext = TextPath((0, 0), ln, size=size, prop=prop).get_extents()
            w = max(w, ext.x1)
    asc, desc = 0.75 * size, 0.25 * size
    return w, asc, desc + (len(lines) - 1) * LINE * size


def box_mm(x, y, text, size, weight, style, dx, dy, ha, va) -> tuple[float, float, float, float]:
    """The label's box (x0, y0, x1, y1) in page mm."""
    w, asc, desc = _extent_pt(text, size, weight, style)
    h = asc + desc
    x0 = {"left": 0.0, "center": -w / 2, "right": -w}[ha] + dx
    base = {"baseline": 0.0, "bottom": desc, "top": -asc, "center": (desc - asc) / 2}[va] + dy  # baseline y
    y0 = base - desc
    return (x + x0 / MM, y + y0 / MM, x + (x0 + w) / MM, y + (y0 + h) / MM)


class _Grid:
    """Boxes in a uniform bucket grid: overlap queries."""

    def __init__(self, cell: float):
        self.cell, self.b, self.boxes = cell, {}, []

    def _keys(self, bx):
        c = self.cell
        for i in range(int(bx[0] // c), int(bx[2] // c) + 1):
            for j in range(int(bx[1] // c), int(bx[3] // c) + 1):
                yield i, j

    def add(self, bx, owner=None) -> None:
        n = len(self.boxes)
        self.boxes.append((bx, owner))
        for k in self._keys(bx):
            self.b.setdefault(k, []).append(n)

    def hits_other(self, bx, owner) -> bool:
        for k in self._keys(bx):
            for n in self.b.get(k, ()):
                o, own = self.boxes[n]
                if own == owner:
                    continue
                if bx[0] < o[2] and o[0] < bx[2] and bx[1] < o[3] and o[1] < bx[3]:
                    return True
        return False


def load_patches(path: Path) -> dict:
    if not path.exists():
        return {}
    return (yaml.safe_load(path.read_text()) or {}).get("labels", {}) or {}


def place(labels: gpd.GeoDataFrame, symbols: dict[str, gpd.GeoDataFrame], patches: dict,
          margin_mm: float = 0.3) -> tuple[gpd.GeoDataFrame, dict]:
    """Labels with ``pos``, ``dx_pt``, ``dy_pt``, ``ha``, ``va`` set and ``shown``;
    and a report (placed, hidden, patched, stale patch ids)."""
    L = labels.copy()
    L["pos"] = ""
    L["shown"] = False
    L["patched"] = False
    grid = _Grid(5.0)
    for layer, side in SYMBOL_MM.items():
        g = symbols.get(layer)
        if g is None:
            continue
        for oid, pt in zip(g["id"], g.geometry, strict=True):
            h = side / 2
            grid.add((pt.x - h, pt.y - h, pt.x + h, pt.y + h), owner=oid)

    known = set(L["of"])
    stale = sorted(set(patches) - known)
    for k in stale:
        logger.warning("stale label patch: %s names no label", k)

    def try_put(i, row, dx, dy, ha, va, force=False) -> bool:
        bx = box_mm(row.geometry.x, row.geometry.y, row.text, row.size_pt, row.weight, row.style, dx, dy, ha, va)
        pad = (bx[0] - margin_mm, bx[1] - margin_mm, bx[2] + margin_mm, bx[3] + margin_mm)
        if not force and grid.hits_other(pad, row.of):
            return False
        grid.add(bx, owner=row.of)
        L.loc[i, ["dx_pt", "dy_pt", "ha", "va", "shown"]] = [dx, dy, ha, va, True]
        return True

    # 1. patched labels: as told, kept even where they collide
    for i, row in L[L["of"].isin(patches)].iterrows():
        pt = patches[row.of] or {}
        if pt.get("hide"):
            L.loc[i, ["pos", "patched"]] = ["hidden", True]
            continue
        row = row.copy()
        if "text" in pt:
            L.loc[i, "text"] = row["text"] = str(pt["text"])
        if "size" in pt:
            L.loc[i, "size_pt"] = row["size_pt"] = float(pt["size"])
        _cands, gap = _CANDIDATES[row.kind]
        if "pos" in pt:
            fx, fy, ha, va = _POS[pt["pos"]]
            dx, dy, pos = fx * gap, fy * gap, pt["pos"]
        else:
            dx, dy = float(pt.get("dx", row.dx_pt)), float(pt.get("dy", row.dy_pt))
            ha, va, pos = pt.get("ha", row.ha), pt.get("va", row.va), "patch"
        try_put(i, row, dx, dy, ha, va, force=True)
        L.loc[i, ["pos", "patched"]] = [pos, True]

    # 2. the rest, greedily by rank then size
    rest = L[~L["patched"]].sort_values(["rank", "size_pt"], ascending=[True, False], kind="stable")
    for i, row in rest.iterrows():
        cands, gap = _CANDIDATES[row.kind]
        for pos in cands:
            fx, fy, ha, va = _POS[pos]
            if try_put(i, row, fx * gap, fy * gap, ha, va):
                L.loc[i, "pos"] = pos
                break
    default = L["kind"].map(lambda k: _CANDIDATES[k][0][0])
    rep = {"labels": len(L), "shown": int(L["shown"].sum()), "patched": int(L["patched"].sum()),
           "hidden": L.loc[~L["shown"] & ~L["patched"], "of"].tolist(), "stale": stale,
           "moved": int((L["shown"] & ~L["patched"] & (L["pos"] != default)).sum())}
    logger.info("labels: %d of %d shown, %d patched, %d moved off their default, %d hidden, %d stale patches",
                rep["shown"], rep["labels"], rep["patched"], rep["moved"], len(rep["hidden"]), len(stale))
    return L, rep
