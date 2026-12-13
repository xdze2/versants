"""Web frame, MapLibre style, range server, and the leaf relief grid and coverage."""

import http.client
import threading
from functools import partial
from http.server import ThreadingHTTPServer

import numpy as np
import shapely
from rasterio.transform import Affine

from valleespyr.poster import web
from valleespyr.poster.leafrelief import _coverage, grid
from valleespyr.poster.style import StyleParams, _Sun, sky_view
from valleespyr.poster.vectors import Frame


def test_frame_scale_and_tile_grid():
    assert abs(web.tile_res(0) * 256 - 2 * 20037508.342789244) < 1e-6
    assert abs(web.px_per_mm(14) / web.px_per_mm(13) - 2) < 1e-12
    assert web.lonlat(0, 0) == (0.0, 0.0)
    # the relief raster covers the page with whole tiles of its zoom
    fr = Frame(0, 0, 0.1, 586.0, 594.0)
    px_mm, W, H = grid(fr, 14)
    assert W % 256 == 0 and H % 256 == 0
    assert W * px_mm >= 586 > (W - 256) * px_mm
    assert abs(px_mm * web.M_PER_MM - web.tile_res(14)) < 1e-9


def _zoom_stops(expr):
    assert expr[:3] == ["interpolate", ["exponential", 2], ["zoom"]]
    return dict(zip(expr[3::2], expr[4::2], strict=True))


def test_print_sizes_scale_with_zoom():
    st = _zoom_stops(web._pt(web.MM))  # 1 mm
    assert abs(st[0] - web.px_per_mm(0)) < 1e-12 and abs(st[24] - web.px_per_mm(24)) < 1e-6
    capped = _zoom_stops(web._pt(["get", "size_pt"], cap=255))
    assert set(capped) == set(range(25)) and capped[20][0] == "min" and capped[20][2] == 255


def test_label_anchor_and_font():
    assert web._anchor("left", "baseline") == "bottom-left"
    assert web._anchor("center", "top") == "top"
    assert web._anchor("center", "center") == "center"
    assert web._anchor("right", "center") == "right"
    assert web._font("bold", "normal") == "Noto Sans Medium"
    assert web._font("normal", "italic") == "Noto Sans Italic"


def test_style_layers():
    meta = {"title": "t", "frame": {"width_mm": 500.0, "height_mm": 400.0},
            "params": {"grid_line_mm": 0.25, "outline_mm": 0.3}}
    st = web.style(meta, raster=True)
    ids = [ly["id"] for ly in st["layers"]]
    assert len(ids) == len(set(ids))
    assert ids.index("shadows") < ids.index("leaves") < ids.index("road-0") < ids.index("labels")
    assert ids.index("road-4") < ids.index("road-0-casing")  # minor roads under major ones
    assert st["sources"]["leaves"]["type"] == "raster"
    w, s, e, n = st["metadata"]["poster:bounds"]
    assert (w, s) == (0.0, 0.0) and e > n > 0
    assert web.style(meta, raster=False)["layers"][ids.index("leaves")]["type"] == "fill"


def test_range_server(tmp_path):
    (tmp_path / "f.bin").write_bytes(bytes(range(256)))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(web._RangeHandler, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        def get(rng=None):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])
            c.request("GET", "/f.bin", headers={"Range": rng} if rng else {})
            r = c.getresponse()
            return r.status, r.read(), r.getheader("Content-Range")

        assert get() == (200, bytes(range(256)), None)
        assert get("bytes=10-19") == (206, bytes(range(10, 20)), "bytes 10-19/256")
        assert get("bytes=250-") == (206, bytes(range(250, 256)), "bytes 250-255/256")
        assert get("bytes=-4") == (206, bytes(range(252, 256)), "bytes 252-255/256")
        assert get("bytes=300-")[0] == 416
    finally:
        srv.shutdown()


def test_coverage_is_area_fraction():
    # a 2 x 1 mm box on a 1 mm grid, its left edge half way through a pixel
    tr = Affine(1.0, 0, 0, 0, -1.0, 4.0)
    cov = _coverage([shapely.box(0.5, 1.0, 2.5, 2.0)], tr, (4, 4), ss=4)
    assert abs(cov.sum() - 2.0) < 1e-6
    assert np.allclose(cov[2, :3], [0.5, 1.0, 0.5])


def test_horizon_matches_gather():
    """The shifted-slice ray march equals the per-pixel gather it replaced."""
    rng = np.random.default_rng(0)
    Hf = ndimage_smooth(rng.normal(size=(40, 50)) * 300)
    for az in (315.0, 200.0, 75.0):
        sun = _Sun(StyleParams(az=az, alt=30.0), 10.0)
        new = sun.horizon(Hf, 0.2)
        cs, rs = sun.sx, -sun.sy
        k = 1.0 / max(abs(cs), abs(rs))
        cs, rs = cs * k, rs * k
        step = np.hypot(cs, rs) * sun.d_m
        old = np.full(Hf.shape, -np.inf)
        rr, cc = np.indices(Hf.shape)
        for i in range(1, int(200 / step) + 1):
            r2 = np.clip(np.round(rr + i * rs).astype(int), 0, Hf.shape[0] - 1)
            c2 = np.clip(np.round(cc + i * cs).astype(int), 0, Hf.shape[1] - 1)
            np.maximum(old, (Hf[r2, c2] - Hf) / (i * step), out=old)
        assert np.allclose(new, old)


def test_sky_view_valley_below_slope_below_flat():
    assert np.allclose(sky_view(np.zeros((60, 60)), 10.0, 1.0), 1.0)
    x = np.arange(-200, 200) * 10.0
    H = np.repeat((np.abs(x) * np.tan(np.radians(30)))[None, :], 120, axis=0)  # V valley, 30° sides
    s = sky_view(H, 10.0, 1.5)
    floor, slope = s[60, 200], s[60, 300]
    assert floor < slope < 1.0
    assert abs(slope - 1 + np.sin(np.radians(30)) / 2) < 0.08  # a 30° plane: half the sky cut by ~30°


def ndimage_smooth(a):
    from scipy import ndimage

    return ndimage.gaussian_filter(a, 2.0)


def test_publish_copies_maps_and_writes_index(tmp_path):
    from PIL import Image

    maps = []
    for key, title in (("a", "La Neste"), ("b", "Tarbes & Andorre")):
        out = tmp_path / "build" / key
        (out / "web").mkdir(parents=True)
        (out / "web" / "index.html").write_text("viewer")
        (out / "web" / "vector.pmtiles").write_bytes(b"x")
        Image.new("RGB", (2000, 1000), "white").save(out / f"{key}_vectors.png")
        maps.append({"key": key, "title": title, "out": out})
    docs = tmp_path / "docs"
    (docs / "a").mkdir(parents=True)
    (docs / "a" / "stale.txt").write_text("old")  # a republish replaces the map's folder
    web.publish(maps, docs, thumb_px=300)
    assert (docs / "a" / "vector.pmtiles").read_bytes() == b"x" and not (docs / "a" / "stale.txt").exists()
    assert Image.open(docs / "b" / "thumb.jpg").size == (300, 150)
    page = (docs / "index.html").read_text()
    assert 'href="a/"' in page and 'href="b/"' in page and "Tarbes &amp; Andorre" in page


def test_publish_link_serves_the_build(tmp_path):
    out = tmp_path / "build" / "a"
    (out / "web").mkdir(parents=True)
    (out / "web" / "index.html").write_text("viewer")
    site = tmp_path / "site"
    site.mkdir()
    m = {"key": "a", "title": "A", "out": out}
    web.publish([m], site, link=True)
    assert (site / "a").is_symlink() and (site / "a" / "index.html").read_text() == "viewer"
    (out / "web" / "index.html").write_text("rebuilt")  # a rebuild shows without republishing
    assert (site / "a" / "index.html").read_text() == "rebuilt"
    web.publish([m], site, link=True)  # again: the link is replaced, the build left alone
    assert (out / "web" / "index.html").is_file()
