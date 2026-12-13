"""Vector overlays of the fractured map, drawn with matplotlib on axes in deformed km.

Each function maps its rest-frame layer through the :class:`~.sheet.Sheet`
(``x`` = node positions, the solve by default, ``mesh.rest`` for the map at
rest) and draws it.
"""

from __future__ import annotations

import matplotlib.patheffects as pe
import numpy as np
from matplotlib.collections import LineCollection

from .sheet import Sheet, pts_km
from .spread import _km

HALO = [pe.withStroke(linewidth=0.8, foreground=(1, 1, 1, 0.75))]

# per road class: (casing colour, casing width, fill colour, fill width), major first
ROAD_STYLE = [("#7a1414", 2.4, "#d7301f", 1.7), ("#8a2a14", 2.0, "#ef5a32", 1.35),
              ("#9a5a10", 1.7, "#fdb042", 1.15), ("#8c7a50", 1.35, "#ffe98a", 0.85),
              ("#a0a0a0", 0.9, "#ffffff", 0.5)]
PLACE_STYLE = {"town": (6.0, "bold", "#222", 2.4), "village": (4.0, "normal", "#333", 1.6),
               "hamlet": (2.6, "normal", "#555", 0.9)}  # font size, weight, colour, marker size
RIVER = "#3d7fc4"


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

    draw(ax, leaf_l(path_sets["track"]), colors=track, linewidths=0.45, zorder=3)
    draw(ax, leaf_l(path_sets["easy"]), colors=easy, linewidths=0.6, linestyles=[(0, (3.0, 1.6))], zorder=3)
    draw(ax, leaf_l(path_sets["hard"]), colors="#111111", linewidths=0.55, linestyles=[(0, (0.8, 1.3))],
         zorder=3)


def draw_border(ax, sheet: Sheet, border, x=None):
    """France / Spain border: a wide translucent violet band and a dash-dot line."""
    lines = sheet.lines(sheet.geoms_km(border.geometry), x, snap_km=1.0)
    draw(ax, lines, colors=(0.55, 0.25, 0.70, 0.45), linewidths=4.0, capstyle="round", zorder=4.8)
    draw(ax, lines, colors="#6a2c8c", linewidths=0.5, linestyles=[(0, (4, 1.5, 1, 1.5))], zorder=4.9)


def draw_ties(ax, sheet: Sheet, x=None):
    """Col springs: the two ends of each tied crack, joined."""
    x = sheet.x if x is None else x
    for t in sheet.ties:
        a, b = sheet.mesh.cracks[t["crack"]]
        seg = np.array([x[a], x[b]])
        road = t["pin"]["kind"] == "road"
        colr = "#d7301f" if road else "#d0201a"
        ax.plot(seg[:, 0], seg[:, 1], color=colr, lw=0.9, ls="-" if road else (0, (2, 1)), zorder=6)
        ax.plot(seg[:, 0], seg[:, 1], "o", ms=1.3, color=colr, zorder=6)


def draw_place(ax, px, py, kind, name, dx, dy, station=False):
    fs, fw, col, ms = PLACE_STYLE[kind]
    if station:  # white dot ringed black, on a diagram road
        ax.plot(px, py, "o", ms=ms * 1.6, mfc="white", mec="#111", mew=0.6, zorder=8)
    else:
        ax.plot(px, py, "o", ms=ms, color="#222", mfc="white" if kind == "hamlet" else "#222", mew=0.3, zorder=8)
    ax.text(px + dx, py + dy, name, fontsize=fs, fontweight=fw, color=col, zorder=8, path_effects=HALO)


def draw_peaks(ax, sheet: Sheet, peaks, x=None, *, per_leaf=3, dy=-0.12, fontsize=2.4):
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
            ax.plot(px, py, "^", ms=2.0, color="#3b2a1a", zorder=8)
            ele = peaks["ele"].iloc[i]
            ax.text(px, py + dy, peaks["name"].iloc[i] + (f"\n{ele:.0f}" if np.isfinite(ele) else ""),
                    fontsize=fontsize, ha="center", va="top", color="#3b2a1a", zorder=8, path_effects=HALO)


def draw_huts_lakes(ax, sheet: Sheet, huts, lakes, x=None):
    """Huts (red squares) and named lakes (blue italics), in the leaves only."""
    for gdf, mk, col, italic in ((huts, "s", "#c62828", False), (lakes, None, "#1f5fa8", True)):
        xy = pts_km(gdf)
        sel = sheet.in_leaf(xy)
        for (px, py), name in zip(sheet.points(xy[sel], x), gdf["name"].values[sel], strict=True):
            if not np.isfinite(px):
                continue
            if mk:
                ax.plot(px, py, mk, ms=1.8, color=col, zorder=8)
            if isinstance(name, str):
                ax.text(px, py + (0.12 if mk else 0), name, fontsize=2.4, color=col, ha="center",
                        va="bottom" if mk else "center", style="italic" if italic else "normal", zorder=8,
                        path_effects=HALO)


def draw_leaf_names(ax, sheet: Sheet, x=None, color="#5a3d22", alpha=0.75):
    """Each named leaf's name, in capitals, at a point inside it."""
    for i, k in enumerate(sheet.part.keys):
        if not k.startswith("L"):
            continue
        lf = sheet.tree.leaves[int(k[1:])]
        if not lf.name:
            continue
        rp = _km(lf.polygon).representative_point()
        q = sheet.points(np.array([[rp.x, rp.y]]), x, region=i)[0]
        if np.isfinite(q[0]):
            ax.text(q[0], q[1], short(lf.name).upper(), fontsize=3.0, ha="center", va="center", color=color,
                    alpha=alpha, style="italic", zorder=7, path_effects=HALO)
