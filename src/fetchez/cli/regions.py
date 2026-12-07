#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.cli.regions
~~~~~~~~~~~~~~~~~~~

Spatial management commands for generating, formatting, and splitting bounding boxes.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import sys
import click
import json

from fetchez.cli.utils import FetchezMainGroup, FetchezMainCommand
from fetchez.spatial import yield_parsed_regions, parse_region, parse_increments

REGION_COMMANDS = [
    "info",
    "echo",
    "buffer",
    "split",
    "transform",
    "intersect",
    "merge",
    "snap",
]


def region_dec(f):
    """Click Decorator to share standard region argument."""

    f = click.option(
        "-R",
        "--region",
        "region_str",
        help="Bounding box (W/E/S/N)",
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


def target_srs_dec(f):
    f = click.option(
        "--t-srs", help="Target spatial reference system (e.g., EPSG:3857)."
    )(f)
    return f


def named_region(region, format, prefix, feat_name, with_name=False):
    prefix_name = f"{prefix}_{feat_name}" if (feat_name and with_name) else ""
    return prefix_name


def emit_regions(regions, format, prefix, with_name=False, out=None):
    """Write regions in the requested output representation."""

    for region, feat_name in yield_parsed_regions(regions):
        region_name = named_region(
            region, format, prefix, feat_name, with_name=with_name
        )
        region_formatted = region.format(format)

        if with_name:
            click.echo(f"{region_name}: {region_formatted}")
        else:
            click.echo(region_formatted)


def regions_to_geojson(regions, prefix, out=None):
    features = []
    for region, feat_name in yield_parsed_regions(regions):
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "NAME": f"{prefix}_{feat_name}",
                    "w": region.xmin,
                    "e": region.xmax,
                    "s": region.ymin,
                    "n": region.ymax,
                },
                "geometry": region.to_geojson_geometry(),
            }
        )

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


def warp_regions(regions, t_srs, default="EPSG:4326"):
    warped_regions = []
    for region, _feat_name in yield_parsed_regions(regions):
        warped_regions.append(
            region.copy().warp(
                dst_srs=t_srs or "EPSG:4326",
                default=default,
            )
        )
    return warped_regions


def init_regions(regions, t_srs=None, default="EPSG:4326"):
    if t_srs is not None:
        parsed_regions = warp_regions(regions, t_srs, default=default)
    else:
        parsed_regions = parse_region(regions)

    return parsed_regions


@click.version_option(package_name="fetchez")
@click.group(
    cls=FetchezMainGroup,
    name="region",
    fetchez_commands=REGION_COMMANDS,
)
def regions_group():  # ctx, region_str):
    """Generate and manipulate spatial bounding boxes and tilesets.

    \b
    Region Formats:
      xmin/xmax/ymin/ymax      : Bounding box
      loc:"City,State"         : Geocode place name
      file.geojson             : Bounding box(es) of vector file
    """

    pass


@regions_group.command("info", cls=FetchezMainCommand)
@region_dec
@format_dec
@prefix_dec
@with_name_dec
@target_srs_dec
@click.option(
    "--want-json",
    is_flag=True,
    help="Output information as json",
)
def region_info(region_str, format, prefix, with_name, t_srs, want_json):
    """Parse a region and return information about it"""

    regions_info = {}
    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")

        for region, feat_name in yield_parsed_regions(regions):
            region_name = named_region(
                region, format, prefix, feat_name, with_name=with_name
            )
            regions_info.setdefault(region_name, {})
            regions_info[region_name].setdefault("region", region.format(format))
            regions_info[region_name].setdefault("CRS", region.get_crs().to_epsg())
            regions_info[region_name].setdefault("w", region.w)
            regions_info[region_name].setdefault("e", region.e)
            regions_info[region_name].setdefault("s", region.s)
            regions_info[region_name].setdefault("n", region.n)
            regions_info[region_name].setdefault("center", region.center())
            regions_info[region_name].setdefault("valid", region.valid_p())
            regions_info[region_name].setdefault(
                "geographic", region.is_geographic_envelope()
            )
            regions_info[region_name].setdefault(
                "wgs_region",
                region.copy()
                .warp(
                    dst_srs="EPSG:4326",
                    default="EPSG:4326",
                )
                .format(format),
            )

        if want_json:
            click.echo(json.dumps(regions_info, indent=2))
        else:
            for key, _value in regions_info.items():
                click.echo(f"name: {key}")
                for k, v in regions_info.get(key).items():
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
@target_srs_dec
def region_echo(region_str, format, out, prefix, with_name, t_srs):
    """Parse a region and echo it to stdout.

    Useful for geocoding a location and piping it to another command.
    Example: globato region echo --region loc:"San Diego, CA" -F wkt
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")

        if out is not None:
            regions_to_geojson(regions, prefix, out=out)
        else:
            emit_regions(regions, format, prefix, with_name=with_name)

    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)


@regions_group.command("buffer", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@target_srs_dec
@click.option(
    "--pct",
    type=float,
    default=5.0,
    help="Percentage to buffer the region (default: 5.0).",
)
# @click.pass_context
def region_buffer(region_str, format, out, prefix, with_name, t_srs, pct):
    """Expand a bounding box by a given percentage.

    Example: fetchez regions --region -120/-119/34/35 buffer --pct 10
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs)

        buffered_regions = [region.copy().buffer(pct=pct) for region in regions]

        if out is not None:
            regions_to_geojson(buffered_regions, prefix, out=out)
        else:
            emit_regions(buffered_regions, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("split", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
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
    region_str, format, out, prefix, with_name, t_srs, size, snap, snap_to_nearest
):
    """Split a region into a GeoJSON tileset for batch processing.

    Example: fetchez region split loc:"California" --size 0.5 -O cali_tiles.geojson
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")
        chunk_size = parse_increments(size)

        tiles = [
            tile
            for region in regions
            for tile in region.chunk(
                chunk_size=chunk_size,
                snap=snap or snap_to_nearest,
                snap_to_nearest=snap_to_nearest,
            )
        ]

        if out is not None:
            regions_to_geojson(tiles, prefix, out=out)
        else:
            emit_regions(tiles, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("transform", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@target_srs_dec
@click.option(
    "--s-srs",
    default=None,
    help="Source spatial reference system.",
)
def region_transform(region_str, format, out, prefix, with_name, t_srs, s_srs):
    """Transform a region to a new coordinate reference system.

    Densifies the boundary before projecting to ensure safe encapsulation.

    Example: fetchez region transform -R loc:"San Francisco" --t-srs EPSG:3857
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default=s_srs or "EPSG:4326")

        if out is not None:
            regions_to_geojson(regions, prefix, out=out)
        else:
            emit_regions(regions, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("intersect", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@target_srs_dec
def region_intersect(region_str, format, out, prefix, with_name, t_srs):
    """Return the region of intersection between given regions."""

    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")

        intersection_region = regions[0].copy()
        for region in regions[1:]:
            if intersection_region is not None:
                intersection_region = intersection_region.intersection(
                    other=region, default=t_srs or "EPSG:4326"
                )

        if intersection_region is not None:
            if out is not None:
                regions_to_geojson([intersection_region], prefix, out=out)
            else:
                emit_regions([intersection_region], format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("merge", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@target_srs_dec
def region_merge(region_str, format, out, prefix, with_name, t_srs):
    """Return the merged region of the given regions."""

    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")

        merged_region = regions[0].copy()
        for region in regions[1:]:
            if merged_region is not None:
                merged_region = merged_region.merge(
                    other=region, default=t_srs or "EPSG:4326"
                )

        if merged_region is not None:
            if out is not None:
                regions_to_geojson([merged_region], prefix, out=out)
            else:
                emit_regions([merged_region], format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("center", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@target_srs_dec
def region_center(region_str, format, out, prefix, with_name, t_srs):
    """Return the merged region of the given regions."""

    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")

        for region in regions:
            region_name = named_region(
                region, format, prefix, region.format("fn"), with_name=with_name
            )
            click.echo(f"{f'{region_name}: ' if with_name else ''}{region.center()}")

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("snap", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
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
def region_snap(region_str, format, out, prefix, with_name, t_srs, step, to_nearest):
    """Snap the region to the given step.

    \b
    e.g.
    snap -R-80.3185973/-80.0685973/25.6491566/25.8991566 --step .25 --to-nearest
    -R-80.25/-80.0/25.75/26.0

    snap -R-80.3185973/-80.0685973/25.6491566/25.8991566 --step .25
    -R-80.5/-80.0/25.5/26.0
    """

    try:
        regions = init_regions(region_str, t_srs=t_srs, default="EPSG:4326")

        snapped_regions = []
        chunk_step = parse_increments(step)
        for region in regions:
            snapped_regions.append(region.align(step=chunk_step, to_nearest=to_nearest))

        if out is not None:
            regions_to_geojson(snapped_regions, prefix, out=out)
        else:
            emit_regions(snapped_regions, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
