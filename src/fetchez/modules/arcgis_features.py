"""
fetchez.modules.arcgis_features
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Fetch complete feature collections from ArcGIS layers with integer object IDs.
"""

from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

from filelock import FileLock

from fetchez import cli
from fetchez.core import DEFAULT_TRIES, FetchError
from fetchez.modules import FetchModule
from fetchez.utils import atomic_output
from fetchez.utils.identity import canonical_json
from fetchez.entry import set_contribution_id


def _digest(value):
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _feature_id(feature, field):
    properties = feature.get("properties") if isinstance(feature, dict) else None
    if (
        not isinstance(properties, dict)
        or feature.get("type") != "Feature"
        or "geometry" not in feature
    ):
        raise FetchError("ArcGIS layer returned an invalid GeoJSON feature")
    ids = [value for key, value in properties.items() if key.casefold() == field]
    if len(ids) != 1 or type(ids[0]) is not int:
        raise FetchError(f"ArcGIS feature has a missing or invalid {field} object ID")
    return ids[0]


def _receipt(features, field, request):
    ids = sorted(_feature_id(feature, field) for feature in features)
    if len(ids) != len(set(ids)):
        raise FetchError("ArcGIS collection contains duplicate object IDs")
    return {
        "schema": "ArcGISFeatureCollection/v1",
        "request": request,
        "object_id_field": field,
        "feature_count": len(ids),
        "id_inventory_sha256": _digest(ids),
        "features_sha256": _digest(features),
    }


@cli.cli_opts(
    help_text="Fetch all features in a region from an ArcGIS layer.",
    url="ArcGIS layer /query URL.",
    where="ArcGIS attribute filter (defaults to '1=1').",
    batch_size="Object IDs per feature request (1–200, defaults to 100).",
)
class ArcGISFeatures(FetchModule):
    name = "arcgis_features"
    meta_category = "Generic"
    meta_desc = "Verified ArcGIS feature collection for a region"
    meta_resolution = "Layer dependent"
    meta_license = "Layer dependent"
    meta_tags = ["arcgis", "vector", "geojson"]
    meta_provides = ["vector"]

    def __init__(self, url=None, where="1=1", batch_size=100, **kwargs):
        src_region = kwargs.get("src_region")
        if src_region is None or not src_region.valid_p():
            raise ValueError("arcgis_features requires a source region")

        self.url = str(url or "").rstrip("/")
        parts = urlsplit(self.url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.netloc
            or not parts.path.endswith("/query")
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "Specify an HTTP(S) ArcGIS layer /query URL without parameters"
            )
        self.where = str(where)
        self.batch_size = int(batch_size)
        if not 1 <= self.batch_size <= 200:
            raise ValueError("ArcGIS batch_size must be between 1 and 200")

        super().__init__(**kwargs)

        if not self.wgs_region.is_geographic_envelope():
            raise ValueError(
                "ArcGIS requires a valid, nonwrapping longitude/latitude envelope"
            )

        self.request = {
            "url": self.url,
            "where": self.where,
            "bbox": list(self.wgs_region.to_bbox()),
        }

    def run(self):
        self.results = []

        request_id = _digest(self.request)
        name = f"features_{request_id[:24]}.geojson"

        self.add_entry_to_results(
            self.url,
            name,
            "vector",
            hdatum="EPSG:4326",
            format="GeoJSON",
            metadata={
                "arcgis_request": self.request.copy(),
            },
        )

        set_contribution_id(
            self.results[-1],
            "arcgis_request",
            request_id,
        )

        return self

    def _collect(self, client, retries):
        def query(params):
            with client.fetch_req(
                params=params, tries=retries, timeout=10, read_timeout=30
            ) as response:
                data = response.json()
            if not isinstance(data, dict) or "error" in data:
                raise FetchError(f"ArcGIS query failed: {data}")
            if data.get("exceededTransferLimit"):
                raise FetchError("ArcGIS query exceeded the transfer limit")
            return data

        inventory = query(
            {
                "where": self.where,
                "geometry": ",".join(map(str, self.request["bbox"])),
                "geometryType": "esriGeometryEnvelope",
                "spatialRel": "esriSpatialRelIntersects",
                "inSR": "4326",
                "returnIdsOnly": "true",
                "f": "json",
            }
        )
        field = inventory.get("objectIdFieldName")
        ids = inventory.get("objectIds")
        # ArcGIS may report a complete empty selection as null or an empty array.
        if "objectIds" in inventory and ids is None:
            ids = []
        if (
            not isinstance(field, str)
            or not field
            or not isinstance(ids, list)
            or any(type(key) is not int for key in ids)
            or len(set(ids)) != len(ids)
        ):
            raise FetchError(
                "ArcGIS did not return a complete integer object ID inventory"
            )
        field = field.casefold()
        ids.sort()

        features = []
        for start in range(0, len(ids), self.batch_size):
            batch = ids[start : start + self.batch_size]
            data = query(
                {
                    "objectIds": ",".join(map(str, batch)),
                    "outFields": "*",
                    "returnGeometry": "true",
                    "outSR": "4326",
                    "f": "geojson",
                }
            )
            chunk = data.get("features")
            if data.get("type") != "FeatureCollection" or not isinstance(chunk, list):
                raise FetchError(
                    "ArcGIS layer did not return a GeoJSON FeatureCollection"
                )
            by_id = {_feature_id(feature, field): feature for feature in chunk}
            if len(by_id) != len(chunk) or by_id.keys() != set(batch):
                raise FetchError(
                    "ArcGIS feature batch does not match the requested object IDs"
                )
            features.extend(by_id[key] for key in batch)
        return features, field

    def fetch_entry(self, entry, check_size=True, retries=DEFAULT_TRIES, verbose=True):
        path = Path(entry["dst_fn"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(f"{path}.lock", timeout=300):
            if path.exists() and not self.overwrite:
                with path.open(encoding="utf-8") as stream:
                    data = json.load(stream)
                meta = data.get("fetchez") if isinstance(data, dict) else None
                if (
                    not isinstance(meta, dict)
                    or data.get("type") != "FeatureCollection"
                    or not isinstance(data.get("features"), list)
                    or not isinstance(meta.get("object_id_field"), str)
                    or meta
                    != _receipt(data["features"], meta["object_id_field"], self.request)
                ):
                    raise FetchError(
                        f"Invalid ArcGIS cache entry: {path}. Rerun with --overwrite."
                    )
            else:
                client = self.make_fetch(self.url)
                with client.session:
                    features, field = self._collect(client, retries)
                meta = _receipt(features, field, self.request)
                data = {
                    "type": "FeatureCollection",
                    "features": features,
                    "fetchez": meta,
                }
                with atomic_output(path) as temporary:
                    temporary.write_text(
                        json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n",
                        encoding="utf-8",
                    )
        entry["metadata"]["arcgis"] = meta
        entry["status"] = 0
        return 0
