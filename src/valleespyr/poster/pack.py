"""Packed-map layout: real geography with the space between leaves squeezed out.

Each leaf keeps its true shape, scale and north-up orientation; only its
*position* moves. Leaf targets are the real centroids contracted toward the
catchment centre by ``contract`` (< 1), so leaves now overlap; an iterative
solver then pushes overlapping pairs apart (by sqrt of overlap area, along
the centroid-to-centroid vector) while a weak spring pulls each back to its
target. The result reads as the map, minus the roaded land between leaves.

Junctions follow along: each sits at its contracted real position, shifted by
the mean displacement its descendant leaves got from the solver.
"""

from __future__ import annotations

import math

import numpy as np
from shapely import affinity
from shapely.strtree import STRtree

from .fan import _leaf_keys, _pt_km, _to_km
from .leaves import LeafTree


def pack(tree: LeafTree, *, contract: float = 0.5, gap_km: float = 0.6, iters: int = 400) -> dict:
    leaves = {f"L{lf.id}": lf for lf in tree.leaves}
    keys = list(leaves)
    polys = {k: _to_km(leaves[k].polygon) for k in keys}
    cent = {k: np.array(polys[k].centroid.coords[0]) for k in keys}
    O = np.array(_to_km(tree.catchment).centroid.coords[0])
    target = {k: O + contract * (cent[k] - O) - cent[k] for k in keys}  # translation
    t = {k: target[k].copy() for k in keys}
    halo = {k: polys[k].buffer(gap_km / 2, resolution=4).simplify(0.2) for k in keys}

    for it in range(iters):
        moved = {k: affinity.translate(halo[k], *t[k]) for k in keys}
        geoms = [moved[k] for k in keys]
        tree_idx = STRtree(geoms)
        push = {k: np.zeros(2) for k in keys}
        n_over = 0
        for i, j in zip(*tree_idx.query(geoms, predicate="intersects")):
            if i >= j:
                continue
            a, b = keys[i], keys[j]
            ov = geoms[i].intersection(geoms[j]).area
            if ov <= 1e-4:
                continue
            n_over += 1
            v = (cent[a] + t[a]) - (cent[b] + t[b])
            n = np.linalg.norm(v) or 1.0
            m = 0.5 * math.sqrt(ov) * v / n
            # bigger leaves move less
            wa = polys[b].area / (polys[a].area + polys[b].area)
            push[a] += 2 * wa * m
            push[b] -= 2 * (1 - wa) * m
        for k in keys:
            t[k] += push[k] + 0.02 * (target[k] - t[k])
        if n_over == 0 and it > 20:
            break

    # node positions (km): leaves = moved outlet, junctions = contracted + mean shift
    pos = {}
    for k, n in tree.nodes.items():
        p = _pt_km(n["lon"], n["lat"])
        if k in leaves:
            pos[k] = p + t[k]
        else:
            ks = list(_leaf_keys(tree.nodes, k))
            shift = np.mean([t[x] - target[x] for x in ks], axis=0)
            pos[k] = O + contract * (p - O) + shift
    up_area = {}
    for k in tree.nodes:
        up_area[k] = sum(leaves[x].area_km2 for x in _leaf_keys(tree.nodes, k))
    return {
        "leaves": leaves,
        "polys": {k: affinity.translate(polys[k], *t[k]) for k in keys},
        "shift": t,
        "pos": pos,
        "up_area": up_area,
        "parent": {c: p for (c, p) in tree.paths},
        "iterations": it + 1,
        "overlaps_left": n_over,
    }


# ------------------------------------------------------------------------ SVG


def render_packed_svg(tree: LeafTree, lay: dict, streams, *, title: str, subtitle: str = "",
                      page_mm=(841, 594)) -> str:
    from html import escape

    import geopandas as gpd

    from .fan import _darken, _elev_color, _lines_d

    W, H = page_mm
    margin = 25
    leaves, polys, pos, parent = lay["leaves"], lay["polys"], lay["pos"], lay["parent"]
    xs = [b for p in polys.values() for b in (p.bounds[0], p.bounds[2])] + [p[0] for p in pos.values()]
    ys = [b for p in polys.values() for b in (p.bounds[1], p.bounds[3])] + [p[1] for p in pos.values()]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    top = margin + 30
    scale = min((W - 2 * margin) / (x1 - x0), (H - top - margin) / (y1 - y0))
    ox = margin + ((W - 2 * margin) - scale * (x1 - x0)) / 2
    oy = top + ((H - top - margin) - scale * (y1 - y0)) / 2

    def P(x, y):
        return ox + scale * (x - x0), oy + scale * (y1 - y)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}" '
        'font-family="Georgia, serif">',
        f'<rect width="{W}" height="{H}" fill="#faf7f0"/>',
    ]

    # branches: Catmull-Rom through (heaviest grandchild) -> child -> parent -> grandparent
    up = lay["up_area"]
    heavy = {k: max(n["children"], key=lambda c: up[c]) for k, n in tree.nodes.items() if n["children"]}
    max_a = up["root"]
    out.append('<g fill="none" stroke="#2f6f9f" stroke-linecap="round">')
    for c, p in parent.items():
        pc, pp = pos[c], pos[p]
        prev = pos[heavy[c]] if c in heavy else pc - (pp - pc)
        nxt = pos[parent[p]] if p in parent else pp + (pp - pc)
        c1 = pc + (pp - prev) / 6
        c2 = pp - (nxt - pc) / 6
        pts = [P(*q) for q in (pc, c1, c2, pp)]
        sw = 0.5 + 5.0 * math.sqrt(up[c] / max_a)
        out.append(
            f'<path d="M{pts[0][0]:.1f},{pts[0][1]:.1f} C{pts[1][0]:.1f},{pts[1][1]:.1f} '
            f'{pts[2][0]:.1f},{pts[2][1]:.1f} {pts[3][0]:.1f},{pts[3][1]:.1f}" stroke-width="{sw:.2f}"/>'
        )
    out.append("</g>")

    s_l93 = streams.to_crs(2154)
    for k, lf in leaves.items():
        poly = polys[k]
        if poly.geom_type != "Polygon":
            poly = max(poly.geoms, key=lambda g: g.area)
        fill = _elev_color(lf.z_outlet or 1000)
        ring = [P(x, y) for x, y in poly.exterior.coords]
        out.append(
            f'<path d="M{" L".join(f"{x:.1f},{y:.1f}" for x, y in ring)} Z" fill="{fill}" '
            f'fill-opacity="0.6" stroke="{_darken(fill)}" stroke-width="0.5" stroke-linejoin="round"/>'
        )
        real = gpd.GeoSeries([lf.polygon], crs=4326).to_crs(2154).iloc[0]
        sub = s_l93[s_l93.intersects(real)].geometry.intersection(real)
        sx, sy = lay["shift"][k]

        def xf(x, y, sx=sx, sy=sy):
            return P(x / 1000 + sx, y / 1000 + sy)

        d = " ".join(_lines_d(g, xf) for g in sub if not g.is_empty)
        if d:
            out.append(f'<path d="{d}" fill="none" stroke="#2f6f9f" stroke-opacity="0.35" stroke-width="0.35"/>')
        c = poly.representative_point()
        lx, ly = P(c.x, c.y)
        fs = max(2.4, min(6.0, 1.3 * math.sqrt(lf.area_km2)))
        name = escape((lf.name or "—").split("/")[0])
        out.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="{fs:.1f}" text-anchor="middle" fill="#2a2a2a">{name}'
            f'<tspan x="{lx:.1f}" dy="{fs * 1.1:.1f}" font-size="{fs * 0.7:.1f}" fill="#555">'
            f"{lf.area_km2:.0f} km² · {lf.z_outlet:.0f} m</tspan></text>"
        )
        ex, ey = P(*pos[k])
        out.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="0.9" fill="#2f6f9f"/>')

    rx, ry = P(*pos["root"])
    out.append(f'<circle cx="{rx:.1f}" cy="{ry:.1f}" r="2.5" fill="#2f6f9f"/>')
    out.append(f'<text x="{rx + 4:.1f}" y="{ry + 1.5:.1f}" font-size="5" fill="#333">→ la Garonne · Montréjeau</text>')
    out.append(f'<text x="{margin}" y="{margin + 12}" font-size="16" fill="#222">{escape(title)}</text>')
    if subtitle:
        out.append(f'<text x="{margin}" y="{margin + 21}" font-size="5.5" fill="#666">{escape(subtitle)}</text>')
    bx, by = W - margin - 5 * scale, H - margin + 8
    out.append(
        f'<line x1="{bx:.1f}" y1="{by}" x2="{bx + 5 * scale:.1f}" y2="{by}" stroke="#333" stroke-width="0.6"/>'
        f'<text x="{bx + 2.5 * scale:.1f}" y="{by - 2}" font-size="4" text-anchor="middle" fill="#333">5 km</text>'
    )
    out.append("</svg>")
    return "\n".join(out)
