"""The solved fractured map: leaf tree, partition, mesh and deformed nodes.

A :class:`Sheet` is what every renderer reads: it loads ``tree.pkl`` and
``fracture.pkl`` (written by the fracture solve) and maps rest-frame
geometry (Lambert-93 km) to the deformed frame.
"""

from __future__ import annotations

import pickle
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import numpy as np

from .fracture import Mesh, Partition, map_lines, map_points
from .geo import to_km
from .leaves import LeafTree


@dataclass
class Sheet:
    tree: LeafTree
    part: Partition
    mesh: Mesh
    x: np.ndarray  # (N, 2) deformed node positions, km
    ties: list[dict] = field(default_factory=list)
    res: dict = field(default_factory=dict)  # the full solve result

    @classmethod
    def load(cls, out: Path) -> Sheet:
        with open(out / "tree.pkl", "rb") as f:
            tree = pickle.load(f)
        with open(out / "fracture.pkl", "rb") as f:
            st = pickle.load(f)
        return cls(tree, st["part"], st["mesh"], st["res"]["x"], st.get("ties", []), st["res"])

    def save(self, out: Path) -> None:
        with open(out / "fracture.pkl", "wb") as f:
            pickle.dump({"part": self.part, "mesh": self.mesh, "res": self.res, "ties": self.ties}, f)

    # ------------------------------------------------------------ regions

    @cached_property
    def is_leaf_reg(self) -> np.ndarray:
        return np.array([k != "corridor" for k in self.part.kinds])

    @cached_property
    def is_leaf_tri(self) -> np.ndarray:
        return self.is_leaf_reg[self.mesh.tri_region]

    def region_at(self, xy: np.ndarray) -> np.ndarray:
        """Region index of each rest point, -1 outside the grid or the map."""
        r, c = self.part.cell_of(xy)
        H, W = self.part.shape
        ok = (r >= 0) & (r < H) & (c >= 0) & (c < W)
        out = np.full(len(xy), -1)
        out[ok] = self.part.lab[r[ok], c[ok]]
        return out

    def in_leaf(self, xy: np.ndarray) -> np.ndarray:
        reg = self.region_at(xy)
        return (reg >= 0) & self.is_leaf_reg[np.maximum(reg, 0)]

    def not_leaf(self, xy: np.ndarray) -> np.ndarray:
        return ~self.in_leaf(xy)

    # ------------------------------------------------------------ mapping

    def lines(self, lines: list[np.ndarray], x: np.ndarray | None = None, **kw) -> list[np.ndarray]:
        """:func:`~.fracture.map_lines` through this sheet (``x`` defaults to the solve)."""
        return map_lines(lines, self.part, self.mesh, self.x if x is None else x, **kw)

    def points(self, xy: np.ndarray, x: np.ndarray | None = None, **kw) -> np.ndarray:
        return map_points(xy, self.part, self.mesh, self.x if x is None else x, **kw)

    def geoms_km(self, geoms) -> list[np.ndarray]:
        """WGS84 line geometries -> rest-frame km polylines, densified to a third of a cell."""
        out = []
        for g in geoms:
            g = to_km(g)
            for ln in getattr(g, "geoms", [g]):
                out.append(np.asarray(ln.segmentize(self.part.h / 3).coords))
        return out


def pts_km(gdf) -> np.ndarray:
    """WGS84 point GeoDataFrame -> (n, 2) rest-frame km."""
    return np.array([[to_km(g).x, to_km(g).y] for g in gdf.geometry]).reshape(-1, 2)
