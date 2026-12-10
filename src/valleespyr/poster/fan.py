"""Fan-dendrogram layout + SVG render of a :class:`~valleespyr.poster.leaves.LeafTree`.

Layout, v0 (topology first, low deformation where it is free):

* the river outlet is the root, bottom-centre; the tree fans upward over a
  half-disc — upstream is "up", which is roughly the map turned 180° (the
  Neste flows north), so left/right order stays geographic;
* at each junction, children are ordered by their turning angle walking
  upstream (left branch first), so subtrees stay contiguous and in map order;
* a leaf sits at radius ``s * (R0 + d)``, ``d`` its river distance to the
  outlet; its angular slot is ``width / radius``, and ``s`` is solved so the
  slots fill the half-disc exactly — leaves never overlap;
* every leaf is at true, shared scale, rotated so its outlet -> centroid axis
  points outward along its radius (outlet on the branch tip).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from html import escape

import geopandas as gpd
import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiLineString, Point

from .leaves import LeafTree


@dataclass
class Placed:
    key: str
    theta: float  # radians, pi = left, 0 = right
    r: float  # km
    up_area: float


def _to_km(geom_4326) -> object:
    g = gpd.GeoSeries([geom_4326], crs=4326).to_crs(2154).iloc[0]
    return affinity.scale(g, 1e-3, 1e-3, origin=(0, 0))


def _pt_km(lon, lat):
    p = _to_km(Point(lon, lat))
    return np.array([p.x, p.y])


def layout(tree: LeafTree, *, R0: float = 8.0, gap_km: float = 1.2) -> dict:
    nodes = tree.nodes
    pos = {k: _pt_km(n["lon"], n["lat"]) for k, n in nodes.items()}
    parent = {c: p for (c, p) in tree.paths}

    # river distance (km) from the root, along the cell paths
    def path_len(pts):
        a = np.array([_pt_km(*p) for p in pts[:: max(1, len(pts) // 50)] + [pts[-1]]])
        return float(np.linalg.norm(np.diff(a, axis=0), axis=1).sum())

    edge_len = {c: path_len(pts) for (c, _), pts in tree.paths.items()}
    dist: dict[str, float] = {"root": 0.0}

    def d(k):
        if k not in dist:
            dist[k] = d(parent[k]) + edge_len[k]
        return dist[k]

    for k in nodes:
        d(k)

    leaves = {f"L{lf.id}": lf for lf in tree.leaves}
    # leaf frames: polygon in km, outlet at origin, axis outlet->centroid along +y
    frames = {}
    for k, lf in leaves.items():
        poly = _to_km(lf.polygon)
        o = pos[k]
        c = np.array(poly.centroid.coords[0]) - o
        ang = math.degrees(math.atan2(c[1], c[0]))
        local = affinity.translate(poly, -o[0], -o[1])
        local = affinity.rotate(local, 90 - ang, origin=(0, 0))
        minx, miny, maxx, maxy = local.bounds
        frames[k] = {"local": local, "rot": 90 - ang, "origin": o, "width": maxx - minx, "len": maxy}

    # child order: turning angle walking upstream, leftmost first
    def centroid_of(k):
        ks = list(_leaf_keys(nodes, k))
        return np.mean([np.array(frames[x]["local"].centroid.coords[0]) * 0 + pos[x] for x in ks], axis=0)

    def ordered_children(k):
        kids = nodes[k]["children"]
        if k == "root":
            heading = np.array([0.0, -1.0])  # walking upstream = south
        else:
            heading = pos[k] - pos[parent[k]]
        h_ang = math.atan2(heading[1], heading[0])

        def turn(c):
            v = centroid_of(c) - pos[k]
            t = math.atan2(v[1], v[0]) - h_ang
            return (t + math.pi) % (2 * math.pi) - math.pi

        return sorted(kids, key=turn, reverse=True)  # CCW (left) first

    order: list[str] = []

    def dfs(k):
        if k in leaves:
            order.append(k)
        for c in ordered_children(k):
            dfs(c)

    dfs("root")

    # solve scale s so sum of angular slots = pi
    w = {k: frames[k]["width"] + gap_km for k in order}
    base = {k: R0 + dist[k] for k in order}
    s = sum(w[k] / base[k] for k in order) / math.pi
    theta = {}
    t = math.pi
    for k in order:
        dt = w[k] / (s * base[k])
        theta[k] = t - dt / 2
        t -= dt

    placed: dict[str, Placed] = {}

    def place(k) -> tuple[float, float, float]:
        """Returns (theta_min, theta_max, area) of the subtree."""
        if k in leaves:
            placed[k] = Placed(k, theta[k], s * base[k], leaves[k].area_km2)
            return theta[k], theta[k], leaves[k].area_km2
        spans = [place(c) for c in nodes[k]["children"]]
        lo, hi = min(x[0] for x in spans), max(x[1] for x in spans)
        area = sum(x[2] for x in spans)
        # internal node: radius from river distance, kept inside its children
        r_kids = min(placed[c].r for c in nodes[k]["children"])
        r = min(s * (R0 + dist[k]), r_kids * 0.8) if k != "root" else 0.0
        placed[k] = Placed(k, (lo + hi) / 2, r, area)
        return lo, hi, area

    place("root")
    return {"placed": placed, "frames": frames, "order": order, "s": s, "leaves": leaves, "parent": parent}


def _leaf_keys(nodes, k):
    if "leaf" in nodes[k]:
        yield k
    for c in nodes[k]["children"]:
        yield from _leaf_keys(nodes, c)


# ------------------------------------------------------------------------ SVG


def _elev_color(z, zmin=500, zmax=2000):
    """Low = warm ochre, high = cool slate-green."""
    t = min(1, max(0, (z - zmin) / (zmax - zmin)))
    lo, hi = np.array([214, 170, 112]), np.array([96, 150, 140])
    c = (lo + (hi - lo) * t).astype(int)
    return "#%02x%02x%02x" % tuple(c)


def _darken(hexc, f=0.6):
    c = [int(hexc[i : i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(v * f) for v in c)


def _lines_d(geom, xf) -> str:
    parts = []
    gs = geom.geoms if isinstance(geom, MultiLineString) else [geom]
    for g in gs:
        if not isinstance(g, LineString) or g.is_empty:
            continue
        pts = [xf(c[0], c[1]) for c in g.coords]
        parts.append("M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts))
    return " ".join(parts)


def render_svg(
    tree: LeafTree,
    lay: dict,
    streams: gpd.GeoDataFrame,
    *,
    title: str,
    subtitle: str = "",
    page_mm=(841, 594),
) -> str:
    placed, frames, leaves, parent = lay["placed"], lay["frames"], lay["leaves"], lay["parent"]
    W, H = page_mm
    margin = 25
    # world extent (km) of the fan, incl. leaf lengths
    rmax = max(placed[k].r + frames[k]["len"] for k in leaves)
    scale = min((W - 2 * margin) / (2 * rmax), (H - 2 * margin - 40) / rmax)  # mm per km
    cx, cy = W / 2, H - margin - 15

    def polar(theta, r):
        return cx + scale * r * math.cos(theta), cy - scale * r * math.sin(theta)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}" '
        'font-family="Georgia, serif">',
        f'<rect width="{W}" height="{H}" fill="#faf7f0"/>',
    ]

    # branches
    max_area = placed["root"].up_area
    out.append('<g fill="none" stroke="#2f6f9f" stroke-linecap="round">')
    for k, p in placed.items():
        if k == "root":
            continue
        q = placed[parent[k]]
        x0, y0 = polar(q.theta, q.r)
        x1, y1 = polar(p.theta, p.r)
        dr = (p.r - q.r) * 0.5
        c0 = polar(q.theta, q.r + dr) if q.r > 0 else polar(p.theta, dr * 0.6)
        c1 = polar(p.theta, p.r - dr)
        sw = 0.4 + 4.0 * math.sqrt(p.up_area / max_area)
        out.append(
            f'<path d="M{x0:.1f},{y0:.1f} C{c0[0]:.1f},{c0[1]:.1f} {c1[0]:.1f},{c1[1]:.1f} '
            f'{x1:.1f},{y1:.1f}" stroke-width="{sw:.2f}"/>'
        )
    out.append("</g>")

    # leaves
    s_km = streams.to_crs(2154)
    for k, lf in leaves.items():
        p, f = placed[k], frames[k]
        # leaf frame (+y = outward) -> page: rotate so +y points along theta
        rot = p.theta - math.pi / 2
        ox, oy = polar(p.theta, p.r)
        cr, sr = math.cos(rot), math.sin(rot)

        def xf(x, y, ox=ox, oy=oy, cr=cr, sr=sr):
            X, Y = x * cr - y * sr, x * sr + y * cr
            return ox + scale * X, oy - scale * Y

        poly = f["local"]
        if poly.geom_type != "Polygon":
            poly = max(poly.geoms, key=lambda g: g.area)
        ring = [xf(x, y) for x, y in poly.exterior.coords]
        fill = _elev_color(lf.z_outlet or 1000)
        out.append(
            f'<path d="M{" L".join(f"{x:.1f},{y:.1f}" for x, y in ring)} Z" fill="{fill}" '
            f'fill-opacity="0.55" stroke="{_darken(fill)}" stroke-width="0.5" stroke-linejoin="round"/>'
        )
        # faded inner network
        poly_l93 = gpd.GeoSeries([lf.polygon], crs=4326).to_crs(2154).iloc[0]
        sub = s_km[s_km.intersects(poly_l93)].geometry.intersection(poly_l93)
        o = f["origin"]

        def to_local(geom, o=o, rotd=f["rot"]):
            g = affinity.scale(geom, 1e-3, 1e-3, origin=(0, 0))
            g = affinity.translate(g, -o[0], -o[1])
            return affinity.rotate(g, rotd, origin=(0, 0))

        d = " ".join(_lines_d(to_local(g), xf) for g in sub if not g.is_empty)
        if d:
            out.append(f'<path d="{d}" fill="none" stroke="#2f6f9f" stroke-opacity="0.35" stroke-width="0.3"/>')
        # label at leaf centroid
        c = poly.centroid
        lx, ly = xf(c.x, c.y)
        fs = max(2.2, min(5.0, 1.2 * math.sqrt(lf.area_km2)))
        name = escape((lf.name or "—").split("/")[0])
        out.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="{fs:.1f}" text-anchor="middle" fill="#333">{name}'
            f'<tspan x="{lx:.1f}" dy="{fs * 1.1:.1f}" font-size="{fs * 0.7:.1f}" fill="#666">'
            f"{lf.area_km2:.0f} km² · {lf.z_outlet:.0f} m</tspan></text>"
        )
        out.append(f'<circle cx="{ox:.1f}" cy="{oy:.1f}" r="0.8" fill="#2f6f9f"/>')

    # root + title
    out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.5" fill="#2f6f9f"/>')
    out.append(
        f'<text x="{cx:.1f}" y="{cy + 9:.1f}" font-size="5" text-anchor="middle" fill="#333">'
        "→ la Garonne · Montréjeau</text>"
    )
    out.append(f'<text x="{margin}" y="{margin + 12}" font-size="16" fill="#222">{escape(title)}</text>')
    if subtitle:
        out.append(f'<text x="{margin}" y="{margin + 21}" font-size="5.5" fill="#666">{escape(subtitle)}</text>')
    # scale bar
    bx, by = W - margin - 10 * scale, H - margin
    out.append(
        f'<line x1="{bx:.1f}" y1="{by}" x2="{bx + 10 * scale:.1f}" y2="{by}" stroke="#333" stroke-width="0.6"/>'
        f'<text x="{bx + 5 * scale:.1f}" y="{by - 2}" font-size="4" text-anchor="middle" fill="#333">10 km</text>'
    )
    out.append("</svg>")
    return "\n".join(out)
