"""Command-line entry point for valleespyr."""

from __future__ import annotations

import sys

import click

from .config import DEFAULT_CONFIG_PATH, load_study_area_if_present
from .dump import dump_layer
from .sources.wfs import GEOPLATEFORME_WFS, LAYER_BASSIN_VERSANT, WFSClient, WFSError

BBOX_HELP = "Bounding box as 'minx,miny,maxx,maxy' (lon/lat WGS84 unless --bbox-crs given)."

# config/study_area.yaml, if present in the current directory, supplies the
# defaults below (WFS endpoint, dump bbox/layers) — falling back to the
# built-in constants when there's no study area config (e.g. running outside
# this project's repo). Read once at import time: these are option
# *defaults*, always overridable by an explicit flag.
_STUDY_AREA = load_study_area_if_present(DEFAULT_CONFIG_PATH)


def _parse_bbox(value: str) -> tuple[float, float, float, float]:
    try:
        parts = tuple(float(x) for x in value.split(","))
    except ValueError as exc:
        raise click.BadParameter("expected 4 comma-separated numbers") from exc
    if len(parts) != 4:
        raise click.BadParameter("expected exactly 4 values: minx,miny,maxx,maxy")
    return parts  # type: ignore[return-value]


@click.group()
@click.version_option(package_name="valleespyr")
@click.option(
    "--wfs-endpoint",
    default=_STUDY_AREA.wfs_endpoint if _STUDY_AREA else GEOPLATEFORME_WFS,
    show_default=True,
    envvar="VALLEESPYR_WFS_ENDPOINT",
    help="WFS 2.0 base URL (defaults from config/study_area.yaml if present, "
    "else IGN Géoplateforme; Sandre also works).",
)
@click.option("--timeout", default=60.0, show_default=True, help="HTTP timeout in seconds.")
@click.pass_context
def cli(ctx: click.Context, wfs_endpoint: str, timeout: float) -> None:
    """valleespyr — fractured-map posters of Pyrenean rivers, and the IGN data they read."""
    ctx.ensure_object(dict)
    ctx.obj["client"] = WFSClient(endpoint=wfs_endpoint, timeout=timeout)


@cli.group()
def wfs() -> None:
    """Explore and download a WFS source (IGN BD TOPO)."""


@wfs.command("layers")
@click.option("-k", "--keyword", default=None, help="Filter name/title/abstract (case-insens.).")
@click.pass_context
def wfs_layers(ctx: click.Context, keyword: str | None) -> None:
    """List advertised feature types."""
    client: WFSClient = ctx.obj["client"]
    try:
        fts = client.list_feature_types(keyword=keyword)
    except (WFSError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    if not fts:
        click.echo("(no matching feature types)")
        return
    for ft in fts:
        click.echo(f"{ft.name}")
        if ft.title:
            click.echo(f"    title : {ft.title}")
        if ft.wgs84_bbox:
            click.echo(f"    bbox  : {', '.join(f'{c:.3f}' for c in ft.wgs84_bbox)}")


@wfs.command("schema")
@click.option("--layer", default=LAYER_BASSIN_VERSANT, show_default=True)
@click.pass_context
def wfs_schema(ctx: click.Context, layer: str) -> None:
    """Show a layer's attribute schema (DescribeFeatureType)."""
    client: WFSClient = ctx.obj["client"]
    try:
        fields = client.describe_feature_type(layer)
    except (WFSError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    for name, ftype in fields:
        click.echo(f"{name:<30} {ftype}")


@wfs.command("count")
@click.option("--layer", default=LAYER_BASSIN_VERSANT, show_default=True)
@click.option("--bbox", "bbox_s", default=None, help=BBOX_HELP)
@click.option("--bbox-crs", default="EPSG:4326", show_default=True)
@click.option("--cql", default=None, help="CQL filter (mutually exclusive with --bbox).")
@click.pass_context
def wfs_count(
    ctx: click.Context, layer: str, bbox_s: str | None, bbox_crs: str, cql: str | None
) -> None:
    """Count matching features without downloading them."""
    client: WFSClient = ctx.obj["client"]
    bbox = _parse_bbox(bbox_s) if bbox_s else None
    try:
        n = client.count_features(layer, bbox=bbox, bbox_crs=bbox_crs, cql_filter=cql)
    except (WFSError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(n)


@wfs.command("dump")
@click.option("--layer", default=LAYER_BASSIN_VERSANT, show_default=True)
@click.option(
    "--bbox",
    "bbox_s",
    default=None,
    show_default=f"study area bbox {_STUDY_AREA.bbox_str}" if _STUDY_AREA else False,
    help=BBOX_HELP + " Defaults from config/study_area.yaml if present and --cql not given.",
)
@click.option("--bbox-crs", default="EPSG:4326", show_default=True)
@click.option("--cql", default=None, help="CQL filter (mutually exclusive with --bbox).")
@click.option(
    "--srs",
    default=_STUDY_AREA.crs if _STUDY_AREA else "EPSG:4326",
    show_default=True,
    help="Output CRS (defaults from config/study_area.yaml if present, else WGS84).",
)
@click.option("--page-size", default=1000, show_default=True, help="Features per WFS request.")
@click.option("--max-features", type=int, default=None, help="Stop after this many features.")
@click.option(
    "-o",
    "--output",
    required=True,
    help="Destination file. Suffix picks the format: .parquet/.gpkg (needs geopandas) or .geojson.",
)
@click.pass_context
def wfs_dump(
    ctx: click.Context,
    layer: str,
    bbox_s: str | None,
    bbox_crs: str,
    cql: str | None,
    srs: str,
    page_size: int,
    max_features: int | None,
    output: str,
) -> None:
    """Bulk-download a whole layer (paged) to GeoJSON / GeoParquet / GeoPackage.

    With no --bbox and no --cql, downloads the whole layer bounded by
    config/study_area.yaml's bbox if that file is present, else the entire
    layer with no bound at all — the watershed layer is ~6.6k features for
    all of metropolitan France, so that is still quick. Pass --bbox
    explicitly (or --cql) to override the study area default.
    """
    client: WFSClient = ctx.obj["client"]
    if bbox_s is not None and cql is not None:
        raise click.UsageError("provide at most one of --bbox or --cql")
    if bbox_s is None and cql is None and _STUDY_AREA is not None:
        bbox_s = _STUDY_AREA.bbox_str
    bbox = _parse_bbox(bbox_s) if bbox_s else None

    def _progress(n: int, total: int | None) -> None:
        click.echo(f"  {n}{f' / {total}' if total else ''} features", err=True)

    try:
        count = dump_layer(
            client,
            layer,
            output,
            bbox=bbox,
            bbox_crs=bbox_crs,
            cql_filter=cql,
            srs_name=srs,
            page_size=page_size,
            max_features=max_features,
            progress=_progress,
        )
    except (WFSError, OSError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"wrote {count} features to {output}", err=True)

from .poster.cli import poster  # noqa: E402

cli.add_command(poster)


def main() -> None:
    try:
        cli(obj={})
    except click.ClickException as exc:
        exc.show()
        sys.exit(exc.exit_code)


if __name__ == "__main__":
    main()
