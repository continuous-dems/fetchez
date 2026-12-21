"""
fetchez.modules.nhd
~~~~~~~~~~~~~~~~~~~

USGS National Hydrography Dataset feature acquisition.
"""

from fetchez import cli
from fetchez.modules.arcgis_features import ArcGISFeatures


NHD_SERVICE = "https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer"

NHD_LAYERS = {
    "flowlines": 3,
    "areas": 8,
}


@cli.cli_opts(
    help_text="USGS NHDPlus HR hydrography features",
    layer="Hydrography layer: flowlines or areas",
    where="ArcGIS attribute filter",
    batch_size="Object IDs per feature request",
)
class NHD(ArcGISFeatures):
    name = "nhd"
    meta_category = "Hydrography"
    meta_desc = "USGS NHDPlus HR hydrography features"
    meta_agency = "USGS"
    meta_region = "USA"
    meta_license = "Public Domain (USGS)"
    meta_tags = [
        "usgs",
        "nhd",
        "hydrography",
        "rivers",
        "vector",
    ]
    meta_provides = ["vector"]
    meta_urls = {
        "service": NHD_SERVICE,
    }

    def __init__(
        self,
        layer="flowlines",
        where="1=1",
        batch_size=100,
        **kwargs,
    ):
        self.layer = str(layer).strip().lower()

        if self.layer not in NHD_LAYERS:
            raise ValueError(
                f"Unknown NHD layer: {layer}. Choose from {', '.join(NHD_LAYERS)}"
            )

        super().__init__(
            url=f"{NHD_SERVICE}/{NHD_LAYERS[self.layer]}/query",
            where=where,
            batch_size=batch_size,
            **kwargs,
        )
