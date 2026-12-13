"""The IGN stream fetcher, offline: WFS paging, error reports, and the CLI's default extent."""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from valleespyr.sources import ign

EXCEPTION = b"""<?xml version="1.0"?>
<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1" version="2.0.0">
  <ows:Exception exceptionCode="InvalidParameterValue" locator="TYPENAMES">
    <ows:ExceptionText>Unknown type name</ows:ExceptionText>
  </ows:Exception>
</ows:ExceptionReport>
"""


class FakeResp:
    def __init__(self, content: bytes = b"{}", json_obj=None):
        self.content, self.text, self._json = content, content.decode(), json_obj
        self.headers = {"Content-Type": "application/json"}

    def raise_for_status(self):
        pass

    def json(self):
        return self._json


class FakeSession:
    """Serves ``n`` point features, ``COUNT`` at a time from ``STARTINDEX``."""

    def __init__(self, n: int):
        self.n, self.calls = n, []

    def get(self, url, params, timeout):
        self.calls.append(params)
        lo = params["STARTINDEX"]
        hi = min(lo + params["COUNT"], self.n)
        feats = [{"type": "Feature", "properties": {"i": i}, "geometry": {"type": "Point", "coordinates": [0, 42]}}
                 for i in range(lo, hi)]
        return FakeResp(json_obj={"features": feats})


def test_iter_features_pages_until_a_short_page():
    s = FakeSession(25)
    feats = list(ign.iter_features((0, 42, 1, 43), page_size=10, session=s))
    assert [f["properties"]["i"] for f in feats] == list(range(25))
    assert [c["STARTINDEX"] for c in s.calls] == [0, 10, 20]
    assert s.calls[0]["BBOX"] == "0,42,1,43,EPSG:4326"


def test_exception_report_raises():
    class S:
        def get(self, *a, **k):
            return FakeResp(EXCEPTION)

    with pytest.raises(ign.WFSError, match="InvalidParameterValue"):
        list(ign.iter_features((0, 42, 1, 43), session=S()))


def test_fetch_streams_writes_parquet(tmp_path):
    gpd = pytest.importorskip("geopandas")
    out = tmp_path / "streams.parquet"
    assert ign.fetch_streams((0, 42, 1, 43), out, session=FakeSession(3)) == 3
    assert len(gpd.read_parquet(out)) == 3


def test_cli_default_bbox_is_the_union_of_the_maps(monkeypatch):
    from valleespyr.cli import cli

    seen = {}
    monkeypatch.setattr(ign, "fetch_streams", lambda box, **k: seen.setdefault("box", box) and 0)
    r = CliRunner().invoke(cli, ["fetch-streams"])
    assert r.exit_code == 0, r.output
    w, s, e, n = seen["box"]
    assert w <= 0.05 and e >= 2.10 and s <= 42.50 and n >= 43.32  # covers neste and tarbes_andorre
