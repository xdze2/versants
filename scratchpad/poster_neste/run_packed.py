"""Render the Neste leaf tree as a packed map (geography kept, gaps squeezed out)."""

import pickle
import sys
from pathlib import Path

import geopandas as gpd

from valleespyr.poster.pack import pack, render_packed_svg

OUT = Path(__file__).parent
CONTRACT = float(sys.argv[1]) if len(sys.argv) > 1 else 0.5
tree = pickle.load(open(OUT / "tree.pkl", "rb"))
b = tree.catchment.bounds
streams = gpd.read_parquet("data/raw/troncon_hydrographique_pyrenees.parquet").cx[b[0] : b[2], b[1] : b[3]]
lay = pack(tree, contract=CONTRACT)
print("iterations", lay["iterations"], "overlaps left", lay["overlaps_left"])
svg = render_packed_svg(tree, lay, streams, title="La Neste",
                        subtitle=f"{len(tree.leaves)} vallons au-delà de la route · formes et échelle réelles, "
                                 f"espaces entre vallons resserrés (×{CONTRACT})")
(OUT / "neste_packed.svg").write_text(svg)
print("wrote", OUT / "neste_packed.svg")
