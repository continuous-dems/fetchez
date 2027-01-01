#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.core
~~~~~~~~~~~~~

This module is the core of the Fetchez library.

It handles the initialization of fetchers, connection pooling,
threading, and the base FetchModule class.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import os
import random
import zlib
import time
import base64
import threading
import netrc
import io
import logging
import re
import collections
from pathlib import Path
from tqdm.auto import tqdm
import urllib.parse
from urllib.error import HTTPError
import urllib3.exceptions
from urllib.request import Request, build_opener, HTTPCookieProcessor, url2pathname
from typing import List, Dict, Optional, Any, Tuple
from dataclasses import dataclass, field
import concurrent.futures
import operator

import requests
import lxml.etree
import lxml.html as lh
import filelock

from . import utils
from .hooks import FetchHook
from .entry import entry_copy
from .artifacts import Artifact as Artifact
from .artifacts import ArtifactCatalog as ArtifactCatalog

from . import __version__


CUDEM_USER_AGENT = f"Fetchez/{__version__}"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0"
)
R_HEADERS = {"User-Agent": DEFAULT_USER_AGENT}

NAMESPACES = {
    "gmd": "http://www.isotc211.org/2005/gmd",
    "gmi": "http://www.isotc211.org/2005/gmi",
    "gco": "http://www.isotc211.org/2005/gco",
    "gml": "http://www.isotc211.org/2005/gml",
    "th": "http://www.unidata.ucar.edu/namespaces/thredds/InvCatalog/v1.0",
    "wms": "http://www.opengis.net/wms",
}

logger = logging.getLogger(__name__)


def _stream_gzip_response(
    response,
    output,
    chunk_size=8192,
    check_cancelled=None,
    progress=None,
):
    """Stream a gzip-encoded HTTP response into a decoded output file.

    Decodes here, not in urllib3, because urllib3 accepts a truncated gzip
    stream when the response has no Content-Length. Supports concatenated gzip
    members and returns the number of encoded bytes received.
    """
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    encoded_size = 0

    try:
        for chunk in response.raw.stream(chunk_size, decode_content=False):
            if check_cancelled is not None:
                check_cancelled()

            if not chunk:
                continue

            encoded_size += len(chunk)
            if progress is not None:
                progress(len(chunk))
            pending = chunk

            while pending:
                if decompressor is None:
                    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)

                decoded = decompressor.decompress(pending)

                if decoded:
                    output.write(decoded)

                if decompressor.eof:
                    remaining = decompressor.flush()

                    if remaining:
                        output.write(remaining)

                    # Any unused bytes may contain another gzip member.
                    pending = decompressor.unused_data
                    decompressor = None
                else:
                    pending = b""

    except urllib3.exceptions.HTTPError as exc:
        raise IncompleteDownloadError(
            "Connection interrupted while reading gzip response"
        ) from exc

    # A stream must finish at the end of a complete gzip member.
    if decompressor is not None:
        raise IncompleteDownloadError("Incomplete gzip response")

    return encoded_size


# Content-Encoding values that urllib3 may decode.
_CONTENT_CODINGS = {"gzip", "x-gzip", "deflate", "br", "zstd"}

# Retry policy for transient failures: exponential backoff with full jitter.
# The wait before retry n is uniform in [0, min(RETRY_BACKOFF_CAP, 2**n)] seconds,
# so parallel processes do not retry in lockstep. Ten tries wait about seven minutes
# on average (at most thirteen and a half), long enough to outlast a short block.
DEFAULT_TRIES = 10
RETRY_BACKOFF_CAP = 300

HOOK_LOCK = threading.Lock()


class FetchezError(Exception):
    """Base exception for Fetchez runtime errors."""


class FetchError(FetchezError):
    """A resource could not be acquired."""


class FetchHTTPError(FetchError):
    """An unsuccessful HTTP response."""

    def __init__(
        self,
        message,
        *,
        status_code,
        response_excerpt=None,
    ):
        super().__init__(message)

        self.status_code = status_code
        self.response_excerpt = response_excerpt


class FetchCancelled(FetchezError):
    """An acquisition or workflow was cancelled."""


class FetchLockTimeout(FetchError):
    """Timed out waiting for a download lock."""


class HookExecutionError(FetchezError):
    """A processing hook failed."""


class PipelineExecutionError(FetchezError):
    """The pipeline could not complete successfully."""


class RetryRangeReset(Exception):
    """Retry once after discarding an invalid Range request."""


class IncompleteDownloadError(Exception):
    """A remote transfer ended before the expected byte count."""


class FetchRetryExhausted(FetchError):
    def __init__(self, url, attempts, cause):
        self.url = url
        self.attempts = attempts
        self.cause = cause

        super().__init__(
            f"Failed to fetch {url} after {attempts} attempts: "
            f"{type(cause).__name__}: {cause}"
        )


class RecursivePipelineError(PipelineExecutionError):
    """A pipeline attempted to invoke itself recursively."""


class RemoteResourceChanged(FetchError):
    """A remote resource changed during random-access reading."""


# =============================================================================
# Helper Functions
# =============================================================================
def fetches_callback(r: List[Any]):
    """Default callback for fetches processes.
    r: [url, local-fn, data-type, fetch-status-or-error-code]
    """

    pass


def _has_header(headers, name) -> bool:
    return any(key.lower() == name.lower() for key in headers)


def _session_sets_header(session_headers, name) -> bool:
    """Whether the caller set a header on a session.

    A value counts only if it differs from the default that Requests puts on
    every session.
    """

    default = requests.utils.default_headers().get(name)
    return any(
        key.lower() == name.lower() and value not in (None, default)
        for key, value in session_headers.items()
    )


def _explicit_accept_encoding(headers, session_headers) -> bool:
    """Whether the caller chose an Accept-Encoding for a file download."""

    return _has_header(headers, "Accept-Encoding") or _session_sets_header(
        session_headers, "Accept-Encoding"
    )


def _keep_authorization(request):
    """Request auth that leaves the Authorization header as it is."""

    return request


def validate_content_range(response, expected_start):
    header = response.headers.get("Content-Range", "")

    try:
        unit, value = header.split(" ", 1)
        range_part, total_part = value.split("/", 1)
        start_str, end_str = range_part.split("-", 1)

        start = int(start_str)
        end = int(end_str)
        total = int(total_part)

    except (ValueError, AttributeError) as exc:
        raise FetchError(f"Malformed Content-Range: {header!r}") from exc

    if unit.lower() != "bytes":
        raise FetchError(f"Invalid Content-Range unit: {unit}")

    if not (0 <= start <= end < total):
        raise FetchError(f"Invalid Content-Range bounds: {header}")

    if start != expected_start:
        raise FetchError(f"Resume mismatch: expected {expected_start}, got {start}")

    return total


def mark_entry_failed(entry, exc, *, stage, hook=None):
    entry["status"] = "failed"
    entry["error_message"] = str(exc)
    entry["error"] = {
        "stage": stage,
        "type": type(exc).__name__,
        "message": str(exc),
    }

    if hook is not None:
        entry["error"]["hook"] = hook


def urlencode_(opts: Dict) -> str:
    """Encode `opts` for use in a URL."""

    return urllib.parse.urlencode(opts)


def urlencode(opts: Dict, doseq: bool = True) -> str:
    """Encode `opts` for use in a URL.

    Args:
        opts: Dictionary of query parameters.
        doseq: If True, lists in values are encoded as separate parameters
               (e.g., {'a': [1, 2]} -> 'a=1&a=2').
    """

    return urllib.parse.urlencode(opts, doseq=doseq)


def xml2py(node) -> Optional[Dict]:
    """Parse an xml file into a python dictionary."""

    texts: Dict[Any, Any] = {}
    if node is None:
        return None

    for child in list(node):
        child_key = lxml.etree.QName(child).localname
        if "name" in child.attrib:
            child_key = child.attrib["name"]

        href = child.attrib.get("{http://www.w3.org/1999/xlink}href")

        if child.text is None or child.text.strip() == "":
            if href is not None:
                if child_key in texts:
                    texts[child_key].append(href)
                else:
                    texts[child_key] = [href]
            else:
                if child_key in texts:
                    ck = xml2py(child)
                    if ck:
                        first_key = list(ck.keys())[0]
                        texts[child_key][first_key].update(ck[first_key])
                else:
                    texts[child_key] = xml2py(child)
        else:
            if child_key in texts:
                texts[child_key].append(child.text)
            else:
                texts[child_key] = [child.text]

    return texts


def get_userpass(
    authenticator_url: str,
    env_user: Optional[str] = None,
    env_pass: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Retrieve username and password from netrc for a given URL."""

    # Environmental Variables
    if env_user and env_pass:
        _user = os.environ.get(env_user)
        _pass = os.environ.get(env_pass)
        if _user and _pass:
            return _user, _pass

    # .netrc
    username = None
    password = None
    try:
        info = netrc.netrc()
        host_auth = urllib.parse.urlparse(authenticator_url).hostname
        if host_auth is not None:
            auth_results = info.authenticators(host_auth)
            if auth_results is not None:
                username, _, password = auth_results
    except Exception as exc:
        if "No such file" not in str(exc):
            logger.error(f"Failed to parse netrc: {exc}")
        username = None
        password = None

    return username, password


def get_raw_credentials(
    url: Optional[str] = None,
    authenticator_url: str = "https://urs.earthdata.nasa.gov",
    env_user: Optional[str] = None,
    env_pass: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Get raw (username, password) from .netrc or interactive prompt.
    Optionally validate against an HTTP `url`.
    """

    credentials_valid = False
    errprefix = ""

    username, password = get_userpass(
        authenticator_url, env_user=env_user, env_pass=env_pass
    )

    while not credentials_valid:
        if not username or not password:
            logger.info("\n--- Authentication Required ---")
            logger.info(f"Destination: {authenticator_url}")
            logger.info("Please enter your credentials. If you don't have an account,")
            logger.info(f"register at: {authenticator_url}\n")

            username = utils.get_username()
            password = utils.get_password()

        if not url:
            # If no validation URL is provided, trust the input and return immediately
            return username, password

        # Validate credentials against the provided test URL
        cred_str = f"{username}:{password}"
        encoded_creds = base64.b64encode(cred_str.encode("utf-8")).decode("utf-8")

        try:
            req = Request(url)
            req.add_header("Authorization", f"Basic {encoded_creds}")
            opener = build_opener(HTTPCookieProcessor())
            opener.open(req)
            credentials_valid = True
        except HTTPError:
            logger.error(f"{errprefix}Incorrect username or password")
            errprefix = ""
            # Wipe variables so the next loop forces a manual prompt
            username = None
            password = None

    return username, password


def get_credentials(
    url: Optional[str] = None,
    authenticator_url: str = "https://urs.earthdata.nasa.gov",
    env_user: Optional[str] = None,
    env_pass: Optional[str] = None,
) -> Optional[str]:
    """Wrapper for get_raw_credentials that returns a Base64 Basic Auth string."""

    username, password = get_raw_credentials(
        url, authenticator_url, env_user=env_user, env_pass=env_pass
    )

    if username and password:
        cred_str = f"{username}:{password}"
        return base64.b64encode(cred_str.encode("utf-8")).decode("utf-8")

    return None


# =============================================================================
# XML / ISO Metadata Helper
# =============================================================================
class iso_xml:
    """Helper class for parsing ISO 19115 XML Metadata."""

    def __init__(self, url=None, xml=None, timeout=20, read_timeout=60):
        self.url = url
        self.xml_doc = None
        self.namespaces = {
            "gmd": "http://www.isotc211.org/2005/gmd",
            "gco": "http://www.isotc211.org/2005/gco",
            "gml": "http://www.opengis.net/gml",
            "gml32": "http://www.opengis.net/gml/3.2",
            "xlink": "http://www.w3.org/1999/xlink",
            "gmi": "http://www.isotc211.org/2005/gmi",
        }

        if self.url is not None:
            with Fetch(self.url).fetch_req(
                timeout=timeout, read_timeout=read_timeout
            ) as req:
                # req = Fetch(self.url).fetch_req(timeout=timeout, read_timeout=read_timeout)
                if req and req.status_code == 200:
                    self._parse(req.content)
        elif xml is not None:
            self._parse(xml)

    def _parse(self, content):
        try:
            # Use recover=True to handle slight XML errors
            parser = lxml.etree.XMLParser(recover=True)
            self.xml_doc = lxml.etree.fromstring(content, parser=parser)
        except Exception as exc:
            logger.error(f"XML Parsing failed: {exc}")
            self.xml_doc = None

    def _xpath_get(self, xpath_str):
        """Helper to safely get first text result of xpath."""

        if self.xml_doc is None:
            return None
        try:
            res = self.xml_doc.xpath(xpath_str, namespaces=self.namespaces)
            if res:
                if isinstance(res[0], str):
                    return str(res[0]).strip()
                if hasattr(res[0], "text"):
                    return str(res[0].text).strip()
            return None
        except Exception:
            return None

    def title(self):
        """Extract Title."""

        return self._xpath_get(
            ".//gmd:identificationInfo//gmd:citation//gmd:title/gco:CharacterString"
        )

    def abstract(self):
        """Extract Abstract."""

        return self._xpath_get(
            ".//gmd:identificationInfo//gmd:abstract/gco:CharacterString"
        )

    def date(self):
        """Extract Date."""

        d = self._xpath_get(".//gmd:date/gco:Date")
        if not d:
            d = self._xpath_get(".//gmd:date/gco:DateTime")
        return d

    def linkages(self):
        """Extract first valid download URL (specifically looking for Zips/Data)."""

        if self.xml_doc is None:
            return None

        try:
            urls = self.xml_doc.xpath(
                ".//gmd:distributionInfo//gmd:URL/text() | .//gmd:distributionInfo//gmd:linkage/gco:CharacterString/text()",
                namespaces=self.namespaces,
            )
            for u in urls:
                u = u.strip()
                # we want zip files (actual data) over metadata links
                if ".zip" in u.lower():
                    return u

            # return first URL if no zip found
            if urls:
                return urls[0].strip()

        except Exception:
            pass
        return None

    def polygon(self, geom=True):
        """Extract Bounding Box and return GeoJSON Polygon."""

        if self.xml_doc is None:
            return None

        out_poly = []
        try:
            # Standard ISO 19115 EX_GeographicBoundingBox
            w_node = self._xpath_get(".//gmd:westBoundLongitude/gco:Decimal")
            e_node = self._xpath_get(".//gmd:eastBoundLongitude/gco:Decimal")
            s_node = self._xpath_get(".//gmd:southBoundLatitude/gco:Decimal")
            n_node = self._xpath_get(".//gmd:northBoundLatitude/gco:Decimal")

            # Legacy FGDC CSDGM Bounding Box
            fgdc_w = self._xpath_get(".//westbc")
            fgdc_e = self._xpath_get(".//eastbc")
            fgdc_s = self._xpath_get(".//southbc")
            fgdc_n = self._xpath_get(".//northbc")

            if all(v is not None for v in [w_node, e_node, s_node, n_node]):
                w, e = float(w_node), float(e_node)
                s, n = float(s_node), float(n_node)
                out_poly = [[w, s], [e, s], [e, n], [w, n], [w, s]]

            elif all(v is not None for v in [fgdc_w, fgdc_e, fgdc_s, fgdc_n]):
                w, e = float(fgdc_w), float(fgdc_e)
                s, n = float(fgdc_s), float(fgdc_n)
                out_poly = [[w, s], [e, s], [e, n], [w, n], [w, s]]

            else:
                # Fallback to GML Polygon
                bbox = self.xml_doc.find(".//{*}Polygon", namespaces=self.namespaces)
                if not bbox:
                    return None

                nodes = bbox.findall(".//{*}pos", namespaces=self.namespaces)
                for node in nodes:
                    lat_lon = [float(x) for x in node.text.split()]
                    out_poly.append([lat_lon[1], lat_lon[0]])

                ## Close polygon
                if out_poly and (
                    out_poly[0][0] != out_poly[-1][0]
                    or out_poly[0][1] != out_poly[-1][1]
                ):
                    out_poly.append(out_poly[0])

            if geom:
                try:
                    from shapely.geometry import Polygon, mapping

                    poly = Polygon(out_poly)
                    geojson_dict = mapping(poly)
                except Exception:
                    geojson_dict = {"type": "Polygon", "coordinates": [out_poly]}
                return geojson_dict
            else:
                return out_poly

        except (IndexError, ValueError) as exc:
            logger.error(f"Could not parse polygon from xml: {exc}")
            return None


# =============================================================================
# Remote Resource Helpers
# =============================================================================
# Existence checks (url_status, get_html_page): per-request timeout, and the
# waits before each retry of a transient failure.
CHECK_TIMEOUT = 30
CHECK_RETRY_WAITS = (2, 10)

# Request errors that no retry can fix.
_PERMANENT_REQUEST_ERRORS = (
    requests.TooManyRedirects,
    requests.exceptions.InvalidURL,
    requests.exceptions.InvalidSchema,
    requests.exceptions.MissingSchema,
)

_RETRYABLE_EXCEPTIONS = (requests.exceptions.RequestException,)


def _is_transient(status: int) -> bool:
    """Statuses worth retrying: timeouts, rate limits and server errors."""

    return status in (408, 429) or (500 <= status < 600 and status != 501)


def url_status(
    url: str, timeout: float = CHECK_TIMEOUT, retry_waits=CHECK_RETRY_WAITS
) -> str:
    """Check whether a remote file exists: 'exists', 'missing' or 'unknown'.

    Uses HEAD, or a one-byte ranged GET when the server refuses HEAD (405,
    501). 404/410 is 'missing'. Other client errors (400, 401, 403, ...) and
    requests that can never succeed (redirect loops, bad URLs) are logged and
    also 'missing', since no retry would change them. Timeouts, connection
    errors, 408, 429 and 5xx are retried; only if they persist is the answer
    'unknown'.
    """

    for attempt, wait in enumerate((0, *retry_waits), 1):
        if wait:
            time.sleep(wait)
        try:
            response = requests.head(url, timeout=timeout, allow_redirects=True)
            method = "HEAD"
            if response.status_code in (405, 501):
                method = "GET"
                response = requests.get(
                    url,
                    timeout=timeout,
                    allow_redirects=True,
                    headers={"Range": "bytes=0-0"},
                    stream=True,
                )
                response.close()
        except _PERMANENT_REQUEST_ERRORS as exc:
            logger.warning(
                f"{url} cannot be fetched ({type(exc).__name__}); treating it as unavailable."
            )
            return "missing"
        except requests.RequestException as exc:
            logger.debug(f"Checking {url} failed (attempt {attempt}): {exc}")
            continue

        status = response.status_code
        if 200 <= status < 400 or (method == "GET" and status == 416):
            return "exists"
        if status in (404, 410):
            return "missing"
        if _is_transient(status):
            logger.debug(f"{method} {url} returned {status} (attempt {attempt})")
            continue
        logger.warning(f"{method} {url} returned {status}; treating it as unavailable.")
        return "missing"
    return "unknown"


def get_html_page(
    url: str, timeout: float = CHECK_TIMEOUT, retry_waits=CHECK_RETRY_WAITS
):
    """Fetch an HTML page: (page, 'exists'), (None, 'missing') or (None, 'unknown').

    Classifies responses as url_status does: 404/410 and other client errors
    are 'missing' (the latter logged), transient failures are retried and are
    'unknown' only if they persist.
    """

    for attempt, wait in enumerate((0, *retry_waits), 1):
        if wait:
            time.sleep(wait)
        try:
            response = requests.get(url, timeout=timeout)
        except _PERMANENT_REQUEST_ERRORS as exc:
            logger.warning(
                f"{url} cannot be fetched ({type(exc).__name__}); treating it as unavailable."
            )
            return None, "missing"
        except requests.RequestException as exc:
            logger.debug(f"GET {url} failed (attempt {attempt}): {exc}")
            continue

        status = response.status_code
        if status == 200:
            return lh.document_fromstring(response.text), "exists"
        if status in (404, 410):
            return None, "missing"
        if _is_transient(status):
            logger.debug(f"GET {url} returned {status} (attempt {attempt})")
            continue
        logger.warning(f"GET {url} returned {status}; treating it as unavailable.")
        return None, "missing"
    return None, "unknown"


def gdal_vsi_path(url: str, *, streaming: bool = False) -> str:
    """Return a GDAL VSI path for a local or remote resource.

    HTTP/HTTPS/FTP resources are exposed through GDAL's virtual filesystem
    so GDAL-backed consumers can perform range-based random access without
    downloading the complete resource.

    Existing VSI paths and local paths are returned unchanged.
    """

    if url.startswith("/vsi"):
        return url

    parsed = urllib.parse.urlparse(url)

    if parsed.scheme in {"http", "https", "ftp"}:
        handler = "/vsicurl_streaming/" if streaming else "/vsicurl/"
        return f"{handler}{url}"

    return url


class _RetryableRangeError(Exception):
    """A transient failure acquiring an HTTP byte range."""

    def __init__(self, status, retry_after=None):
        self.status = status
        self.retry_after = retry_after

        super().__init__(f"Transient HTTP {status} acquiring byte range")


class HttpFile(io.IOBase):
    """A file-like object backed by an HTTP URL.

    Translates read() calls into HTTP Range requests to fetch only needed bytes.
    """

    def __init__(
        self,
        url,
        session=None,
        callback=None,
        *,
        cache_redirects=False,
        block_size=16 * 1024,
        cache_size=0,
        timeout=10,
        read_timeout=60,
        tries=3,
        cancel_event=None,
    ):
        self.url = url
        self._resolved_url = None
        self._validator_url = None
        self.cache_redirects = cache_redirects
        self.timeout = timeout
        self.read_timeout = read_timeout
        self.tries = tries
        self.cancel_event = cancel_event

        self.stats = {
            "range_requests": 0,
            "http_requests": 0,
            "bytes_received": 0,
            "bytes_returned": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "cache_evictions": 0,
            "redirects": 0,
            "redirect_refreshes": 0,
            "retries": 0,
        }

        self._owns_session = session is None
        self.session = session if session is not None else requests.Session()

        if self._owns_session:
            self.session.headers.update(R_HEADERS)

        self.callback = callback
        self.offset = 0

        if block_size <= 0:
            raise ValueError("block_size must be positive")

        if cache_size < 0:
            raise ValueError("cache_size cannot be negative")

        self.block_size = block_size
        self.cache_size = cache_size

        self._blocks = collections.OrderedDict()
        self._cached_bytes = 0

        self._etag = None
        self._last_modified = None
        self._invalidated = False

        try:
            self.size = self._get_size()
        except Exception:
            if self._owns_session:
                self.session.close()
            raise

    @staticmethod
    def _origin(url):
        parsed = urllib.parse.urlsplit(url)

        port = parsed.port
        if port is None:
            port = {"http": 80, "https": 443}.get(parsed.scheme.lower())

        return (
            parsed.scheme.lower(),
            parsed.hostname,
            port,
        )

    def _invalidate_resource(self, message):
        """Prevent further reads from an inconsistent resource."""

        self._invalidated = True

        self._blocks.clear()
        self._cached_bytes = 0
        self._resolved_url = None

        raise RemoteResourceChanged(message)

    def _validate_resource(self, response, *, initial=False):
        """Check that the remote representation remains consistent."""

        etag = response.headers.get("ETag")
        last_modified = response.headers.get("Last-Modified")

        if initial:
            self._etag = etag
            self._last_modified = last_modified
            self._validator_url = response.url
            return

        if self._etag is not None and etag is not None:
            if etag != self._etag:
                self._invalidate_resource("Remote resource ETag changed during access")

        if (
            self._last_modified is not None
            and last_modified is not None
            and last_modified != self._last_modified
        ):
            self._invalidate_resource(
                "Remote resource modification time changed during access"
            )

    def _check_valid(self):
        if self.closed:
            raise ValueError("I/O operation on closed file")

        if self._invalidated:
            raise RemoteResourceChanged("Remote resource changed; reopen the file")

    def _check_cancelled(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise FetchCancelled("Remote file read cancelled")

    def _get_block(self, block_index):
        """Return an aligned block of remote file bytes."""

        if block_index in self._blocks:
            self.stats["cache_hits"] += 1
            self._blocks.move_to_end(block_index)
            return self._blocks[block_index]

        self.stats["cache_misses"] += 1

        start = block_index * self.block_size
        end = min(
            start + self.block_size - 1,
            self.size - 1,
        )

        data, _ = self._read_range(
            start,
            end,
            expected_total=self.size,
        )

        if len(data) <= self.cache_size:
            while self._blocks and self._cached_bytes + len(data) > self.cache_size:
                _, evicted = self._blocks.popitem(last=False)
                self._cached_bytes -= len(evicted)
                self.stats["cache_evictions"] += 1

            self._blocks[block_index] = data
            self._cached_bytes += len(data)

        return data

    def _read_cached(self, start, end):
        """Read an inclusive byte range using cached blocks."""

        first_block = start // self.block_size
        last_block = end // self.block_size

        parts = []

        for block_index in range(first_block, last_block + 1):
            block = self._get_block(block_index)
            block_start = block_index * self.block_size

            local_start = max(0, start - block_start)
            local_end = min(
                len(block),
                end - block_start + 1,
            )

            parts.append(block[local_start:local_end])

        return b"".join(parts)

    def _read_body(self, response, expected_size):
        """Read and validate a range response body."""

        data = bytearray()
        remaining = expected_size + 1

        while remaining > 0:
            self._check_cancelled()

            chunk = response.raw.read(
                min(remaining, 256 * 1024),
                decode_content=False,
            )

            if not chunk:
                break

            data.extend(chunk)
            remaining -= len(chunk)

        self._check_cancelled()

        if len(data) != expected_size:
            raise IncompleteDownloadError(
                f"Expected {expected_size} bytes, received {len(data)}"
            )

        return bytes(data)

    def _read_range(self, start, end, *, expected_total=None):
        """Acquire an exact range with bounded transient retries."""

        self._check_valid()

        for attempt in range(1, self.tries + 1):
            self._check_cancelled()

            retry_after = None

            try:
                return self._read_range_once(
                    start,
                    end,
                    expected_total=expected_total,
                )

            except _RetryableRangeError as exc:
                reason = f"HTTP {exc.status}"
                retry_after = exc.retry_after

            except (
                requests.exceptions.SSLError,
                requests.exceptions.ProxyError,
                *_PERMANENT_REQUEST_ERRORS,
            ) as exc:
                raise FetchError(
                    f"Remote range request failed: {type(exc).__name__}"
                ) from None

            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
                urllib3.exceptions.ReadTimeoutError,
                urllib3.exceptions.ProtocolError,
                urllib3.exceptions.IncompleteRead,
                IncompleteDownloadError,
            ) as exc:
                reason = type(exc).__name__

            except requests.RequestException as exc:
                raise FetchError(
                    f"Remote range request failed: {type(exc).__name__}"
                ) from None

            self._check_cancelled()

            if attempt == self.tries:
                raise FetchError(
                    f"Remote byte range {start}-{end} failed "
                    f"after {attempt} attempts: {reason}"
                )

            delay = random.uniform(
                0,
                min(RETRY_BACKOFF_CAP, 2**attempt),
            )

            if retry_after and retry_after.isdigit():
                delay = min(int(retry_after), 120)

            self.stats["retries"] += 1

            logger.debug(
                "HttpFile range %d-%d failed (%s); retrying attempt %d/%d",
                start,
                end,
                reason,
                attempt + 1,
                self.tries,
            )

            if self.cancel_event is not None:
                if self.cancel_event.wait(delay):
                    raise FetchCancelled("Remote file read cancelled")
            else:
                time.sleep(delay)

    def _read_range_once(self, start, end, *, expected_total=None):
        """Read an exact inclusive byte range from the remote file.

        A stale cached redirect may be refreshed once through
        the original resource URL.
        """

        self._check_valid()

        headers = {
            "Range": f"bytes={start}-{end}",
            "Accept-Encoding": "identity",
        }
        if (
            self.url == self._validator_url
            and self._etag
            and not self._etag.startswith("W/")
        ):
            headers["If-Match"] = self._etag

        requested_size = end - start + 1

        # Try the cached endpoint first, if enabled.
        urls = [self.url]

        if self.cache_redirects and self._resolved_url:
            if self._resolved_url != self.url:
                urls.insert(0, self._resolved_url)

        for index, url in enumerate(urls):
            using_cached = index < len(urls) - 1
            self._check_cancelled()

            with self.session.get(
                url,
                headers=headers,
                allow_redirects=True,
                timeout=(self.timeout, self.read_timeout),
                stream=True,
            ) as response:
                self.stats["range_requests"] += 1
                self.stats["http_requests"] += 1 + len(response.history)
                self.stats["redirects"] += len(response.history)

                if _is_transient(response.status_code):
                    raise _RetryableRangeError(
                        response.status_code,
                        response.headers.get("Retry-After"),
                    )

                # Recover once from stale redirect authorization.
                if using_cached and response.status_code in (401, 403):
                    self._resolved_url = None
                    self.stats["redirect_refreshes"] += 1

                    logger.debug(
                        "HttpFile cached redirect rejected; resolving original URL"
                    )

                    continue

                if response.status_code == 412 and "If-Match" in headers:
                    self._invalidate_resource(
                        "Remote resource no longer matches its original ETag"
                    )

                if response.status_code >= 400:
                    # Do not expose temporary signed URLs.
                    raise FetchError(
                        f"HTTP {response.status_code} requesting remote byte range"
                    )

                if response.status_code != 206:
                    raise OSError("HTTP server did not honor requested byte range")

                encoding = response.headers.get("Content-Encoding", "identity").lower()

                if encoding != "identity":
                    raise OSError("HTTP server returned an encoded byte range")

                total = validate_content_range(
                    response,
                    expected_start=start,
                )

                self._validate_resource(
                    response,
                    initial=expected_total is None,
                )

                self._validated_url = response.url

                if expected_total is not None and total != expected_total:
                    self._invalidate_resource("Remote file size changed during access")

                expected = f"bytes {start}-{end}/{total}"

                if response.headers.get("Content-Range") != expected:
                    raise OSError("HTTP server returned an unexpected byte range")

                data = self._read_body(response, requested_size)
                # data = response.raw.read(
                #     requested_size + 1,
                #     decode_content=False,
                # )

                if self.callback:
                    self.callback(len(data))

                self.stats["bytes_received"] += len(data)

                # Cache only after successful validation.
                if self.cache_redirects:
                    self._resolved_url = response.url

                return data, total

        raise FetchError("Unable to acquire remote byte range")

    def _get_size(self):
        """Determine remote file size and verify range support."""

        _, total = self._read_range(0, 0)
        return total

    def readable(self):
        self._check_valid()
        return True

    def seekable(self):
        self._check_valid()
        return True

    def writable(self):
        self._check_valid()
        return False

    def tell(self):
        if self.closed:
            raise ValueError("I/O operation on closed file")

        return self.offset

    def readinto(self, buffer):
        view = memoryview(buffer).cast("B")

        if view.readonly:
            raise TypeError("readinto requires a writable buffer")

        data = self.read(view.nbytes)

        n = len(data)
        view[:n] = data

        return n

    def seek(self, offset, whence=io.SEEK_SET):
        if self.closed:
            raise ValueError("I/O operation on closed file")

        offset = operator.index(offset)
        whence = operator.index(whence)

        if whence == io.SEEK_SET:
            position = offset
        elif whence == io.SEEK_CUR:
            position = self.offset + offset
        elif whence == io.SEEK_END:
            position = self.size + offset
        else:
            raise ValueError(f"Invalid whence: {whence}")

        if position < 0:
            raise ValueError("Negative seek position")

        self.offset = position
        return self.offset

    def read(self, size=-1):
        if self.closed:
            raise ValueError("I/O operation on closed file")

        self._check_valid()
        self._check_cancelled()

        size = -1 if size is None else operator.index(size)

        if size is None or size < 0:
            end = self.size - 1
        else:
            end = min(
                self.offset + size - 1,
                self.size - 1,
            )

        if self.offset > end:
            return b""

        requested_size = end - self.offset + 1

        if self.cache_size >= self.block_size and requested_size <= self.block_size:
            data = self._read_cached(self.offset, end)
        else:
            data, _ = self._read_range(
                self.offset,
                end,
                expected_total=self.size,
            )
        # if (
        #     self.cache_size > 0
        #     and requested_size <= self.block_size
        # ):
        #     data = self._read_cached(self.offset, end)

        # else:
        #     data, _ = self._read_range(
        #         self.offset,
        #         end,
        #         expected_total=self.size,
        #     )

        self.offset += len(data)
        self.stats["bytes_returned"] += len(data)

        return data

    def close(self):
        if not self.closed:
            try:
                if self._owns_session:
                    self.session.close()
            finally:
                self._owns_session = False
                self.session = None

                self._blocks = collections.OrderedDict()
                self._cached_bytes = 0
                self._resolved_url = None

                super().close()


# =============================================================================
# Fetch
# =============================================================================


class fetchezSession(requests.Session):
    """A session that keeps its credentials when a redirect changes the host.

    ``rauth`` and an ``Authorization`` value in ``rheaders`` are only applied to
    redirected requests. The first request gets its credentials from ``Fetch``.
    """

    def __init__(self, rauth=None, rheaders=None, **kwargs):
        self.rauth = rauth
        self.rheaders = rheaders or {}
        super().__init__(**kwargs)

    def rebuild_auth(self, prepared_request, response):
        """Intercept the security sweep to preserve credentials."""

        super().rebuild_auth(prepared_request, response)

        if self.rauth:
            self.rauth(prepared_request)
        elif "Authorization" in self.rheaders:
            prepared_request.headers["Authorization"] = self.rheaders["Authorization"]


class Fetch:
    """Fetch ftp/http data files with an instance-owned copy of the headers.

    By default each ``Fetch`` creates its own :class:`fetchezSession`. Pass
    ``session`` to share cookies, credentials and connections between requests::

        with fetchezSession() as session:
            with Fetch(catalog_url, session=session).fetch_req() as response:
                projects = response.json()

            Fetch(download_url, session=session).fetch_file(dst_fn)

    **Ownership:** a supplied session belongs to the caller. ``Fetch`` never
    closes it, nor changes its headers or auth. :meth:`close`, or leaving a
    ``with Fetch(...)`` block, closes only a session that ``Fetch`` created.

    **Precedence with a supplied session:**

    - ``headers`` win over the session's headers. Without ``headers``, the
      Fetchez defaults fill in only what the session does not set.
    - ``auth`` wins over an ``Authorization`` header, which wins over
      ``session.auth``.
    - ``verify`` wins over ``session.verify`` when it is given.
    - The session decides which credentials follow a redirect to another host.
      ``requests.Session`` drops them; ``fetchezSession`` applies its own.

    **Threads:** Requests does not guarantee that a session is thread-safe. Use
    one session per acquisition or per thread, not one for concurrent fetches.
    """

    def __init__(
        self,
        url: str,
        callback=fetches_callback,
        headers: Optional[Dict] = None,
        verify: Optional[bool] = None,
        allow_redirects: bool = True,
        auth: Optional[Any] = None,
        cancel_event=None,
        session: Optional[requests.Session] = None,
    ):
        self.url = url
        self.callback = callback
        if headers is None:
            headers = {
                name: value
                for name, value in R_HEADERS.items()
                if session is None or not _session_sets_header(session.headers, name)
            }
        self.headers = dict(headers)
        self._owns_session = session is None
        # None leaves the choice to a supplied session.
        self.verify = True if verify is None and self._owns_session else verify
        self.allow_redirects = allow_redirects
        self.auth = auth
        self.cancel_event = cancel_event
        self.silent = logger.getEffectiveLevel() > logging.INFO

        self.session = (
            fetchezSession(rauth=self.auth, rheaders=self.headers)
            if session is None
            else session
        )

    def close(self):
        """Close the HTTP session, unless the caller supplied it."""

        if self._owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _execute_request(
        self,
        method: str,
        timeout_tuple: tuple,
        stream: bool = True,
        **kwargs,
    ) -> requests.Response:
        """Execute one HTTP request and classify its response."""

        if self.cancel_event is not None and self.cancel_event.is_set():
            raise FetchCancelled("Fetch cancelled")

        auth = self.auth
        if (
            auth is None
            and _has_header(self.headers, "Authorization")
            and not self._owns_session
        ):
            # Requests would replace the header with session.auth.
            auth = _keep_authorization

        try:
            response = self.session.request(
                method=method,
                url=self.url,
                timeout=timeout_tuple,
                verify=self.verify,
                allow_redirects=self.allow_redirects,
                auth=auth,
                stream=stream,
                **kwargs,
            )

        except _PERMANENT_REQUEST_ERRORS as exc:
            raise FetchError(f"Invalid request for {self.url}: {exc}") from exc

        status = response.status_code

        # Successful response, or special statuses handled by the caller.
        if 200 <= status < 300 or status in (304, 416):
            return response

        # Retryable HTTP failure.
        if _is_transient(status):
            error = requests.HTTPError(
                f"HTTP {status} requesting {self.url}",
                response=response,
            )
            response.close()
            raise error

        # Permanent HTTP failure.
        error = requests.HTTPError(
            f"HTTP {status} requesting {self.url}",
            response=response,
        )

        response.close()

        raise FetchError(f"HTTP {status} requesting {self.url}") from error

    def _with_retries(self, operation, *, tries=DEFAULT_TRIES, method="GET"):
        if tries < 1:
            raise ValueError("tries must be >= 1")

        attempt = 0
        range_resets = 0

        while attempt < tries:
            self._check_cancelled()
            attempt += 1

            try:
                return operation(attempt)

            except FetchCancelled:
                raise

            except FetchError:
                raise

            except RetryRangeReset as exc:
                if range_resets >= 1:
                    raise FetchError(f"Repeated Range reset for {self.url}") from exc

                range_resets += 1
                attempt -= 1
                continue

            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
                requests.HTTPError,
                IncompleteDownloadError,
            ) as exc:
                if isinstance(exc, requests.HTTPError):
                    response = exc.response
                    if response is None or not _is_transient(response.status_code):
                        raise FetchError(
                            f"Non-retryable HTTP error for {self.url}: {exc}"
                        ) from exc

                if method.upper() not in ("GET", "HEAD"):
                    raise FetchError(
                        f"Automatic retry is not enabled for {method}"
                    ) from exc

                if attempt == tries:
                    raise FetchRetryExhausted(
                        url=self.url,
                        attempts=attempt,
                        cause=exc,
                    ) from exc

                delay = self._retry_delay(attempt, exc)

                logger.debug(
                    "Attempt %d/%d failed for %s: %s",
                    attempt,
                    tries,
                    self.url,
                    exc,
                )

                self._wait_for_retry(delay)

        raise FetchError(f"Retry loop terminated unexpectedly for {self.url}")

    def _check_cancelled(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise FetchCancelled("Fetch cancelled")

    def _wait_for_retry(self, seconds):
        if self.cancel_event is not None:
            if self.cancel_event.wait(seconds):
                raise FetchCancelled("Fetch cancelled during retry wait")
        else:
            time.sleep(seconds)

    def _retry_delay(self, attempt, exc):
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            if exc.response.status_code == 429:
                retry_after = exc.response.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    return min(int(retry_after), 120)

        return random.uniform(0, min(RETRY_BACKOFF_CAP, 2**attempt))

    def fetch_req(
        self,
        method="GET",
        params=None,
        data=None,
        json=None,
        tries=DEFAULT_TRIES,
        timeout=30,
        read_timeout=120,
    ) -> requests.Response:
        headers = self.headers.copy()
        range_reset = False

        def attempt(_number):
            nonlocal range_reset

            response = self._execute_request(
                method=method,
                timeout_tuple=(timeout, read_timeout),
                stream=True,
                headers=headers,
                params=params,
                data=data,
                json=json,
            )

            if response.status_code == 416:
                response.close()

                if "Range" in headers and not range_reset:
                    range_reset = True
                    headers.pop("Range")
                    raise RetryRangeReset()

                raise FetchError(f"HTTP 416 without recoverable Range for {self.url}")

            if response.status_code == 304:
                response.close()
                raise FetchError(f"Unexpected HTTP 304 for {self.url}")

            return response

        return self._with_retries(
            attempt,
            tries=tries,
            method=method,
        )

    def fetch_html(self, timeout=2):
        """Fetch src_url and return it as an HTML object."""

        req = self.fetch_req(timeout=timeout)

        try:
            return lh.document_fromstring(req.text)
        finally:
            req.close()

    def fetch_xml(self, timeout=2, read_timeout=10):
        response = self.fetch_req(
            timeout=timeout,
            read_timeout=read_timeout,
        )
        try:
            return lxml.etree.fromstring(response.content)
        finally:
            response.close()

    def fetch_file(
        self,
        dst_fn: str | Path,
        method: str = "GET",
        params: Optional[Dict] = None,
        overwrite: bool = False,
        timeout: int = 30,
        read_timeout: int = 120,
        tries: int = DEFAULT_TRIES,
        check_size=True,
        verbose=True,
    ) -> int:
        """Fetch src_url and save to dst_fn with resume support."""

        # check if input `url` is a file path. Either check if it exists and move on or
        # copy it to the destination directory.
        if self.url and self.url.startswith("file://"):
            local_path = self.url[7:]
            # Path.as_uri() adds a slash before a Windows drive and quotes the path.
            # Keep the legacy file://<native path> spelling, including literal %.
            if os.name == "nt" and re.match(r"/[A-Za-z]:/", local_path):
                local_path = url2pathname(local_path)
            src_path = Path(local_path)

            if not src_path.is_absolute():
                src_path = Path(dst_fn).resolve().parent / src_path

            # Source == Destination
            # Just index/verify the file, not move it.
            if src_path.resolve() == Path(dst_fn).resolve():
                if src_path.exists():
                    if verbose:
                        logger.debug(f"Verified local: {src_path}")
                    return 0
                else:
                    raise IOError(f"Missing local file: {src_path}")

            # Copy from Network/Local -> Output Dir
            else:
                try:
                    import shutil

                    Path(dst_fn).parent.mkdir(parents=True, exist_ok=True)
                    if not Path(src_path).resolve() == Path(dst_fn).resolve():
                        shutil.copy2(src_path, dst_fn)
                    return 0
                except shutil.SameFileError:
                    logger.debug(
                        "Source and destination share the same; skipping copy."
                    )
                    return 0
                except Exception as exc:
                    raise FetchError(f"Local copy failed: {exc}") from exc

        # Regular file fetching here-on-out
        dst_fn = Path(dst_fn)
        dst_dir = Path(dst_fn).parent.resolve()
        dst_dir.mkdir(parents=True, exist_ok=True)

        part_fn = Path(f"{dst_fn}.part")
        lock_fn = Path(f"{dst_fn}.lock")
        decoded_fn = Path(f"{part_fn}.decoded")

        if not overwrite and dst_fn.exists():
            if not check_size or dst_fn.stat().st_size > 0:
                return 0  # Exists

        lock = filelock.FileLock(lock_fn, timeout=3600)
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise FetchCancelled("Fetch Cancelled.")

        def attempt(_number):
            self._check_cancelled()

            # Recalculate on EVERY attempt because the previous attempt
            # may have written additional bytes.
            resume_pos = part_fn.stat().st_size if part_fn.exists() else 0

            headers = self.headers.copy()
            headers.pop("Range", None)
            # Content-Length and Range count bytes of the encoded response, but
            # the file holds decoded bytes. Request identity so they match,
            # unless the caller chose an encoding.
            if not _explicit_accept_encoding(
                headers, getattr(self.session, "headers", {})
            ):
                headers["Accept-Encoding"] = "identity"

            mode = "wb"

            if resume_pos > 0:
                headers["Range"] = f"bytes={resume_pos}-"
                mode = "ab"

            response = self._execute_request(
                method=method,
                timeout_tuple=(timeout, read_timeout),
                stream=True,
                headers=headers,
                params=params,
            )

            with response:
                if response.status_code == 416:
                    if resume_pos == 0:
                        raise FetchError(
                            f"HTTP 416 without a Range request for {self.url}"
                        )

                    logger.warning(
                        "Server rejected resume for %s; restarting from beginning",
                        dst_fn.name,
                    )

                    part_fn.unlink(missing_ok=True)
                    raise RetryRangeReset()

                if response.status_code == 304:
                    if dst_fn.exists() and dst_fn.stat().st_size > 0:
                        return 0
                    raise FetchError(f"HTTP 304 without a cached file: {self.url}")

                if response.status_code not in (200, 206):
                    raise FetchError(
                        f"Unexpected HTTP {response.status_code}: {self.url}"
                    )

                if resume_pos and response.status_code == 200:
                    logger.warning(
                        "Server ignored Range for %s; restarting download",
                        dst_fn.name,
                    )
                    resume_pos = 0
                    mode = "wb"

                codings = [
                    item.strip().lower()
                    for item in response.headers.get("Content-Encoding", "").split(",")
                    if item.strip().lower() not in ("", "identity")
                ]
                # Other labels (e.g. "none") are passed through undecoded.
                encoded = any(item in _CONTENT_CODINGS for item in codings)

                if encoded and response.status_code == 206:
                    # Range offsets count encoded bytes, which are not on disk.
                    if resume_pos == 0:
                        raise FetchError(
                            f"Unexpected encoded partial response: {self.url}"
                        )
                    part_fn.unlink(missing_ok=True)
                    raise RetryRangeReset()

                if response.status_code == 206:
                    total_size = validate_content_range(response, resume_pos)
                else:
                    total_size = int(response.headers.get("Content-Length", 0))

                # Decoded output never goes to .part, so it is never resumed,
                # even if the process is killed.
                if encoded:
                    part_fn.unlink(missing_ok=True)
                    output_fn, mode = decoded_fn, "wb"
                else:
                    output_fn = part_fn

                try:
                    received = 0

                    with open(output_fn, mode) as output:
                        with tqdm(
                            desc=utils.format_dataset_id(self.url),
                            total=total_size,
                            initial=resume_pos,
                            disable=not (verbose and not self.silent),
                            unit="B",
                            unit_scale=True,
                            unit_divisor=1024,
                            leave=False,
                        ) as pbar:
                            if codings in (["gzip"], ["x-gzip"]):
                                received = _stream_gzip_response(
                                    response,
                                    output,
                                    check_cancelled=self._check_cancelled,
                                    progress=pbar.update,
                                )
                            else:
                                for chunk in response.iter_content(chunk_size=8192):
                                    self._check_cancelled()

                                    if encoded:
                                        # Progress and size count bytes received.
                                        received = response.raw.tell()
                                        pbar.update(received - pbar.n)

                                    if chunk:
                                        output.write(chunk)
                                        if not encoded:
                                            pbar.update(len(chunk))

                                if encoded:
                                    received = response.raw.tell()

                    if check_size and total_size > 0:
                        actual_size = received if encoded else output_fn.stat().st_size

                        if actual_size < total_size:
                            raise IncompleteDownloadError(
                                f"Incomplete download: {actual_size}/{total_size}"
                            )

                        if actual_size > total_size:
                            raise FetchError(
                                f"Download exceeds expected size: "
                                f"{actual_size}/{total_size}"
                            )

                    self._check_cancelled()

                    os.replace(output_fn, dst_fn)
                    return 0

                except (zlib.error, requests.exceptions.ContentDecodingError) as exc:
                    raise FetchError(f"Invalid encoded response: {exc}") from exc

                finally:
                    decoded_fn.unlink(missing_ok=True)

        try:
            with lock:
                if not overwrite and dst_fn.exists():
                    if not check_size or dst_fn.stat().st_size > 0:
                        logger.debug(
                            f"File {dst_fn.name} was downloaded by another process. Skipping."
                        )
                        return 0

                return self._with_retries(
                    attempt,
                    tries=tries,
                    method=method,
                )

        except filelock.Timeout as exc:
            raise FetchLockTimeout(
                f"Timeout waiting for lock on {dst_fn}. Another process may be hanging."
            ) from exc

        raise FetchError("Fetch failed for unknown reason.")

    def fetch_ftp_file(
        self,
        dst_fn: str | Path,
        params: Optional[Dict] = None,
        overwrite: bool = False,
    ):
        """Fetch an FTP file with atomic replacement and cancellation support."""

        import ftplib

        dst_fn = Path(dst_fn)
        dst_fn.parent.mkdir(parents=True, exist_ok=True)

        self._check_cancelled()

        lock = filelock.FileLock(f"{dst_fn}.lock", timeout=3600)

        try:
            with lock:
                self._check_cancelled()

                if not overwrite and dst_fn.is_file() and dst_fn.stat().st_size > 0:
                    return 0

                logger.info("Fetching remote FTP file: %s...", self.url)

                ftp = None

                try:
                    parsed = urllib.parse.urlparse(self.url)
                    host = parsed.hostname
                    path = parsed.path
                    username = parsed.username or "anonymous"
                    password = parsed.password or "anonymous@"

                    ftp = ftplib.FTP(str(host))
                    # ftp.connect(str(host), port=parsed.port or 21, timeout=120)
                    ftp.login(user=username, passwd=password)
                    ftp.voidcmd("TYPE I")

                    try:
                        total_size = ftp.size(path)
                    except ftplib.error_perm:
                        total_size = None

                    self._check_cancelled()

                    with utils.atomic_output(dst_fn) as temporary:
                        with temporary.open("wb") as stream:
                            with tqdm(
                                total=total_size,
                                unit="B",
                                unit_scale=True,
                                desc=dst_fn.name,
                                disable=self.silent,
                                leave=False,
                            ) as pbar:

                                def callback(data):
                                    self._check_cancelled()
                                    stream.write(data)
                                    pbar.update(len(data))

                                ftp.retrbinary(f"RETR {path}", callback)

                        self._check_cancelled()

                        if total_size is not None:
                            actual_size = temporary.stat().st_size

                            if actual_size != total_size:
                                raise FetchError(
                                    f"Incomplete FTP download: "
                                    f"{actual_size}/{total_size}"
                                )

                    logger.info(
                        "Fetched remote FTP file: %s.",
                        dst_fn.name,
                    )

                finally:
                    if ftp is not None:
                        try:
                            ftp.quit()
                        except Exception:
                            ftp.close()

                return 0

        except FetchCancelled:
            raise

        except filelock.Timeout as exc:
            raise FetchLockTimeout(f"Timeout waiting for lock on {dst_fn}") from exc

        except FetchError:
            raise

        except Exception as exc:
            raise FetchError(f"FTP Error: {exc}") from exc


@dataclass
class FetchExecutionContext:
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def cancel(self):
        self.cancel_event.set()

    @property
    def cancelled(self):
        return self.cancel_event.is_set()


class EntryStash:
    """Execution-scoped storage for pipeline entry snapshots."""

    def __init__(self):
        self._entries = {}

    def save(self, key, entries):
        self._entries[key] = [(mod, entry.copy()) for mod, entry in entries]

    def get(self, key):
        if key not in self._entries:
            raise KeyError(f"Unknown entry stash: {key!r}")

        return [(mod, entry.copy()) for mod, entry in self._entries[key]]

    def has(self, key):
        return key in self._entries

    def keys(self):
        return tuple(self._entries)


@dataclass
class PipelineResult:
    """Result of a completed pipeline execution."""

    entries: list
    context: "FetchContext"

    @property
    def artifacts(self):
        return self.context.artifacts


@dataclass
class FetchContext:
    """Shared context for one Fetchez pipeline execution."""

    plan: Any | None = None
    execution: FetchExecutionContext = field(default_factory=FetchExecutionContext)
    stashes: EntryStash = field(default_factory=EntryStash)
    artifacts: ArtifactCatalog = field(default_factory=ArtifactCatalog)

    scratch: Any | None = None
    parent: "FetchContext | None" = None

    @property
    def cancelled(self):
        return self.execution.cancelled or (
            self.parent is not None and self.parent.cancelled
        )

    @property
    def ignore_failures(self) -> bool:
        if self.plan is not None:
            return self.plan.ignore_failures

        if self.parent is not None:
            return self.parent.ignore_failures

        return False

    def cancel(self):
        self.execution.cancel()

    def child(self, *, plan=None):
        return FetchContext(
            plan=plan,
            parent=self,
        )

    def execute(self, plan, inputs=None):
        """Execute a compiled pipeline in an isolated child context."""

        current = self

        while current is not None:
            if current.plan is plan:
                raise RecursivePipelineError(
                    "Cannot execute a pipeline already active "
                    "in the parent execution chain"
                )
            current = current.parent

        child_context = self.child(plan=plan)

        entries = plan.execute(context=child_context, inputs=inputs)

        return PipelineResult(
            entries=entries,
            context=child_context,
        )


def normalize_context(context=None) -> FetchContext:
    if context is None:
        return FetchContext()

    if isinstance(context, FetchContext):
        return context

    if isinstance(context, FetchExecutionContext):
        return FetchContext(execution=context)

    raise TypeError("context must be FetchContext or FetchExecutionContext")


def bind_context(context, modules, global_hooks):
    for module in modules:
        module.context = context
        for hook in module.hooks:
            hook.context = context

    scratch = context.scratch
    if scratch is not None:
        scratch.context = context

    for hook in global_hooks or []:
        hook.context = context


def clear_context(modules, global_hooks, context=None):
    for module in modules:
        module.context = None
        for hook in module.hooks:
            hook.context = None

    if context is not None and context.scratch is not None:
        context.scratch.context = None

    for hook in global_hooks or []:
        hook.context = None


def _fetch_worker(module, entry, verbose=True, context=None, tries=None):
    if context is not None and context.cancelled:
        raise FetchCancelled("Fetch Cancelled.")

    # Only pass the retry count when the caller set one, so module
    # fetch_entry() overrides without a ``retries`` argument keep working.
    options = {} if tries is None else {"retries": tries}

    return module.fetch_entry(
        entry,
        check_size=True,
        verbose=verbose,
        **options,
    )


def _teardown_hooks(hooks, *, ignore_failures=False, seen=None):
    """Teardown hooks once, preserving the failure policy."""
    if seen is None:
        seen = set()

    first_error = None

    for hook in hooks:
        if id(hook) in seen:
            continue
        seen.add(id(hook))

        teardown = getattr(hook, "teardown", None)
        if not callable(teardown):
            continue

        try:
            teardown()
        except Exception as exc:
            logger.exception(
                "Teardown failed for hook '%s'",
                getattr(hook, "name", type(hook).__name__),
            )
            if first_error is None:
                first_error = exc

    if first_error is not None and not ignore_failures:
        raise RuntimeError("One or more hooks failed during teardown") from first_error


def _validate_hook_stage(hook):
    stage = FetchHook.normalize_stage(hook.stage)

    allowed = getattr(hook, "meta_stages", None)

    if allowed is not None:
        supported = {FetchHook.normalize_stage(s) for s in allowed}

        if stage not in supported:
            raise ValueError(f"Hook {hook.name!r} cannot run at stage {stage!r}")

    return stage


def _run_hook_chain(
    hooks,
    entries,
    *,
    context,
    stage,
    scope,
    ignore_failures=False,
    seen=None,
):
    try:
        for hook in hooks:
            if context.cancelled:
                raise FetchCancelled("Pipeline cancelled")

            try:
                result = hook.run(entries)

                if result is None:
                    entries = []
                elif isinstance(result, list):
                    entries = result
                else:
                    raise TypeError(
                        f"Hook {hook.name!r} returned "
                        f"{type(result).__name__}; expected list or None"
                    )

                utils._log_hook_history(entries, hook)

            except FetchCancelled:
                raise

            except Exception as exc:
                if not ignore_failures:
                    raise HookExecutionError(
                        f"{scope} {stage} hook {hook.name!r} failed: {exc}"
                    ) from exc

                logger.exception(
                    "%s %s hook %r failed",
                    scope,
                    stage,
                    hook.name,
                )

    finally:
        _teardown_hooks(
            hooks,
            ignore_failures=ignore_failures,
            seen=seen,
        )

    return entries


def _run_grouped_stage(
    stage,
    modules,
    global_hooks,
    *,
    source_entries,
    global_entries=None,
    merge_local=True,
    skip_empty_local=False,
    context=None,
    ignore_failures=False,
    update_module_results=False,
    seen=None,
):
    modules = modules or []
    global_hooks = global_hooks or []
    source_entries = source_entries if source_entries is not None else []

    context = normalize_context(context)

    if seen is None:
        seen = set()

    if not merge_local and global_entries is None:
        raise ValueError("global_entries is required when merge_local=False")

    runtime_modules = list(modules)

    scratch = getattr(context, "scratch", None)
    if scratch is not None and scratch not in runtime_modules:
        runtime_modules.append(scratch)

    # Group source entries by owning module, preserving order.
    entries_by_mod = {mod: [] for mod in runtime_modules}

    for owner, entry in source_entries:
        if not isinstance(entry, dict):
            err_msg = (
                f"Malformed entry in module "
                f"{getattr(owner, 'name', owner)!r}: "
                f"expected dict, got {type(entry).__name__}"
            )

            if ignore_failures:
                logger.warning(err_msg)
                continue

            raise ValueError(err_msg)

        if owner in entries_by_mod:
            entries_by_mod[owner].append((owner, entry))
        else:
            raise ValueError(f"Unknown Module Owner {owner}")

    # Execute module-local hooks.
    local_results = []

    for mod in runtime_modules:
        if context.cancelled:
            raise FetchCancelled("Pipeline cancelled")

        mod_hooks = [hook for hook in mod.hooks if hook.stage == stage]

        mod_entries = entries_by_mod[mod]

        if mod_hooks and not (skip_empty_local and not mod_entries):
            mod_entries = _run_hook_chain(
                mod_hooks,
                mod_entries,
                context=context,
                stage=stage,
                scope=f"module {mod.name!r}",
                ignore_failures=ignore_failures,
                seen=seen,
            )

        if update_module_results:
            mod.results = [entry for owner, entry in mod_entries if owner is mod]

        local_results.extend(mod_entries)

    # Manifest and collection:
    # Feed module-local output into global hooks.
    #
    # Finalize:
    # Use the independently supplied collection output.
    if merge_local:
        stage_entries = local_results
    else:
        stage_entries = global_entries

    global_stage_hooks = [hook for hook in global_hooks if hook.stage == stage]

    return _run_hook_chain(
        global_stage_hooks,
        stage_entries,
        context=context,
        stage=stage,
        scope="global",
        ignore_failures=ignore_failures,
        seen=seen,
    )


def _process_acquired_entry(
    mod,
    entry,
    *,
    global_hooks,
    context,
    runtime_hooks,
    ignore_failures=False,
) -> list[tuple[Any, dict]]:
    """Apply file and stream hooks to one acquired entry.

    Return the resulting (module, entry) pairs.
    """
    original_entry = entry
    file_name = Path(entry.get("dst_fn", "item")).name

    gf_hooks = [h for h in global_hooks if h.stage == "file"]
    lf_hooks = [h for h in mod.hooks if h.stage == "file"]

    active_file_hooks = utils.merge_hooks(lf_hooks, gf_hooks)
    current_entries = [(mod, original_entry)]

    hook_failed = False
    for hook in active_file_hooks:
        if context.cancelled:
            raise FetchCancelled("Pipeline cancelled")
        try:
            current_entries = hook.run(current_entries)
            if current_entries is None:
                current_entries = []
            utils._log_hook_history(current_entries, hook)
        except FetchCancelled:
            raise
        except Exception as exc:
            err_msg = f'File hook "{hook.name}" failed on {file_name}: {exc}'
            if not ignore_failures:
                logger.critical(f"CRITICAL: [{mod.name}] {err_msg}")
                context.cancel()
                raise HookExecutionError(err_msg) from exc

            logger.error(f"[{mod.name}] {err_msg}")
            mark_entry_failed(
                original_entry,
                exc,
                stage="file",
                hook=hook.name,
            )
            hook_failed = True
            break

    if hook_failed:
        return [(mod, original_entry)]

    # --- Stream Hooks ---
    gs_hooks = [h for h in global_hooks if h.stage == "stream"]
    ls_hooks = [h for h in mod.hooks if h.stage == "stream"]

    active_stream_hooks = utils.merge_hooks(ls_hooks, gs_hooks)

    stream_init_names = {"stream-init", "stream_data"}

    # Ensure explicit stream initializers run before other stream hooks.
    active_stream_hooks.sort(key=lambda hook: hook.name not in stream_init_names)

    if active_stream_hooks:
        has_stream = any(item.get("stream") is not None for _, item in current_entries)

        has_stream_init = any(
            hook.name in stream_init_names for hook in active_stream_hooks
        )

        if not has_stream and not has_stream_init:
            try:
                from fetchez.hooks.stream_init import DataStream

                init_hook_cls = DataStream
                logger.debug(f"Auto-initializing stream for {mod.name}")
                init_hook = init_hook_cls()
                init_hook.context = context
                active_stream_hooks.insert(0, init_hook)
                runtime_hooks.append(init_hook)
            except FetchCancelled:
                raise
            except Exception as exc:
                logger.warning(f"Could not auto-initialize stream: {exc}")

        # Run the stream transforms.
        for hook in active_stream_hooks:
            if context.cancelled:
                raise FetchCancelled("Pipeline cancelled")
            try:
                current_entries = hook.run(current_entries)
                if current_entries is None:
                    current_entries = []
                utils._log_hook_history(current_entries, hook)
            except FetchCancelled:
                raise
            except Exception as exc:
                err_msg = f'Stream hook "{hook.name}" failed on {file_name}: {exc}'
                if not ignore_failures:
                    logger.critical(f"CRITICAL: [{mod.name}] {err_msg}")
                    context.cancel()
                    raise HookExecutionError(err_msg) from exc

                logger.error(f"[{mod.name}] {err_msg}")
                mark_entry_failed(
                    original_entry,
                    exc,
                    stage="stream",
                    hook=hook.name,
                )
                hook_failed = True
                break

    if hook_failed:
        return [(mod, original_entry)]

    # --- Stream Exhaustion ---
    processed_entries = []
    for owner, item in current_entries:
        stream = item.get("stream")
        if stream and isinstance(
            stream,
            (collections.abc.Iterator, collections.abc.Generator),
        ):
            try:
                logger.debug(
                    f"Exhausting stream for {Path(item.get('dst_fn', '')).name}..."
                )
                collections.deque(stream, maxlen=0)
            except FetchCancelled:
                raise
            except Exception as exc:
                err_msg = f"Stream processing error in {Path(item.get('dst_fn', '')).name}: {exc}"
                if not ignore_failures:
                    logger.critical(f"CRITICAL: [{mod.name}] {err_msg}")
                    context.cancel()
                    raise RuntimeError(err_msg) from exc

                logger.error(f"[{mod.name}] {err_msg}")
                mark_entry_failed(
                    item,
                    exc,
                    stage="stream",
                )

        processed_entries.append((owner, item))

    return processed_entries


def _run_acquisition(
    entries,
    *,
    modules,
    global_hooks,
    threads,
    context,
    ignore_failures=False,
    seen=None,
    prepared_entries=None,
    tries=None,
):
    """Fetch and process manifest entries.

    Return post-file/stream entries with module ownership.
    """
    silent = logger.getEffectiveLevel() > logging.INFO
    # all_entries = entries
    runtime_hooks = []

    prepared_entries = prepared_entries or []

    if not entries and not prepared_entries:
        logger.debug("No entries to process.")
        return []

    total_files = len([*entries, *prepared_entries])
    # if total_files == 0:
    #     logger.debug("No files to fetch.")
    #     return []

    logger.debug(
        f"Processing {len(entries)} discovered and {len(prepared_entries)} prepared entries"
    )
    final_results_with_owner = []
    all_hooks = [
        *global_hooks,
        *(hook for module in modules for hook in module.hooks),
    ]

    pre_collection_hooks = [
        hook for hook in all_hooks if hook.stage in {"file", "stream"}
    ]

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=threads)

    aborted = False

    try:
        futures = {
            executor.submit(
                _fetch_worker,
                mod,
                entry,
                verbose=True,
                context=context,
                tries=tries,
            ): (mod, entry)
            for mod, entry in entries
        }

        with tqdm(
            total=total_files,
            unit="file",
            desc="Starting Pipeline...",
            position=0,
            leave=False,
            disable=silent,
        ) as pbar:
            for future in concurrent.futures.as_completed(futures):
                if context.cancelled:
                    raise FetchCancelled("Pipeline cancelled")

                mod, original_entry = futures[future]

                file_name = Path(original_entry.get("dst_fn", "item")).name

                short_name = (
                    file_name[:30] + "..." if len(file_name) > 30 else file_name
                )

                pbar.set_description(f"[{mod.name}] {short_name}")
                pbar.update(1)

                try:
                    result = future.result()

                    if result != 0:
                        raise FetchError(
                            f"Module '{mod.name}' returned unexpected fetch result "
                            f"{result!r} for '{file_name}'. Expected 0 on success; "
                            f"failures must raise an exception."
                        )

                except FetchCancelled:
                    context.cancel()
                    raise

                except Exception as exc:
                    err_msg = f"Failed to fetch {file_name}: {exc}"

                    if not ignore_failures:
                        logger.critical(
                            "CRITICAL: [%s] %s",
                            mod.name,
                            err_msg,
                        )
                        context.cancel()
                        # raise PipelineExecutionError(err_msg) from exc
                        raise RuntimeError(err_msg) from exc

                    logger.error("[%s] %s (Continuing...)", mod.name, err_msg)
                    mark_entry_failed(
                        original_entry,
                        exc,
                        stage="fetch",
                    )

                    final_results_with_owner.append((mod, original_entry))
                    continue

                processed_entries = _process_acquired_entry(
                    mod,
                    original_entry,
                    global_hooks=global_hooks,
                    context=context,
                    runtime_hooks=runtime_hooks,
                    ignore_failures=ignore_failures,
                )
                final_results_with_owner.extend(processed_entries)

            for mod, entry in prepared_entries:
                if context.cancelled:
                    raise FetchCancelled("Pipeline cancelled")

                path = Path(entry["dst_fn"])

                if not path.is_file():
                    raise FileNotFoundError(f"Prepared input does not exist: {path}")

                file_name = Path(entry.get("dst_fn", "item")).name

                short_name = (
                    file_name[:30] + "..." if len(file_name) > 30 else file_name
                )

                pbar.set_description(f"[{mod.name}] {short_name}")
                pbar.update(1)

                processed_entries = _process_acquired_entry(
                    mod,
                    entry,
                    global_hooks=global_hooks,
                    context=context,
                    runtime_hooks=runtime_hooks,
                    ignore_failures=ignore_failures,
                )

                final_results_with_owner.extend(processed_entries)

        return final_results_with_owner

    except BaseException:
        aborted = True
        context.cancel()

        logger.warning("Cancelling Fetchez pipeline...")
        raise

    finally:
        try:
            _teardown_hooks(
                [*runtime_hooks, *pre_collection_hooks],
                ignore_failures=ignore_failures,
                seen=seen,
            )
        finally:
            executor.shutdown(
                wait=not aborted,
                cancel_futures=aborted,
            )


def run_fetchez(
    modules: List[Any],
    threads: int = 3,
    global_hooks: Optional[List[Any]] = None,
    ignore_failures: bool = False,
    context=None,
    discover=False,
    # When True, process prepared module results through manifest
    # and finalize only. Module discovery occurs if discover=True.
    # No data acquisition or collection hooks are executed.
    discover_only=False,
    *,
    inputs=None,
    tries=None,
):
    """Run Fetchez in parallel with hooks.

    Args:
        modules: List of FetchModule instances.
        threads: Number of parallel download threads.
        global_hooks: List of hooks to run globally across all entries.
        ignore_failures: If False (default), raises an exception on any failure.
                         If True, tags failed entries with status='failed' and continues.
        context: The FetchContext for the plan and execution context.
        discover: Execute module.run directly, if False, module results discovery should have
                  already taken place (historical usage).
        discover_only: Only run the manifest and finalize stages, skipping file, stream
                       and collection
        inputs: Perpared entry inputs, accepts (module, entry) pairs representing already-materialized
                entries and begins processing at the file stage, skipping the manifest stage and
                discovery.
        tries: Maximum attempts for each file download, retried with exponential backoff and
               jitter. Defaults to ``DEFAULT_TRIES``.
    """

    context = normalize_context(context)
    if context.scratch is None:
        from fetchez.modules.scratch import Scratch

        context.scratch = Scratch(use_cache=False)

    prepared_entries = []

    for _mod, entry in inputs or []:
        copied_entry = entry_copy(entry)

        # Preserve source metadata in the copied entry.
        # The original module is not the child's execution owner.
        prepared_entries.append((context.scratch, copied_entry))

    seen: set[Any] = set()

    if global_hooks is None:
        global_hooks = []

    # --- Validate Hook Stages ---
    for hook in global_hooks:
        _validate_hook_stage(hook)

    for module in modules:
        for hook in module.hooks:
            _validate_hook_stage(hook)

    try:
        # -- Context and Discovery --
        bind_context(context, modules, global_hooks)
        if discover:
            for mod in modules:
                if context.cancelled:
                    raise FetchCancelled("Pipeline cancelled")

                try:
                    mod.run()

                except FetchCancelled:
                    raise

                except Exception:
                    if not ignore_failures:
                        raise

                    logger.exception(
                        "Module '%s' failed during discovery",
                        getattr(mod, "name", type(mod).__name__),
                    )

        discovered_entries = [(mod, entry) for mod in modules for entry in mod.results]

        # --- Manifest Stage ---
        manifest_entries = _run_grouped_stage(
            "manifest",
            modules,
            global_hooks,
            source_entries=discovered_entries,
            merge_local=True,
            skip_empty_local=False,
            update_module_results=True,
            ignore_failures=ignore_failures,
            context=context,
            seen=seen,
        )

        if discover_only:
            source_entries = manifest_entries
            collection_entries = manifest_entries
        else:
            # --- Acquisition - File & Stream Stage ---
            source_entries = _run_acquisition(
                manifest_entries,
                modules=modules,
                global_hooks=global_hooks,
                threads=threads,
                context=context,
                ignore_failures=ignore_failures,
                seen=seen,
                prepared_entries=prepared_entries,
                tries=tries,
            )

            # --- Collection Stage ---
            collection_entries = _run_grouped_stage(
                "collection",
                modules,
                global_hooks,
                source_entries=source_entries,
                merge_local=True,
                skip_empty_local=True,
                ignore_failures=ignore_failures,
                context=context,
                seen=seen,
            )

        # --- Finalize Stage ---
        final_entries = _run_grouped_stage(
            "finalize",
            modules,
            global_hooks,
            source_entries=source_entries,
            global_entries=collection_entries,
            merge_local=False,
            skip_empty_local=False,
            ignore_failures=ignore_failures,
            context=context,
            seen=seen,
        )

        return final_entries

    finally:
        clear_context(modules, global_hooks, context=context)
