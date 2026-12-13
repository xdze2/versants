"""``valleespyr poster``: the poster pipeline from the command line (see :mod:`.pipeline`).

    valleespyr poster list
    valleespyr poster build tarbes_andorre            # every stage, in order
    valleespyr poster vectors neste --set az=315    # one stage, style params overridden
    valleespyr poster serve                           # every built web map, http://127.0.0.1:8642/

Maps are the entries of ``config/posters/maps.yaml``; outputs go to
``build/posters/<map>/``. Run from the repository root.
"""

from __future__ import annotations

import logging
from pathlib import Path

import click

STAGES = ("leaves", "fracture", "vectors", "relief", "web")


def _setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("valleespyr.poster.access", "valleespyr.poster.maplayers", "valleespyr.poster.layers",
                  "rasterio", "pyogrio", "fiona"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _map(key: str) -> dict:
    from .maps import get_map

    try:
        return get_map(key)
    except KeyError as e:
        raise click.BadParameter(str(e.args[0]), param_hint="MAP") from e


def _sets(values: tuple[str, ...]) -> dict:
    out = {}
    for v in values:
        k, sep, val = v.partition("=")
        if not sep:
            raise click.BadParameter(f"expected key=value, got {v!r}", param_hint="--set")
        out[k.strip().replace("-", "_")] = val.strip()
    return out


SET = click.option("--set", "sets", multiple=True, metavar="KEY=VALUE",
                   help="Override a style parameter (StyleParams field), e.g. --set az=315. Repeatable.")
MAP = click.argument("map_key", metavar="MAP")


@click.group()
def poster() -> None:
    """Fractured-map posters: leaves, fracture, vectors, relief raster, web map."""
    _setup_logging()


@poster.command("list")
def list_maps() -> None:
    """The maps of config/posters/maps.yaml and their outputs."""
    from .maps import load_maps

    for key, m in load_maps().items():
        have = [s for s, f in (("leaves", "tree.pkl"), ("fracture", "fracture.pkl"), ("vectors", "poster.gpkg"),
                               ("relief", "leaves.tif"), ("web", "web/style.json")) if (m["out"] / f).exists()]
        click.echo(f"{key:16} {m['title']}\n{'':16} {m['out']}  [{', '.join(have) or 'nothing built'}]")


@poster.command("leaves")
@MAP
@click.option("--min-area", default=3.0, show_default=True, help="Smallest leaf, km².")
@click.option("--road-tol", default=10, show_default=True, help="Road tolerance, DEM cells.")
def leaves_cmd(map_key, min_area, road_tol):
    """DEM conditioning, road-free leaves and the junction tree."""
    from . import pipeline

    pipeline.leaves(_map(map_key), min_area_km2=min_area, road_tol_cells=road_tol)


@poster.command("fracture")
@MAP
@click.option("--gap", default=0.8, show_default=True, help="Target crack gap, km.")
@click.option("--tie-k", default=5.0, show_default=True, help="Stiffness of the col springs (cracks: 3).")
@click.option("--river-gap", type=float, default=None, help="Wider gap between top-level river catchments, km.")
@click.option("--preview/--no-preview", default=True, show_default=True, help="Write <map>_fracture.png.")
@click.option("--rest", is_flag=True, help="Also preview the map at rest.")
@click.option("--bg", default=1.0, show_default=True, help="Preview background grey, 0-1.")
def fracture_cmd(map_key, gap, tie_k, river_gap, preview, rest, bg):
    """Partition, mesh, col ties and the elastic solve."""
    from . import pipeline

    pipeline.fracture(_map(map_key), gap_km=gap, tie_k=tie_k, river_gap_km=river_gap, preview=preview, rest=rest,
                      bg=bg)


@poster.command("vectors")
@MAP
@SET
@click.option("--preview/--no-preview", default=True, show_default=True, help="Write <map>_vectors.png.")
@click.option("--dpi", default=150.0, show_default=True)
def vectors_cmd(map_key, sets, preview, dpi):
    """The vector dataset in page mm (poster.gpkg) and the label placement."""
    from . import pipeline

    pipeline.vectors(_map(map_key), overrides=_sets(sets), preview=preview, dpi=dpi)


@poster.command("relief")
@MAP
@click.option("--zoom", default=14, show_default=True, help="Web zoom of a pixel (14: 0.095 mm, ~266 dpi).")
@click.option("--block", default=2048, show_default=True, help="Block size, px: memory is per block.")
@click.option("--halo", default=3.0, show_default=True, help="km around each block: leaf-on-leaf shadow reach.")
def relief_cmd(map_key, zoom, block, halo):
    """The leaves' relief raster (leaves.tif), with the vectors' style params."""
    from . import pipeline

    pipeline.relief(_map(map_key), zoom=zoom, block=block, halo_km=halo)


@poster.command("web")
@MAP
@click.option("--minzoom", default=8, show_default=True)
@click.option("--no-raster", is_flag=True, help="Vector tiles only, leaves as flat fills.")
def web_cmd(map_key, minzoom, no_raster):
    """Vector and raster PMTiles, MapLibre style and viewer (web/)."""
    from . import pipeline

    pipeline.web(_map(map_key), minzoom=minzoom, raster=not no_raster)


@poster.command("serve")
@click.argument("map_keys", nargs=-1, metavar="[MAP]...")
@click.option("--port", default=8642, show_default=True)
def serve_cmd(map_keys, port):
    """Serve the built web maps as the published site (an index, one page per map), from build/site/.

    Every map with a web/ build by default. PMTiles needs HTTP Range requests, which this server answers."""
    from .maps import BUILD, load_maps
    from .web import publish, serve

    maps = load_maps()
    keys = map_keys or [k for k, m in maps.items() if (m["out"] / "web" / "index.html").is_file()]
    if not keys:
        raise click.UsageError("no web map built yet: run `valleespyr poster web <map>`")
    site = BUILD.parent / "site"
    site.mkdir(parents=True, exist_ok=True)
    publish([_map(k) for k in keys], site, link=True)
    serve(site, port)


@poster.command("publish")
@click.argument("map_keys", nargs=-1, required=True, metavar="MAP...")
@click.option("--docs", type=click.Path(file_okay=False, path_type=Path), default=Path("docs"), show_default=True,
              help="Site directory (GitHub Pages serves docs/).")
def publish_cmd(map_keys, docs):
    """Copy the maps' web/ into the site directory, with an index page linking them."""
    from .web import publish

    docs.mkdir(parents=True, exist_ok=True)
    click.echo(publish([_map(k) for k in map_keys], docs))


@poster.command("build")
@MAP
@SET
@click.option("--from", "start", type=click.Choice(STAGES), default="leaves", show_default=True,
              help="First stage to run; the ones before are read from build/.")
@click.option("--to", "stop", type=click.Choice(STAGES), default="web", show_default=True, help="Last stage.")
@click.option("--block", default=2048, show_default=True, help="relief: block size, px.")
def build_cmd(map_key, sets, start, stop, block):
    """Every stage from --from to --to, with default options."""
    from . import pipeline

    m = _map(map_key)
    run = STAGES[STAGES.index(start) : STAGES.index(stop) + 1]
    for s in run:
        click.echo(f"== {s}", err=True)
        if s == "leaves":
            pipeline.leaves(m)
        elif s == "fracture":
            pipeline.fracture(m)
        elif s == "vectors":
            pipeline.vectors(m, overrides=_sets(sets))
        elif s == "relief":
            pipeline.relief(m, block=block)
        elif s == "web":
            pipeline.web(m)


@poster.command("style")
@MAP
@SET
@click.option("--win", default=None, metavar="X0,Y0,X1,Y1", help="Window in the deformed frame, km.")
@click.option("--full", is_flag=True, help="The whole map at the map's own resolution.")
@click.option("--px", type=float, default=None, help="km per pixel.")
@click.option("--km-per-mm", type=float, default=None, help="Print scale (default: from page_mm).")
@click.option("--tag", default="", help="Suffix of the PNG name.")
def style_cmd(map_key, sets, win, full, px, km_per_mm, tag):
    """Raster style study of a window, or of the whole map (<map>_style*.png)."""
    from . import pipeline

    view = tuple(float(v) for v in win.split(",")) if win else None
    pipeline.style(_map(map_key), view=view, full=full, px_km=px, overrides=_sets(sets), km_per_mm=km_per_mm,
                   tag=tag)
