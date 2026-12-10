"""Prototype: split la Neste into road-free leaves (departmental roads+), dump them.

    uv run python scratchpad/poster_neste/run_leaves.py [map] [min_area_km2] [road_tol_cells]

``map`` is a key of maps.MAPS (default neste). A map with ``outlets``
(several rivers) gets one tree per river, merged into one.
"""

import json
import logging
import pickle
import sys
from pathlib import Path

import geopandas as gpd

from valleespyr.hydro.dem import condition, fetch_dem_s3
from valleespyr.poster.leaves import (
    departmental,
    extract_leaves,
    fetch_roads,
    fetch_waterways,
    leaf_contours,
    merge_trees,
    name_leaves,
)

sys.path.insert(0, str(Path(__file__).parent))
from maps import MAPS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
M = MAPS[sys.argv[1] if len(sys.argv) > 1 else "neste"]
OUT = M["out"]
OUT.mkdir(parents=True, exist_ok=True)
MIN_AREA = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
ROAD_TOL = int(sys.argv[3]) if len(sys.argv) > 3 else 10
BBOX = M["bbox"]
OUTLETS = M.get("outlets") or {None: M["outlet"]}

dem = fetch_dem_s3(BBOX)
cg = condition(dem)
roads = departmental(fetch_roads(BBOX))
print("roads:", len(roads))

trees = {name: extract_leaves(cg, dem, roads, xy, min_area_km2=MIN_AREA, road_tol_cells=ROAD_TOL)
         for name, xy in OUTLETS.items()}
tree = trees[None] if None in trees else merge_trees(trees)
del cg
if M["names"] in ("osm", "mixed"):
    name_leaves(tree, fetch_waterways(BBOX), "name")
if M["names"] in ("ign", "mixed"):  # IGN wins where it covers
    troncons = gpd.read_parquet("data/raw/troncon_hydrographique_pyrenees.parquet").cx[
        BBOX[0] : BBOX[2], BBOX[1] : BBOX[3]
    ]
    name_leaves(tree, troncons)
leaf_contours(tree, dem)

# --- dump ------------------------------------------------------------------
gdf = gpd.GeoDataFrame(
    [
        {"id": lf.id, "kind": lf.kind, "name": lf.name, "area_km2": round(lf.area_km2, 2), "z_outlet": lf.z_outlet,
         "lon": lf.lon, "lat": lf.lat, "geometry": lf.polygon}
        for lf in tree.leaves
    ],
    crs=4326,
)
gdf.to_file(OUT / "leaves.geojson", driver="GeoJSON")
(OUT / "tree.json").write_text(
    json.dumps(
        {
            "nodes": tree.nodes,
            "edges": [{"child": c, "parent": p, "path": pts} for (c, p), pts in tree.paths.items()],
            "catchment": tree.catchment.__geo_interface__,
        }
    )
)
with open(OUT / "tree.pkl", "wb") as f:
    pickle.dump(tree, f)

tot = gpd.GeoSeries([tree.catchment], crs=4326).to_crs(2154).area.iloc[0] / 1e6
print(f"\n{len(tree.leaves)} leaves, {gdf.area_km2.sum():.0f} km² of {tot:.0f} km² catchment")
for lf in tree.leaves:
    print(f"  L{lf.id:<3} {lf.kind:4} {lf.area_km2:6.1f} km²  z={lf.z_outlet:5.0f}  {lf.river or ''}  {lf.name}")
n_junc = sum(1 for k in tree.nodes if k.startswith("J"))
print(f"{n_junc} junctions")

