import io

import pytest
import requests

from fetchez.core import (
    FetchError,
    HttpFile,
    RemoteResourceChanged,
)


URL = "https://example.test/archive.zip"


class Response:
    def __init__(self, status, headers, data=b""):
        self.status_code = status
        self.headers = headers
        self.data = io.BytesIO(data)
        self.raw = self
        self.reads = 0
        self.closed = False
        self.history = []
        self.url = URL

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.closed = True

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                str(self.status_code),
                response=self,
            )

    def read(self, size, decode_content=False):
        self.reads += 1
        return self.data.read(size)


class Session:
    def __init__(self):
        self.payload = b"0123456789"

        self.probe_response = Response(
            206,
            {"Content-Range": "bytes 0-0/10"},
            b"0",
        )

        self.get_response = None
        self.ranges = []
        self.headers = {}
        self.auth = None

    def get(self, url, headers, **kwargs):
        assert kwargs["stream"] is True
        assert headers["Accept-Encoding"] == "identity"

        start, end = map(
            int,
            headers["Range"].removeprefix("bytes=").split("-"),
        )

        self.ranges.append((start, end))

        if len(self.ranges) == 1:
            return self.probe_response

        return self.get_response or Response(
            206,
            {"Content-Range": f"bytes {start}-{end}/{len(self.payload)}"},
            self.payload[start : end + 1],
        )


def test_random_access_and_eof_only_read_requested_ranges():
    session = Session()
    sizes = []

    with HttpFile(URL, session, sizes.append) as remote:
        assert remote.read(3) == b"012"

        remote.seek(-2, io.SEEK_END)

        assert remote.read() == b"89"
        assert remote.read() == b""

        remote.seek(2)

        assert remote.read(0) == b""
        assert remote.read(2) == b"23"
        assert remote.tell() == 4

    # Include the initial one-byte range probe.
    assert session.ranges == [
        (0, 0),
        (0, 2),
        (8, 9),
        (2, 3),
    ]

    assert sizes == [1, 3, 2, 2]


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (Response(500, {}), FetchError),
        (Response(403, {}), FetchError),
        (Response(200, {}), OSError),
        (Response(206, {}), FetchError),
    ],
)
def test_failed_or_missing_file_size_raises(
    response,
    error,
):
    session = Session()
    session.probe_response = response

    with pytest.raises(error):
        HttpFile(URL, session, tries=1)

    assert response.closed


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (
            Response(200, {}, b"0123456789"),
            OSError,
        ),
        (
            Response(
                206,
                {"Content-Range": "bytes 0-2/11"},
                b"012",
            ),
            RemoteResourceChanged,
        ),
        (
            Response(
                206,
                {"Content-Range": "bytes 1-3/10"},
                b"123",
            ),
            FetchError,
        ),
        (
            Response(
                206,
                {"Content-Range": "bytes 0-3/10"},
                b"0123",
            ),
            OSError,
        ),
    ],
)
def test_ignored_or_inconsistent_range_is_rejected_before_body_read(
    response,
    error,
):
    session = Session()
    session.get_response = response

    with HttpFile(URL, session, tries=1) as remote:
        with pytest.raises(error):
            remote.read(3)

        assert remote.tell() == 0

    assert response.reads == 0
    assert response.closed


@pytest.mark.parametrize(
    "body",
    [b"01", b"0123"],
)
def test_truncated_or_oversized_range_is_rejected(body):
    session = Session()

    session.get_response = Response(
        206,
        {"Content-Range": "bytes 0-2/10"},
        body,
    )

    with HttpFile(URL, session, tries=1) as remote:
        with pytest.raises(FetchError):
            remote.read(3)

        assert remote.tell() == 0

    assert session.get_response.closed


def test_encoded_range_is_rejected_before_body_read():
    session = Session()

    response = Response(
        206,
        {
            "Content-Range": "bytes 0-2/10",
            "Content-Encoding": "gzip",
        },
        b"012",
    )

    session.get_response = response

    with HttpFile(URL, session, tries=1) as remote:
        with pytest.raises(
            OSError,
            match="encoded byte range",
        ):
            remote.read(3)

        assert remote.tell() == 0

    assert response.reads == 0
    assert response.closed


def test_successful_responses_are_closed():
    session = Session()

    response = Response(
        206,
        {"Content-Range": "bytes 0-2/10"},
        b"012",
    )

    session.get_response = response

    with HttpFile(URL, session) as remote:
        assert session.probe_response.closed
        assert remote.read(3) == b"012"
        assert response.closed


def test_changed_etag_without_precondition_enforcement():
    session = Session()

    session.probe_response.headers["ETag"] = '"version-1"'

    session.get_response = Response(
        206,
        {
            "Content-Range": "bytes 0-2/10",
            "ETag": '"version-2"',
        },
        b"012",
    )

    with HttpFile(URL, session, tries=1) as remote:
        with pytest.raises(RemoteResourceChanged):
            remote.read(3)

        assert remote.tell() == 0

        with pytest.raises(RemoteResourceChanged):
            remote.read(1)

    assert session.get_response.closed
