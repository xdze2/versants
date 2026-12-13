"""The poster as a static zoomable web map: MapLibre over PMTiles, in a fake Web Mercator frame over page mm.

The page is laid on Web Mercator metres as is, 1 mm = :data:`M_PER_MM` m,
its lower left corner at (0, 0) (off the Gulf of Guinea: lon/lat mean
nothing here). The frame is linear, so the tiles are the page cut on the web
tile grid, and zoom ``z`` shows the page at :func:`px_per_mm` pixels per mm:
at 100 m/mm, zoom 14 is 0.095 mm per pixel, about 266 dpi.

* :func:`vector_tiles`: ``poster.gpkg`` -> ``vector.pmtiles`` (``ogr2ogr``),
  plus a ``page`` layer, the labels pre-digested for MapLibre;
* :func:`raster_tiles`: the leaf relief COG (:mod:`.leafrelief`) ->
  ``leaves.pmtiles`` (WebP, through MBTiles: ``gdal_translate``, ``gdaladdo``);
* :func:`style`: the MapLibre style. Widths and text sizes are print sizes
  (pt, mm) turned to pixels with the zoom, so the map is the poster at every
  zoom, not a map that keeps its symbols the same size on screen;
* :func:`serve`: a static server that answers HTTP Range requests, which
  PMTiles needs (``python -m http.server`` does not).
"""

from __future__ import annotations

import json
import logging
import math
import shutil
import sqlite3
import subprocess
import tempfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

M_PER_MM = 100.0  # web metres per page mm
_HALF = 20037508.342789244  # half the Web Mercator world, m
_R = 6378137.0
MM = 72 / 25.4  # pt per mm
VIEWER = Path(__file__).with_name("viewer.html")


def tile_res(z: float) -> float:
    """Metres per pixel of the web tiles at zoom ``z``."""
    return 2 * _HALF / (256 * 2**z)


def px_per_mm(z: float) -> float:
    return M_PER_MM / tile_res(z)


def lonlat(x_mm: float, y_mm: float) -> tuple[float, float]:
    x, y = x_mm * M_PER_MM, y_mm * M_PER_MM
    return math.degrees(x / _R), math.degrees(2 * math.atan(math.exp(y / _R)) - math.pi / 2)


# ------------------------------------------------------------------ tiles


def _anchor(ha: str, va: str) -> str:
    v = {"top": "top", "bottom": "bottom", "baseline": "bottom"}.get(va, "")
    h = {"left": "left", "right": "right"}.get(ha, "")
    return "-".join(s for s in (v, h) if s) or "center"


def _font(weight: str, style: str) -> str:
    if style == "italic":
        return "Noto Sans Italic"
    return "Noto Sans Medium" if weight == "bold" else "Noto Sans Regular"


def vector_tiles(gpkg: Path, frame: dict, out: Path, *, minzoom: int = 8, maxzoom: int = 14) -> Path:
    """Every layer of ``gpkg`` (page mm) as vector tiles, scaled to the web frame."""
    import geopandas as gpd
    import pyogrio
    import shapely

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "web.gpkg"
        for name, _ in pyogrio.list_layers(gpkg):
            g = gpd.read_file(gpkg, layer=name)
            if name == "labels":  # placed already: the shown ones, with MapLibre's anchor and font. The
                # offset (pt) is a fixed length on the page, so it moves the anchor itself
                g = g[g["shown"]].copy()
                # MapLibre anchors at the box's bottom, matplotlib at the baseline: one descender lower
                desc = np.where(g["va"] == "baseline", 0.22 * g["size_pt"], 0.0)
                g = g.set_geometry(shapely.points(g.geometry.x + g["dx_pt"] / MM,
                                                  g.geometry.y + (g["dy_pt"] - desc) / MM))
                g["anchor"] = [_anchor(h, v) for h, v in zip(g["ha"], g["va"], strict=True)]
                g["font"] = [_font(w, s) for w, s in zip(g["weight"], g["style"], strict=True)]
            g = g.set_geometry(shapely.transform(g.geometry.values, lambda c: c * M_PER_MM)).set_crs(3857,
                                                                                                    allow_override=True)
            # valid, on a 0.1 m lattice (1 µm of paper): with full-precision coordinates GDAL's tile
            # clip turned one crack on Tarbes → Andorra into a strip the height of its z9 tile
            g = g.set_geometry(shapely.set_precision(shapely.make_valid(g.geometry.values), 0.1))
            # one part per feature: MapLibre cannot draw a feature of over 65535 vertices in one
            # tile (the crack grid and the land outline are one feature each in the gpkg)
            g = g[~g.geometry.is_empty].explode(index_parts=False)
            if g.geom_type.str.contains("Polygon").any():  # collapsed parts out of make_valid
                g = g[g.geom_type.str.contains("Polygon")]
            g.to_file(tmp, layer=name, driver="GPKG")
        page = shapely.box(0, 0, frame["width_mm"] * M_PER_MM, frame["height_mm"] * M_PER_MM)
        gpd.GeoDataFrame({"id": ["page"]}, geometry=[page], crs=3857).to_file(tmp, layer="page", driver="GPKG")
        out.unlink(missing_ok=True)
        subprocess.run(["ogr2ogr", "-f", "PMTiles", str(out), str(tmp), "-dsco", f"MINZOOM={minzoom}",
                        "-dsco", f"MAXZOOM={maxzoom}", "-dsco", "MAX_SIZE=4000000", "-dsco", "MAX_FEATURES=1000000"],
                       check=True)
    logger.info("wrote %s (%.1f MB)", out, out.stat().st_size / 1e6)
    return out


def zoom_range(pm: Path) -> tuple[int, int]:
    """(min, max) zoom of a PMTiles archive."""
    from pmtiles.reader import MmapSource, Reader

    with open(pm, "rb") as f:
        h = Reader(MmapSource(f)).header()
    return h["min_zoom"], h["max_zoom"]


def raster_tiles(cog: Path, out: Path, *, minzoom: int = 8, quality: int = 88) -> Path:
    """The leaf relief COG as WebP tiles, from its own zoom down to ``minzoom`` (GDAL stops
    the pyramid earlier when the page fits in one tile: :func:`zoom_range` tells)."""
    from pmtiles.convert import mbtiles_to_pmtiles

    with tempfile.TemporaryDirectory() as td:
        mb = Path(td) / "leaves.mbtiles"
        subprocess.run(["gdal_translate", "-q", "-of", "MBTiles", "-co", "TILE_FORMAT=WEBP", "-co",
                        f"QUALITY={quality}", "-co", "RESAMPLING=NEAREST", str(cog), str(mb)], check=True)
        with sqlite3.connect(mb) as db:
            maxzoom = db.execute("select max(zoom_level) from tiles").fetchone()[0]
        factors = [str(2**k) for k in range(1, maxzoom - minzoom + 1)]
        if factors:
            subprocess.run(["gdaladdo", "-q", "-r", "average", str(mb), *factors], check=True)
        with sqlite3.connect(mb) as db:  # pmtiles reads the zoom range from the metadata
            db.execute("insert or replace into metadata (name, value) values ('minzoom', ?)", (str(minzoom),))
            db.execute("insert or replace into metadata (name, value) values ('maxzoom', ?)", (str(maxzoom),))
            n = db.execute("select count(*) from tiles").fetchone()[0]
        out.unlink(missing_ok=True)
        mbtiles_to_pmtiles(str(mb), str(out), maxzoom)
    logger.info("wrote %s (%.1f MB, %d tiles, z%d-%d)", out, out.stat().st_size / 1e6, n, minzoom, maxzoom)
    return out


# ------------------------------------------------------------------ style


def _hex(rgb) -> str:
    return "#" + "".join(f"{round(255 * c):02x}" for c in rgb)


def _mm(v_mm, cap: float | None = None):
    """``v_mm`` print mm (a number or an expression) as pixels at the current zoom,
    at most ``cap`` pixels (MapLibre refuses text above 255 px)."""
    def at(z):
        v = v_mm * px_per_mm(z) if isinstance(v_mm, (int, float)) else ["*", v_mm, px_per_mm(z)]
        if cap is None:
            return v
        return min(v, cap) if isinstance(v, float) else ["min", v, cap]

    zs = [0, 24] if cap is None else range(0, 25)  # a cap bends the curve: a stop per zoom
    return ["interpolate", ["exponential", 2], ["zoom"], *[x for z in zs for x in (z, at(z))]]


def _pt(v_pt, cap: float | None = None):
    return _mm(v_pt / MM if isinstance(v_pt, (int, float)) else ["/", v_pt, MM], cap)


def style(meta: dict, *, raster: bool, minzoom: int = 8, maxzoom: int = 14,
          raster_zooms: tuple[int, int] = (8, 14)) -> dict:
    """The MapLibre style of the poster (see the module docstring); ``meta`` is ``poster.json``."""
    from .overlays import PATH_STYLE, PLACE_STYLE, RIVER, RIVER_W, ROAD_STYLE, STREAM_W
    from .style import GRID_COL, PAPER

    fr, prm = meta["frame"], meta["params"]
    W, H = fr["width_mm"], fr["height_mm"]
    src = {"source": "poster"}

    def layer(id_, type_, src_layer, paint, layout=None, filt=None, **kw):
        d = {"id": id_, "type": type_, **src, "source-layer": src_layer, "paint": paint, **kw}
        if layout:
            d["layout"] = layout
        if filt:
            d["filter"] = filt
        return d

    def line(id_, src_layer, color, w_pt, filt=None, dash=None, opacity=1.0, cap="round"):
        paint = {"line-color": color, "line-width": _pt(w_pt), "line-opacity": opacity}
        if dash:
            paint["line-dasharray"] = list(dash)
        return layer(id_, "line", src_layer, paint, {"line-cap": cap, "line-join": "round"}, filt)

    L = [
        {"id": "desk", "type": "background", "paint": {"background-color": "#cfcac0"}},
        layer("page", "fill", "page", {"fill-color": _hex(PAPER)}),
        layer("cracks", "fill", "cracks", {"fill-color": _hex((0.94, 0.93, 0.90))}),
        layer("grid", "line", "grid", {"line-color": _hex(GRID_COL), "line-width": _mm(prm["grid_line_mm"])}),
        layer("flat", "fill", "flat", {"fill-color": ["coalesce", ["get", "fill"], _hex((0.93, 0.945, 0.87))]}),
        layer("shadows", "fill", "shadows", {"fill-color": _hex((0.30, 0.32, 0.45)), "fill-opacity": 0.28}),
        layer("flat_edge", "line", "flat_edge", {"line-color": ["coalesce", ["get", "color"], "#111"],
                                                 "line-width": _mm(prm["outline_mm"])}),
    ]
    if raster:
        L.append({"id": "leaves", "type": "raster", "source": "leaves",
                  "paint": {"raster-resampling": "linear", "raster-fade-duration": 0}})
    else:
        L.append(layer("leaves", "fill", "leaves", {"fill-color": _hex((0.62, 0.72, 0.52))}))
    L += [
        layer("leaves-hit", "fill", "leaves", {"fill-opacity": 0}),
        line("streams", "streams", "#3f7fc0", STREAM_W, opacity=0.85),
        *(line(f"paths-{k}", "paths", col, PATH_STYLE[k][0], ["==", ["get", "kind"], k], dash=PATH_STYLE[k][1],
               cap="butt") for k, col in (("track", "#6b4420"), ("easy", "#c41a14"), ("hard", "#111111"))),
        line("rivers", "rivers", RIVER, RIVER_W),
    ]
    for k in reversed(range(len(ROAD_STYLE))):  # minor roads under major ones
        c_col, c_w, f_col, f_w = ROAD_STYLE[k]
        filt = ["==", ["get", "cls"], k]
        L += [line(f"road-{k}-casing", "roads", c_col, c_w, filt), line(f"road-{k}", "roads", f_col, f_w, filt)]
    L += [
        line("border-band", "border", "rgba(140,64,179,0.45)", 8.0),
        line("border", "border", "#6a2c8c", 1.0, dash=(4, 1.5, 1, 1.5), cap="butt"),
        line("ties", "ties", "#d0201a", 1.8, dash=(2, 1), cap="butt"),
    ]
    ms = ["match", ["get", "kind"], *[x for k, v in PLACE_STYLE.items() for x in (k, v[3])], 3.2]
    L += [
        layer("places", "circle", "places", {
            "circle-radius": _pt(["/", ms, 2]),
            "circle-color": ["case", ["get", "station"], "#ffffff",
                             ["==", ["get", "kind"], "hamlet"], "#ffffff", "#222222"],
            "circle-stroke-color": "#111", "circle-stroke-width": _pt(0.6)}),
        layer("peaks", "symbol", "peaks", {"icon-color": "#3b2a1a"},
              {"icon-image": "triangle", "icon-size": _pt(4.0 / 32), "icon-allow-overlap": True,
               "icon-ignore-placement": True}),
        layer("huts", "symbol", "huts", {"icon-color": "#c62828"},
              {"icon-image": "square", "icon-size": _pt(3.6 / 32), "icon-allow-overlap": True,
               "icon-ignore-placement": True}),
    ]
    # labels, placed already: no collisions; faded out where they print below ~4 px
    fade = ["interpolate", ["linear"], ["zoom"],
            *[x for z in range(minzoom - 2, 21)
              for x in (z, ["min", 1, ["max", 0, ["/", ["-", ["*", ["get", "size_pt"], px_per_mm(z) / MM], 4], 2]]])]]
    L.append(layer("labels", "symbol", "labels", {
        "text-color": ["get", "color"], "text-opacity": fade,
        "text-halo-color": "rgba(255,255,255,0.75)", "text-halo-width": _pt(0.8)}, {
        "text-field": ["get", "text"],
        "text-size": _pt(["get", "size_pt"], cap=255), "text-anchor": ["get", "anchor"],
        "text-max-width": 100, "text-line-height": 1.15, "text-allow-overlap": True,
        "text-ignore-placement": True, "text-padding": 0}))
    L[-1]["layout"]["text-font"] = ["case",
                                    ["==", ["get", "font"], "Noto Sans Italic"], ["literal", ["Noto Sans Italic"]],
                                    ["==", ["get", "font"], "Noto Sans Medium"], ["literal", ["Noto Sans Medium"]],
                                    ["literal", ["Noto Sans Regular"]]]

    sources = {"poster": {"type": "vector", "url": "pmtiles://vector.pmtiles", "minzoom": minzoom, "maxzoom": maxzoom}}
    if raster:
        sources["leaves"] = {"type": "raster", "url": "pmtiles://leaves.pmtiles", "tileSize": 256,
                             "minzoom": raster_zooms[0], "maxzoom": raster_zooms[1]}
    (w0, s0), (e0, n0) = lonlat(0, 0), lonlat(W, H)
    return {
        "version": 8,
        "name": meta.get("title", "poster"),
        "glyphs": "https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf",
        "sources": sources,
        "layers": L,
        "metadata": {"poster:bounds": [w0, s0, e0, n0], "poster:title": meta.get("title", ""),
                     "poster:m_per_mm": M_PER_MM, "poster:page_mm": [W, H],
                     "poster:px_per_mm_z0": px_per_mm(0)},
    }


# ------------------------------------------------------------------ site


def site(out: Path, meta: dict, *, raster: bool) -> Path:
    """``out``/style.json and the viewer, next to the tiles (``vector.pmtiles``, ``leaves.pmtiles``)."""
    vz = zoom_range(out / "vector.pmtiles")
    st = style(meta, raster=raster, minzoom=vz[0], maxzoom=vz[1],
               raster_zooms=zoom_range(out / "leaves.pmtiles") if raster else vz)
    (out / "style.json").write_text(json.dumps(st, ensure_ascii=False))
    shutil.copy(VIEWER, out / "index.html")
    return out / "index.html"


_INDEX = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cartes fracturées des Pyrénées</title>
<style>
  body {{ margin: 0; background: #f6f3ec; color: #3b2f25; font: 16px/1.5 system-ui, sans-serif; }}
  main {{ max-width: 1100px; margin: 0 auto; padding: 32px 20px 48px; }}
  h1 {{ font-weight: 600; margin: 0 0 8px; }}
  p.lead {{ max-width: 46em; margin: 0 0 28px; color: #5b4a3a; }}
  ul {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 24px;
        grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); }}
  a {{ color: inherit; text-decoration: none; display: block; background: #fff; border-radius: 6px;
       box-shadow: 0 1px 4px rgba(60, 45, 30, .18); overflow: hidden; }}
  a:hover {{ box-shadow: 0 2px 10px rgba(60, 45, 30, .3); }}
  img {{ display: block; width: 100%; aspect-ratio: 4 / 3; object-fit: cover; background: #f6f3ec; }}
  span {{ display: block; padding: 10px 14px 12px; font-weight: 600; }}
</style>
</head>
<body>
<main>
<h1>Cartes fracturées des Pyrénées</h1>
<p class="lead">Chaque carte montre un bassin versant d'un seul tenant, fendu le long de ses crêtes :
les vallons sans route restent rigides et portent une carte de randonnée, les fonds de vallée
s'étirent et portent une carte routière, et les cols franchis par une route ou un sentier sont
tendus comme des ressorts à travers les fissures.</p>
<ul>
{items}
</ul>
</main>
</body>
</html>
"""


def publish(maps: list[dict], docs: Path, thumb_px: int = 900, *, link: bool = False) -> Path:
    """The web maps of ``maps`` as one static site: each ``web/`` copied to
    ``docs``/<key>/ (``link``: a symlink to it, for serving the build locally),
    a thumbnail from its vectors preview, and an index page."""
    from html import escape

    from PIL import Image

    Image.MAX_IMAGE_PIXELS = None
    items = []
    for m in maps:
        src, dst = m["out"] / "web", docs / m["key"]
        if not (src / "index.html").is_file():
            raise FileNotFoundError(f"{src}: run `valleespyr poster web {m['key']}` first")
        if dst.is_symlink():
            dst.unlink()
        shutil.rmtree(dst, ignore_errors=True)
        if link:
            dst.symlink_to(src.resolve(), target_is_directory=True)
        else:
            shutil.copytree(src, dst)
        png = m["out"] / f"{m['key']}_vectors.png"
        thumb = ""
        if png.is_file():
            im = Image.open(png).convert("RGB")
            im.thumbnail((thumb_px, thumb_px))
            im.save(dst / "thumb.jpg", quality=85)
            thumb = f'<img src="{m["key"]}/thumb.jpg" alt="" loading="lazy">'
        title = escape(m.get("title", m["key"]))
        items.append(f'<li><a href="{m["key"]}/">{thumb}<span>{title}</span></a></li>')
        logger.info("%s %s -> %s", "linked" if link else "published", m["key"], dst)
    (docs / "index.html").write_text(_INDEX.format(items="\n".join(items)), encoding="utf-8")
    return docs / "index.html"


class _RangeHandler(SimpleHTTPRequestHandler):
    """Static files with single-range ``Range: bytes=a-b`` requests answered (206)."""

    def send_head(self):
        rng = self.headers.get("Range")
        path = Path(self.translate_path(self.path))
        if not rng or not rng.startswith("bytes=") or not path.is_file():
            return super().send_head()
        size = path.stat().st_size
        a, _, b = rng[6:].split(",")[0].partition("-")
        start, end = (size - int(b), size - 1) if not a else (int(a), min(int(b) if b else size - 1, size - 1))
        if start >= size or start > end:
            self.send_error(416)
            return None
        f = open(path, "rb")  # noqa: SIM115  (closed by the base handler after copyfile)
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._left = end - start + 1
        return f

    def copyfile(self, source, outputfile):
        left = getattr(self, "_left", None)
        if left is None:
            return super().copyfile(source, outputfile)
        while left > 0:
            buf = source.read(min(left, 1 << 16))
            if not buf:
                break
            outputfile.write(buf)
            left -= len(buf)
        self._left = None

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def serve(root: Path, port: int = 8642) -> None:
    """Serve ``root`` on localhost:``port`` until interrupted."""
    httpd = ThreadingHTTPServer(("127.0.0.1", port), partial(_RangeHandler, directory=str(root)))
    print(f"http://127.0.0.1:{port}/  (Ctrl-C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
