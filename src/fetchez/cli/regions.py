#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.cli.regions
~~~~~~~~~~~~~~~~~~~

Spatial management commands for generating, formatting, and splitting bounding boxes.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import json
from decimal import Decimal, localcontext

import click

from pyproj.exceptions import ProjError

from fetchez.cli.utils import FetchezMainGroup, FetchezMainCommand
from fetchez.spatial import (
    Region,
    yield_parsed_regions,
    parse_region,
    region_help_msg,
)

REGION_COMMANDS = [
    "info",
    "echo",
    "buffer",
    "split",
    "transform",
    "intersect",
    "merge",
    "snap",
    "grid",
]

GRID_DTYPE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "uint64": 8,
    "int64": 8,
    "float32": 4,
    "float64": 8,
}


def format_size(size):
    """Format a byte count with a binary unit."""

    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB", "ZiB", "YiB")
    if size < 1024:
        return f"{size} B"

    with localcontext() as context:
        context.prec = 12
        value = Decimal(size)
        unit_index = 0
        while value >= 1024 and unit_index < len(units) - 1:
            value /= 1024
            unit_index += 1
        formatted = value
    return f"{formatted:.2f} {units[unit_index]}"


def region_grid_summary(region, increment, dtype, bands):
    """Build grid metadata using Fetchez increment and grid-node conventions."""

    crs = region.get_crs()
    x_inc, y_inc = region.increment_pair(increment)
    try:
        columns, rows, geotransform = region.geo_transform(x_inc, y_inc, node="grid")
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError(
            "The requested increments exceed the numeric grid range"
        ) from exc
    if columns <= 0 or rows <= 0:
        raise ValueError(
            "The requested increments produce a zero-sized grid; use smaller increments"
        )

    effective = Region.from_geo_transform((geotransform, columns, rows), srs=region.srs)
    cells = columns * rows
    array_bytes = cells * bands * GRID_DTYPE_BYTES[dtype]
    return {
        "input_region": region.to_string(include_crs=True),
        "extent": effective.to_string(include_crs=True),
        "effective_extent": effective.to_dict(),
        "crs": crs.to_string(),
        "increment": [x_inc, y_inc],
        "columns": columns,
        "rows": rows,
        "cells": cells,
        "geotransform": list(geotransform),
        "bands": bands,
        "dtype": dtype,
        "array_bytes": array_bytes,
        "array_size": format_size(array_bytes),
    }


def region_dec(f):
    """Click Decorator to share standard region argument."""

    f = click.option(
        "-R",
        "--region",
        "region_str",
        help=f"""\b
Bounding box (W/E/S/N)
{region_help_msg()}
""",
        hidden=False,
        required=True,
        multiple=True,
    )(f)
    return f


def format_dec(f):
    """Shared region output options."""

    f = click.option(
        "--format",
        "-F",
        type=click.Choice(
            [
                "gmt",
                "bbox",
                "wkt",
                "geojson",
                "fn",
                "region",
                "crs",
                "bbox_wesn",
                "arcgis",
                "json",
                "csv",
            ]
        ),
        default="gmt",
        help="Output format.",
    )(f)
    return f


def with_name_dec(f):
    """Shared with_name boolean option."""
    f = click.option(
        "--with-name",
        is_flag=True,
        help="Include generated tile name.",
    )(f)
    return f


def prefix_dec(f):
    f = click.option(
        "--prefix",
        default="tile",
        help="Prefix for the generated tile names (default: 'tile').",
    )(f)
    return f


def out_dec(f):
    f = click.option(
        "--out", "-O", required=False, help="Output GeoJSON file to save the tileset."
    )(f)
    return f


def source_srs_dec(f):
    f = click.option(
        "--s-srs", help="Source spatial reference system (e.g., EPSG:3857)."
    )(f)
    return f


def target_srs_dec(f):
    f = click.option(
        "--t-srs", help="Target spatial reference system (e.g., EPSG:3857)."
    )(f)
    return f


def named_region(region, prefix, index):
    crs = region.get_crs()

    if crs.is_geographic and region.is_geographic_envelope():
        return f"{prefix}_{region.format('fn')}_{index:03d}"

    return f"{prefix}_{index:03d}"


def emit_regions(regions, format, prefix, with_name=False, out=None):
    """Write regions in the requested output representation."""

    if out is not None:
        regions_to_geojson(regions, prefix, out=out)
    else:
        if format == "json":
            records = []

            for idx, region in enumerate(regions):
                record = region.to_dict()

                if with_name:
                    record["name"] = named_region(region, prefix, idx)

                records.append(record)

            click.echo(json.dumps(records, indent=2))
            return

        idx = 0
        for region, _ in yield_parsed_regions(regions):
            if region.valid_p():
                region_name = named_region(region, prefix, idx)
                region_formatted = region.format(format)

                if with_name:
                    click.echo(f"{region_name}: {region_formatted}")
                else:
                    click.echo(region_formatted)
                idx += 1


def region_feature(region, name):
    """Construct a GeoJSON feature from a region."""

    geographic = region.copy().warp(
        dst_srs="EPSG:4326",
        default="EPSG:4326",
    )

    if not geographic.is_geographic_envelope():
        raise ValueError(
            "Region cannot be represented as a valid WGS84 geographic envelope"
        )

    return {
        "type": "Feature",
        "properties": {
            "NAME": name,
            "w": region.w,
            "e": region.e,
            "s": region.s,
            "n": region.n,
            "crs": region.get_crs().to_string(),
            "region": region.to_string(include_crs=True),
        },
        "geometry": geographic.to_geojson_geometry(),
    }


def regions_to_geojson(regions, prefix, out=None):
    features = [
        region_feature(
            region,
            named_region(region, prefix, idx),
        )
        for idx, region in enumerate(regions)
    ]

    feature_collection = {"type": "FeatureCollection", "features": features}

    if out is None:
        out = f"{prefix}.geojson"

    with open(out, "w") as f:
        json.dump(feature_collection, f, indent=2)

    click.secho(
        f"Generated {len(features)} tiles and saved to: {out}",
        fg="green",
        err=True,
    )
    click.echo(f"Run these using: fetchez run my_recipe.yaml {out}", err=True)


def init_regions(
    regions,
    t_srs=None,
    default="EPSG:4326",
):
    """Parse, validate and optionally reproject regions."""

    inputs = []

    for value in regions:
        if value == "-":
            inputs.extend(
                line.strip() for line in click.get_text_stream("stdin") if line.strip()
            )
        else:
            inputs.append(value)

    parsed = parse_region(inputs)

    if not parsed:
        raise ValueError("No regions found in input")

    for region in parsed:
        if region is None or not region.valid_p():
            raise ValueError(f"Invalid region: {region}")

        crs = region.get_crs(default=default)

        if region.srs is None:
            region.srs = crs.to_string()

        if t_srs is not None:
            region.warp(dst_srs=t_srs)

    return parsed


@click.version_option(package_name="fetchez")
@click.group(
    cls=FetchezMainGroup,
    name="region",
    fetchez_commands=REGION_COMMANDS,
)
def regions_group():  # ctx, region_str):
    """Generate and manipulate fetchez regions, spatial bounding boxes and tilesets."""

    pass


@regions_group.command("info", cls=FetchezMainCommand)
@region_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
@click.option(
    "--as-json",
    is_flag=True,
    help="Output information as json",
)
def region_info(region_str, prefix, with_name, s_srs, t_srs, as_json):
    """Parse a region and return information about it"""

    try:
        regions_info = []
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        for idx, region in enumerate(regions):
            crs = region.get_crs()

            regions_info.append(
                {
                    "name": named_region(region, prefix, idx),
                    "region": region.to_string(include_crs=True),
                    "crs": crs.to_string(),
                    "crs_name": crs.name,
                    "units": crs.axis_info[0].unit_name,
                    "epsg": crs.to_epsg(),
                    "width": region.width,
                    "height": region.height,
                    "center": region.center(),
                    "valid": region.valid_p(),
                    "geographic": crs.is_geographic,
                    "projected": crs.is_projected,
                    "geographic_envelope": region.is_geographic_envelope(),
                }
            )

        if as_json:
            click.echo(json.dumps(regions_info, indent=2))
        else:
            for region in regions_info:
                if not with_name:
                    region.pop("name")

                for k, v in region.items():
                    click.echo(f"{k}: {v}")
                click.echo("------")

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("echo", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
def region_echo(region_str, format, out, prefix, with_name, s_srs, t_srs):
    """Parse a region and echo it to stdout.

    Useful for geocoding a location and piping it to another command.
    Example: globato region echo --region loc:"San Diego, CA" -F wkt
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        emit_regions(regions, format, prefix, with_name=with_name, out=out)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("buffer", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
@click.option(
    "--pct",
    type=float,
    default=5.0,
    help="Percentage to buffer the region (default: 5.0).",
)
@click.option(
    "--x-buffer-value",
    help="Buffer value in the x direction",
)
@click.option(
    "--y-buffer-value",
    help="Buffer value in the y direction.",
)
@click.option(
    "--x-increment",
    help="Buffer increment in the x direction",
)
@click.option(
    "--y-increment",
    help="Buffer increment in the y direction.",
)
# @click.pass_context
def region_buffer(
    region_str,
    format,
    out,
    prefix,
    with_name,
    s_srs,
    t_srs,
    pct,
    x_buffer_value,
    y_buffer_value,
    x_increment,
    y_increment,
):
    """Expand a region by a given percentage.

    \b
    Examples:
    fetchez regions buffer -R -120/-119/34/35 --pct 10
    fetchez regions buffer -R seattle --x-buffer-value "(6/9)s" --x-increment "(1/9)s"
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        buffered_regions = [
            region.copy().buffer(
                pct=pct,
                x_bv=x_buffer_value,
                y_bv=y_buffer_value,
                x_inc=x_increment,
                y_inc=y_increment,
            )
            for region in regions
        ]
        emit_regions(buffered_regions, format, prefix, with_name=with_name, out=out)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("split", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
@click.option(
    "--size",
    required=True,
    help="Tile size in fetchez increments (e.g., 0.25d for 1/4 degree tiles).",
)
@click.option("--snap", is_flag=True, help="Snap the region to the given size")
@click.option(
    "--snap-to-nearest",
    is_flag=True,
    help="Snap the region to the given size using the nearest method",
)
def region_split(
    region_str,
    format,
    out,
    prefix,
    with_name,
    s_srs,
    t_srs,
    size,
    snap,
    snap_to_nearest,
):
    """Split a region into a GeoJSON tileset for batch processing.

    Example: fetchez region split -R loc:"California" --size 0.5 -O cali_tiles.geojson
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        tiles = [
            tile
            for region in regions
            for tile in region.chunk(
                chunk_size=region.increment(size),
                snap=snap or snap_to_nearest,
                snap_to_nearest=snap_to_nearest,
            )
        ]

        emit_regions(tiles, format, prefix, with_name=with_name, out=out)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("transform", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
def region_transform(region_str, format, out, prefix, with_name, s_srs, t_srs):
    """Transform a region to a new coordinate reference system.

    Densifies the boundary before projecting to ensure safe encapsulation.

    Example: fetchez region transform -R loc:"San Francisco" --t-srs EPSG:3857
    """

    try:
        regions = init_regions(
            region_str,
            t_srs=t_srs or s_srs or "EPSG:4326",
            default=s_srs or "EPSG:4326",
        )
        emit_regions(regions, format, prefix, with_name=with_name, out=out)
    except (ValueError, ProjError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("intersect", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
def region_intersect(region_str, format, out, prefix, with_name, s_srs, t_srs):
    """Return the region of intersection between given regions."""

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        intersection_region = regions[0].copy()
        for region in regions[1:]:
            if intersection_region is not None:
                intersection_region = intersection_region.intersection(
                    other=region, default=t_srs or "EPSG:4326"
                )

        if intersection_region is not None:
            emit_regions(
                [intersection_region], format, prefix, with_name=with_name, out=out
            )
            return 0

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    if intersection_region is None:
        click.echo("No overlapping region", err=True)
        raise click.exceptions.Exit(1)


@regions_group.command("merge", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
def region_merge(region_str, format, out, prefix, with_name, s_srs, t_srs):
    """Return the merged region of the given regions."""

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        merged_region = regions[0].copy()
        for region in regions[1:]:
            if merged_region is not None:
                merged_region = merged_region.merge(
                    other=region, default=t_srs or "EPSG:4326"
                )

        if merged_region is not None:
            emit_regions([merged_region], format, prefix, with_name=with_name, out=out)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("center", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
def region_center(region_str, format, out, prefix, with_name, s_srs, t_srs):
    """Return the center point of the region."""

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        for idx, region in enumerate(regions):
            region_name = named_region(region, prefix, idx)
            click.echo(f"{f'{region_name}: ' if with_name else ''}{region.center()}")

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("snap", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@source_srs_dec
@target_srs_dec
@click.option(
    "--step",
    required=True,
    help="Tile step in fetchez increments (e.g., 0.25d for 1/4 degree step).",
)
@click.option(
    "--to-nearest",
    is_flag=True,
    help="Snap to the nearest value, rather than up/down from min/max.",
)
def region_snap(
    region_str, format, out, prefix, with_name, s_srs, t_srs, step, to_nearest
):
    """Snap the region to the given step.

    Examples::

        fetchez region snap -R-80.3185973/-80.0685973/25.6491566/25.8991566 --step .25 --to-nearest
        fetchez region snap -R-80.3185973/-80.0685973/25.6491566/25.8991566 --step .25
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        snapped_regions = []
        for region in regions:
            snapped_regions.append(
                region.align(step=region.increment(step), to_nearest=to_nearest)
            )

        emit_regions(snapped_regions, format, prefix, with_name=with_name, out=out)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("grid", cls=FetchezMainCommand)
@region_dec
@source_srs_dec
@target_srs_dec
@click.option(
    "-I",
    "--increment",
    required=True,
    help="Grid resolution in Fetchez increment syntax. Use one value or an X/Y pair.",
)
@click.option(
    "--dtype",
    type=click.Choice(tuple(GRID_DTYPE_BYTES), case_sensitive=False),
    default="float32",
    show_default=True,
    help="Sample type used for the uncompressed array-size estimate.",
)
@click.option(
    "--bands",
    type=click.IntRange(min=1),
    default=1,
    show_default=True,
    help="Number of raster bands used for the uncompressed array-size estimate.",
)
@click.option(
    "--format",
    "-F",
    "output_format",
    type=click.Choice(("text", "json"), case_sensitive=False),
    default="text",
    show_default=True,
    help="Output as human-readable text or a JSON array.",
)
def region_grid(region_str, s_srs, t_srs, increment, dtype, bands, output_format):
    """Inspect a prospective raster grid without creating a raster.

    Grid dimensions use Region.geo_transform's historical grid-node rounding.
    The reported extent is reconstructed from the resulting geotransform and
    counts, so it may differ slightly from a non-aligned input extent.
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")
        summaries = [
            region_grid_summary(region, increment, dtype.lower(), bands)
            for region in regions
        ]
    except (ValueError, ProjError) as exc:
        raise click.ClickException(str(exc)) from exc

    if output_format == "json":
        click.echo(json.dumps(summaries, indent=2))
        return

    for index, summary in enumerate(summaries, start=1):
        click.echo(f"Region:       {index} of {len(summaries)}")
        click.echo(f"Input extent: {summary['input_region']}")
        click.echo(f"Extent:       {summary['extent']}")
        click.echo(f"CRS:          {summary['crs']}")
        click.echo(
            "Increment:    "
            f"{summary['increment'][0]:g} x {summary['increment'][1]:g} CRS units"
        )
        click.echo(f"Columns:      {summary['columns']}")
        click.echo(f"Rows:         {summary['rows']}")
        click.echo(f"Cells:        {summary['cells']}")
        click.echo(f"Bands:        {summary['bands']}")
        click.echo(f"Data type:    {summary['dtype']}")
        click.echo(f"Array size:   {summary['array_size']} (uncompressed)")
        click.echo(f"GeoTransform: {summary['geotransform']}")
        if index < len(summaries):
            click.echo("------")
