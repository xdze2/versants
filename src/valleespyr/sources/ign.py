"""IGN BD TOPO stream segments (``troncon_hydrographique``) from the Géoplateforme WFS.

The posters read them for the leaf names and the streams layer, filtered by each map's lon/lat box,
from one GeoParquet file in EPSG:4326: :data:`STREAMS`, written by ``valleespyr fetch-streams``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import requests

WFS = "https://data.geopf.fr/wfs/ows"
LAYER = "BDTOPO_V3:troncon_hydrographique"
STREAMS = Path("data/raw/troncon_hydrographique_pyrenees.parquet")

Bbox = tuple[float, float, float, float]
_OWS = {"ows": "http://www.opengis.net/ows/1.1"}


class WFSError(RuntimeError):
    """The WFS answered with an OGC ExceptionReport or something that is not GeoJSON."""


def iter_features(bbox: Bbox, *, layer: str = LAYER, page_size: int = 1000,
                  session: requests.Session | None = None, timeout: float = 60.0) -> Iterator[dict[str, Any]]:
    """Every GeoJSON feature of ``layer`` in the lon/lat ``bbox``, paged with STARTINDEX/COUNT."""
    session = session or requests.Session()
    start = 0
    while True:
        resp = session.get(WFS, timeout=timeout, params={
            "SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature", "TYPENAMES": layer,
            "SRSNAME": "EPSG:4326", "OUTPUTFORMAT": "application/json",
            "BBOX": ",".join(str(c) for c in (*bbox, "EPSG:4326")), "COUNT": page_size, "STARTINDEX": start})
        resp.raise_for_status()
        if b"ExceptionReport" in resp.content[:2000]:  # OGC servers answer 200 on logical errors
            raise WFSError(_exception_text(resp.content))
        try:
            feats = resp.json().get("features", [])
        except ValueError as exc:
            raise WFSError(f"expected GeoJSON, got {resp.headers.get('Content-Type')}: {resp.text[:500]}") from exc
        yield from feats
        if len(feats) < page_size:
            return
        start += page_size


def fetch_streams(bbox: Bbox, out: Path = STREAMS, *, progress: Callable[[int], None] | None = None,
                  **kwargs: Any) -> int:
    """Download the stream segments in ``bbox`` to the GeoParquet ``out``; returns the feature count."""
    import geopandas as gpd

    feats = []
    for f in iter_features(bbox, **kwargs):
        feats.append(f)
        if progress and len(feats) % 5000 == 0:
            progress(len(feats))
    if not feats:
        raise WFSError(f"no {LAYER} feature in {bbox}")
    out.parent.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame.from_features(feats, crs=4326).to_parquet(out)
    return len(feats)


def _exception_text(content: bytes) -> str:
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return content.decode("utf-8", "replace")[:500]
    exc = root.find(".//ows:Exception", _OWS)
    code = exc.get("exceptionCode", "") if exc is not None else ""
    texts = [(e.text or "").strip() for e in root.iterfind(".//ows:ExceptionText", _OWS)]
    return f"WFS exception [{code}]: " + " | ".join(t for t in texts if t)
