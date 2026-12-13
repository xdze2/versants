"""Command-line entry point: ``valleespyr poster …`` and ``valleespyr fetch-streams``."""

from __future__ import annotations

import click

from .poster.cli import poster


@click.group()
@click.version_option(package_name="valleespyr")
def cli() -> None:
    """valleespyr — fractured-map posters of Pyrenean rivers."""


cli.add_command(poster)


@cli.command("fetch-streams")
@click.option("--bbox", default=None, metavar="W,S,E,N",
              help="Lon/lat box. Default: the union of every map's bbox in config/posters/maps.yaml.")
def fetch_streams_cmd(bbox: str | None) -> None:
    """Download the IGN BD TOPO stream segments the posters read (data/raw/, GeoParquet)."""
    from .poster.maps import load_maps
    from .sources.ign import STREAMS, WFSError, fetch_streams

    if bbox:
        try:
            box = tuple(float(v) for v in bbox.split(","))
        except ValueError as e:
            raise click.BadParameter("expected 4 comma-separated numbers", param_hint="--bbox") from e
        if len(box) != 4:
            raise click.BadParameter("expected W,S,E,N", param_hint="--bbox")
    else:
        bbs = [m["bbox"] for m in load_maps().values()]
        box = (min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs))
    click.echo(f"fetching IGN streams in {box}", err=True)
    try:
        n = fetch_streams(box, progress=lambda k: click.echo(f"  {k} features", err=True))
    except (WFSError, OSError) as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"wrote {n} features to {STREAMS}", err=True)
