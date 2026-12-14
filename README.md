# valleespyr

**Fractured-map posters of the Pyrenees**: each river system on one sheet,
its catchment cracked open along the ridges. Built from open topographic,
hydrographic and map data.

**Web maps: <https://xdze2.github.io/versants/>**

## Vision

The Pyrenees are not a flat map. They are a highly folded territory made of
hundreds of valleys, each a small world of its own. Two valleys that look
close as the crow flies can be a full day's drive apart by road, separated by
a ridge. Which valleys can you walk between, and which only meet far
downstream? An ordinary map does not answer that at a glance.

**valleespyr** treats *rivers*, not roads or grid tiles, as the map's spine.
A **fractured map** shows a whole river system on one sheet. The catchment is
treated as an elastic material and **cracked open along its ridges**:

- The road-free side valleys (walk-in *leaves*) stay rigid, and the valley
  floors stretch.
- Each cracked ridge stays joined only where water flows across it.
- A col that a road or an easy path crosses becomes a spring drawn across the
  crack.

Each part gets the map style that suits it. The roaded valley floors are
drawn as a car map (roads by class, towns). The leaves are drawn as a hiking
map (relief, contours, vegetation, paths by difficulty, summits, lakes, huts).

![la Neste — fractured map: car map in the valley floors, hiking map in the walk-in valleys, cols as springs across the cracks](docs/images/neste_fracture_map.jpg)

Each sheet is built in two forms:

- A **vector dataset** in paper millimetres: one GeoPackage, every feature
  with a stable id, so labels can be hand-patched.
- A **zoomable static web map** (MapLibre on PMTiles), with the leaves'
  relief as a raster.

The leaves are lit from the west-north-west and cast their shadows on the
paper. The junction land between them is drawn on the cracks' grid, in steps
and 45° diagonals. On a large sheet, each river's trunk and its main branches
get their own pale tint, so the shape of the tree stays readable.

The largest sheet so far runs from Tarbes to Andorra and covers four rivers
(Adour, Garonne, Salat and Ariège):

![De Tarbes à l'Andorre — web map: relief leaves, junction land tinted per main branch](docs/images/tarbes_andorre_web.jpg)

## How it's built

1. **Leaves.** A Copernicus GLO-30 elevation model is conditioned (pits
   filled, flow directions). Each river's catchment is cut into leaves, the
   road-free side valleys found from OpenStreetMap roads, linked down to the
   outlet by a junction tree.
2. **Fracture.** The catchment is meshed and solved as an elastic sheet. It
   cracks along the ridges between leaves and stays tied where water, roads
   or paths cross.

   The mesh is a regular grid of 150 m cells, two triangles each. It is
   solved as-rigid-as-possible: the leaves stay rigid, and the junction land
   may stretch (up to ×3). Crack faces are pushed apart, and each col is a
   spring across its crack.

   ![The Neste mesh at rest and solved: ridges (red) crack open, cols (green) stay tied](docs/images/neste_mesh_overview.png)

   ![Close-up of the triangles: rigid leaves, stretched valley floor, open cracks](docs/images/neste_mesh_zoom.png)

   ![Local stretch: ×1 in the leaves, up to ×3 in the junction land](docs/images/neste_mesh_stretch.png)

   `uv run python tools/mesh_figures.py <map> docs/images` redraws these
   figures from a built map.
3. **Vectors and relief.** Every layer is placed on the page in millimetres:
   - streams from IGN BD TOPO, with OSM where IGN has none;
   - roads, paths, peaks and huts from OSM;
   - land cover from ESA WorldCover;
   - labels placed without overlaps.

   The leaves' relief is rendered as a raster.
4. **Web.** The vectors and the relief are tiled into PMTiles, with a
   MapLibre style and viewer. The site is static and needs no server.

The pipeline, its data formats and its design choices are described in
[ARCHITECTURE.md](ARCHITECTURE.md).

## Running

```sh
uv sync --extra dev
uv run valleespyr poster build neste      # leaves, fracture, vectors, relief, web
uv run valleespyr poster serve            # every built web map, http://127.0.0.1:8642/
uv run valleespyr poster --help           # the stages and their options
```

The maps are listed in [config/posters/maps.yaml](config/posters/maps.yaml),
and everything they write goes to `build/posters/<map>/` (not in git).
`make poster MAP=neste` and `make serve` do the same.

To run from a given stage on and change a style parameter (any
`StyleParams` field):

```sh
uv run valleespyr poster build tarbes_andorre --from vectors --set flat_snap=2
```

Hand label patches live in `config/posters/patches/<map>.yaml`.

- **Downloaded on demand:** the DEM, OSM and WorldCover inputs are cached in
  `data/raw/`.
- **Fetched once:** the IGN stream segments, over the union of the maps'
  boxes (or `--bbox W,S,E,N`). Run it again after adding a map further out:

  ```sh
  uv run valleespyr fetch-streams
  ```

  Where a map reaches beyond IGN's coverage (Spain, Andorra), name its
  leaves from OSM (`names: osm` or `mixed`).

To publish the web maps to the GitHub Pages site, run
`uv run valleespyr poster publish neste tarbes_andorre` (or `make publish`).
It copies each map's `web/` into `docs/<map>/` and writes an index page,
`docs/index.html`. Then commit `docs/`. The maps weigh about 12 MB (Neste) and
41 MB (Tarbes → Andorra), and each republish adds that to the git history.

To check the web map headless (console errors, screenshot), run
`python tools/cdp.py URL [seconds] [shot.png]`.

## Status

The posters work on la Neste and on the four-river Tarbes → Andorra sheet.
Still to do:

- a print backend (SVG/PDF);
- better label placement;
- the whole French side, from Hendaye to Collioure.
