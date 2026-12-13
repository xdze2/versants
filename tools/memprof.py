"""Peak RSS per stage: wrap functions, reset VmHWM before each, report peak - start.

    uv run python tools/memprof.py poster fracture <map>       # any `valleespyr` command
    uv run python tools/memprof.py path/to/script.py [args]   # or a script

Add targets to the list below to profile other functions (e.g. vectors.build)."""
import functools, importlib, runpy, sys

def rss(field):
    for ln in open("/proc/self/status"):
        if ln.startswith(field):
            return int(ln.split()[1]) / 1024  # MB

def reset_peak():
    with open("/proc/self/clear_refs", "w") as f:
        f.write("5")

depth = [0]
stack = []  # running peak of each open stage
def wrap(mod, name, label):
    obj = importlib.import_module(mod)
    *path, attr = name.split(".")
    for p in path:
        obj = getattr(obj, p)
    fn = getattr(obj, attr)
    @functools.wraps(fn)
    def w(*a, **k):
        if stack:
            stack[-1] = max(stack[-1], rss("VmHWM"))
        reset_peak()
        start = rss("VmRSS")
        stack.append(start)
        depth[0] += 1
        try:
            return fn(*a, **k)
        finally:
            depth[0] -= 1
            peak = max(stack.pop(), rss("VmHWM"))
            if stack:
                stack[-1] = max(stack[-1], peak)
            reset_peak()
            print(f"  {'  ' * depth[0]}{label:28s} start {start:6.0f} MB  peak {peak:6.0f} MB  (+{peak - start:5.0f})", flush=True)
    setattr(obj, attr, w)
    return w

import valleespyr.poster.fracture as fr, valleespyr.poster.style as st, valleespyr.poster.layers as ly, valleespyr.poster.leaves as lv, valleespyr.hydro.dem as hd
targets = [
    ("valleespyr.poster.layers", "Layers.load", "layers load"),
    ("valleespyr.hydro.dem", "condition", "DEM condition"),
    ("valleespyr.poster.leaves", "extract_leaves", "EXTRACT LEAVES"),
    ("valleespyr.poster.leaves", "leaf_contours", "leaf contours"),
    ("valleespyr.poster.leaves", "name_leaves", "name leaves"),
    ("valleespyr.poster.fracture", "build_partition", "partition"),
    ("valleespyr.poster.fracture", "find_pins", "pins"),
    ("valleespyr.poster.fracture", "build_mesh", "mesh"),
    ("valleespyr.poster.fracture", "solve", "SOLVE"),
    ("valleespyr.poster.maplayers", "relief", "dem relief"),
    ("valleespyr.poster.maplayers", "landcover", "landcover"),
    ("valleespyr.poster.maplayers", "hiking_texture", "hiking texture"),
    ("valleespyr.poster.style", "source_texture", "source texture"),
    ("valleespyr.render.hillshade", "shaded_relief", "shaded_relief"),
    ("valleespyr.render.hillshade", "compose_relief", "compose_relief"),
    ("rasterio.warp", "reproject", "reproject"),
    ("scipy.ndimage", "distance_transform_edt", "distance transform"),
    ("valleespyr.poster.fracture", "warp_raster", "warp raster"),
    ("valleespyr.poster.style", "_Sun.horizon", "shadow ray-march"),
    ("valleespyr.poster.style", "render_raster", "RENDER RASTER (total)"),
    ("valleespyr.poster.style", "draw_overlays", "overlays (vectors)"),
    ("matplotlib.figure", "Figure.savefig", "savefig"),
    ("valleespyr.poster.vectors", "build", "VECTORS BUILD"),
    ("valleespyr.poster.leafrelief", "render_block", "relief block"),
    ("valleespyr.poster.web", "vector_tiles", "vector tiles"),
    ("valleespyr.poster.web", "raster_tiles", "raster tiles"),
]
for m, n, l in targets:
    w = wrap(m, n, l)
    # re-bind names already imported into other modules
    for mod in (fr, st, ly, lv, hd):
        if hasattr(mod, n) and "." not in n:
            setattr(mod, n, w)
import valleespyr.poster.maplayers as ml
for n in ("relief", "landcover"):
    setattr(st, n, getattr(ml, n))
if sys.argv[1].endswith(".py"):
    script = sys.argv[1]
    sys.argv = sys.argv[1:]
    runpy.run_path(script, run_name="__main__")
else:  # a valleespyr command line
    from valleespyr.cli import cli
    try:
        cli.main(args=sys.argv[1:], prog_name="valleespyr", standalone_mode=False)
    except SystemExit:
        pass
print(f"process peak since last reset, final RSS {rss('VmRSS'):.0f} MB")
