# 2026-12-10 — Poster prototype: a river as a tree of leaves

A different direction from the per-valley atlas: one SVG **poster** per river,
halfway between a map and an illustrated phylogenetic tree. The terrain is not
flat, so a 2D map shows neither the water's topology nor how people get in.
Each catchment is cut into **leaves** (side valleys beyond the road), and the
land in between is turned into the connections (rivers, roads, junctions).

Test river: **la Neste**, then the **Garonne above Montréjeau** (Neste +
Pique + upper Garonne from the Val d'Aran).

Code: [`src/valleespyr/poster/`](../src/valleespyr/poster/). Drivers:
[`scratchpad/poster_neste/`](../scratchpad/poster_neste/) (`run_leaves.py`,
`run_spread.py`, map definitions in `maps.py`). The generated SVG/PNG/pickle
outputs are not committed.

```sh
uv run python scratchpad/poster_neste/run_leaves.py [neste|garonne]   # DEM + OSM -> tree.pkl
uv run python scratchpad/poster_neste/run_spread.py [neste|garonne]   # tree.pkl -> <map>_leaves.svg, <map>_spread.svg
```

## 1. Cutting the catchment into leaves (`leaves.py`)

- Copernicus GLO-30 DEM → pysheds (fill, D8, accumulation).
- OSM drivable roads, **kept only from departmental level up**
  (`D`/`N`/`A` refs or primary+; Spanish `N-`, Catalan `C-`). Communal roads
  made far too many small leaves.
- Road cells are accumulated along the flow. A **leaf outlet** is a cell with
  ≤ 10 road cells upstream whose downstream cell has more, and at least
  3 km² upstream. Leaves are disjoint by construction.
- **Junction tree**: each leaf outlet is walked downstream to the river's
  outlet; cells reached from ≥ 2 paths become junctions.
- Names: the named watercourse with the most length inside the leaf (IGN
  tronçons for the Neste; OSM waterways for the Garonne, because the IGN
  layer stops at 0.676°E and so misses Aran and the upper Garonne).
- Contours every 100 m, clipped to each leaf, replace the stream network
  inside it.

Two later additions to fill **holes** (see §4):

- **Roaded leaves**: maximal side catchments ≥ 4 km² that hold no walk-in
  leaf and drain into the tree. A valley a departmental road climbs to its
  col (Aspin, Peyresourde, Azet…) otherwise had no branch at all and simply
  disappeared.
- **Corridors**: every cell left in no leaf goes to the tree edge its flow
  reaches first (pointer doubling down D8). This gives the valley floors and
  faces along each branch, so the map covers the whole catchment.

| | Neste | Garonne at Montréjeau |
|---|---|---|
| catchment | 1 080 km² | 2 139 km² |
| walk-in leaves | 48 | 102 |
| roaded leaves | 13 | 18 |
| land in leaves | 628 km² | 1 337 km² |
| junctions | 60 | 119 |

## 2. Layouts tried

### Fan dendrogram (`fan.py`, `run_poster.py`) — dropped

Leaves at the tips of a radial dendrogram, rivers as Bézier branches. With a
shared scale the ring must be ≈ Σwidth/π ≈ 64 km in radius, so the leaves end
up tiny. It reads as a tree, not as a place.

![fan](img/01_neste_fan.jpg)

### Packed map (`pack.py`, `run_packed.py`) — dropped

Real positions contracted ×0.5 toward the centre, then overlaps resolved.
"A good start, but don't try to fill empty area."

![packed](img/02_neste_packed.jpg)

### Spread map (`spread.py`) — current

- Leaves keep their **true shape, scale, north-up orientation and real
  position**; a force solver only translates them apart (no rotation).
- The in-between lines (trunk rivers, roads, border, corridors) are **warped**
  by an inverse-distance blend of the leaf translations (weight
  `1/d²`), so they stay glued to the leaves and stretch across the gaps.
  Branch ends get a fading correction so each one lands on its own leaf's
  outlet.
- **The gap is topological.** Each pair of leaves within 1.5 km of each other
  is pulled toward `0.15 + 0.12 × (hops − 2)` km (max 2.5 km), where hops is
  the number of tree edges between them. Junction edges shorter than 500 m
  count as zero hops, because D8 splits one confluence into several cells.
  Side combes on the same confluence sit a thin white line apart. Valleys
  that only meet far downstream drift apart.
- An earlier version used walking difficulty for the gap (OSM `sac_scale`
  across the shared ridge: easy / hard / col only / nothing). Superseded by
  tree distance, but the crossings are still drawn.
- Solver: pair springs plus a minimum-gap halo, 4000 iterations, then a
  **cleanup phase** of halo repulsion only. Without it the pair springs lock
  three interleaved valleys into an overlap that no amount of iterations or
  spring tuning removed (13 overlapping pairs → 0).
- `iters=0` gives the undisplaced real map with the same style
  (`<map>_leaves.svg`).

![neste real map](img/03_neste_leaves.jpg)

![neste spread](img/04_neste_spread.jpg)

## 3. What is drawn

- Leaf: pale fill tinted by outlet altitude (ochre 500 m → slate green
  2000 m), contours (bold every 500 m), name. Roaded leaves: grey, dashed
  outline, italic name, their roads kept.
- Trunk rivers, width ∝ √(upstream leaf area); departmental roads; corridors
  in pale beige; catchment limit; France/Spain border as a wide purple line.
- **Walking crossings** between touching leaves: the easiest OSM path over
  the shared ridge, graded by `sac_scale` (T1–T2 brown, T3+ red), named after
  the nearest col node, drawn as a segment between the two moved copies of
  the col with a `)(` icon. **Exits** out of the basin are arrows; "España"
  when they cross the border.
- **Summits**: per leaf, its 2 highest named peaks on the ridge. A peak shared
  by several leaves is drawn once per leaf, with lines joining the copies to
  a ▲ at their mean.
- Legend (French), scale bar.

Hillshade was tried first and dropped: the lighting made the leaves hard to
read, and contours work better.

## 4. Larger map: Garonne above Montréjeau

![garonne spread](img/05_garonne_spread.jpg)

Detail, Aran / Luchon border. Rivers now run along the outlines instead of
through the moved valleys, but labels pile up:

![detail](img/06_garonne_aran_detail.jpg)

Fixes it needed: OSM names (Aranese "Arriu…", "Barranc…"), Catalan `C-`
roads, unnamed leaves drawn without a label. The warp could drag a river or
road through a valley it does not belong to; such vertices are now pushed back
onto that valley's outline (`_push_out`).

## Open issues

- **Hop counts are large** (up to 25 on the Neste, 39 on the Garonne). Two
  valleys facing each other across the trunk join it at different
  confluences, so they count as far apart. Counting only confluences with a
  named river may match the intuition better.
- **Clutter**: summit and col labels in dense border areas; summit links can
  get long once leaves move.
- **Duplicate leaf names** (two "Ruisseau de Baricave", "Arriu de
  Cumedan"…), and one roaded leaf near Montréjeau named "la Garonne".
- A few warped segments still cut a valley's corner between two vertices
  (Pont du Roy / Fos).
- The automatic layout is a starting point; hand placement is still expected
  for a final poster.
