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
from fetchez.spatial import yield_parsed_regions

REGION_COMMANDS = ["echo", "buffer", "split", "transform"]


def region_dec(f):
    """Click Decorator to share standard region argument."""

    f = click.option(
        "-R",
        "--region",
        "region_str",
        help="Bounding box (W/E/S/N)",
        hidden=False,
        required=True,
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


def emit_regions(regions, format, prefix, with_name=False, out=None):
    """Write regions in the requested output representation."""

    for region, feat_name in yield_parsed_regions(regions):
        prefix_name = f"{prefix}_{feat_name}: " if (feat_name and with_name) else ""
        click.echo(f"{prefix_name}{region.format(format)}")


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


@regions_group.command("echo", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
def region_echo(region_str, format, out, prefix, with_name):
    """Parse a region and echo it to stdout.

    Useful for geocoding a location and piping it to another command.
    Example: globato region echo --region loc:"San Diego, CA" -F wkt
    """

    try:
        if out is not None:
            regions_to_geojson(region_str, prefix, out=out)
        else:
            emit_regions(region_str, format, prefix, with_name=with_name)

    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)


@regions_group.command("buffer", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@click.option(
    "--pct",
    type=float,
    default=5.0,
    help="Percentage to buffer the region (default: 5.0).",
)
# @click.pass_context
def region_buffer(region_str, format, out, prefix, with_name, pct):
    """Expand a bounding box by a given percentage.

    Example: fetchez regions --region -120/-119/34/35 buffer --pct 10
    """

    try:
        regions = []
        for region, _feat_name in yield_parsed_regions(region_str):
            regions.append(region.copy().buffer(pct=pct))

        if out is not None:
            regions_to_geojson(regions, prefix, out=out)
        else:
            emit_regions(regions, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("split", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@click.option(
    "--size",
    type=float,
    required=True,
    help="Tile size in decimal degrees (e.g., 0.25 for 1/4 degree tiles).",
)
def region_split(region_str, format, out, prefix, with_name, size):
    """Split a region into a GeoJSON tileset for batch processing.

    Example: fetchez region split loc:"California" --size 0.5 -O cali_tiles.geojson
    """

    try:
        regions = []
        for region, _ in yield_parsed_regions(region_str):
            for tile in region.chunk(chunk_size=size):
                regions.append(tile)

        if out is not None:
            regions_to_geojson(regions, prefix, out=out)
        else:
            emit_regions(regions, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@regions_group.command("transform", cls=FetchezMainCommand)
@region_dec
@format_dec
@out_dec
@prefix_dec
@with_name_dec
@click.option(
    "--t-srs", required=True, help="Target spatial reference system (e.g., EPSG:3857)."
)
@click.option(
    "--s-srs",
    default="EPSG:4326",
    help="Source spatial reference system (default: EPSG:4326).",
)
def region_transform(region_str, format, out, prefix, with_name, t_srs, s_srs):
    """Transform a region to a new coordinate reference system.

    Densifies the boundary before projecting to ensure safe encapsulation.

    Example: fetchez region transform -R loc:"San Francisco" --t-srs EPSG:3857
    """

    try:
        regions = []
        for region, _feat_name in yield_parsed_regions(region_str):
            regions.append(
                region.copy().warp(
                    dst_srs=t_srs,
                    default=s_srs if s_srs is not None else "EPSG:4326",
                )
            )

        if out is not None:
            regions_to_geojson(regions, prefix, out=out)
        else:
            emit_regions(regions, format, prefix, with_name=with_name)

    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
