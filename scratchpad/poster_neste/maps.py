"""Poster prototypes: one entry per map (see run_leaves.py, run_spread.py)."""

from pathlib import Path

HERE = Path(__file__).parent

MAPS = {
    "neste": {
        "title": "La Neste",
        "bbox": (0.05, 42.62, 0.65, 43.15),
        "outlet": (0.56590643, 43.07517088),  # Neste -> Garonne, Montréjeau
        "root_label": "→ la Garonne · Montréjeau",
        "names": "ign",
        "out": HERE,
        "page_mm": (841, 594),
    },
    "garonne": {
        "title": "La Garonne à Montréjeau",
        "bbox": (0.05, 42.60, 1.05, 43.15),
        "outlet": (0.5895, 43.0780),  # just below the Neste confluence
        "root_label": "→ Saint-Gaudens · Toulouse",
        "names": "osm",  # IGN tronçons stop at 0.676°E: no Aran, no upper Garonne
        "out": HERE.parent / "poster_garonne",
        "page_mm": (1189, 841),
    },
}
