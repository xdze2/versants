"""Render a map's leaf tree twice from tree.pkl (see run_leaves.py, maps.py):

* <map>_leaves.svg — real map, no displacement;
* <map>_spread.svg — valleys pushed apart; neighbours are kept at a gap that
  grows with their topological (hop) distance (valleespyr.poster.spread.tree_pair_gaps),
  down to a thin white line. Walking crossings, cols and summits are drawn.
  Rivers, roads, border in between morphed.

    uv run python scratchpad/poster_neste/run_spread.py [map]
"""

import collections
import pickle
import sys
from pathlib import Path

import shapely

from valleespyr.poster.access import fetch_access, fetch_peaks, find_crossings, find_summits
from valleespyr.poster.leaves import departmental, fetch_roads
from valleespyr.poster.spread import render_spread_svg, spread, tree_pair_gaps

sys.path.insert(0, str(Path(__file__).parent))
from maps import MAPS  # noqa: E402

KEY = sys.argv[1] if len(sys.argv) > 1 else "neste"
M = MAPS[KEY]
OUT, BBOX = M["out"], M["bbox"]

tree = pickle.load(open(OUT / "tree.pkl", "rb"))
roads = departmental(fetch_roads(BBOX))
access = fetch_access(BBOX)
crossings = find_crossings(tree, access)
summits = find_summits(tree, fetch_peaks(BBOX))
print(len(summits), 'summits')
border = shapely.union_all(list(access["border"].geometry))
pair_gap, hops = tree_pair_gaps(tree)
print(len(pair_gap), 'neighbour pairs; hops histogram', sorted(collections.Counter(hops.values()).items()))
n = len(tree.leaves)

for name, lay, sub, note in [
    (f"{KEY}_leaves", spread(tree, iters=0), "carte réelle", False),
    (f"{KEY}_spread", spread(tree, pair_gap=pair_gap, gap_min_km=0.15), "vallons écartés selon leur distance dans l'arbre", True),
]:
    n_walk = sum(lf.kind == "walk" for lf in tree.leaves)
    print(name, "iterations", lay["iterations"], "overlaps left", lay["overlaps_left"])
    svg = render_spread_svg(
        tree, lay, roads, crossings=crossings, summits=summits, border=border, gap_note=note, title=M["title"],
        root_label=M["root_label"], page_mm=M["page_mm"],
        subtitle=f"{n_walk} vallons au-delà des routes départementales, {n - n_walk} vallons routiers · {sub}",
    )
    (OUT / f"{name}.svg").write_text(svg)
    print("wrote", OUT / f"{name}.svg")
