"""Vector layers of a poster map, loaded once per map (all WGS84, cached sources).

* roads (OSM, every drivable class), paths and the national border
  (:func:`~.access.fetch_access`), streams (IGN, OSM or IGN + OSM where IGN
  has none, see :func:`load_streams`), places / huts / lakes
  (:func:`~.maplayers.fetch_features`) and peaks.
* the main rivers of the leaf tree (its edge paths), in rest-frame km.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer

from .access import fetch_access, fetch_peaks
from .leaves import LeafTree, fetch_roads, fetch_waterways
from .maplayers import fetch_features

logger = logging.getLogger(__name__)

IGN_STREAMS = Path("data/raw/troncon_hydrographique_pyrenees.parquet")

# road class: lower = more important
ROAD_CLASS = {"motorway": 0, "trunk": 0, "motorway_link": 0, "trunk_link": 0, "primary": 1, "primary_link": 1,
              "secondary": 2, "secondary_link": 2, "tertiary": 3, "tertiary_link": 3}
N_ROAD_CLASSES = 5  # 4: every other drivable road


def road_class(roads: gpd.GeoDataFrame) -> np.ndarray:
    return roads["highway"].map(lambda h: ROAD_CLASS.get(h, 4)).values


def load_streams(bbox, names: str) -> gpd.GeoDataFrame:
    """Streams in ``bbox`` (WGS84), column ``src`` the source id (``w<id>``
    an OSM way, ``ign:<cleabs>`` an IGN tronçon). ``names``: ``ign`` every IGN tronçon (local
    file, France west of 0.676°E), ``osm`` OSM waterways, ``mixed`` IGN plus
    the OSM streams that mostly run where IGN has none."""
    if names not in ("ign", "mixed"):
        try:
            return fetch_waterways(bbox).rename(columns={"osm": "src"})
        except RuntimeError as exc:
            logger.warning("no streams: %s", exc)
            return gpd.GeoDataFrame(geometry=[], crs=4326)
    streams = gpd.read_parquet(IGN_STREAMS).cx[bbox[0] : bbox[2], bbox[1] : bbox[3]].to_crs(4326)
    streams["src"] = "ign:" + streams["cleabs"]
    if names == "mixed":
        osm = fetch_waterways(bbox).to_crs(2154)
        ign_tree = shapely.STRtree(streams.to_crs(2154).geometry.values)
        pts = shapely.segmentize(osm.geometry.values, 100.0)
        coords, idx = shapely.get_coordinates(pts, return_index=True)
        near = np.zeros(len(coords), bool)
        near[np.unique(ign_tree.query(shapely.points(coords), predicate="dwithin", distance=150.0)[0])] = True
        share = np.bincount(idx, weights=near, minlength=len(osm)) / np.bincount(idx, minlength=len(osm))
        extra = osm[share < 0.5].to_crs(4326)
        logger.info("streams: %d IGN + %d OSM", len(streams), len(extra))
        extra = extra.rename(columns={"osm": "src"})
        streams = pd.concat([streams[["src", "geometry"]], extra[["src", "geometry"]]], ignore_index=True)
    return streams


@dataclass
class Layers:
    roads: gpd.GeoDataFrame  # every drivable road, column ``highway``
    paths: gpd.GeoDataFrame  # columns ``highway``, ``sac``
    border: gpd.GeoDataFrame
    streams: gpd.GeoDataFrame
    places: gpd.GeoDataFrame  # columns ``kind`` (town | village | hamlet), ``name``
    huts: gpd.GeoDataFrame
    lakes: gpd.GeoDataFrame
    peaks: gpd.GeoDataFrame  # columns ``name``, ``ele``

    @classmethod
    def load(cls, m: dict) -> Layers:
        """Every layer of map entry ``m`` (see :mod:`.maps`)."""
        bbox = m["bbox"]
        access = fetch_access(bbox)
        feats = fetch_features(bbox)
        return cls(roads=fetch_roads(bbox), paths=access["paths"], border=access["border"],
                   streams=load_streams(bbox, m["names"]), places=feats["places"], huts=feats["huts"],
                   lakes=feats["lakes"], peaks=fetch_peaks(bbox))

    def clip(self, lonlat_box, bbox) -> Layers:
        """Roads, paths, streams, places and peaks cut to the features touching
        ``lonlat_box`` (its west and south edges no farther out than ``bbox``)."""
        def cut(gdf):
            return gdf.cx[max(lonlat_box[0], bbox[0]) : lonlat_box[2], max(lonlat_box[1], bbox[1]) : lonlat_box[3]]

        return replace(self, roads=cut(self.roads), paths=cut(self.paths), streams=cut(self.streams),
                       places=cut(self.places), peaks=cut(self.peaks))

    def path_sets(self) -> dict[str, gpd.GeoSeries]:
        """Paths by kind: ``track``, ``easy`` (T1-T2), ``hard`` (T3+)."""
        P = self.paths
        foot = P["highway"] != "track"
        return {"track": P[~foot].geometry, "easy": P[foot & (P["sac"] <= 2)].geometry,
                "hard": P[foot & (P["sac"] >= 3)].geometry}


_TO_L93 = Transformer.from_crs(4326, 2154, always_xy=True)


def rivers_km(tree: LeafTree, seg_km: float) -> list[np.ndarray]:
    """The leaf tree's edge paths (the main rivers) in rest-frame km, densified."""
    out = []
    for pts in tree.paths.values():
        xx, yy = _TO_L93.transform(*np.asarray(pts).T)
        out.append(np.asarray(shapely.LineString(np.column_stack([xx, yy]) / 1000).segmentize(seg_km).coords))
    return out
