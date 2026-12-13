"""The poster's leaf relief raster and its zoomable web map (see valleespyr.poster.leafrelief, .web).

    uv run python scratchpad/poster_neste/run_web.py [map] [--zoom 14] [--block 2048] [--halo 3]
        [--minzoom 8] [--no-raster] [--rerender] [--serve] [--port 8642]

Reads tree.pkl, fracture.pkl and the vector dataset poster.gpkg / poster.json
(run_vectors.py: run it first). Writes

* ``<out>/leaves.tif``: the leaves' relief, RGBA COG at the pixel size of web
  zoom ``--zoom`` (14: 0.095 mm per pixel, ~266 dpi); kept unless
  ``--rerender``, since it is the slow step;
* ``<out>/web/``: ``vector.pmtiles``, ``leaves.pmtiles``, ``style.json`` and
  ``index.html``. ``--serve`` serves it (PMTiles needs HTTP Range requests).
"""

import argparse
import json
import logging
import sys
import time
from pathlib import Path

import geopandas as gpd

from valleespyr.poster import leafrelief, web
from valleespyr.poster.sheet import Sheet
from valleespyr.poster.style import StyleParams
from valleespyr.poster.vectors import Frame

sys.path.insert(0, str(Path(__file__).parent))
from maps import MAPS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
for noisy in ("valleespyr.poster.maplayers", "rasterio", "pyogrio"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
ap = argparse.ArgumentParser()
ap.add_argument("map", nargs="?", default="neste")
ap.add_argument("--zoom", type=int, default=14, help="web zoom of the relief raster's pixel")
ap.add_argument("--minzoom", type=int, default=8)
ap.add_argument("--block", type=int, default=2048)
ap.add_argument("--halo", type=float, default=3.0, help="km around each block: leaf-on-leaf shadow reach")
ap.add_argument("--no-raster", action="store_true", help="vector tiles only, leaves as flat fills")
ap.add_argument("--rerender", action="store_true")
ap.add_argument("--serve", action="store_true")
ap.add_argument("--port", type=int, default=8642)
a = ap.parse_args()
M = MAPS[a.map]
OUT = M["out"]
WEB = OUT / "web"
WEB.mkdir(exist_ok=True)

meta = json.loads((OUT / "poster.json").read_text())
p = StyleParams(**meta["params"])  # the parameters the vectors (shadows) were built with
t0 = time.time()
tif = OUT / "leaves.tif"
if not a.no_raster and (a.rerender or not tif.exists()):
    fr = Frame(**meta["frame"])
    leaves = gpd.read_file(OUT / "poster.gpkg", layer="leaves")
    leafrelief.render(Sheet.load(OUT), M["bbox"], leaves, fr, p, tif, zoom=a.zoom, block=a.block, halo_km=a.halo)
web.vector_tiles(OUT / "poster.gpkg", meta["frame"], WEB / "vector.pmtiles", minzoom=a.minzoom, maxzoom=14)
if not a.no_raster:
    web.raster_tiles(tif, WEB / "leaves.pmtiles", minzoom=a.minzoom)
web.site(WEB, meta, raster=not a.no_raster)
print(f"web map in {WEB} ({time.time() - t0:.0f} s)")
if a.serve:
    web.serve(WEB, a.port)
