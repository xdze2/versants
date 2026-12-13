"""Poster maps: one entry per sheet. Paths are relative to the repository root
(the scripts run from there: they also read ``data/raw``)."""

from pathlib import Path

_SCRATCH = Path("scratchpad")

MAPS = {
    "neste": {
        "title": "La Neste",
        "bbox": (0.05, 42.62, 0.65, 43.15),
        "outlet": (0.56590643, 43.07517088),  # Neste -> Garonne, Montréjeau
        "root_label": "→ la Garonne · Montréjeau",
        "names": "ign",
        "out": _SCRATCH / "poster_neste",
        "page_mm": (841, 594),
    },
    "garonne": {
        "title": "La Garonne à Montréjeau",
        "bbox": (0.05, 42.60, 1.05, 43.15),
        "outlet": (0.5895, 43.0780),  # just below the Neste confluence
        "root_label": "→ Saint-Gaudens · Toulouse",
        "names": "osm",  # IGN tronçons stop at 0.676°E: no Aran, no upper Garonne
        "out": _SCRATCH / "poster_garonne",
        "page_mm": (1189, 841),
    },
    # several rivers side by side: one tree each, merged (leaves.merge_trees)
    "centre": {
        "title": "Gave de Pau · Adour · Neste · Garonne",
        "bbox": (-0.40, 42.62, 1.05, 43.27),
        "outlets": {  # main-channel cells checked on the conditioned DEM
            "Gave de Pau": (-0.0626, 43.0982),  # Lourdes
            "Adour": (0.0835, 43.2460),  # Tarbes
            "Garonne": (0.5924, 43.0788),  # Montréjeau, below the Neste
        },
        "names": "mixed",  # OSM names everywhere, IGN where it covers (France, west of 0.676°E)
        "out": _SCRATCH / "poster_centre",
        "cell_km": 0.15,
        "px_km": 0.035,  # coarser texture: the sheet is 4x the Neste
    },
}
