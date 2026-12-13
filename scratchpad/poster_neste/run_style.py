"""Style study on the fractured map: flat paper land, 3D leaves (see valleespyr.poster.style).

    uv run python scratchpad/poster_neste/run_style.py [map] [--win=x0,y0,x1,y1 | --full] [--px=km]
        [--ex=1.3] [--lift=120] [--vs=0.6] [--alt=35] [--az=315] [--soft=0.07] [--blur=0.02]
        [--amb=0.62] [--gain=0.48] [--schema=none|simplify|octi|bundle] [--flat=car|bands]
        [--tol-mm=1.2] [--radius-mm=1.5] [--max-turn=110] [--minor] [--offset-mm=0.9] [--reach-mm=3]
        [--contour=50] [--contour-mm=0.2] [--outline-mm=0.3] [--rim-mm=0.25] [--grid-mm=2] [--grid-line-mm=0.25] [--close=1.5] [--margin=km]
        [--km-per-mm=auto from page_mm] [--tag=name]

Reads tree.pkl and fracture.pkl (run_fracture.py, no new solve). The window
is in the deformed frame (km, Lambert-93-like). Symbols print at the page scale
(page_mm of the map, or --km-per-mm) in a window study too. Writes <map>_style[_full][_schema][_tag].png.
"""

import logging
import sys

import matplotlib

matplotlib.use("Agg")

from valleespyr.poster.maps import MAPS  # noqa: E402
from valleespyr.poster.sheet import Sheet  # noqa: E402
from valleespyr.poster.style import StyleParams, render  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
for noisy in ("valleespyr.poster.access", "valleespyr.poster.maplayers", "valleespyr.poster.layers"):
    logging.getLogger(noisy).setLevel(logging.WARNING)


def opt(name, default, conv=float):
    v = next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{name}=")), None)
    return default if v is None else conv(v)


ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
KEY = ARGS[0] if ARGS else "neste"
M = MAPS[KEY]
FULL = "--full" in sys.argv  # the whole map, at the map's own resolution
SCHEMA = opt("schema", "none", str)
p = StyleParams(
    px_km=opt("px", M.get("px_km", 0.025) if FULL else 0.010),
    ex=opt("ex", 1.3), lift=opt("lift", 120.0), vs=opt("vs", 0.6), alt=opt("alt", 35.0), az=opt("az", 315.0),
    soft_km=opt("soft", 0.07), blur_km=opt("blur", 0.02), amb=opt("amb", 0.62), gain=opt("gain", 0.48),
    flat=opt("flat", "car" if SCHEMA == "none" else "bands", str), contour_m=opt("contour", 50.0),
    contour_mm=opt("contour-mm", 0.2), outline_mm=opt("outline-mm", 0.3), rim_mm=opt("rim-mm", 0.25),
    grid_mm=opt("grid-mm", 2.0), grid_line_mm=opt("grid-line-mm", 0.25),
    close_km=opt("close", 1.5), schema=SCHEMA, minor="--minor" in sys.argv, tol_mm=opt("tol-mm", 1.2),
    radius_mm=opt("radius-mm", 1.5), max_turn=opt("max-turn", 110.0), reach_mm=opt("reach-mm", 3.0),
    offset_mm=opt("offset-mm", 0.9), margin_km=opt("margin", 0.0 if FULL else 2.0),
)
view = None if FULL else opt("win", (476.0, 6199.0, 490.0, 6209.0), lambda s: tuple(float(v) for v in s.split(",")))
TAG = opt("tag", "", str)
fname = M["out"] / f"{KEY}_style{'_full' if FULL else ''}{'_' + SCHEMA if SCHEMA != 'none' else ''}{'_' + TAG if TAG else ''}.png"
render(Sheet.load(M["out"]), M, view, p, fname, km_per_mm=opt("km-per-mm", None))
