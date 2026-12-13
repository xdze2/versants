"""The poster pipeline, stage by stage: what ``valleespyr poster <stage> <map>`` runs.

Every stage reads the outputs of the one before from ``m["out"]``
(``build/posters/<map>/``) and writes its own there:

=========  =====================================================  ==========================================
stage      does                                                   writes
=========  =====================================================  ==========================================
leaves     DEM conditioning, road-free leaves, the junction tree  tree.pkl, tree.json, leaves.geojson
fracture   partition, mesh, col ties, elastic solve               fracture.pkl (+ <map>_fracture.png)
vectors    the vector dataset in page mm, label placement         poster.gpkg, poster.json, labels_report.json
                                                                  (+ <map>_vectors.png)
relief     the leaves' relief raster, by blocks                   leaves.tif (COG)
web        vector + raster PMTiles, MapLibre style and viewer     web/
style      raster style study of a window or the whole map        <map>_style*.png
=========  =====================================================  ==========================================
"""

from __future__ import annotations

import json
import logging
import pickle
import time
from dataclasses import fields

import numpy as np

from .style import StyleParams

logger = logging.getLogger(__name__)


def style_params(overrides: dict | None = None, base: dict | None = None) -> StyleParams:
    """:class:`StyleParams` from ``base`` (e.g. the params stored in poster.json)
    with ``overrides`` (strings from the command line, converted to each field's type)."""
    p = StyleParams(**(base or {}))
    for k, v in (overrides or {}).items():
        f = {f.name: f for f in fields(StyleParams)}.get(k)
        if f is None:
            raise KeyError(f"no style parameter {k!r}")
        cur = getattr(p, k)
        setattr(p, k, (v.lower() in ("1", "true", "yes")) if isinstance(cur, bool) else type(cur)(v))
    return p


# ------------------------------------------------------------------ leaves


def leaves(m: dict, *, min_area_km2: float = 3.0, road_tol_cells: int = 10) -> None:
    """Split each river's catchment into road-free leaves and the junction tree between them."""
    import geopandas as gpd

    from ..hydro.dem import condition, fetch_dem_s3
    from ..sources.ign import STREAMS
    from .leaves import (
        departmental,
        extract_leaves,
        fetch_roads,
        fetch_waterways,
        leaf_contours,
        merge_trees,
        name_leaves,
    )

    out, bbox = m["out"], m["bbox"]
    outlets = m.get("outlets") or {None: m["outlet"]}
    dem = fetch_dem_s3(bbox)
    cg = condition(dem)
    roads = departmental(fetch_roads(bbox))
    trees = {name: extract_leaves(cg, dem, roads, xy, min_area_km2=min_area_km2, road_tol_cells=road_tol_cells)
             for name, xy in outlets.items()}
    tree = trees[None] if None in trees else merge_trees(trees)
    del cg
    if m["names"] in ("osm", "mixed"):
        name_leaves(tree, fetch_waterways(bbox), "name")
    if m["names"] in ("ign", "mixed"):  # IGN wins where it covers
        troncons = gpd.read_parquet(STREAMS).cx[
            bbox[0] : bbox[2], bbox[1] : bbox[3]]
        name_leaves(tree, troncons)
    leaf_contours(tree, dem)

    gdf = gpd.GeoDataFrame(
        [{"id": lf.id, "kind": lf.kind, "name": lf.name, "area_km2": round(lf.area_km2, 2), "z_outlet": lf.z_outlet,
          "lon": lf.lon, "lat": lf.lat, "geometry": lf.polygon} for lf in tree.leaves], crs=4326)
    gdf.to_file(out / "leaves.geojson", driver="GeoJSON")
    (out / "tree.json").write_text(json.dumps({
        "nodes": tree.nodes,
        "edges": [{"child": c, "parent": p, "path": pts} for (c, p), pts in tree.paths.items()],
        "catchment": tree.catchment.__geo_interface__}))
    with open(out / "tree.pkl", "wb") as f:
        pickle.dump(tree, f)
    tot = gpd.GeoSeries([tree.catchment], crs=4326).to_crs(2154).area.iloc[0] / 1e6
    logger.info("%d leaves, %.0f km² of %.0f km² catchment, %d junctions", len(tree.leaves), gdf.area_km2.sum(), tot,
                sum(1 for k in tree.nodes if k.startswith("J")))


# ------------------------------------------------------------------ fracture


def fracture(m: dict, *, gap_km: float = 0.8, tie_k: float = 5.0, river_gap_km: float | None = None,
             preview: bool = True, rest: bool = False, bg: float = 1.0) -> None:
    """The catchment as an elastic sheet cracked along its ridges: solve and save ``fracture.pkl``.
    ``preview``: a raster PNG of the deformed map (``rest``: also the map at rest)."""
    from .fracture import build_mesh, build_partition, crack_gaps, find_pins, find_ties, solve
    from .layers import Layers
    from .leaves import departmental
    from .sheet import Sheet

    out = m["out"]
    with open(out / "tree.pkl", "rb") as f:
        tree = pickle.load(f)
    lay = Layers.load(m)
    t0 = time.time()
    part = build_partition(tree, cell_km=m.get("cell_km", 0.15))
    part.pins = find_pins(part, tree, roads=departmental(lay.roads), paths=lay.paths)
    mesh = build_mesh(part)
    ties = find_ties(mesh, part)
    res = solve(mesh, part, gap_km=crack_gaps(mesh, part, gap_km, river_gap_km), ties=ties, tie_k=tie_k)
    sheet = Sheet(tree, part, mesh, res["x"], ties, res)
    sheet.save(out)
    L = np.array([np.hypot(*(res["x"][mesh.cracks[t["crack"], 1]] - res["x"][mesh.cracks[t["crack"], 0]]))
                  for t in ties])
    logger.info("solve %.1f s; col springs: %d, length p50 %.2f km, max %.2f km", time.time() - t0, len(ties),
                np.median(L) if len(L) else 0, L.max() if len(L) else 0)
    if preview:
        from .preview import fracture_png

        gap_txt = f"écart {gap_km:g} km" + (f", {river_gap_km:g} km entre rivières" if river_gap_km is not None else "")
        if rest:
            fracture_png(sheet, lay, m, mesh.rest, out / f"{m['key']}_fracture_rest.png",
                         f"{m['title']} · carte réelle", bg)
        fracture_png(sheet, lay, m, res["x"], out / f"{m['key']}_fracture.png",
                     f"{m['title']} · carte fracturée ({gap_txt})", bg)


# ------------------------------------------------------------------ vectors


def vectors(m: dict, *, overrides: dict | None = None, preview: bool = True, dpi: float = 150) -> None:
    """The vector dataset (page mm) and the label placement, with the hand patches."""
    from . import labels
    from . import vectors as vec
    from .layers import Layers
    from .sheet import Sheet
    from .style import page_scale

    out = m["out"]
    t0 = time.time()
    sheet = Sheet.load(out)
    p = style_params(overrides)
    kpm = page_scale(sheet, m.get("page_mm", (841, 594)))
    L, fr = vec.build(sheet, Layers.load(m), m, p, kpm)
    L["labels"], rep = labels.place(L["labels"], L, labels.load_patches(m["patches"]))
    (out / "labels_report.json").write_text(json.dumps(rep, indent=1))
    vec.write(L, fr, out / "poster", {"map": m["key"], "title": m["title"], "params": p.__dict__})
    logger.info("vectors: build + write %.0f s", time.time() - t0)
    if preview:
        from .preview import vectors_png

        vectors_png(out / "poster.gpkg", json.loads((out / "poster.json").read_text()),
                    out / f"{m['key']}_vectors.png", dpi)


# ------------------------------------------------------------------ relief, web


def relief(m: dict, *, zoom: int = 14, block: int = 2048, halo_km: float = 3.0) -> None:
    """The leaves' relief raster (``leaves.tif``), with the style params the vectors were built with."""
    import geopandas as gpd

    from . import leafrelief
    from .sheet import Sheet
    from .vectors import Frame

    out = m["out"]
    meta = json.loads((out / "poster.json").read_text())
    leafrelief.render(Sheet.load(out), m["bbox"], gpd.read_file(out / "poster.gpkg", layer="leaves"),
                      Frame(**meta["frame"]), style_params(base=meta["params"]), out / "leaves.tif",
                      zoom=zoom, block=block, halo_km=halo_km)


def web(m: dict, *, minzoom: int = 8, raster: bool = True) -> None:
    """``web/``: vector tiles of poster.gpkg, raster tiles of leaves.tif, style and viewer."""
    from . import web as w

    out = m["out"]
    site = out / "web"
    site.mkdir(exist_ok=True)
    meta = json.loads((out / "poster.json").read_text())
    w.vector_tiles(out / "poster.gpkg", meta["frame"], site / "vector.pmtiles", minzoom=minzoom, maxzoom=14)
    if raster:
        w.raster_tiles(out / "leaves.tif", site / "leaves.pmtiles", minzoom=minzoom)
    w.site(site, meta, raster=raster)


# ------------------------------------------------------------------ style study


def style(m: dict, *, view=None, full: bool = False, px_km: float | None = None, overrides: dict | None = None,
          km_per_mm: float | None = None, tag: str = "") -> None:
    """Raster style study (see :mod:`.style`): window ``view`` (deformed km) or the whole map."""
    from .sheet import Sheet
    from .style import render

    over = dict(overrides or {})
    over.setdefault("px_km", str(px_km or (m.get("px_km", 0.025) if full else 0.010)))
    over.setdefault("margin_km", "0" if full else "2")
    if over.get("schema", StyleParams.schema) != "none":  # a diagram on the junction land: no contours
        over.setdefault("flat", "bands")
    p = style_params(over)
    if not full and view is None:
        view = (476.0, 6199.0, 490.0, 6209.0)
    suffix = ("_full" if full else "") + (f"_{p.schema}" if p.schema != "none" else "") + (f"_{tag}" if tag else "")
    name = f"{m['key']}_style{suffix}"
    render(Sheet.load(m["out"]), m, None if full else view, p, m["out"] / f"{name}.png", km_per_mm=km_per_mm)
