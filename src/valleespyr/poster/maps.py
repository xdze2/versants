"""Poster maps, read from ``config/posters/maps.yaml``: one entry per sheet.

Each entry becomes a dict with its config keys (``bbox`` and outlets as
tuples) plus ``key``, ``out`` (``build/posters/<key>/``, where every stage
writes) and ``patches`` (``config/posters/patches/<key>.yaml``, the hand label
patches). Paths are relative to the repository root: the CLI runs from there
(it also reads ``data/raw``).
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

CONFIG = Path("config/posters")
BUILD = Path(os.environ.get("VALLEESPYR_BUILD", "build")) / "posters"


def _entry(key: str, m: dict) -> dict:
    m = dict(m)
    m["key"] = key
    m["bbox"] = tuple(m["bbox"])
    if "outlet" in m:
        m["outlet"] = tuple(m["outlet"])
    if "outlets" in m:
        m["outlets"] = {k: tuple(v) for k, v in m["outlets"].items()}
    if "page_mm" in m:
        m["page_mm"] = tuple(m["page_mm"])
    m["out"] = BUILD / key
    m["patches"] = CONFIG / "patches" / f"{key}.yaml"
    return m


def load_maps(path: Path = CONFIG / "maps.yaml") -> dict[str, dict]:
    return {k: _entry(k, v) for k, v in (yaml.safe_load(path.read_text()) or {}).items()}


def get_map(key: str, path: Path = CONFIG / "maps.yaml") -> dict:
    maps = load_maps(path)
    if key not in maps:
        raise KeyError(f"no poster map {key!r} in {path} (have: {', '.join(maps)})")
    m = maps[key]
    m["out"].mkdir(parents=True, exist_ok=True)
    return m
