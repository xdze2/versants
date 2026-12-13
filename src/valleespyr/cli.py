"""Command-line entry point for valleespyr."""

from __future__ import annotations

import json
import sys
from typing import Any

import click

from . import watershed as ws
from .config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_VALLEY_OVERRIDES_PATH,
    load_study_area_if_present,
)
from .dump import dump_layer
from .sources.wfs import GEOPLATEFORME_WFS, LAYER_BASSIN_VERSANT, WFSClient, WFSError

TRONCON_BBOX_HELP = (
    "Bounding box as 'minx,miny,maxx,maxy' (lon/lat WGS84) to fetch tronçons live."
)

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


def _dump(obj, path: str | None) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        click.echo(f"wrote {path}", err=True)
    else:
        click.echo(text)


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
    """valleespyr — explore topographic & watershed data for Pyrénées valleys."""
    ctx.ensure_object(dict)
    ctx.obj["client"] = WFSClient(endpoint=wfs_endpoint, timeout=timeout)


@cli.group()
def wfs() -> None:
    """Explore a WFS source (BD TOPAGE / BD TOPO watersheds)."""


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


@wfs.command("watersheds")
@click.option("--layer", default=LAYER_BASSIN_VERSANT, show_default=True)
@click.option("--bbox", "bbox_s", default=None, help=BBOX_HELP)
@click.option("--bbox-crs", default="EPSG:4326", show_default=True)
@click.option("--point", default=None, help="'lon,lat' WGS84: fetch watershed(s) containing it.")
@click.option("--srs", default="EPSG:4326", show_default=True, help="Output CRS (e.g. EPSG:2154).")
@click.option("--max-features", type=int, default=None, help="Cap on features returned.")
@click.option("-o", "--output", default=None, help="Write GeoJSON here instead of stdout.")
@click.pass_context
def wfs_watersheds(
    ctx: click.Context,
    layer: str,
    bbox_s: str | None,
    bbox_crs: str,
    point: str | None,
    srs: str,
    max_features: int | None,
    output: str | None,
) -> None:
    """Fetch watershed polygons by bounding box or by a contained point, as GeoJSON."""
    client: WFSClient = ctx.obj["client"]
    if (bbox_s is None) == (point is None):
        raise click.UsageError("provide exactly one of --bbox or --point")
    try:
        if point is not None:
            lon, lat = (float(x) for x in point.split(","))
            fc = ws.fetch_watershed_by_point(client, lon, lat, layer=layer, srs_name=srs)
        else:
            fc = ws.fetch_watersheds_bbox(
                client,
                _parse_bbox(bbox_s),  # type: ignore[arg-type]
                layer=layer,
                bbox_crs=bbox_crs,
                srs_name=srs,
                max_features=max_features,
            )
    except (WFSError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    n = len(fc.get("features", []))
    click.echo(f"{n} feature(s)", err=True)
    _dump(fc, output)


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


@cli.group()
def hydro() -> None:
    """Stream-network topology (BD TOPO tronçon_hydrographique)."""


@hydro.command("tree")
@click.option(
    "--from-file",
    "from_file",
    default=None,
    help="Local tronçon dump (GeoJSON/GeoParquet). Offline; skips the WFS.",
)
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option(
    "--point",
    "point_s",
    default=None,
    help="Pour point 'lon,lat' WGS84. Defaults to the bbox / file centroid.",
)
@click.option(
    "--min-order", type=int, default=None, help="Prune branches below this Strahler order."
)
@click.option("--no-fictif", is_flag=True, help="Hide fictitious edges (lake/void connectors).")
@click.option("--no-collapse", is_flag=True, help="Do not fold unbranched same-river chains.")
@click.option("--max-depth", type=int, default=None, help="Limit printed tree depth.")
@click.option(
    "--json", "as_json", is_flag=True, help="Emit the nested dict as JSON, not a tree."
)
@click.pass_context
def hydro_tree(
    ctx: click.Context,
    from_file: str | None,
    bbox_s: str | None,
    point_s: str | None,
    min_order: int | None,
    no_fictif: bool,
    no_collapse: bool,
    max_depth: int | None,
    as_json: bool,
) -> None:
    """Trace the stream network upstream of a pour point and print it as a tree."""
    from .hydro import (
        build_graph,
        drop_fictif,
        snap_pour_point,
        to_tree,
        trace_upstream,
    )
    from .hydro.network import fetch_troncons, load_troncons

    if (from_file is None) == (bbox_s is None):
        raise click.UsageError("provide exactly one of --from-file or --bbox")

    try:
        if from_file is not None:
            gdf = load_troncons(from_file)
        else:
            client: WFSClient = ctx.obj["client"]
            gdf = fetch_troncons(client, _parse_bbox(bbox_s))  # type: ignore[arg-type]
    except (WFSError, OSError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc

    if not len(gdf):
        raise click.ClickException("no tronçons loaded")

    if point_s is not None:
        lon, lat = (float(x) for x in point_s.split(","))
    else:
        minx, miny, maxx, maxy = gdf.total_bounds
        lon, lat = (minx + maxx) / 2, (miny + maxy) / 2
        click.echo(f"no --point; using centroid {lon:.5f},{lat:.5f}", err=True)

    snap = snap_pour_point(gdf, lon, lat)
    click.echo(
        f"snapped to {snap['cleabs']} "
        f"({snap['toponyme'] or 'unnamed'}, {snap['distance_m']:.0f} m away)",
        err=True,
    )

    # Fictif edges (lake/void connectors) stay in the graph for connectivity — they
    # often carry the main stem through a lake — and are folded out of the view below.
    graph = build_graph(gdf)
    edge_ids, sub = trace_upstream(graph, snap["root_node"])
    tree = to_tree(
        sub, snap["root_node"], collapse_chains=not no_collapse, min_order=min_order
    )
    if no_fictif:
        drop_fictif(tree)

    if as_json:
        _dump(tree, None)
        return

    shown = "shown" if (min_order or no_fictif) else "total"
    click.echo(
        f"upstream of {snap['toponyme'] or snap['cleabs']}: "
        f"{len(edge_ids)} edges traced; "
        f"{tree['upstream_segments']} segments / {tree['upstream_length_m'] / 1000:.1f} km {shown}"
        + (" (fictif hidden)" if no_fictif else "")
    )
    for line in _render_tree(tree, max_depth=max_depth):
        click.echo(line)


def _load_troncons_gdf(ctx: click.Context, from_file: str | None, bbox_s: str | None):
    """Shared loader for the hydro commands: local file or a live WFS bbox."""
    from .hydro.network import fetch_troncons, load_troncons

    if (from_file is None) == (bbox_s is None):
        raise click.UsageError("provide exactly one of --from-file or --bbox")
    try:
        if from_file is not None:
            gdf = load_troncons(from_file)
        else:
            client: WFSClient = ctx.obj["client"]
            gdf = fetch_troncons(client, _parse_bbox(bbox_s))  # type: ignore[arg-type]
    except (WFSError, OSError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if not len(gdf):
        raise click.ClickException("no tronçons loaded")
    return gdf


@hydro.group("rivers")
def hydro_rivers() -> None:
    """Roll the tronçon network up into a browsable river graph."""


@hydro_rivers.command("list")
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option("--named-only", is_flag=True, help="Only rivers that carry a toponyme.")
@click.option("--roots", "roots_only", is_flag=True, help="Only rivers with no river downstream.")
@click.option("--min-length-km", type=float, default=0.0, help="Hide rivers shorter than this.")
@click.option("-n", "--limit", type=int, default=40, show_default=True, help="Max rows (0 = all).")
@click.option("--json", "as_json", is_flag=True, help="Emit the summary rows as JSON.")
@click.pass_context
def rivers_list(
    ctx: click.Context,
    from_file: str | None,
    bbox_s: str | None,
    named_only: bool,
    roots_only: bool,
    min_length_km: float,
    limit: int,
    as_json: bool,
) -> None:
    """List the rivers found in the loaded network, longest first."""
    from .hydro import build_graph, build_river_network

    gdf = _load_troncons_gdf(ctx, from_file, bbox_s)
    rn = build_river_network(build_graph(gdf))

    rows = rn.summary()
    if named_only:
        rows = [r for r in rows if r["name"]]
    if roots_only:
        rows = [r for r in rows if r["is_root"]]
    if min_length_km:
        rows = [r for r in rows if r["length_km"] >= min_length_km]
    if limit:
        rows = rows[:limit]

    if as_json:
        _dump(rows, None)
        return

    click.echo(
        f"{len(rn)} rivers "
        f"({sum(1 for x in rn if x.name)} named, {len(rn.roots())} roots, "
        f"{len(rn.leaves())} leaves); {rn.graph.number_of_edges()} 'flows into' links",
        err=True,
    )
    click.echo(f"{'length':>9}  {'ord':>3}  {'seg':>4}  {'R/L':>3}  {'trib':>4}  name / id")
    for r in rows:
        flag = ("R" if r["is_root"] else " ") + ("L" if r["is_leaf"] else " ")
        click.echo(
            f"{r['length_km']:>7.1f}km  {str(r['max_order'] or ''):>3}  "
            f"{r['n_segments']:>4}  {flag:>3}  {r['n_children']:>4}  {r['name'] or r['id']}"
        )


@hydro_rivers.command("show")
@click.argument("query")
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option(
    "--geojson",
    type=click.Choice(["path", "catchment"]),
    default=None,
    help="Emit GeoJSON instead of the report: the river's own lines, or its whole catchment.",
)
@click.option("-o", "--output", default=None, help="Write output here instead of stdout.")
@click.pass_context
def rivers_show(
    ctx: click.Context,
    query: str,
    from_file: str | None,
    bbox_s: str | None,
    geojson: str | None,
    output: str | None,
) -> None:
    """Inspect one river: parent, tributaries, catchment rivers, root/leaf state.

    QUERY is a river name (case-insensitive substring) or a ``COURDEAU…`` id.
    """
    from .hydro import build_graph, build_river_network

    gdf = _load_troncons_gdf(ctx, from_file, bbox_s)
    rn = build_river_network(build_graph(gdf))

    river = rn.get(query)
    if river is None:
        matches = rn.by_name(query)
        if not matches:
            raise click.ClickException(f"no river matching {query!r}")
        if len(matches) > 1:
            click.echo(f"{len(matches)} rivers match {query!r}:", err=True)
            for m in sorted(matches, key=lambda r: r.length_m, reverse=True):
                click.echo(f"  {m.length_m / 1000:6.1f} km  {m.name}  [{m.id}]", err=True)
            raise click.ClickException("be more specific or pass the id")
        river = matches[0]

    if geojson is not None:
        fc = (
            rn.river_path_geojson(river.id)
            if geojson == "path"
            else rn.river_catchment_geojson(river.id)
        )
        click.echo(f"{len(fc['features'])} line feature(s)", err=True)
        _dump(fc, output)
        return

    parent = rn.parent(river.id)
    kids = rn.children(river.id)
    catchment = rn.upstream_rivers(river.id, named_only=True)
    state = "root" if river.is_root else "leaf" if river.is_leaf else "interior"
    downstream = (parent.name or parent.id) if parent else "— (drains out of the loaded network)"

    lines = [
        f"{river.name or '(unnamed)'}   [{river.id}]",
        f"  state        : {state}  (root={river.is_root}, leaf={river.is_leaf})",
        f"  length       : {river.length_m / 1000:.1f} km over {len(river.segments)} tronçons",
        f"  Strahler     : {river.max_order}",
        f"  outlet node  : {river.outlet}",
        f"  downstream   : {downstream}",
        f"  direct tribs : {len(kids)}",
    ]
    for c in kids[:20]:
        lines.append(f"      {c.length_m / 1000:6.1f} km  {c.name or c.id}")
    if len(kids) > 20:
        lines.append(f"      … {len(kids) - 20} more")
    lines.append(f"  catchment rivers (named, recursive): {len(catchment)}")
    for c in catchment[:25]:
        lines.append(f"      {c.length_m / 1000:6.1f} km  {c.name}")
    if len(catchment) > 25:
        lines.append(f"      … {len(catchment) - 25} more")
    click.echo("\n".join(lines))


def _load_river_network(ctx: click.Context, from_file: str | None, bbox_s: str | None):
    """Load a tronçon dump / bbox and roll it up into a :class:`RiverNetwork`."""
    from .hydro import build_graph, build_river_network

    gdf = _load_troncons_gdf(ctx, from_file, bbox_s)
    return build_river_network(build_graph(gdf))


def _echo_diag(diag: dict) -> None:
    """Print delineation diagnostics to stderr as a compact aligned block."""
    rows = [
        ("area_km2", f"{diag['area_km2']:.2f}"),
        ("snap_moved_cells", str(diag["snap_moved_cells"])),
        ("depression_fill_frac", f"{diag['depression_fill_frac'] * 100:.2f}%"),
        ("course_inside_frac", f"{diag['course_inside_frac'] * 100:.2f}%"),
        ("n_cells", str(diag["n_cells"])),
        ("dem_tif", str(diag["dem_tif"])),
    ]
    width = max(len(k) for k, _ in rows)
    for key, value in rows:
        click.echo(f"  {key:<{width}}  {value}", err=True)


@cli.group()
def valley() -> None:
    """Pick a valley and build its 3D catchment render."""


@valley.command("list")
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option("--named-only", is_flag=True, help="Only rivers that carry a toponyme.")
@click.option("--min-length-km", type=float, default=0.0, help="Hide rivers shorter than this.")
@click.option("-n", "--limit", type=int, default=40, show_default=True, help="Max rows (0 = all).")
@click.option("--json", "as_json", is_flag=True, help="Emit the rows as JSON.")
@click.pass_context
def valley_list(
    ctx: click.Context,
    from_file: str | None,
    bbox_s: str | None,
    named_only: bool,
    min_length_km: float,
    limit: int,
    as_json: bool,
) -> None:
    """List the loaded rivers as render candidates, longest first.

    A trimmed view aimed at picking a valley to render; ``hydro rivers list``
    has the fuller column set (segments, tributaries, leaf state).
    """
    rn = _load_river_network(ctx, from_file, bbox_s)

    rows = rn.summary()
    if named_only:
        rows = [r for r in rows if r["name"]]
    if min_length_km:
        rows = [r for r in rows if r["length_km"] >= min_length_km]
    if limit:
        rows = rows[:limit]

    if as_json:
        _dump(rows, None)
        return

    click.echo(
        f"{len(rn)} rivers "
        f"({sum(1 for x in rn if x.name)} named, {len(rn.roots())} roots); "
        f"pick one for 'valley catchment' / 'valley render'",
        err=True,
    )
    click.echo(f"{'length':>9}  {'ord':>3}  {'root':>4}  name / id")
    for r in rows:
        click.echo(
            f"{r['length_km']:>7.1f}km  {str(r['max_order'] or ''):>3}  "
            f"{('yes' if r['is_root'] else ''):>4}  {r['name'] or r['id']}"
        )


@valley.command("catchment")
@click.argument("query")
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option("--demtype", default="COP30", show_default=True, help="OpenTopography DEM type.")
@click.option(
    "--acc-channel-cells",
    type=int,
    default=1000,
    show_default=True,
    help="Flow-accumulation threshold (cells) that defines a channel for the snap.",
)
@click.option(
    "--dem-dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Cache the DEM tile here (default: fetch_dem's own cache location).",
)
@click.option("-o", "--output", default=None, help="Write GeoJSON here instead of stdout.")
@click.pass_context
def valley_catchment(
    ctx: click.Context,
    query: str,
    from_file: str | None,
    bbox_s: str | None,
    demtype: str,
    acc_channel_cells: int,
    dem_dir: str | None,
    output: str | None,
) -> None:
    """Delineate one river's DEM catchment polygon and emit it as GeoJSON.

    QUERY is a river name (case-insensitive substring) or a ``COURDEAU…`` id.
    Needs an OpenTopography API key (``OPENTOPOGRAPHY_API_KEY`` or
    ``key.secret``); the DEM tile is fetched live.
    """
    from pathlib import Path

    from shapely.geometry import mapping

    from . import valley as valley_mod

    rn = _load_river_network(ctx, from_file, bbox_s)
    try:
        river = valley_mod.resolve_river(rn, query)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    try:
        poly, diag = valley_mod.delineate_river(
            rn,
            river.id,
            dem_dir=Path(dem_dir) if dem_dir else None,
            demtype=demtype,
            acc_channel_cells=acc_channel_cells,
        )
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc

    _echo_diag(diag)

    feature = {
        "type": "Feature",
        "geometry": mapping(poly),
        "properties": {
            "name": river.name,
            "id": river.id,
            "area_km2": diag["area_km2"],
            "source": "dem_" + demtype.lower(),
        },
    }
    _dump({"type": "FeatureCollection", "features": [feature]}, output)


@valley.group("catchments")
def valley_catchments() -> None:
    """Batch operations over many rivers' catchments (see 'precompute')."""


@valley_catchments.command("_delineate-one", hidden=True)
@click.argument("river_id")
@click.option("--from-file", "from_file", default=None)
@click.option("--bbox", "bbox_s", default=None)
@click.option("--dem-dir", type=click.Path(file_okay=False), default="data/raw/dem")
@click.option("--dem-source", type=click.Choice(["s3", "opentopography"]), default="s3")
@click.option("--demtype", default="COP30")
@click.option("-o", "--out", "out_path", type=click.Path(dir_okay=False), required=True)
@click.pass_context
def _valley_catchments_delineate_one(
    ctx: click.Context,
    river_id: str,
    from_file: str | None,
    bbox_s: str | None,
    dem_dir: str,
    dem_source: str,
    demtype: str,
    out_path: str,
) -> None:
    """Delineate exactly one river, writing ``{"catchment_rings", "diag"}`` to ``--out``.

    Internal worker for ``valley catchments precompute``, run as its own
    subprocess per river: pysheds' ``grid.catchment()`` occasionally corrupts
    memory in a way no Python ``except`` can catch (see METHOD.md), which used
    to kill the whole batch. One river per process means that crash only takes
    down this one subprocess — the parent sees a nonzero/signal exit and
    records the river as undetermined instead of losing the whole run.
    """
    from pathlib import Path

    from . import valley as valley_mod
    from .catalog import polygon_to_rings

    rn = _load_river_network(ctx, from_file, bbox_s)
    result = valley_mod.delineate_river_search(
        rn,
        river_id,
        dem_dir=Path(dem_dir),
        demtype=demtype,
        dem_source=dem_source,
    )
    if result is None:
        Path(out_path).write_text(json.dumps({"undetermined": True}), encoding="utf-8")
        return

    poly, diag = result
    rings = polygon_to_rings(poly)
    Path(out_path).write_text(
        json.dumps({"catchment_rings": rings, "diag": diag}, ensure_ascii=False),
        encoding="utf-8",
    )


def _delineate_one_subprocess(
    river_id: str,
    *,
    from_file: str | None,
    bbox_s: str | None,
    dem_dir: str,
    dem_source: str,
    demtype: str,
) -> tuple[tuple[Any, dict] | None, str | None]:
    """Delineate one river in its own subprocess; return ``(result, crash_msg)``.

    Exactly one of the two is non-``None``: ``result`` is ``None`` (river
    undetermined) or ``(rings, diag)`` on success; ``crash_msg`` is set when
    the subprocess died (segfault, uncaught exception, ...) instead — the
    caller should treat that river as retryable, not resolved.
    """
    import subprocess
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "result.json"
        args = [
            sys.executable,
            "-m",
            "valleespyr.cli",
            "valley",
            "catchments",
            "_delineate-one",
            river_id,
            "--dem-dir",
            dem_dir,
            "--dem-source",
            dem_source,
            "--demtype",
            demtype,
            "-o",
            str(out_path),
        ]
        if from_file is not None:
            args += ["--from-file", from_file]
        if bbox_s is not None:
            args += ["--bbox", bbox_s]

        proc = subprocess.run(args, capture_output=True, text=True)
        if proc.returncode != 0 or not out_path.exists():
            tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
            return None, f"subprocess exit {proc.returncode}: {tail or '(no stderr)'}"

        payload = json.loads(out_path.read_text("utf-8"))

    if payload.get("undetermined"):
        return None, None
    return (payload["catchment_rings"], payload["diag"]), None


# COP30 is ~30m/pixel (~0.00027° at Pyrenees latitudes); a catchment_bbox
# narrower than this on either side can't yield a usable DEM crop at all — the
# raster crop rounds to zero rows/columns and rasterio errors out
# ("Attempt to create 1x0 dataset"). Real headwaters are always much wider
# than this once catchment_bbox pads them; only a degenerate near-point or
# near-zero-length tronçon (a data artifact, not a real river reach) is this
# narrow. 10 pixels gives comfortable margin over the bare minimum.
_MIN_BBOX_DEGREES = 0.003


@valley_catchments.command("precompute")
@click.argument("root_query")
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option(
    "--bassins",
    "bassins_path",
    type=click.Path(dir_okay=False, exists=True),
    default=None,
    help="Local bassin_versant_topographique dump — any river it already covers "
    "is skipped (WFS wins, DEM only fills gaps).",
)
@click.option(
    "--dem-dir",
    type=click.Path(file_okay=False),
    default="data/raw/dem",
    show_default=True,
    help="Cache DEM tiles here.",
)
@click.option(
    "--dem-source",
    type=click.Choice(["s3", "opentopography"]),
    default="s3",
    show_default=True,
    help="'s3': public, unauthenticated Copernicus GLO-30 tiles, no rate limit "
    "(cached per 1x1 degree cell, shared across nearby rivers). "
    "'opentopography': the REST API, needs a key and caps at 50 downloads/24h.",
)
@click.option("--demtype", default="COP30", show_default=True, help="OpenTopography DEM type.")
@click.option(
    "--area-min",
    "area_min",
    type=float,
    default=None,
    help="Discard a delineated catchment smaller than this (km²). "
    "Default: catalog._VALLEY_AREA_MIN_KM2.",
)
@click.option(
    "--area-max",
    "area_max",
    type=float,
    default=None,
    help="Discard a delineated catchment bigger than this (km²). "
    "Default: catalog._VALLEY_AREA_MAX_KM2.",
)
@click.option(
    "-o",
    "--out",
    "out_path",
    type=click.Path(dir_okay=False),
    default="data/processed/catchments.json",
    show_default=True,
    help="Output JSON (merged incrementally with whatever is already there).",
)
@click.pass_context
def valley_catchments_precompute(
    ctx: click.Context,
    root_query: str,
    from_file: str | None,
    bbox_s: str | None,
    bassins_path: str | None,
    dem_dir: str,
    dem_source: str,
    demtype: str,
    area_min: float | None,
    area_max: float | None,
    out_path: str,
) -> None:
    """DEM-delineate a catchment for every river upstream of ROOT_QUERY, as a batch.

    ``bassin_versant_topographique`` (the WFS watershed dump) only covers a small
    fraction of named rivers, so the HTML catalog's per-valley map mask (see
    ``valleespyr catalog --geo --bassins``) is blank for most of them. This
    command fills that gap offline, ahead of time: for every river in
    ROOT_QUERY's upstream network that isn't already covered by ``--bassins``
    (when given) or already present in ``--out``, it delineates a catchment from
    a Copernicus DEM (:func:`valleespyr.valley.delineate_river_search`, which
    tries several pour points to survive confluence ambiguity — see
    METHOD.md) and keeps the result only if the *measured* area falls in
    ``[--area-min, --area-max]`` — the same "reads as one valley" range
    ``valleespyr catalog`` uses. A river whose search finds no confident pour
    point (``course_inside_frac`` never clears 0.9) is recorded separately as
    "undetermined" and never gets a polygon in the catalog. Load the output's
    ``"rivers"`` dict and pass it as ``build_catalog(..., dem_catchments=...)``
    to use it — an entry without ``"source": "dem"`` (discarded/undetermined)
    has no ``"catchment"`` key and is ignored there.

    Needs the ``dem`` extra installed. With the default ``--dem-source s3``
    (public, unauthenticated Copernicus tiles) no API key or quota applies.
    With ``--dem-source opentopography`` an API key is needed
    (``OPENTOPOGRAPHY_API_KEY`` or ``key.secret``) and its free tier caps at 50
    downloads/24h; hitting that quota stops the batch early (after writing out
    everything collected so far) rather than crashing.

    Safe to re-run: every river with a *deterministic* outcome for these
    inputs — kept, discarded (outside the area range) or undetermined (no
    confident pour point) — is recorded in ``--out`` and skipped on the next
    run, so an interrupted run (including pysheds' occasional unrecoverable
    native crash on a sparse tile, see METHOD.md) resumes without redoing that
    work. Only a transient failure (a download hiccup, an unexpected
    exception) is retried next time; to force a full re-run after changing
    ``--area-min``/``--area-max``, delete ``--out`` first.

    ROOT_QUERY is a river name (case-insensitive substring) or a ``COURDEAU…``
    id, resolved the same way as the other ``valley`` commands.
    """
    from pathlib import Path

    from . import valley as valley_mod
    from .catalog import _VALLEY_AREA_MAX_KM2, _VALLEY_AREA_MIN_KM2

    area_min = _VALLEY_AREA_MIN_KM2 if area_min is None else area_min
    area_max = _VALLEY_AREA_MAX_KM2 if area_max is None else area_max

    rn = _load_river_network(ctx, from_file, bbox_s)
    try:
        root = valley_mod.resolve_river(rn, root_query)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    candidates = [root] + rn.upstream_rivers(root.id)

    bassins = None
    if bassins_path:
        bassins = ws.load_bassins(bassins_path)

    out_file = Path(out_path)
    if out_file.exists():
        existing = json.loads(out_file.read_text("utf-8"))
        rivers_out: dict = existing.get("rivers", {})
    else:
        rivers_out = {}

    n_skipped_wfs = 0
    n_skipped_cached = 0
    n_kept = 0
    n_discarded = 0
    n_undetermined = 0
    n_failed = 0
    n_crashed = 0
    stopped_early = None

    def _write_out() -> None:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "meta": {
                "demtype": demtype,
                "area_min_km2": area_min,
                "area_max_km2": area_max,
                "root_id": root.id,
            },
            "rivers": rivers_out,
        }
        out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    for river in candidates:
        if river.id in rivers_out:
            n_skipped_cached += 1
            continue
        if bassins is not None:
            ids = {river.id} | {r.id for r in rn.upstream_rivers(river.id)}
            if ws.catchment_polygon(bassins, ids) is not None:
                n_skipped_wfs += 1
                continue

        west, south, east, north = valley_mod.catchment_bbox(rn, river.id)
        bbox_too_narrow = (east - west) < _MIN_BBOX_DEGREES or (north - south) < _MIN_BBOX_DEGREES

        result: tuple[Any, dict] | None = None
        crash_msg: str | None = None
        undetermined_reason = "no confident pour point"
        if bbox_too_narrow:
            # A degenerate/near-point tronçon (e.g. a stray ~20m fragment) -
            # no DEM tile this narrow can be cropped (rasterio errors with
            # "Attempt to create 1x0 dataset"), and it could never reach
            # area_min anyway. Undetermined (falls through below, like a
            # search that found no confident pour point), not a crash to
            # keep retrying.
            undetermined_reason = (
                f"catchment bbox too narrow for a DEM crop "
                f"({(east - west):.5f}° x {(north - south):.5f}°)"
            )
        else:
            result, crash_msg = _delineate_one_subprocess(
                river.id,
                from_file=from_file,
                bbox_s=bbox_s,
                dem_dir=dem_dir,
                dem_source=dem_source,
                demtype=demtype,
            )
        if crash_msg is not None:
            if "rate limit" in crash_msg.lower():
                # OpenTopography's daily-quota rejection comes back as a 401
                # (not a 429) with a "rate limit" XML body — not "bad key",
                # "no more calls today". This is the one failure that isn't
                # specific to this river — stop the whole batch (after
                # writing out what we have) instead of ploughing into the
                # same wall for every river left.
                stopped_early = (
                    "hit OpenTopography's daily rate limit "
                    f"({river.name or river.id} was next) — re-run this "
                    "command later today or tomorrow to pick up where it left off"
                )
                break
            click.echo(f"warning: {river.name or river.id}: {crash_msg}", err=True)
            n_crashed += 1
            continue

        if result is None:
            # No candidate pour point reached course_inside_frac >= 0.9 - a
            # confluence too ambiguous for this DEM to resolve (see
            # METHOD.md). Left out of the *catalog* (no polygon), but recorded
            # here as "undetermined" so a crash-and-resume (see below) doesn't
            # redo the same expensive DEM search for it every time.
            click.echo(f"undetermined {river.name or river.id}: {undetermined_reason}", err=True)
            rivers_out[river.id] = {"source": "undetermined"}
            n_undetermined += 1
        else:
            rings, diag = result
            area = diag["area_km2"]
            if not (area_min <= area <= area_max):
                click.echo(
                    f"discarding {river.name or river.id}: {area:.1f} km² outside "
                    f"[{area_min}, {area_max}]",
                    err=True,
                )
                rivers_out[river.id] = {"source": "discarded", "area_km2": round(area, 1)}
                n_discarded += 1
            else:
                if rings is None:
                    click.echo(
                        f"warning: {river.name or river.id}: empty polygon after simplify",
                        err=True,
                    )
                    n_failed += 1
                    continue

                rivers_out[river.id] = {
                    "catchment": rings,
                    "area_km2": round(area, 1),
                    "source": "dem",
                    "outlet_lonlat": list(diag["outlet_lonlat"]),
                    "snap_moved_cells": diag["snap_moved_cells"],
                    "offset_m": diag["offset_m"],
                    "acc_channel_cells": diag["acc_channel_cells"],
                    "course_inside_frac": round(diag["course_inside_frac"], 3),
                }
                n_kept += 1
                click.echo(
                    f"kept {river.name or river.id}: {area:.1f} km² "
                    f"(offset {diag['offset_m']:.0f}m, inside {diag['course_inside_frac']:.0%})",
                    err=True,
                )

        # Write out after every resolved river, not just at the end: a batch
        # this size runs long enough to hit an unrecoverable native crash
        # (GDAL/rasterio memory corruption, a killed process, ...) that no
        # Python except can catch. Every resolved river (kept, discarded or
        # undetermined — anything with a deterministic outcome for these
        # inputs) is recorded in rivers_out as it's decided and saved
        # immediately, so a crash loses at most the one river in flight, not
        # the whole run since the last save — including a long run of
        # small-headwater discards, which used to get redone from scratch on
        # every resume.
        _write_out()

    _write_out()

    click.echo(
        f"{len(candidates)} river(s) considered under {root.name or root.id}: "
        f"{n_kept} kept, {n_skipped_wfs} skipped (WFS-covered), "
        f"{n_skipped_cached} skipped (already cached), "
        f"{n_discarded} discarded (out of area range), "
        f"{n_undetermined} undetermined (no confident pour point), "
        f"{n_failed} failed, {n_crashed} crashed (subprocess died - retried next run)",
        err=True,
    )
    n_dem = sum(1 for v in rivers_out.values() if v.get("source") == "dem")
    click.echo(
        f"wrote {out_file} ({n_dem} river(s) with a DEM catchment, "
        f"{len(rivers_out)} total resolved (incl. discarded/undetermined))",
        err=True,
    )
    if stopped_early:
        click.echo(f"stopped early: {stopped_early}", err=True)


@valley_catchments.command("terrain-precompute")
@click.argument("catchments_path", type=click.Path(dir_okay=False, exists=True))
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option(
    "--dem-dir",
    type=click.Path(file_okay=False),
    default="data/raw/dem",
    show_default=True,
    help="Cached DEM tiles (shared with 'catchments precompute').",
)
@click.option(
    "--dem-source",
    type=click.Choice(["s3", "opentopography"]),
    default="s3",
    show_default=True,
)
@click.option("--demtype", default="COP30", show_default=True)
@click.option(
    "--exaggeration",
    type=float,
    default=1.0,
    show_default=True,
    help="Vertical exaggeration baked into the terrain (1.0 = true scale).",
)
@click.option(
    "--basemap",
    is_flag=True,
    help="Also bake the IGN Plan raster onto each terrain's grid (draped instead of "
    "the flat hypsometric tint). Needs network access at bake time; a river the "
    "WMTS fetch fails for just falls back to the tint, the batch doesn't stop.",
)
@click.option(
    "--basemap-tile-dir",
    type=click.Path(file_okay=False),
    default="data/raw/basemap_tiles",
    show_default=True,
    help="Cache individual WMTS tiles here, shared across nearby rivers.",
)
@click.option(
    "-o",
    "--out-dir",
    "out_dir",
    type=click.Path(file_okay=False),
    default="data/processed/terrain",
    show_default=True,
    help="One <river_id>.json per river, for the catalog's 3D view to fetch lazily.",
)
@click.pass_context
def valley_catchments_terrain_precompute(
    ctx: click.Context,
    catchments_path: str,
    from_file: str | None,
    bbox_s: str | None,
    dem_dir: str,
    dem_source: str,
    demtype: str,
    exaggeration: float,
    basemap: bool,
    basemap_tile_dir: str,
    out_dir: str,
) -> None:
    """Bake a 3D terrain file (heightmap + streams + contours) per river.

    CATCHMENTS_PATH is the output of ``valley catchments precompute`` - every
    river in its ``"rivers"`` dict with ``"source": "dem"`` gets a
    ``<out_dir>/<river_id>.json`` terrain file, re-delineating from the DEM
    to recover the polygon (the precompute output doesn't keep it, only the
    catchment). See ``valleespyr.render.catalog_html``'s 3D view, which
    fetches these lazily by river id on selection.

    Safe to re-run: a river whose output file already exists is skipped.
    """
    from pathlib import Path

    from .render.terrain_precompute import precompute_terrain

    rn = _load_river_network(ctx, from_file, bbox_s)
    catchments = json.loads(Path(catchments_path).read_text("utf-8"))
    river_ids = [
        rid for rid, entry in catchments.get("rivers", {}).items()
        if entry.get("source") == "dem"
    ]
    if not river_ids:
        raise click.ClickException(f"no DEM-sourced rivers found in {catchments_path}")

    click.echo(f"{len(river_ids)} river(s) with a DEM catchment to consider", err=True)
    summary = precompute_terrain(
        rn, river_ids, Path(out_dir),
        dem_dir=Path(dem_dir), demtype=demtype, dem_source=dem_source,
        z_exaggeration=exaggeration,
        basemap=basemap, basemap_tile_dir=Path(basemap_tile_dir),
    )
    click.echo(
        f"terrain: {len(summary['done'])} baked, {len(summary['skipped'])} skipped "
        f"(cached or undetermined), {len(summary['failed'])} failed",
        err=True,
    )
    for rid, reason in summary["failed"].items():
        click.echo(f"  failed {rid}: {reason}", err=True)
    click.echo(f"wrote {out_dir}/", err=True)


@cli.command("catalog")
@click.argument("root_query")
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option(
    "--bassins",
    "bassins_path",
    type=click.Path(dir_okay=False, exists=True),
    default=None,
    help="Local bassin_versant_topographique dump — adds a drainage area per "
    "valley where a sub-basin covers it.",
)
@click.option(
    "--dem-catchments",
    "dem_catchments_path",
    type=click.Path(dir_okay=False, exists=True),
    default=None,
    help="Output of `valley catchments precompute` (data/processed/catchments.json) — "
    "fills the map mask (--geo) for rivers --bassins doesn't cover.",
)
@click.option(
    "--overrides",
    "overrides_path",
    type=click.Path(dir_okay=False, exists=True),
    default=str(DEFAULT_VALLEY_OVERRIDES_PATH)
    if DEFAULT_VALLEY_OVERRIDES_PATH.is_file()
    else None,
    help="Hand-curated per-river data — blacklist and 3D camera overrides. "
    "Defaults to config/valley_overrides.yaml when present in the cwd.",
)
@click.option(
    "--max-depth",
    type=int,
    default=None,
    help="Fold the tree beyond this many confluences from the root into "
    "'+N rivers' leaves (default: no limit). Applies to both the JSON and the "
    "HTML graph.",
)
@click.option(
    "--geo",
    is_flag=True,
    help="Embed a simplified [lon, lat] centreline + outlet per river, so the HTML "
    "gets a click-to-draw mini-map of the selected river's network.",
)
@click.option(
    "--terrain-dir",
    "terrain_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Output of `valley catchments terrain-precompute` — turns the map column "
    "into a 3D scene that fetches <river_id>.json from here (relative to "
    "--html's directory) on selection. Implies --geo. A river with no terrain "
    "file there falls back to a flat footprint.",
)
@click.option(
    "-o", "--output", default=None, help="Write the catalog JSON here (default: stdout)."
)
@click.option(
    "--html",
    "html_output",
    default=None,
    help="Also write a self-contained HTML river-git-graph here.",
)
@click.pass_context
def catalog_cmd(
    ctx: click.Context,
    root_query: str,
    from_file: str | None,
    bbox_s: str | None,
    bassins_path: str | None,
    dem_catchments_path: str | None,
    overrides_path: str | None,
    max_depth: int | None,
    geo: bool,
    terrain_dir: str | None,
    output: str | None,
    html_output: str | None,
) -> None:
    """Walk the river graph from ROOT_QUERY into a git-shaped valley-tree JSON.

    ROOT_QUERY is a river name (case-insensitive substring) or a ``COURDEAU…``
    id. Each node splits its upstream into a ``mainline`` (the same valley
    continuing) and ``tributaries`` (branches merging in), carries length,
    Strahler order, valleys upstream and a study-local Pfafstetter code, and —
    with ``--bassins`` — a drainage ``area_km2``. ``--html`` renders it as a
    static git-graph: one lane per river, tinted by Strahler order; add
    ``--geo`` and each row also draws the selected river's network on a map,
    masked to the river's own catchment where ``--bassins`` (or
    ``--dem-catchments`` filling the gap) has one.
    """
    from pathlib import Path

    from .catalog import build_catalog
    from .render.catalog_html import render_catalog_html

    if terrain_dir:
        geo = True

    rn = _load_river_network(ctx, from_file, bbox_s)

    bassins = None
    if bassins_path:
        from .watershed import load_bassins

        bassins = load_bassins(bassins_path)

    dem_catchments = None
    if dem_catchments_path:
        from pathlib import Path

        dem_catchments = json.loads(Path(dem_catchments_path).read_text("utf-8")).get("rivers", {})

    overrides = None
    if overrides_path:
        from .config import load_valley_overrides

        overrides = load_valley_overrides(overrides_path)

    try:
        catalog = build_catalog(
            rn,
            root_query,
            bassins=bassins,
            dem_catchments=dem_catchments,
            overrides=overrides,
            max_depth=max_depth,
            geo=geo,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    m = catalog["meta"]
    click.echo(
        f"{m['n_nodes']} rivers under {m['root_name'] or m['root_id']}"
        + (f"; areas from {bassins_path}" if m["has_areas"] else ""),
        err=True,
    )
    _dump(catalog, output)
    if html_output:
        terrain_url = None
        if terrain_dir:
            import os

            html_dir = Path(html_output).resolve().parent
            terrain_url = os.path.relpath(Path(terrain_dir).resolve(), html_dir)
        render_catalog_html(catalog, html_output, terrain_url=terrain_url)
        click.echo(f"wrote {html_output}", err=True)


@cli.command("catalog-forest")
@click.option(
    "--study-area",
    "study_area_path",
    type=click.Path(dir_okay=False, exists=True),
    default=str(DEFAULT_CONFIG_PATH),
    show_default=True,
    help="Lists the root rivers to build — one per top-level branch.",
)
@click.option("--from-file", "from_file", default=None, help="Local tronçon dump (offline).")
@click.option("--bbox", "bbox_s", default=None, help=TRONCON_BBOX_HELP)
@click.option(
    "--bassins",
    "bassins_path",
    type=click.Path(dir_okay=False, exists=True),
    default=None,
    help="Local bassin_versant_topographique dump — adds a drainage area per "
    "valley where a sub-basin covers it.",
)
@click.option(
    "--dem-catchments",
    "dem_catchments_path",
    type=click.Path(dir_okay=False, exists=True),
    default=None,
    help="Output of `valley catchments precompute` (data/processed/catchments.json) — "
    "fills the map mask (--geo) for rivers --bassins doesn't cover.",
)
@click.option(
    "--overrides",
    "overrides_path",
    type=click.Path(dir_okay=False, exists=True),
    default=str(DEFAULT_VALLEY_OVERRIDES_PATH)
    if DEFAULT_VALLEY_OVERRIDES_PATH.is_file()
    else None,
    help="Hand-curated per-river data — blacklist and 3D camera overrides. "
    "Defaults to config/valley_overrides.yaml when present in the cwd.",
)
@click.option(
    "--max-depth",
    type=int,
    default=None,
    help="Fold each root's tree beyond this many confluences into "
    "'+N rivers' leaves (default: no limit).",
)
@click.option(
    "--geo",
    is_flag=True,
    help="Embed a simplified [lon, lat] centreline + outlet per river, so the HTML "
    "gets a click-to-draw mini-map of the selected river's network.",
)
@click.option(
    "--terrain-dir",
    "terrain_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Output of `valley catchments terrain-precompute` — turns the map column "
    "into a 3D scene that fetches <river_id>.json from here (relative to "
    "--html's directory) on selection. Implies --geo.",
)
@click.option(
    "-o", "--output", default=None, help="Write the catalog JSON here (default: stdout)."
)
@click.option(
    "--html",
    "html_output",
    default=None,
    help="Also write a self-contained HTML river-git-graph here.",
)
@click.pass_context
def catalog_forest_cmd(
    ctx: click.Context,
    study_area_path: str,
    from_file: str | None,
    bbox_s: str | None,
    bassins_path: str | None,
    dem_catchments_path: str | None,
    overrides_path: str | None,
    max_depth: int | None,
    geo: bool,
    terrain_dir: str | None,
    output: str | None,
    html_output: str | None,
) -> None:
    """Build one catalog spanning every root river in --study-area, as one tree.

    Garonne and Adour (say) are not two independent sites — they are both
    top-level branches of one implicit root (the sea / the study area), same
    as any confluence splits into tributaries upstream. This walks every
    resolved root in the study area config and wraps their trees under one
    synthetic top node, so the single generated page's existing "go back"
    link doubles as the valley switcher — no separate per-root HTML/JSON
    files, no picker UI.
    """
    from pathlib import Path

    from .catalog import build_forest_catalog
    from .config import load_study_area
    from .render.catalog_html import render_catalog_html

    if terrain_dir:
        geo = True

    study_area = load_study_area(study_area_path)
    roots = study_area.resolved_roots()
    if not roots:
        raise click.ClickException(f"no resolved roots in {study_area_path}")

    rn = _load_river_network(ctx, from_file, bbox_s)

    bassins = None
    if bassins_path:
        from .watershed import load_bassins

        bassins = load_bassins(bassins_path)

    dem_catchments = None
    if dem_catchments_path:
        dem_catchments = json.loads(Path(dem_catchments_path).read_text("utf-8")).get(
            "rivers", {}
        )

    overrides = None
    if overrides_path:
        from .config import load_valley_overrides

        overrides = load_valley_overrides(overrides_path)

    try:
        catalog = build_forest_catalog(
            rn,
            [(r.name, r.query) for r in roots],
            forest_name=study_area.name,
            bassins=bassins,
            dem_catchments=dem_catchments,
            overrides=overrides,
            max_depth=max_depth,
            geo=geo,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    m = catalog["meta"]
    click.echo(
        f"{m['n_nodes']} rivers across {len(roots)} root(s) under {m['root_name']}"
        + (f"; areas from {bassins_path}" if m["has_areas"] else ""),
        err=True,
    )
    _dump(catalog, output)
    if html_output:
        terrain_url = None
        if terrain_dir:
            import os

            html_dir = Path(html_output).resolve().parent
            terrain_url = os.path.relpath(Path(terrain_dir).resolve(), html_dir)
        render_catalog_html(catalog, html_output, terrain_url=terrain_url)
        click.echo(f"wrote {html_output}", err=True)


def _render_tree(node: dict, *, max_depth: int | None) -> list[str]:
    """ASCII tree lines: '├── Gave de Pau  (order 4, 8.2 km, 12 seg)'."""
    lines: list[str] = []

    def label(n: dict) -> str:
        e = n.get("edge")
        if e is None:
            return "● (pour point)"
        name = e.get("toponyme") or "(unnamed)"
        bits = []
        if e.get("order") is not None:
            bits.append(f"order {e['order']}")
        length = e.get("length_m", 0.0) + n.get("collapsed_length_m", 0.0)
        bits.append(f"{length / 1000:.1f} km")
        seg = 1 + n.get("collapsed_segments", 0)
        if seg > 1:
            bits.append(f"{seg} seg")
        if e.get("fictif"):
            bits.append("fictif")
        return f"{name}  ({', '.join(bits)})"

    def walk(n: dict, prefix: str, is_last: bool, depth: int) -> None:
        if depth == 0:
            lines.append(label(n))
        else:
            lines.append(f"{prefix}{'└── ' if is_last else '├── '}{label(n)}")
        if max_depth is not None and depth >= max_depth:
            if n["children"]:
                more = sum(c["upstream_segments"] for c in n["children"])
                child_prefix = prefix + ("    " if is_last else "│   ")
                lines.append(f"{child_prefix}… {len(n['children'])} branch(es), {more} seg")
            return
        kids = n["children"]
        for i, child in enumerate(kids):
            last = i == len(kids) - 1
            child_prefix = prefix + ("" if depth == 0 else ("    " if is_last else "│   "))
            walk(child, child_prefix, last, depth + 1)

    walk(node, "", True, 0)
    return lines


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
