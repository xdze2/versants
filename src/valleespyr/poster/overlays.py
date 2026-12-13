"""Vector overlays of the fractured map, drawn with matplotlib on axes in deformed km.

Each function maps its rest-frame layer through the :class:`~.sheet.Sheet`
(``x`` = node positions, the solve by default, ``mesh.rest`` for the map at
rest) and draws it.

Sizes are print sizes: the figure is the printed page (:func:`paper_figure`),
so line widths, marker and font sizes are in points on paper, and label
offsets in points (``offset points``), whatever the output resolution.
"""

from __future__ import annotations

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.collections import LineCollection

from .geo import to_km
from .sheet import Sheet, pts_km

HALO = [pe.withStroke(linewidth=1.6, foreground=(1, 1, 1, 0.75))]

# per road class: (casing colour, casing width, fill colour, fill width) in pt, major first
ROAD_STYLE = [("#7a1414", 4.8, "#d7301f", 3.4), ("#8a2a14", 4.0, "#ef5a32", 2.7),
              ("#9a5a10", 3.4, "#fdb042", 2.3), ("#8c7a50", 2.7, "#ffe98a", 1.7),
              ("#a0a0a0", 1.8, "#ffffff", 1.0)]
PLACE_STYLE = {"town": (12.0, "bold", "#222", 4.8), "village": (8.0, "normal", "#333", 3.2),
               "hamlet": (5.2, "normal", "#555", 1.8)}  # font size, weight, colour, marker size
RIVER, RIVER_W = "#3d7fc4", 1.3
STREAM_W = 0.6
# footpaths: width in pt and dash pattern in line widths (matplotlib and MapLibre
# both scale dashes by the width): about 3.6 / 1.9 pt dashes, 0.9 / 1.4 pt dots
PATH_STYLE = {"track": (0.6, None), "easy": (0.8, (4.5, 2.4)), "hard": (0.75, (1.2, 1.9))}
MM = 72 / 25.4  # pt per mm


def paper_figure(view, km_per_mm: float, width_px: int):
    """A figure the size of ``view`` (deformed km) printed at ``km_per_mm``,
    ``width_px`` pixels wide, with one axes filling it. Returns (fig, ax, dpi)."""
    w_in = (view[2] - view[0]) / km_per_mm / 25.4
    h_in = (view[3] - view[1]) / km_per_mm / 25.4
    dpi = width_px / w_in
    fig = plt.figure(figsize=(w_in, h_in), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    return fig, ax, dpi


def label(ax, x, y, text, dx=0.0, dy=0.0, **kw):
    """Text at (x, y) in data units, shifted by (dx, dy) points on paper, with a halo."""
    ax.annotate(text, (x, y), xytext=(dx, dy), textcoords="offset points", path_effects=HALO, **kw)


def draw(ax, segs, **kw):
    if segs:
        ax.add_collection(LineCollection(segs, **kw))


def short(name: str) -> str:
    return name.replace("Ruisseau d", "R. d").replace("Ruisseau", "R.").replace("Neste d", "N. d")


def draw_roads(ax, road_lines: dict[int, list[np.ndarray]], **kw):
    """Cased roads, minor classes below major ones."""
    for k in sorted(road_lines, reverse=True):
        segs = road_lines[k]
        c_col, c_w, f_col, f_w = ROAD_STYLE[k]
        draw(ax, segs, colors=c_col, linewidths=c_w, capstyle="round", zorder=4 + (4 - k) * 0.1, **kw)
        draw(ax, segs, colors=f_col, linewidths=f_w, capstyle="round", zorder=4.05 + (4 - k) * 0.1, **kw)


def draw_paths(ax, sheet: Sheet, path_sets: dict, x=None, track="#8b5a2b", easy="#d0201a"):
    """Tracks and footpaths (red dashes T1-T2, black dots T3+), in the leaves only."""
    def leaf_l(geoms):
        return sheet.lines(sheet.geoms_km(geoms), x, keep=sheet.in_leaf)

    for kind, col in (("track", track), ("easy", easy), ("hard", "#111111")):
        w, dash = PATH_STYLE[kind]
        draw(ax, leaf_l(path_sets[kind]), colors=col, linewidths=w, zorder=3,
             **({"linestyles": [(0, dash)]} if dash else {}))


def draw_border(ax, sheet: Sheet, border, x=None):
    """France / Spain border: a wide translucent violet band and a dash-dot line."""
    lines = sheet.lines(sheet.geoms_km(border.geometry), x, snap_km=1.0)
    draw(ax, lines, colors=(0.55, 0.25, 0.70, 0.45), linewidths=8.0, capstyle="round", zorder=4.8)
    draw(ax, lines, colors="#6a2c8c", linewidths=1.0, linestyles=[(0, (4, 1.5, 1, 1.5))], zorder=4.9)


def draw_ties(ax, sheet: Sheet, x=None):
    """Col springs: the two ends of each tied crack, joined."""
    x = sheet.x if x is None else x
    for t in sheet.ties:
        a, b = sheet.mesh.cracks[t["crack"]]
        seg = np.array([x[a], x[b]])
        road = t["pin"]["kind"] == "road"
        colr = "#d7301f" if road else "#d0201a"
        ax.plot(seg[:, 0], seg[:, 1], color=colr, lw=1.8, ls="-" if road else (0, (2, 1)), zorder=6)
        ax.plot(seg[:, 0], seg[:, 1], "o", ms=2.6, color=colr, zorder=6)


def draw_place(ax, px, py, kind, name, dx=2.3, dy=1.4, station=False):
    """A place dot and its name, ``(dx, dy)`` pt up and right of it."""
    fs, fw, col, ms = PLACE_STYLE[kind]
    if station:  # white dot ringed black, on a diagram road
        ax.plot(px, py, "o", ms=ms * 1.6, mfc="white", mec="#111", mew=1.2, zorder=8)
    else:
        ax.plot(px, py, "o", ms=ms, color="#222", mfc="white" if kind == "hamlet" else "#222", mew=0.6, zorder=8)
    label(ax, px, py, name, dx, dy, fontsize=fs, fontweight=fw, color=col, zorder=8)


def draw_peaks(ax, sheet: Sheet, peaks, x=None, *, per_leaf=3, dy=-1.8, fontsize=5.2):
    """In each leaf, its ``per_leaf`` highest peaks, named, with their height."""
    xy = pts_km(peaks)
    reg = sheet.region_at(xy)
    ele_all = np.nan_to_num(peaks["ele"].values.astype(float), nan=-1)
    for r_ in np.unique(reg[reg >= 0]):
        if not sheet.is_leaf_reg[r_]:
            continue
        idx = np.nonzero(reg == r_)[0]
        idx = idx[np.argsort(-ele_all[idx])][:per_leaf]
        for (px, py), i in zip(sheet.points(xy[idx], x, region=int(r_)), idx, strict=True):
            if not np.isfinite(px):
                continue
            ax.plot(px, py, "^", ms=4.0, color="#3b2a1a", zorder=8)
            ele = peaks["ele"].iloc[i]
            label(ax, px, py, peaks["name"].iloc[i] + (f"\n{ele:.0f}" if np.isfinite(ele) else ""), 0, dy,
                  fontsize=fontsize, ha="center", va="top", color="#3b2a1a", zorder=8)


def draw_huts_lakes(ax, sheet: Sheet, huts, lakes, x=None):
    """Huts (red squares) and named lakes (blue italics), in the leaves only."""
    for gdf, mk, col, italic in ((huts, "s", "#c62828", False), (lakes, None, "#1f5fa8", True)):
        xy = pts_km(gdf)
        sel = sheet.in_leaf(xy)
        for (px, py), name in zip(sheet.points(xy[sel], x), gdf["name"].values[sel], strict=True):
            if not np.isfinite(px):
                continue
            if mk:
                ax.plot(px, py, mk, ms=3.6, color=col, zorder=8)
            if isinstance(name, str):
                label(ax, px, py, name, 0, 3.5 if mk else 0, fontsize=4.8, color=col, ha="center",
                      va="bottom" if mk else "center", style="italic" if italic else "normal", zorder=8)


def draw_leaf_names(ax, sheet: Sheet, x=None, color="#5a3d22", alpha=0.75):
    """Each named leaf's name, in capitals, at a point inside it."""
    for i, k in enumerate(sheet.part.keys):
        if not k.startswith("L"):
            continue
        lf = sheet.tree.leaves[int(k[1:])]
        if not lf.name:
            continue
        rp = to_km(lf.polygon).representative_point()
        q = sheet.points(np.array([[rp.x, rp.y]]), x, region=i)[0]
        if np.isfinite(q[0]):
            label(ax, q[0], q[1], short(lf.name).upper(), fontsize=6.0, ha="center", va="center", color=color,
                  alpha=alpha, style="italic", zorder=7)
