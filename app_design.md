# App design

Technical choices for rebuilding valleespyr to the scope in
[app_requirements.md](app_requirements.md): stack, data sources, algorithms,
and the pipeline that turns raw data into the published static site.

## Architecture overview

```
                     OFFLINE (Python CLI, run by a contributor / CI)
┌──────────────┐   ┌──────────────┐   ┌──────────────┐   ┌──────────────┐
│ IGN BD TOPO  │──▶│ river graph  │──▶│ drainage tree│──▶│catalog_index │
│ (WFS/dump)   │   │ (networkx)   │   │ (JSON, main- │   │   .json      │
└──────────────┘   └──────────────┘   │  line/tribs) │   └──────────────┘
                                       └──────────────┘          │
┌──────────────┐   ┌──────────────┐   ┌──────────────┐          │
│ Copernicus   │──▶│ catchment    │──▶│ per-river    │──────────┤
│ GLO-30 DEM   │   │ delineation  │   │ terrain.json │          │
│ (S3, no key) │   │ (pysheds)    │   │ (heightmap + │          │
└──────────────┘   └──────────────┘   │  streams +   │          │
                                       │  IGN texture)│          ▼
┌──────────────┐                      └──────────────┘   ┌──────────────┐
│ IGN WMTS     │──────────────────────────────────────────▶│ docs/  │
│ basemap tiles│              (baked once per valley)     │ (static site,│
└──────────────┘                                          │  GitHub Pages)│
                                                           └──────────────┘
                                                                   │
                                                          ONLINE (browser)
                                                          no server, no DB
```

Everything above the dotted line into `docs/` runs offline, ahead of time.
The browser only ever reads static JSON/HTML/JS and draws.

## Stack

| Concern                     | Choice                                   | Why |
|------------------------------|-------------------------------------------|-----|
| Data pipeline / CLI          | Python, `click`                          | Good geo-data ecosystem (geopandas, rasterio, pysheds, shapely, networkx). |
| River topology               | `networkx.DiGraph`                       | Graph is the natural structure; upstream/downstream walks are graph traversals. |
| Vector geo data               | `geopandas` / `shapely`                  | Reading WFS/GeoParquet, dissolving polygons, geometry ops. |
| Raster / DEM                 | `rasterio` + `pysheds`                   | Standard hydrology raster stack; pysheds gives D8 flow routing + watershed delineation. |
| Published output             | Static HTML + vanilla JS, no framework   | No backend requirement; a build step, not a running app. Revisit once the UI spec (tree/map/3D shell) has stopped moving — see "Open question" below. |
| 2D map                       | MapLibre GL JS + IGN/MapTiler layers     | Vector-capable (a custom style needs client-side rendering); current basemap sources are interim, not the shared offline-baked texture requirements calls for — see "Basemap texture — current status" below. |
| 3D terrain view               | three.js (from CDN at view time)         | Only mainstream option for in-browser WebGL with no plugins. |
| Site hosting                  | GitHub Pages, serving `docs/`            | Free, static, matches "no backend" requirement. |

No JS build step (bundler/transpiler) for now — the published page is
authored JS/CSS directly, so "view source" on the output is the actual code.
"Static site" is the actual hard requirement, not "no build step" — a
compiled framework output is still static files, so this is a choice to
revisit deliberately, not a constraint (see "Open question" below).

**Open question — Svelte for the interactive shell.** The tree
selector/map/3D-panel UI is stateful enough (re-centering on selection,
URL sync, swapping map for 3D view) that a component framework like Svelte
would remove a fair amount of hand-rolled reactivity, at the cost of adding
a compile step to the offline pipeline (cheap — it's one more Makefile
stage alongside the existing Python CLI steps) and losing "view source on
the output is the authored code." Deliberately deferred rather than decided:
the UI shape is still being designed (lane layout, hover-preview, filter
box), and re-platforming a settled small vanilla shell later is a bounded
job, while re-platforming mid-design means doing the design twice. Decide
this once the UI spec in `app_requirements.md` has stopped moving. If
adopted, scope it to the interactive shell only — catalog data stays
framework-agnostic JSON the shell fetches, so the choice stays swappable.

## Data sources

| Source | What we take from it | Access |
|---|---|---|
| IGN BD TOPO® v3, `troncon_hydrographique` | Stream segments: geometry, flow direction, Strahler order, `cours_d_eau` id, nature/fictif flags | Géoplateforme WFS 2.0, or a bulk local dump (GeoParquet) for repeated runs |
| IGN BD TOPO® v3, `bassin_versant_topographique` | Pre-computed drainage-basin polygons, keyed to a watercourse | Same WFS, bulk dump |
| Copernicus GLO-30 DEM | ~30 m global elevation, for catchment delineation and 3D terrain | Public unauthenticated AWS S3 bucket `copernicus-dem-30m` (1°×1° COG tiles, plain HTTPS, no key, no rate limit) |
| IGN Plan IGN (WMTS) | Basemap texture: live tiles for the 2D map today, baked once offline into the 3D terrain block; being extended to a per-catchment offline bake for 2D too — see "Basemap texture — current status" below | Key-free WMTS endpoint, Web Mercator tile grid, French government open data (redistribution-safe) |
| MapTiler (custom vector style + `streets-v2` raster) | Alternate 2D basemap options, live client-side — being retired, see "Basemap texture — current status" below | Free tier, needs an origin-restricted API key; ToS does not permit baking/redistributing tiles |

A local bulk dump (GeoParquet) is the standard input for pipeline runs, not
live WFS paging — faster, reproducible, and avoids re-fetching identical data
on every rebuild. Live WFS access remains available for exploring a new area
or refreshing the dump itself.

The study area itself is scoped by the **extent of the input dump** (a bbox
around the Pyrenees) — there is no elevation/relief-based filter. A trunk
river like la Garonne is included for as much of its course as the loaded
dump covers, even where that course leaves the mountains proper; "restrict to
the Pyrenees" means "bound the data pull to a Pyrenees-covering bbox", not
"exclude low-elevation reaches of an otherwise-mountain river."

## Algorithm: from stream segments to a drainage tree

### 1. Segment graph → directed, downstream-pointing

Build a `networkx.DiGraph` from `troncon_hydrographique`, one edge per
segment, oriented downstream:

- A segment flagged "Sens inverse" is un-swapped by flipping its two
  endpoint nodes (not its geometry).
- A segment flagged "Double sens" or "Indéterminé" (canals, tidal reaches)
  has no reliable downstream direction — keep its drawn orientation but mark
  it `ambiguous=True`; never guess.
- Parallel edges between the same node pair (braided channels) collapse to
  the longer one; self-loops are dropped.

### 2. Segment graph → river graph

Roll individual segments up into **rivers**, one node per named watercourse.
A "river" is a curated *group of segments* sharing a `cours_d_eau` id, not
necessarily a single simple line:

- Group every edge carrying a `cours_d_eau` id by that id (first id when a
  segment lists several, `/`-joined).
- An edge with **no** id (an unnamed reach) merges into whichever named river
  it drains into.
- A `cours_d_eau` that has an id but **no name** — a headwater BD TOPO
  tracked but nobody named — is folded into the named river directly
  downstream of it. Left standalone these are pure noise in a browsable
  tree (this step alone can cut the node count nearly in half on a real
  catchment). This is the only automatic *merge* of a small/unnamed river
  into a larger one; there is no general size-based pruning beyond it (see
  "Known simplifications" below).
- Collapsing the above can turn an indirect path between two named rivers
  into a direct edge, creating a cycle *between two different river ids* —
  detect (as a strongly-connected component in the river graph) and merge
  these too.

**A named `cours_d_eau` can genuinely branch** — a braided channel, an
anabranch, a distributary that splits and rejoins — so its segment group is
not guaranteed to be a simple path, and is not even guaranteed to be one
connected component. The roll-up handles this pragmatically rather than by
deriving a single canonical channel:
- `length_m` sums every segment in the group — correct regardless of
  topology.
- A braid point (a node with more than one downstream edge within the same
  river) picks one outgoing edge deterministically (prefer one that already
  carries this river's id, else a stable tie-break) so the graph stays a
  DAG; the alternate channel is not discarded from the segment set, just not
  used to extend the "flows into" walk past that point.
- A river can leave the network at more than one node (a braid rejoining the
  parent in two places, or a BD-TOPO split at the mouth) — the outlet used
  downstream (as a DEM pour point, as "the" course endpoint) is one
  *representative* point chosen from the candidates, not a derived "true"
  single mouth.
- The exported course/path for a river is its full segment set as a
  collection of lines, not one ordered polyline — a braided river simply
  renders as multiple line pieces rather than requiring an ordering.

This is a deliberate simplification, not an oversight: solving "what is the
one true main channel through a braid" is a real hydrology problem with no
generally-correct answer, and nothing in the app's UI needs one — the map
and 3D view read a segment set + a representative outlet just fine. Revisit
only if a specific braided river visibly breaks the catalog or the DEM
pour-point delineation.

The result: a much smaller `DiGraph`, one node per river, one "flows into"
edge to its parent, each node carrying its segment set, total length, a
representative outlet node, and Strahler order. This is the graph every
later step (a river's own path, its upstream catchment, tree navigation)
walks.

**Known data quirks to handle:**
- This WFS layer only returns features when queried with the URN CRS form
  and then answers in **lat, lon** order — swap axes back on ingest from the
  live API (a local dump is assumed already lon, lat).
- Null text fields arrive inconsistently as float `NaN`, pandas `NA`, or the
  literal strings `"nan"`/`"None"` — normalize all to Python `None` before
  any name-matching or id-grouping, or the river roll-up silently
  mis-groups.
- A river's recorded outlet node can be short of its true mouth after the
  cycle-merge step above; re-walk the river's own edges downstream from the
  recorded outlet to find the actual terminal node before using it as a
  DEM pour point.

### 3. River graph → drainage tree for the UI

Pick a root river (e.g. la Garonne). For each river, split its upstream
neighbours (children in the flow-into graph) into:

- **mainline**: the one child continuing the same valley upstream — the
  child sharing this river's own name if one does, else the child with the
  largest sub-catchment. `None` at a headwater.
- **tributaries**: every other child, ordered by where it joins (mouth to
  source, the order met walking upstream) — each the top of a side branch.

A river with more than one downstream (a genuine bifurcation — anabranch,
delta, canal tap) is attached under its first downstream in topological
order; the alternates are recorded as `also_flows_into` rather than
duplicating the node. (This is a different, coarser kind of branching than
the intra-river braiding in step 2: here it's one river id flowing into two
*different* river ids.)

Each node also carries: length, Strahler order, count of valleys upstream,
a **study-local Pfafstetter-style code** (a path from the chosen root over
the *loaded* network — sorts and supports "is upstream of" *within one
catalog build*, not comparable across a different root or a published
Pfafstetter dataset), and drainage `area_km2` where a watershed polygon
covers it.

**Known simplifications:**
- No general small-river pruning/merging beyond the nameless-id fold in
  step 2. Length- or order-based thresholds elsewhere in the codebase (e.g.
  a minimum-length CLI option) are display/query filters over the built
  tree, not merges that change its shape.
- No connectivity check that a single river id's segments form one
  component — braid handling (step 2) assumes overlap/adjacency from the
  source data, not a verified graph property.

## Algorithm: catchment delineation

Two sources feed a catchment polygon, tried in this order — WFS first
because it's authoritative where it exists, DEM only fills the gap:

### A. WFS `bassin_versant_topographique` (preferred)

Dissolve the pre-computed polygons keyed to a river's segment set. Covers
only a fraction of named rivers, and only for a whole watercourse (not an
arbitrary point on it) — the DEM path below exists entirely to cover what
this can't.

### B. DEM delineation (fills the gap)

Given a river with no WFS polygon:

1. **bbox**: bounds of the river's own upstream stream network, padded 15%
   per side plus an extra 10% on the sides away from the outlet (the real
   drainage divide keeps widening upstream of mapped streams).
2. **fetch**: download the covering Copernicus GLO-30 tile(s); mosaic when
   the bbox spans more than one 1°×1° cell.
3. **condition** (once per tile, expensive): pit-fill → depression-fill →
   resolve-flats, then D8 flow direction + flow accumulation over the whole
   tile. Log a warning if more than 5% of cells get filled — may be
   swallowing a real glacial cirque rather than a DEM artifact.
4. **snap the pour point**: the river's outlet rarely lands exactly on the
   DEM's own channel cells — snap to the nearest cell where flow
   accumulation exceeds a channel threshold (default ≈0.9 km² contributing
   area, a sane channel head for a Pyrenean torrent). Warn if the snap moves
   the point more than a few cells.
5. **delineate + vectorize**: trace every cell draining to the snapped
   point (pysheds `grid.catchment()`), vectorize the mask, keep the largest
   connected component, simplify lightly, measure area in an equal-area CRS
   (Lambert-93 is equal-area enough here).
6. **sanity check**: `course_inside_frac` — the fraction of the river's own
   mapped course that falls inside the delineated polygon. Low values catch
   a wrong-basin delineation before it's trusted.

**Confluence pixel ambiguity, and why one snap isn't enough.** When a
tributary's true mouth sits only one or two DEM cells from a much larger
trunk stream, a single-threshold snap has no way to prefer the tributary's
own small inflow cell over the neighbouring trunk cell — the accumulation
raster genuinely can't resolve the two as separate flow paths for a stretch
near the confluence at 30 m posting. The fix that actually works: don't
trust one snap. Walk back along the river's own segment chain by a handful
of offsets (0, 100, …, ~1 km — try the unmodified pour point first, since
most rivers need no offset), try each against a couple of channel
thresholds, all against one shared conditioned grid (condition once per
river, not once per candidate). Score every candidate by
`course_inside_frac`; keep the best if it clears ~0.9; report the river
**undetermined** — no polygon written — if nothing does, rather than caching
a wrong basin. This is a search over plausible pour points, not a smarter
single heuristic — the ambiguity lives in the terrain data itself.

**Batch driver requirements:**
- Keep a result only if the *measured* area falls in a "reads as one valley"
  range (roughly 5–150 km²) — this range is also what the map-masking and
  3D-view eligibility (in the app) key off.
- Write output after every kept river, not just at the end — a run over
  hundreds of rivers is long enough to hit an unrecoverable native crash.
- Run each river's delineation in its own subprocess. `pysheds`'
  `grid.catchment()` has been observed to corrupt memory (an unrecoverable
  C-level abort, not a catchable Python exception) on a tile whose channel
  mask is nearly empty — guard with a minimum-channel-cells check that
  raises a clean error first, but don't rely on the guard alone: isolate
  each river's native calls in a subprocess so a crash only kills that one
  worker.
- One river's failure (bad geometry, a degenerate bbox, an unresolved
  confluence) must not abort the batch — log and skip, keep going.

## Algorithm / pipeline: 3D terrain view

Per valley eligible for a 3D view (has a catchment polygon that reads as
"one valley"):

1. Re-run DEM delineation (search variant, not the plain snap — see above)
   to get the catchment polygon and conditioned grid already in hand.
2. Clip the DEM to the catchment polygon (plus a small padding apron of
   cells so the block doesn't end on a knife edge), keep only the largest
   connected component, and export:
   - `terrain.npy` / equivalent — a float array of elevation, `NaN` outside
     the divide, plus a small JSON of geographic bounds, cell size, and
     z-range;
   - `streams.json` — the traced stream network as polylines, densified and
     normalized into the same `[0,1]×[0,1]` grid space as the heightmap, so
     the client drapes them with no separate UV math.
3. Bake a basemap texture: fetch the IGN WMTS tiles covering the same bbox,
   mosaic in Web Mercator, and warp onto the *exact same grid* the heightmap
   uses — texture and heightmap line up pixel-for-pixel with no client-side
   georeferencing. Baking this offline (rather than live WMTS-to-mesh-UV in
   the browser) is a deliberate simplification: the alternative is
   reimplementing tile mosaicking and warping in JavaScript for a one-shot
   payload the client would otherwise fetch every view.
4. Write one self-contained JSON per river; the page loads it lazily only
   when that river is selected (never inline everything in the main
   catalog payload — this data is orders of magnitude larger per-river than
   the tree/map data).

Client side: three.js builds a solid extruded terrain mesh from the
heightmap (reads as a physical relief block, not a floating sheet), drapes
the stream polylines and the baked basemap texture on top, and provides
orbit/pan/zoom.

## Basemap texture — current status

`app_requirements.md`'s actual requirement is a **custom, free, outdoor-style
basemap**, shared between the 2D map and the 3D terrain texture, both masked
to the catchment boundary. Still not implemented — no custom style exists,
and the current 2D approach is being retired in favor of the 3D texture's
offline-bake pattern (below), not built out further.

- **2D map** (`catalog_map.js`, ported from Leaflet to **MapLibre GL JS**
  so a vector style can render client-side): today offers three
  radio-selectable basemaps, all fetched live, client-side, per pageview —
  IGN Plan (key-free WMTS, `data.geopf.fr/wmts?...PLANIGNV2`), an OSM-based
  raster layer via MapTiler (`api.maptiler.com/maps/streets-v2`), and a
  MapTiler Cloud **custom vector style** (hand-designed, an outdoor look),
  the last two needing a free, origin-restricted API key (`MAPTILER_API_KEY`
  env var or a gitignored `maptiler.secret` file at the repo root — see
  `catalog_html.py::_maptiler_api_key`). **This live client-side approach is
  broken by design, not just untested**: the custom style's `style.json`
  request 403s from any origin MapTiler's key config doesn't allow-list
  (confirmed against the real key from `localhost` — the production
  GitHub Pages origin was never separately verified either), and on failure
  MapLibre neither falls back to IGN nor shows an error — the map column
  just renders as a blank gray box. Even where the key does resolve,
  MapTiler's free-tier terms don't permit baking/redistributing their tiles
  as static files, so this path can't become an offline bake without a paid
  tier. Decision: **retire the MapTiler radio options** (custom style and
  OSM-via-MapTiler) and bake IGN Plan IGN for the 2D map too, the same way
  the 3D texture already does — see next point. IGN is French government
  open data (key-free, redistribution-safe), so this drops the last
  client-side third-party API key from the page entirely.
- **3D terrain texture** (`render/basemap.py`, baked offline): fetches
  key-free IGN Plan WMTS tiles, mosaics and warps them onto the heightmap
  grid, wired into `terrain_precompute.py`'s `--basemap` flag. Fixed as of
  the sRGB/tube-scale/orbit-drag pass (commit `1d8c771`) — bakes now
  produce correct textures; earlier missing-`basemap`-key batches need a
  re-run to pick up real textures (was a transient/rate-limit failure, not
  a code bug).
- **Planned: per-catchment offline 2D bake.** Extend `basemap.py`'s
  approach (already keyed by `(rows, cols, bounds)`, same as the 3D
  heightmap grid) to also bake a basemap image per river with a catchment
  polygon, published as a static file the 2D map fetches on selection —
  mirroring how `terrain.json` is fetched lazily today. This removes the
  live per-pageview WMTS/MapTiler calls from the 2D map, matches the 3D
  view's already-offline model, and is a bounded per-river artifact (like
  `terrain.json`), not a whole-study-area tile pyramid — the "self-hosted
  full-Pyrenees pyramid" option below stays set aside. Not yet started;
  needs deciding whether the 2D map keeps live IGN WMTS as a fallback for
  panning outside the baked catchment extent, or is capped to the
  catchment's own bbox like the 3D view already is.
- **Catchment masking** (`catalog_map.js::paintMask`) only applies in the 2D
  view today; the 3D view has no equivalent — a selected valley's 3D block
  currently shows the full baked tile extent, not clipped to the catchment
  boundary.
- The two views' basemaps are still neither the same *style* (IGN raster
  vs. a to-be-designed outdoor look) nor on one shared code path yet —
  "shared style across 2D and 3D" (per requirements) has not been started,
  though baking both from the same IGN source (once the 2D bake above
  lands) is a step toward it.

Options considered for the real custom style, not yet decided between:
a hosted vector-style editor (MapTiler Cloud / Mapbox Studio) exported as
raster XYZ tiles baked offline (keeps the "no live third-party call" property
the 2D bake above establishes, at the cost of losing live style editing in
production); or a free/keyless open stack (OpenFreeMap's vector tiles +
Maputnik's open-source style editor), baked to raster offline the same way.
A live MapTiler vector style client-side is off the table now, per the
paragraph above — not a redistribution-safe or reliably-available option.
Self-hosting a pre-baked tile pyramid was also considered and stays set
aside: full-Pyrenees coverage up to a trail-usable zoom (~z14) is roughly
500 MB–1 GB as static files (PMTiles or plain XYZ) — fits the static-site
architecture but is a separate, sizeable effort against the per-catchment
bake above, which only needs to cover the (much smaller) set of actual
catchment extents.

## Per-valley hand-curated overrides

Some per-river data can't be computed from the WFS/DEM pipeline and isn't
worth generalizing into a formula — `config/valley_overrides.yaml`, keyed by
`cours_d_eau_id`, holds it. Loaded by
`valleespyr.config.load_valley_overrides`/`_if_present` (same
default-if-present pattern as `study_area.yaml`), passed as `build_catalog`'s
`overrides` param, and consumed via the existing `keep(cid)` child-filter
closure (`blacklist`) and `_build_geo`'s per-river dict (`camera`, folded
into `geo.rivers[id]["camera"]`). Every field is optional and every river not
listed gets the computed defaults — the file is safe to leave absent
entirely.

Two fields exist today:

- **`blacklist: true`** — drops the river, and everything upstream of it,
  from the tree, folded into the parent's `n_folded` count (same mechanism a
  DEM-undetermined leaf uses). For pruning data errors/unnamed ditches out of
  the catalog, not for hiding something that might come back without a
  pipeline re-run.
- **`camera`** — overrides the 3D view's auto-computed initial shot
  (`catalog_3d.js`'s `shotFor()`). The computed default derives camera
  height/backoff purely from the valley's *horizontal* footprint size, with
  no reference to actual relief (`z_min`/`z_max`), so a narrow/steep or
  wide/flat valley can get a shot that clips into the hillside or frames
  mostly empty space — this override is a hand-tunable escape hatch for
  those cases, not a fix to the general formula (see the "Basemap texture"
  section above for the same "escape hatch vs. real fix" pattern). All keys
  optional, each spherical relative to the target: `azimuth_deg` (compass
  bearing, 0 = north; default 0), `elevation_deg` (angle above horizon;
  default 20), `distance_m` (camera-to-target distance; default ~0.6× the
  valley's footprint size), `target_height_m` (look-target height above the
  valley floor; default a small fraction of footprint size).
  `catalog_3d.js`'s `shotFor()` checks `geo.rivers[id].camera` first,
  converting the spherical params into the same `{pos, target}` shape the
  computed fallback produces, so the rest of the fly-to/orbit code is
  unchanged. Tuned by hand — open the river in the browser, orbit/zoom to a
  shot that looks right, estimate `azimuth_deg` from the compass widget and
  `distance_m`/`elevation_deg` by feel; there's no live-camera read-back yet.
  One entry exists so far (Ruisseau de Lastie, whose computed shot clips into
  the hillside).

Worth revisiting once more valleys have baked terrain and it's clearer how
often the computed default actually misses: deriving `shotFor()`'s
height/target from the terrain payload's `z_min`/`z_max`/`z_exaggeration`
instead of horizontal footprint size alone would likely shrink how often a
hand override is needed, without eliminating the need for this file (data
errors needing `blacklist` aren't something a formula fixes).

## Build pipeline (offline)

Stages, each independently re-runnable and cacheable:

1. **Ingest**: bulk-dump `troncon_hydrographique` and
   `bassin_versant_topographique` for the study area to local GeoParquet.
   (Manual/occasional — data doesn't change often.)
2. **River graph**: build the segment graph → river graph (§ above) from the
   local dump. Cheap, deterministic, safe to always rebuild.
3. **Catchment precompute** (batch, slow): for every river in the tree
   without WFS coverage, DEM-delineate a catchment polygon; cache results
   keyed by river id, including "undetermined" outcomes so they aren't
   endlessly retried. Resumable; a crash loses at most the river in flight.
4. **Terrain precompute** (batch, slow, network-heavy): for every river with
   a catchment polygon in the "one valley" range, bake `terrain.json`
   (heightmap + streams + basemap texture). Resumable — a river whose output
   file already exists is skipped.
5. **Catalog build**: walk the river graph from the chosen root into the
   mainline/tributary JSON tree (§3 above), folding in catchment polygons (for map
   masking) and the set of rivers with baked terrain (so the UI knows which
   selections can offer a 3D view). Write `catalog_index.json` — the whole
   tree/map data for the study area, everything the UI needs to render the
   selector, map, and facts panel with no per-click fetch. `index.html` is a
   thin static shell (markup/CSS/JS only, no baked-in data) that fetches
   `catalog_index.json` on load and the relevant per-river `terrain.json`
   lazily on selection. Keeping data out of the HTML means a data-only
   rebuild changes `catalog_index.json` without touching the shell, and the
   catalog is inspectable/diffable as plain JSON.
6. **Publish**: commit the generated `docs/` (or the relevant subset — raw
   dumps and intermediate caches stay out of git) and let GitHub Pages serve
   it from the default branch.

A single entry point (e.g. a `Makefile` or equivalent task runner) should
chain 2–6 given the stage-1 dump already present locally, so "rebuild the
site" is one command once the raw data is on disk.

**Study area config.** `config/study_area.yaml` is the source of truth for
the study bbox (stage 1's dump extent) and the list of root rivers. Its
`roots` are not separate catalogs — Garonne and Adour are both top-level
branches of one implicit root (the sea / the study area), same as any
confluence splits into tributaries upstream. `valleespyr catalog-forest`
(`catalog.build_forest_catalog`) builds each root's tree and wraps them all
as "tributaries" of one synthetic node, so the published site is a single
`docs/index.html` + `docs/catalog_index.json` spanning every root — the
existing tree UI's "go back" / tributary-row navigation doubles as the
valley switcher, with no separate picker and no per-root page duplication.
`make site` drives this by default; `make ROOT=<id> site` bypasses the study
area entirely for a one-off single-river build (`valleespyr catalog`, the
single-root command `build_forest_catalog` builds on top of).

## Deliberately out of scope for this design

- No incremental/live re-computation — the site is a build artifact,
  rebuilt from scratch (or from cached intermediate stages) on demand, never
  computed per-request.
- No attempt to make the study-local Pfafstetter code comparable across
  catalog builds with a different root — it's an internal sort/ordering aid,
  not a published identifier scheme.
- No cross-tile-sharing of DEM conditioning across different rivers in the
  batch precompute — each river conditions its own (possibly overlapping)
  tile. Worth revisiting only if the batch runtime becomes a real problem at
  full-Pyrenees scale.
