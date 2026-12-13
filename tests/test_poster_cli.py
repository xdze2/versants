"""Poster map config and the CLI's style overrides."""

import pytest
from click.testing import CliRunner

from valleespyr.poster.cli import _sets, poster
from valleespyr.poster.maps import load_maps
from valleespyr.poster.pipeline import style_params


def test_maps_config():
    maps = load_maps()
    assert {"neste", "tarbes_andorre"} <= set(maps)
    n = maps["neste"]
    assert n["bbox"] == (0.05, 42.62, 0.65, 43.15) and isinstance(n["outlet"], tuple)
    assert n["out"].parts[-2:] == ("posters", "neste")
    assert n["patches"].name == "neste.yaml" and n["patches"].exists()
    assert set(maps["tarbes_andorre"]["outlets"]) == {"Adour", "Garonne", "Ariège"}


def test_style_overrides():
    p = style_params(_sets(("az=200", "minor=true", "schema=bundle")), base={"lift": 90.0})
    assert p.az == 200.0 and p.minor is True and p.schema == "bundle" and p.lift == 90.0
    with pytest.raises(KeyError):
        style_params({"nope": "1"})


def test_cli_help_and_unknown_map():
    r = CliRunner().invoke(poster, ["--help"])
    assert r.exit_code == 0 and "relief" in r.output
    r = CliRunner().invoke(poster, ["web", "nowhere"])
    assert r.exit_code != 0 and "no poster map" in r.output
