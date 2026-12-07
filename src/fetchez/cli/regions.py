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


@click.version_option(package_name="fetchez")
@click.group(
    cls=FetchezMainGroup,
    name="region",
    fetchez_commands=REGION_COMMANDS,
)
# @click.option(
#     "-R",
#     "--region",
#     "region_str",
#     # required=True,
#     help="Bounding box (W/E/S/N) or location string, or geojson file.",
# )
# @region_dec
# @click.pass_context
def regions_group():  # ctx, region_str):
    """Generate and manipulate spatial bounding boxes and tilesets.

    \b
    Region Formats:
      xmin/xmax/ymin/ymax      : Bounding box
      loc:"City,State"         : Geocode place name
      file.geojson             : Bounding box(es) of vector file
    """

    # ctx.ensure_object(dict)
    # ctx.obj["region_str"] = region_str

    pass


@regions_group.command("echo", cls=FetchezMainCommand)
@region_dec
@click.option(
    "--format",
    "-F",
    type=click.Choice(["gmt", "bbox", "wkt", "geojson", "fn"]),
    default="gmt",
    help="Output format.",
)
@click.option(
    "--prefix",
    default="tile",
    help="Prefix for the generated tile names (default: 'tile').",
)
@click.option(
    "--with-name",
    is_flag=True,
    help="Include generated tile name.",
)
# @click.pass_context
def region_echo(region_str, format, prefix, with_name):
    """Parse a region and echo it to stdout.

    Useful for geocoding a location and piping it to another command.
    Example: globato region echo --region loc:"San Diego, CA" -F wkt
    """

    # region_str = region_str or ctx.obj.get("region_str")
    try:
        for region, feat_name in yield_parsed_regions(region_str):
            prefix_name = f"{prefix}_{feat_name}: " if (feat_name and with_name) else ""
            click.echo(f"{prefix_name}{region.format(format)}")

    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)

    # except AttributeError as e:
    #     click.echo(ctx.get_help())
    #     click.secho(str(e), fg="red", err=True)


@regions_group.command("buffer", cls=FetchezMainCommand)
@region_dec
@click.option(
    "--pct",
    type=float,
    default=5.0,
    help="Percentage to buffer the region (default: 5.0).",
)
@click.option(
    "--format",
    "-F",
    type=click.Choice(["gmt", "bbox", "wkt", "geojson", "fn"]),
    default="gmt",
)
@click.option(
    "--prefix",
    default="tile",
    help="Prefix for the generated tile names (default: 'tile').",
)
@click.option(
    "--with-name",
    is_flag=True,
    help="Include generated tile name.",
)
# @click.pass_context
def region_buffer(region_str, pct, format, prefix, with_name):
    """Expand a bounding box by a given percentage.

    Example: fetchez regions --region -120/-119/34/35 buffer --pct 10
    """

    # region_str = ctx.obj.get("region_str")
    try:
        for region, feat_name in yield_parsed_regions(region_str):
            prefix_name = f"{prefix}_{feat_name}: " if (feat_name and with_name) else ""
            buffered = region.copy().buffer(pct=pct)
            click.echo(f"{prefix_name}{buffered.format(format)}")

    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)


@regions_group.command("split", cls=FetchezMainCommand)
@region_dec
@click.option(
    "--size",
    type=float,
    required=True,
    help="Tile size in decimal degrees (e.g., 0.25 for 1/4 degree tiles).",
)
@click.option(
    "--out", "-O", required=True, help="Output GeoJSON file to save the tileset."
)
@click.option(
    "--prefix",
    default="tile",
    help="Prefix for the generated tile names (default: 'tile').",
)
@click.option(
    "--with-name",
    is_flag=True,
    help="Include generated tile name.",
)
# @click.pass_context
def region_split(region_str, size, out, prefix, with_name):
    """Split a region into a GeoJSON tileset for batch processing.

    Example: fetchez region split loc:"California" --size 0.5 -O cali_tiles.geojson
    """

    # region_str = ctx.obj.get("region_str")
    try:
        features = []
        for region, _ in yield_parsed_regions(region_str):
            for tile in region.chunk(chunk_size=size):
                features.append(
                    {
                        "type": "Feature",
                        "properties": {
                            "NAME": f"{prefix}_{tile.format('fn')}",
                            "w": tile.xmin,
                            "e": tile.xmax,
                            "s": tile.ymin,
                            "n": tile.ymax,
                        },
                        "geometry": tile.to_geojson_geometry(),
                    }
                )

        feature_collection = {"type": "FeatureCollection", "features": features}

        with open(out, "w") as f:
            json.dump(feature_collection, f, indent=2)

        click.secho(
            f"Generated {len(features)} tiles and saved to: {out}",
            fg="green",
            err=True,
        )
        click.echo(f"Run these using: fetchez run my_recipe.yaml {out}", err=True)

    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)


@regions_group.command("transform", cls=FetchezMainCommand)
@region_dec
@click.option(
    "--t-srs", required=True, help="Target spatial reference system (e.g., EPSG:3857)."
)
@click.option(
    "--s-srs",
    default="EPSG:4326",
    help="Source spatial reference system (default: EPSG:4326).",
)
@click.option(
    "--format",
    "-F",
    type=click.Choice(["gmt", "bbox", "wkt", "geojson", "fn"]),
    default="gmt",
    help="Output format.",
)
@click.option(
    "--prefix",
    default="tile",
    help="Prefix for the generated tile names (default: 'tile').",
)
@click.option(
    "--with-name",
    is_flag=True,
    help="Include generated tile name.",
)
# @click.pass_context
def region_transform(region_str, t_srs, s_srs, format, prefix, with_name):
    """Transform a region to a new coordinate reference system.

    Densifies the boundary before projecting to ensure safe encapsulation.

    Example: fetchez region transform -R loc:"San Francisco" --t-srs EPSG:3857
    """

    # region_str = ctx.obj.get("region_str")
    try:
        for region, feat_name in yield_parsed_regions(region_str):
            prefix_name = f"{prefix}_{feat_name}: " if (feat_name and with_name) else ""
            warped = region.copy().warp(
                dst_srs=t_srs,
                default=s_srs if s_srs is not None else "EPSG:4326",
            )
            click.echo(f"{prefix_name}{warped.format(format)}")

    except ValueError as e:
        click.secho(str(e), fg="red", err=True)
        sys.exit(1)
