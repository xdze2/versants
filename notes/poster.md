# Poster pipeline

The fractured-map poster: the leaves (road-free side valleys) drawn as lifted relief blocks, and the
junction land drawn as flat paper with roads or a road diagram on it. The aim is a pipeline that renders
the whole French side (Hendaye → Collioure) without huge memory, and outputs both a zoomable web map and a
print poster, with hand tuning through patches.

For the current state of the work and the next tasks, see [handoff.md](handoff.md).

## History

| Commit | What |
|---|---|
| `2372984` | Refactor: shared package modules (`sheet`, `layers`, `overlays`, `style`, `maps`). |
| `2711d2d` | Print units: the figure is the printed page, symbol sizes in pt, raster ink in mm (`km_per_mm` = page scale). |
| `78cd26f` | Memory: one leaf label raster (pointer jumping) instead of a mask per leaf; no unused shade pass. |
| `b578edb` | `tarbes_andorre` map entry. |
| `732867b` | `extract_leaves` runs on each river's catchment window (642 s → 188 s, +2.9 → +1.5 GB). |
| `a976831` | **Vector dataset** `vectors.py`: every layer in page mm with stable ids → `poster.gpkg`. |
| `c0d54b4` | **Label placement** `labels.py` + hand patches. |
| `075872e` | **Leaf relief raster** `leafrelief.py` and the **web map** `web.py`. |

## The pipeline

```
valleespyr poster leaves <map>    DEM condition → leaves + junction tree   → tree.pkl, tree.json, leaves.geojson
valleespyr poster fracture <map>  partition, mesh, ties, elastic solve     → fracture.pkl (+ <map>_fracture.png)
valleespyr poster vectors <map>   vector dataset + label placement         → poster.gpkg, poster.json,
                                                                             labels_report.json, <map>_vectors.png
valleespyr poster relief <map>    the leaves' relief raster, by blocks     → leaves.tif (COG)
valleespyr poster web <map>       PMTiles, MapLibre style, viewer          → web/
valleespyr poster build <map>     all of the above (--from / --to)
valleespyr poster serve [<map>…]  the built web maps as the site, http://127.0.0.1:8642/
valleespyr poster publish <map>…  web/ of each map into docs/<map>/ + index  → docs/ (GitHub Pages)
valleespyr poster style <map>     raster style study (window or --full)    → <map>_style*.png
```

- **Run** from the repository root (inputs are read from `data/raw/`). `make poster MAP=<map>` = `build`.
- **Maps:** `config/posters/maps.yaml` (`neste`, `garonne`, `centre`, `tarbes_andorre`), loaded by
  `poster/maps.py`. Outputs in `build/posters/<map>/` (gitignored; `VALLEESPYR_BUILD` moves `build/`).
- **Hand patches:** `config/posters/patches/<map>.yaml`.
- **Style parameters** (`StyleParams`): `--set key=value` on `vectors`, `build` and `style`. `relief` and
  `web` reuse the params stored in `poster.json` by `vectors`, so shadows and relief stay consistent.
- **Code:** `poster/cli.py` (click group, registered in `valleespyr.cli`), `poster/pipeline.py` (one
  function per stage), `poster/preview.py` (the PNG previews).
- **Profiling:** `tools/memprof.py` (peak RSS per wrapped function).
- **Modules:** in `src/valleespyr/poster/`.
  - `leaves.py`: leaf extraction and the junction tree.
  - `fracture.py`: partition, mesh, solve, `map_lines(return_src=)`, `warp_raster`.
  - `sheet.py`: the solved map, loaded from pickles.
  - `layers.py`: OSM and IGN layers. Every row has an `osm` id; streams have `src`.
  - `style.py`: `StyleParams`, `render_raster`, `render`.
  - `overlays.py`: matplotlib drawing helpers.
  - `schematic.py`: the road and river diagram (`node_together`, `untangle`, `diagram`, `snap_to_vertex`);
    `style.road_diagram` calls it with the style params, for the raster study and the vectors.
  - `vectors.py`: `build` and `write`.
  - `labels.py`: `place` and `load_patches`.
  - `leafrelief.py`: `render` (the leaves' relief raster, by blocks) and `render_block`.
  - `web.py`: the web frame, `vector_tiles`, `raster_tiles`, `style`, `site`, `serve`; `viewer.html`.

### Vector dataset (`vectors.build`)

- **Coordinates:** page mm, y up, origin at the page's lower left. `poster.json` holds the frame
  (`x0`, `y0`, `km_per_mm`, `width_mm`, `height_mm`) and the parameters.
- **Layers:** `leaves`, `flat` (per corridor), `flat_edge`, `cracks`, `grid`, `shadows`, `roads`, `rivers`,
  `streams`, `paths`, `border`, `ties`, `places`, `peaks`, `huts`, `lakes`, `labels`.
- **Ids:**
  - OSM `n…`/`w…`/`r…`; IGN streams `ign:<cleabs>`.
  - Leaves `leaf:<lon>,<lat>` of their outlet; corridors `corr:<partition key>`.
  - Rivers `river:<child>><parent>`; diagram edges `diagram:<i>`. Diagram ids are not stable.
- **Region outlines:** built from the mesh's boundary edges, noded first, because folded triangles make
  them cross themselves. When a region's area is off by more than 2%, its outline falls back to the union
  of its triangles. Leaf outlines are smoothed by simplify + Chaikin.
- **Junction land (`flat`):** no smoothing: the corridors' raw outlines, grown a step into the leaf regions
  (never across a crack), snapped to the crack grid (`vectors.snap_grid`: grid nodes and 45° diagonals,
  step `grid_mm / flat_snap`), minus the smoothed leaves. `flat_snap=0` brings back the smoothed outline.
  On Tarbes → Andorra it keeps 91 % of the smoothed area, no corridor vanishes, and 1.15 % of the road
  length falls off the land (0.6 % with `flat_snap=2`, 0.34 % smoothed). Cut per corridor by
  `_partition`: each its own part, slivers to the nearest.
- **Branch hues (`branches.py`, `StyleParams.branch_share`):** each river's trunk (up the child draining
  the most) and each side branch off it draining ≥ 5 % of the river get a pale hue; neighbours differ.
  `flat` gets `branch`, `level`, `river`, `name`, `fill`; `flat_edge` is split per branch with a darker
  `color`. `branch_share=0` gives one flat fill.
- **Sun:** `StyleParams.az = 292.5` (west-north-west), `alt = 35`, for the vector shadows, the relief raster
  and the fracture preview's hillshade. The sun came from the WSW (247.5°) before: light from the bottom of
  the map made valleys read as ridges.
- **Sky view (`style.sky_view`, in `leaf_light`):** the share of the sky each leaf pixel sees, from horizon
  angles in 16 directions up to `sky_km = 2` km, on a ~40 m grid (milliseconds). It is the cue that tells a
  valley from a ridge whatever the sun. Relative to a fixed `sky_ref = 0.72` (the median on the Neste
  leaves; fixed so the relief blocks agree), `r = svf / sky_ref`:
  - the sky fill is `amb · r ** sky` (`amb = 0.85`, `sky = 2`);
  - all light, the sun's included, is scaled by `1 + ao · (r − 1)` (`ao = 0.6`): valleys dim, ridges lift.
  - The sun is `gain = 0.40`. `sky_km = 0` brings back the local-slope sky term only. The 3 km relief block
    halo covers the scan.
- **Land:** the junction land plus the leaves. Cracks = closing of the land minus the land; the closing is
  computed on a simplified land, because on the smoothed one GEOS needs 3 GB.
- **Shadows:** each leaf's rim is swept away from the sun. The length at each rim vertex is
  `(lift + vs·(z − z_outlet)) / tan(alt)`, capped at 8 km. Leaf-on-leaf shadows are not modelled.

### Road / river diagram (`schematic.diagram`, `schema`)

- **Default `schema=bundle`** (the metro style): the junction land shows the diagram, the leaves the
  real roads. `schema=none` brings back the real roads everywhere; `simplify` and `octi` are the other
  variants.

- **One noded network:** roads and rivers are noded together (`node_together`). Every bridge (a river
  meeting a road) is an end of the edges on both sides, and generalisation keeps edge ends, so bridges
  never move.
- **No crossing the ground does not have (`untangle`):** after generalising, any two edges that cross elsewhere, or
  overlap for more than `node_mm` (0.6 mm), fall back a level (half the tolerance, down to the original
  line after 4 halvings). The less important line gives way: a river before a road, a minor road before a
  major one. Touching within `node_mm` of a shared node (two lines leaving it along the same 45° leg) is
  allowed.
- **Neste, Arreau window:** 223 road and 198 river edges, 91 bridges, 0 extra crossings. 369 edges stay
  fully generalised; 25, mostly rivers hugging a road, go back to their original line.

### Labels (`labels.place`)

- **Placement:** greedy by `rank`, then size. Each label takes the first of its kind's candidate positions
  (`place`, `station`, `peak`, `hut`, `lake`, `leaf`) whose true text box (matplotlib `TextPath`) overlaps no
  placed label and no other point symbol. A label that fits nowhere is hidden.
- **Patches:** `<out>/patches.yaml`, `labels:` keyed by the labelled feature's id:
  - `{pos: SW}` pins a candidate position; `{dx, dy, ha, va}` pins any position, in pt;
  - `{text, size}` changes the label; `{hide: true}` hides it.
  - Patched labels are placed first and kept even where they collide. Stale ids are reported.
  - Example: `config/posters/patches/neste.yaml`. It includes the stale id `n1` on purpose; remove it
    once it's no longer needed as a demonstration.
- **Results:** Neste 395 of 434 shown; Tarbes → Andorra 2171 of 2941 at A0.
- **Tests:** `tests/test_poster_labels.py`. The full suite is 146 tests.

### Leaf relief raster (`leafrelief.render`)

- **What:** the leaves' relief only: `style.leaf_light` (hillshade, sun and sky, rim), shared with
  `render_raster`, and the shadows the leaves cast on themselves and on each other. Alpha = coverage of
  the gpkg `leaves` polygons (4×4 supersampling), so the raster and the vectors share one outline. The
  paper, its drop shadows and the cracks are vectors.
- **Blocks:** `--block` px (default 2048), each rendered with a halo of `--halo` km (default 3). A leaf
  outside the halo casts no shadow into the block. Only the leaf triangles that land in the window are
  warped. Memory is per block, whatever the map's size.
- **Grid:** the web tile grid at `--zoom` (default 14, 0.0955 mm/px ≈ 266 dpi). `leaves.tif` is an RGBA
  COG in EPSG:3857 of the web frame below: page mm = metres / 100.
- **Cast shadows:** the height field is `lift + vs·z` on leaves, 0 elsewhere (the paper never shades a
  leaf). That equals `render_raster`'s field on leaves wherever the leaf stands above its paper.
- `_Sun.horizon` now slices a padded copy per step instead of gathering. It gives the same result
  (tested) and is faster for `poster style` too.

### Web map (`web.py`, `poster web`)

- **Frame:** page mm laid on Web Mercator metres, 1 mm = 100 m, page lower left at (0, 0). Lon/lat mean
  nothing. Zoom z shows 1 mm = `px_per_mm(z)` px; z14 ≈ 266 dpi; "taille réelle" on screen is about z12.5.
- **Vector tiles:** `ogr2ogr -f PMTiles` (system GDAL 3.8) from a temporary copy of the gpkg scaled to
  metres, z8–14, plus a `page` layer. Labels: only the shown ones; the pt offset moves the anchor point
  (a fixed length on the page), the matplotlib baseline is turned into MapLibre's bottom anchor (0.22 em).
- **Raster tiles:** `gdal_translate -of MBTiles` (WebP, q88) + `gdaladdo` + `pmtiles.convert` (new dep
  `pmtiles`). GDAL stops the pyramid when the page fits one tile; `site` reads the zoom range back.
- **Style:** generated from `overlays` / `style` constants: line widths and text sizes are print sizes
  interpolated by zoom (the map *is* the poster at every zoom); text capped at 255 px; labels fade out
  below ~4 px; no collisions in MapLibre (placement done by `labels.place`). Fonts: Noto Sans from the
  protomaps glyph CDN; MapLibre 5.24.1 and pmtiles 4.5.0 from unpkg.
- **Viewer:** `index.html` (copied from `viewer.html`): layer toggles, print-scale readout, click popups,
  view in the URL hash, map errors shown in the panel.
- **Serve:** `valleespyr poster serve` (port 8642) serves the same site as `publish` (index and one page per
  map, every map with a `web/` by default) from `build/site/`, whose map folders are symlinks to each
  `web/`. PMTiles needs HTTP Range requests:
  `python -m http.server` does not answer them; `web.serve` does.
- **Publish:** `valleespyr poster publish neste tarbes_andorre` copies each `web/` to `docs/<map>/`,
  makes a thumbnail from `<map>_vectors.png` and writes `docs/index.html`. GitHub Pages serves `docs/`
  (it answers Range requests) at https://xdze2.github.io/versants/. Each republish adds the PMTiles
  (12 MB Neste, 41 MB Tarbes → Andorra) to the git history.
- **Testing in a browser:** headless `google-chrome --screenshot` fires before MapLibre's workers have
  drawn the vector tiles. `tools/cdp.py` waits, prints the console, can evaluate JS (`window.map`) and
  screenshots. One at a time: its debug port is fixed.

## Measurements (machine: 15 GB RAM, only about 2–4 GB free)

Tarbes → Andorra: 384 leaves, 6268 km² of catchment, 22.8 M DEM cells, mesh of 307k vertices and 557k
triangles.

| Stage | Time | Extra peak |
|---|---|---|
| DEM condition (whole bbox) | | **+1.9 GB**: now the largest upstream |
| extract_leaves (Garonne window) | 188 s for all leaves | +1.46 GB |
| layers load | | +0.6–0.7 GB |
| solve | 123 s, 60 iterations | +0.73 GB |
| vectors build + write | 73 s | +0.46 GB, 49 MB gpkg |
| raster fracture render at 50 m/px | | warp +0.7 GB, savefig +0.74 GB |

On the raster style render (Neste, full map), memory goes to `warp_raster`, the distance transforms, the
ray-march and savefig. The solve is not the problem.

## Known issues

- **Web:** the junction land is a fill per branch hue: the raster style's car-map tints and contours on
  it are not in the web map or the gpkg. The viewer needs the CDNs (MapLibre, pmtiles, glyphs) and the fonts differ
  from matplotlib's (Noto vs DejaVu), so label widths differ slightly from the placement's boxes.
- **Leaf relief:** leaf-on-leaf shadows longer than the halo are cut. The vector `shadows` are drawn
  under the leaves, so a leaf's drop shadow onto a neighbouring leaf is not shown (as before).

- **Neste bbox:** it clips the catchment on its east edge. One leaf touches the last grid column.
- **Same-name places:** two labels read "Cazaux-Debat" near Avajan / Ris. It may be a duplicate place in
  OSM; check.
- **Diagram:**
  - bridges are consistent (`schematic.node_together` + fallback, see below), but a river hugging a road
    falls back to its detailed line between its bridges, wiggly beside the clean road; the planned
    fix is shared edges with offsets;
  - river and road are generalised separately, which gives staggered steps;
  - octilinear has no per-junction direction conflict check;
  - `bundle()` is O(points × segments);
  - the 0.9 mm river offset is smaller than the road casing.
  - The planned fix is shared edges with line offsets, LOOM-style.
- **Labels:**
  - they ignore lines (roads, rivers);
  - there is no selection policy for which labels to drop at small scales: about a quarter are hidden
    on Tarbes → Andorra at A0.
- **Stable ids:** leaf and junction keys (`L<n>`, `J<row>_<col>`) depend on the bbox grid and on
  numbering. Leaf ids use outlet lon/lat, but river and corridor ids still use these keys.
- **Lint:** several pre-existing violations in `fracture.py`, `fan.py`, `pack.py` and `spread.py`. Lint new
  code with `ruff check --ignore E501 <files>`.

## Next steps (agreed direction)

1. ~~Leaf relief as a raster clipped to `leaves`~~: done, `leafrelief.py`.
2. ~~Web viewer~~: done, `web.py` + `poster web`.
3. **Print backend.** SVG/PDF from the gpkg plus the leaf raster, or QGIS.
4. **Labels.** Avoid lines; add a drop policy by rank; maybe leader lines.
5. **Diagram.** Rework as shared edges with line offsets.
6. **Scale to Hendaye → Collioure.**
   - Condition the DEM per river on windows aligned to a shared lattice: the whole-bbox conditioning
     would be about 6 GB.
   - Read layers by bbox from GeoParquet.
   - The solve, at about 900k vertices, probably fits (estimated 2–4 GB). Split it by region if not.

## Tools

- `tools/memprof.py` reports the peak RSS per wrapped function. It resets `VmHWM` through
  `/proc/self/clear_refs` and propagates nested peaks.
- Image checks: downscale or crop the PNGs with PIL. Set `Image.MAX_IMAGE_PIXELS=None` for the big ones.
- Generated outputs live in `build/` (gitignored); old experiments in `archive/` (gitignored).
