"""Load ``config/study_area.yaml``: the defaults of the ``valleespyr wfs`` commands.

The study area bounds the IGN data pull (``valleespyr wfs dump``) and names the
WFS endpoint and layers. This module only parses it into plain values.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path("config/study_area.yaml")


@dataclass(frozen=True)
class StudyArea:
    """Parsed ``study_area.yaml``: dump extent, CRS, WFS sources."""

    name: str
    bbox_wgs84: tuple[float, float, float, float]
    crs: str
    wfs_endpoint: str
    troncon_layer: str
    watershed_layer: str

    @property
    def bbox_str(self) -> str:
        """The bbox formatted as the CLI's ``minx,miny,maxx,maxy`` string."""
        return ",".join(str(c) for c in self.bbox_wgs84)


def load_study_area(path: str | Path = DEFAULT_CONFIG_PATH) -> StudyArea:
    """Parse a ``study_area.yaml`` file into a :class:`StudyArea`."""
    path = Path(path)
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return _from_dict(data, path)


def load_study_area_if_present(path: str | Path = DEFAULT_CONFIG_PATH) -> StudyArea | None:
    """Like :func:`load_study_area`, but ``None`` if ``path`` doesn't exist.

    Used to pick CLI option defaults: fall back to the built-in constants
    when there's no study area config (e.g. outside this project's repo)
    rather than failing every command.
    """
    path = Path(path)
    if not path.is_file():
        return None
    return load_study_area(path)


def _from_dict(data: dict[str, Any], path: Path) -> StudyArea:
    bbox = data["bbox_wgs84"]
    if len(bbox) != 4:
        raise ValueError(f"{path}: bbox_wgs84 must have exactly 4 values, got {bbox!r}")
    sources = data.get("sources", {})
    return StudyArea(
        name=data["name"],
        bbox_wgs84=tuple(float(c) for c in bbox),  # type: ignore[arg-type]
        crs=data["crs"],
        wfs_endpoint=sources["wfs_endpoint"],
        troncon_layer=sources["troncon_layer"],
        watershed_layer=sources["watershed_layer"],
    )
