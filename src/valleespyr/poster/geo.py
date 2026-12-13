"""Projection helper: lon/lat geometries to Lambert-93 kilometres, the working frame of the pipeline."""

from __future__ import annotations

import numpy as np
import shapely
from pyproj import Transformer

_TO_L93 = Transformer.from_crs(4326, 2154, always_xy=True)


def to_km(geom_4326):
    """WGS84 geometry -> Lambert-93 kilometres."""
    return shapely.transform(geom_4326, lambda xy: np.column_stack(_TO_L93.transform(xy[:, 0], xy[:, 1])) / 1000)
