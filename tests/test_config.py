"""Tests for parsing config/study_area.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest

from valleespyr.config import load_study_area, load_study_area_if_present

_YAML = """
name: test-area
bbox_wgs84: [-1.5, 42.0, 3.5, 43.5]
crs: EPSG:2154
sources:
  wfs_endpoint: https://example.org/wfs
  troncon_layer: BDTOPO_V3:troncon_hydrographique
  watershed_layer: BDTOPO_V3:bassin_versant_topographique
"""


def _write(tmp_path: Path, text: str = _YAML) -> Path:
    path = tmp_path / "study_area.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_study_area_parses_fields(tmp_path: Path) -> None:
    area = load_study_area(_write(tmp_path))

    assert area.name == "test-area"
    assert area.bbox_wgs84 == (-1.5, 42.0, 3.5, 43.5)
    assert area.crs == "EPSG:2154"
    assert area.wfs_endpoint == "https://example.org/wfs"
    assert area.troncon_layer == "BDTOPO_V3:troncon_hydrographique"
    assert area.watershed_layer == "BDTOPO_V3:bassin_versant_topographique"
    assert area.bbox_str == "-1.5,42.0,3.5,43.5"


def test_load_study_area_rejects_bad_bbox(tmp_path: Path) -> None:
    bad = _YAML.replace("[-1.5, 42.0, 3.5, 43.5]", "[-1.5, 42.0, 3.5]")
    with pytest.raises(ValueError, match="4 values"):
        load_study_area(_write(tmp_path, bad))


def test_missing_config_is_none(tmp_path: Path) -> None:
    assert load_study_area_if_present(tmp_path / "nope.yaml") is None


def test_the_real_project_config_loads() -> None:
    """config/study_area.yaml itself should always parse."""
    path = Path(__file__).resolve().parent.parent / "config" / "study_area.yaml"
    area = load_study_area(path)
    assert area.crs == "EPSG:2154"
