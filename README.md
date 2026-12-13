# valleespyr

**Catalogue des vallées des Pyrénées** — an atlas for exploring the Pyrenees
one valley at a time, built from open topographic and hydrographic data.

**Live app: <https://xdze2.github.io/versants/>**

## Vision

The Pyrenees are not a flat map — they're a highly folded territory made of
hundreds of valleys, each a small world of its own. Two valleys that look
close as the crow flies can be a full day's drive apart by road, separated by
a ridge. There's no natural "next" or "nearby" between them — only the river
network that drains them, and the mountain passes that occasionally connect
them.

**valleespyr** treats *rivers*, not roads or grid tiles, as the map's spine.
Every named watercourse in the range is a node in one big tree, rooted at the
Garonne. Browsing the tree — trunk to tributary, tributary to headwater — is
the way to move through the mountains: pick a valley, see where it sits in
its river system, drop into a 3D view of its terrain, then climb back down
and branch off into the next one.

The result ships as one static, self-contained webpage: no backend, no
database, no login — open the page and start exploring.

## What it looks like

A two-level **drainage-tree selector**: the trunk river runs down the left as
a lane, tributaries branch off it (visually not unlike a commit graph), and
picking one re-centers the view one level down. Next to it, a map traces the
selected valley's course and catchment; picking a valley with a baked terrain
model swaps that map for an interactive 3D relief block — heightmap, draped
stream network, and a real IGN aerial/topo texture — built from open
elevation and map data.

![la Garonne — river drainage-tree selector](docs/images/garonne_catalog_html.png)

![Gave de Lutour — 3D terrain block, IGN basemap draped over a DEM heightmap](docs/images/lutour_3d_preview.png)

## New direction: the fractured map

Valley-by-valley navigation shows one catchment at a time, which hides
what makes the range hard to read: which valleys you can walk between and
which only meet far downstream. A **fractured map** shows a whole river
system on one sheet instead. The catchment is treated as an elastic
material and **cracked open along its ridges**. The road-free side valleys
(walk-in *leaves*) stay rigid, the valley floors stretch, and each cracked
ridge stays joined only where water flows across it. A col that a road or
an easy path crosses becomes a spring drawn across the crack. Each part gets
the map style that suits it: the roaded valley floors are drawn as a car
map (roads by class, towns), the leaves as a hiking map (relief, contours,
vegetation, paths by difficulty, summits, lakes, huts).

![la Neste — fractured map: car map in the valley floors, hiking map in the walk-in valleys, cols as springs across the cracks](docs/images/neste_fracture_map.jpg)

Prototype on la Neste; notes in
[notes/journal/2026-12-10_poster_fracture_map.md](notes/journal/2026-12-10_poster_fracture_map.md).
Next step: the same map for the whole Pyrenees.

## How it's built, in one paragraph

IGN's BD TOPO stream-segment layer is rolled up into a graph of whole rivers
("flows into" edges), which gives the browsable tree and each valley's
catchment network for free. Where IGN's own watershed layer doesn't cover a
river, its drainage basin is delineated instead from a Copernicus GLO-30
elevation model. Everything — the tree, the maps, the 3D terrain blocks — is
precomputed offline into static JSON/HTML and published as a GitHub Pages
site with no server component.

See **[notes/app_requirements.md](notes/app_requirements.md)** for what the app does and
its UI, and **[notes/app_design.md](notes/app_design.md)** for the technical choices,
data sources, and algorithms behind it.

## Running locally

The site is static, so any file server works (opening `docs/index.html` via
`file://` won't, since the page `fetch`es its JSON):

```sh
python3 -m http.server 8000 --directory docs
```

then open <http://localhost:8000/>.

### Posters

The fractured-map posters are built by the `valleespyr poster` commands, one
stage at a time or all at once, for a map of
[config/posters/maps.yaml](config/posters/maps.yaml); everything they write
goes to `build/posters/<map>/` (not in git):

```sh
uv run valleespyr poster build neste      # leaves, fracture, vectors, relief, web
uv run valleespyr poster serve neste      # the zoomable web map, http://127.0.0.1:8642/
uv run valleespyr poster --help           # the stages and their options
```

Hand label patches live in `config/posters/patches/<map>.yaml`; the pipeline
notes in [notes/poster.md](notes/poster.md).

## Status

This repository is being rebuilt from scratch around the minimal scope
captured in those two documents, after an earlier, messier exploration phase
established what was worth keeping: the river-graph catalog, the DEM
catchment pipeline, and the 3D terrain view.

The fractured map above is now the main direction: river posters built
from the leaf/junction partition of each catchment, to be scaled from one
river to the whole range.
