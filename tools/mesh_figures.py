"""Explanatory figures of the fracture mesh (rest vs solved), for presenting the method.

    uv run python tools/mesh_figures.py [map] [out_dir]

Reads build/posters/<map>/{tree,fracture}.pkl; writes <out_dir>/<map>_mesh_*.png.
"""

from __future__ import annotations

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.patches import Rectangle

from valleespyr.poster.sheet import Sheet

CORR = (0.86, 0.84, 0.80)
CRACK = "#c0392b"
TIE = "#1a7f37"


def region_colors(sheet: Sheet) -> np.ndarray:
    """One pastel per leaf (walk: greens/blues, roaded: ochres), corridors grey."""
    rng = np.random.default_rng(3)
    cols = []
    for k in sheet.part.kinds:
        if k == "corridor":
            cols.append(CORR)
        elif k == "walk":
            h = rng.uniform(0.25, 0.6)
            cols.append(matplotlib.colors.hsv_to_rgb((h, rng.uniform(0.25, 0.45), rng.uniform(0.75, 0.92))))
        else:
            h = rng.uniform(0.07, 0.13)
            cols.append(matplotlib.colors.hsv_to_rgb((h, rng.uniform(0.35, 0.5), rng.uniform(0.85, 0.95))))
    return np.array(cols)


def draw(ax, sheet: Sheet, xy: np.ndarray, fc: np.ndarray, *, edges: bool, window=None, ties=True):
    tris = sheet.mesh.tris
    sel = np.ones(len(tris), bool)
    if window is not None:
        (x0, x1), (y0, y1) = window
        c = xy[tris].mean(1)
        pad = 1.0
        sel = (c[:, 0] > x0 - pad) & (c[:, 0] < x1 + pad) & (c[:, 1] > y0 - pad) & (c[:, 1] < y1 + pad)
    ax.add_collection(PolyCollection(xy[tris[sel]], facecolors=fc[sel],
                                     edgecolors=(0.25, 0.25, 0.25, 0.35) if edges else "face",
                                     linewidths=0.3 if edges else 0.05))
    a, b = sheet.mesh.cracks[:, 0], sheet.mesh.cracks[:, 1]
    tie_ids = np.array([t["crack"] for t in sheet.ties], int)
    if ties and len(tie_ids):
        ax.add_collection(LineCollection(np.stack([xy[a[tie_ids]], xy[b[tie_ids]]], 1),
                                         colors=TIE, linewidths=1.6 if edges else 1.0, zorder=4))
        ax.scatter(*xy[a[tie_ids]].T, s=6 if edges else 2, c=TIE, zorder=5, lw=0)
        ax.scatter(*xy[b[tie_ids]].T, s=6 if edges else 2, c=TIE, zorder=5, lw=0)
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    if window is not None:
        ax.set_xlim(*window[0])
        ax.set_ylim(*window[1])
    else:
        ax.autoscale_view()


def crack_lines(sheet: Sheet, xy: np.ndarray) -> LineCollection:
    """Mesh edges whose both ends are crack nodes on the same side: the fracture lines."""
    tris = sheet.mesh.tris
    on = np.zeros(len(xy), bool)
    on[sheet.mesh.cracks.ravel()] = True
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    e = e[on[e[:, 0]] & on[e[:, 1]]]
    return LineCollection(xy[e], colors=CRACK, linewidths=0.6, zorder=3)


def main(name: str = "neste", out: str = "docs/images") -> None:
    sheet = Sheet.load(Path("build/posters") / name)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rest, x = sheet.mesh.rest, sheet.x
    fc = region_colors(sheet)[sheet.mesh.tri_region]

    # zoom window: around the col spring whose surroundings mix most regions, in rest km
    tie_xy = np.array([t["pin"]["xy"] for t in sheet.ties])
    cen = tie_xy[np.argmin(np.abs(tie_xy - np.median(tie_xy, 0)).sum(1))]
    half = 2.2
    win_rest = ((cen[0] - half, cen[0] + half), (cen[1] - half, cen[1] + half))
    # same nodes after the solve: bounding box of the window's nodes, mapped
    inw = ((rest[:, 0] > win_rest[0][0]) & (rest[:, 0] < win_rest[0][1])
           & (rest[:, 1] > win_rest[1][0]) & (rest[:, 1] < win_rest[1][1]))
    c2 = x[inw].mean(0)
    h2 = 1.15 * np.abs(x[inw] - c2).max()
    win_x = ((c2[0] - h2, c2[0] + h2), (c2[1] - h2, c2[1] + h2))

    # 1. overview: before / after
    fig, axs = plt.subplots(1, 2, figsize=(16, 8.6), dpi=150)
    draw(axs[0], sheet, rest, fc, edges=False, ties=False)
    axs[0].add_collection(crack_lines(sheet, rest))
    draw(axs[1], sheet, x, fc, edges=False)
    for ax, w in ((axs[0], win_rest), (axs[1], win_x)):
        ax.add_patch(Rectangle((w[0][0], w[1][0]), w[0][1] - w[0][0], w[1][1] - w[1][0],
                               fill=False, ec="k", lw=1.0, ls="--", zorder=6))
    axs[0].set_title("1. Au repos : le bassin découpé en régions\n(rouge : lignes de crête qui vont se fissurer)",
                     fontsize=12)
    axs[1].set_title("2. Après résolution : les fissures s'ouvrent\n(vert : ressorts des cols, routes et sentiers)",
                     fontsize=12)
    _legend(fig)
    fig.suptitle(f"{name.capitalize()} — maillage élastique : "
                 f"{len(rest):,} nœuds, {len(sheet.mesh.tris):,} triangles".replace(",", " "), fontsize=14)
    fig.tight_layout(rect=(0, 0.05, 1, 0.97))
    fig.savefig(out / f"{name}_mesh_overview.png", facecolor="white")
    plt.close(fig)

    # 2. zoom: the actual triangles, before / after
    fig, axs = plt.subplots(1, 2, figsize=(16, 8.4), dpi=150)
    draw(axs[0], sheet, rest, fc, edges=True, window=win_rest, ties=False)
    axs[0].add_collection(crack_lines(sheet, rest))
    draw(axs[1], sheet, x, fc, edges=True, window=win_x)
    axs[0].set_title("Au repos : grille régulière (mailles de 150 m)", fontsize=12)
    axs[1].set_title("Déformé : vallons rigides, fonds de vallée étirés, fissures ouvertes", fontsize=12)
    _legend(fig)
    fig.tight_layout(rect=(0, 0.05, 1, 0.96))
    fig.savefig(out / f"{name}_mesh_zoom.png", facecolor="white")
    plt.close(fig)

    # 3. stretch: largest singular value of each triangle's deformation
    sv = sheet.res["stretch"][:, 0] if "stretch" in sheet.res else None
    if sv is not None:
        fig, ax = plt.subplots(figsize=(9, 9.4), dpi=150)
        norm = matplotlib.colors.LogNorm(1.0, 3.0)
        cmap = plt.get_cmap("magma_r")
        draw(ax, sheet, x, cmap(norm(np.clip(sv, 1.0, 3.0))), edges=False, ties=False)
        sm = matplotlib.cm.ScalarMappable(norm=norm, cmap=cmap)
        cb = fig.colorbar(sm, ax=ax, shrink=0.6, pad=0.02)
        cb.set_ticks([1, 1.5, 2, 3])
        cb.set_ticklabels(["×1", "×1.5", "×2", "×3"])
        cb.set_label("étirement local")
        ax.set_title("Où la carte s'étire : les vallons restent à l'échelle (×1),\n"
                     "les fonds de vallée absorbent l'écartement", fontsize=12)
        fig.tight_layout()
        fig.savefig(out / f"{name}_mesh_stretch.png", facecolor="white", bbox_inches="tight", pad_inches=0.2)
        plt.close(fig)
    print("written:", *sorted(out.glob(f"{name}_mesh_*.png")))


def _legend(fig):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    h = [Patch(fc=(0.62, 0.82, 0.72), label="vallon sans route (rigide)"),
         Patch(fc=(0.93, 0.80, 0.58), label="vallon avec route (rigide)"),
         Patch(fc=CORR, label="fond de vallée / accès (souple)"),
         Line2D([], [], color=CRACK, lw=1.5, label="ligne de fissure (crête)"),
         Line2D([], [], color=TIE, lw=2, label="ressort de col (route, sentier facile)")]
    fig.legend(handles=h, loc="lower center", ncol=5, frameon=False, fontsize=10)


if __name__ == "__main__":
    main(*sys.argv[1:])
