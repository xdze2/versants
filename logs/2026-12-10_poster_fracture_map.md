# 2026-12-10 — Fractured map: the catchment as an elastic sheet

Same goal as [the leaf tree](2026-12-10_poster_leaf_tree.md) (a river poster
that shows the topology of the valleys and how you get into them), taken the
other way round. The leaves are not cut out and then re-linked by drawn
connections. The whole map stays one continuous 2D material that is
**cracked along the ridges** and deformed. It still reads as a map, so a
normal map style can be draped on it.

Code: [`src/valleespyr/poster/fracture.py`](../src/valleespyr/poster/fracture.py)
(partition, mesh, solve, warp),
[`src/valleespyr/poster/maplayers.py`](../src/valleespyr/poster/maplayers.py)
(land cover, OSM features, textures). Driver:

```sh
uv run python scratchpad/poster_neste/run_fracture.py [neste|garonne] [gap_km=0.8] [tie_k=5] [--rest] [--docs]
```

It reads `tree.pkl` from `run_leaves.py`. The Neste also needs the IGN
streams in `data/raw/troncon_hydrographique_pyrenees.parquet`. `--docs`
writes the JPEG below (quality 85). On the Neste, the solve takes about
20 s and the whole run about 1 min.

![neste fractured map](../docs/images/neste_fracture_map.jpg)

## 1. Partition and fractures

- The leaves and corridors of `tree.pkl` are rasterised on a **150 m
  Lambert-93 grid**: 48 k cells and 96 k triangles for the Neste. Corridors
  are the land in no leaf, split by tree edge (valley floors and faces,
  the *junction land*).
- Every region boundary is a drainage divide, except at tree nodes (leaf
  outlets, junctions), where water crosses it. Mesh nodes on a divide are
  **duplicated**: one copy per side, grouped by union-find around each grid
  node. Divides stay **welded** within 450 m of a tree node. Where a crack
  meets a weld, the node stays shared (the crack tip), so cracks open as
  wedges.
- **Corridor–corridor boundaries never crack**: the junction land is one
  piece. Cracking them too riddled the valley floors with small holes.

## 2. Cols as springs

- Crossings: a departmental road or an easy path (T1–T2, or ungraded) that
  goes from one side of a divide to the other where, **walking at most
  1 km along the network** from the crossing, you get **≥ 350 m from the
  divide on both sides**. A crest trail that weaves along the divide does
  not count, except where trails go down both sides close together (a col).
  The test walks the network, not one OSM way, because at a col the trail
  is usually split into several ways at a junction. The catchment edge is
  not a divide, and all corridors count as one side. Crossings of one region
  pair are clustered within 800 m into one pin. On the Neste there are 21
  road pins and 133 path pins, held by 151 springs.
- A crossing does not weld the crack. Its crack node pair gets a
  **zero-length spring** of stiffness `tie_k` (the crack springs, with a
  0.8 km target, are 3). It is drawn as a segment between the col's two
  copies. With `tie_k`=5, the springs stretch 0.39 km at the median and
  0.91 km at most. With `tie_k`=300 they are effectively welded again.
- A single spring only pulls one node pair, so the crack around a col still
  opens almost fully. Spreading it over nearby nodes would pinch the crack
  visibly.

## 3. Elastic solve

- Local/global iterations, 60 of them, with a sparse LU factorisation done
  once.
  - **Leaves**: as-rigid-as-possible, 30× stiffer.
  - **Corridors**: as-similar-as-possible, scale clamped to [1, 3].
  - **Cracks**: springs pushing the two faces of every crack `gap_km`
    apart, along the local normal.
- The global rotation and translation are removed at the end
  (area-weighted Procrustes), so north stays up.
- Neste: leaf stretch ≤ 1.01 (p95). The corridors stretch 1.19 at the
  median and 1.54 at p95. 6 of 96 k triangles fold over.

## 4. Rendering: two map styles

The mesh is warped once with a 6-channel texture. A pixel takes the hiking
colours when its triangle belongs to a leaf, and the car-map colours
otherwise.

- **Junction land = car map**: flat cream background. Built-up areas are pink
  and forest light green, from ESA WorldCover 2021 (10 m, public COG,
  cropped and cached in `data/raw/worldcover/`). All OSM drivable roads,
  by class:

  | Class | Colour |
  |---|---|
  | motorway / trunk | dark red |
  | primary | red |
  | secondary | orange |
  | tertiary | yellow |
  | minor | white |

  Towns, villages and hamlets come from OSM `place` nodes.
- **Leaves = hiking map**: WorldCover vegetation (forest, heath, pasture,
  rock with a stipple, snow, lakes) shaded by relief, with contours every
  100 m and 500 m burned into the texture. Every IGN stream is drawn.
  Paths are clipped to the leaves: tracks brown, T1–T2 dashed red, T3+
  dotted black. Each leaf shows its 3 highest named summits, plus huts and
  lake names.
- **France–Spain border**: a wide translucent violet band. It lies on the
  catchment edge, so its points are snapped to the nearest map cell within
  1 km and move with the leaf they follow.

![detail: Aure and Louron](img/08_neste_fracture_detail.jpg)

## Compared with the spread map

The pieces are no longer placed by a force layout. The elastic solve places
them, and every line in the junction land stays continuous without any
warp-and-push-back tricks. The poster reads as a real map with the ridges
opened. This is also the direction to pursue over the catalogue's
valley-by-valley navigation.

## Open issues / next

- **Whole Pyrenees**: grow from one river to the range. This needs:
  - the leaf extraction on a range-wide DEM;
  - WorldCover crops spanning several 3° tiles (not supported yet);
  - an Overpass cache by tile;
  - the mesh and solve at about 50× the size. The current direct LU will
    not scale; it needs multigrid or a coarser mesh in the junction land.
- Overpass was down during this work. The Neste uses the local IGN streams,
  but the Garonne (OSM names and streams) has not been rerun.
- Label clutter (dense villages, summits) needs placement with collision
  avoidance.
- Crack edges show the 150 m staircase. Fix by smoothing the boundary nodes
  or using a finer grid.
- Contours are pixel-traced on the 25 m texture. Vector contours would be
  sharper.
- ~~A few minor-road stubs still zigzag along crack edges.~~ Fixed: lines
  were split only where a jump exceeded 0.6 km, and 58% of crack node pairs
  open less than that. `fracture.map_lines` now splits wherever two
  consecutive points sit in cells that are not bonded.
