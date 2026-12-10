"""Render the Neste leaf tree (from run_leaves.py's tree.pkl) as a fan-dendrogram SVG."""

import pickle
from pathlib import Path

import geopandas as gpd

from valleespyr.poster.fan import layout, render_svg

OUT = Path(__file__).parent
tree = pickle.load(open(OUT / "tree.pkl", "rb"))
b = tree.catchment.bounds
streams = gpd.read_parquet("data/raw/troncon_hydrographique_pyrenees.parquet").cx[b[0] : b[2], b[1] : b[3]]

lay = layout(tree)
svg = render_svg(
    tree,
    lay,
    streams,
    title="La Neste",
    subtitle=f"{len(tree.leaves)} vallons au-delà de la route · échelle commune",
)
(OUT / "neste_poster.svg").write_text(svg)
print("wrote", OUT / "neste_poster.svg")
