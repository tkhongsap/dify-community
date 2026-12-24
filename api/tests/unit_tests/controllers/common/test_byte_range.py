"""Unit tests for byte-range selection on stored-file previews."""

from collections.abc import Iterator
from http import HTTPStatus

import pytest
from flask import Response

from controllers.common.byte_range import ByteRangeBody, apply_byte_range, select_byte_range

_FILE = b"0123456789abcdefghij"


def _chunks(data: bytes = _FILE, size: int = 3) -> Iterator[bytes]:
    yield from (data[index : index + size] for index in range(0, len(data), size))


def _read(body: ByteRangeBody) -> bytes:
    return body.content if isinstance(body.content, bytes) else b"".join(body.content)


@pytest.mark.parametrize(
    ("range_header", "expected", "content_range"),
    [
        ("bytes=0-4", b"01234", "bytes 0-4/20"),
        ("bytes=4-10", b"456789a", "bytes 4-10/20"),
        ("bytes=18-", b"ij", "bytes 18-19/20"),
        ("bytes=-3", b"hij", "bytes 17-19/20"),
        ("bytes=15-99", b"fghij", "bytes 15-19/20"),
        ("bytes=7-7", b"7", "bytes 7-7/20"),
    ],
)
@pytest.mark.parametrize("as_stream", [True, False], ids=["stream", "bytes"])
def test_single_range_returns_exactly_the_requested_bytes(
    range_header: str, expected: bytes, content_range: str, as_stream: bool
) -> None:
    content = _chunks() if as_stream else _FILE

    body = select_byte_range(content, size=len(_FILE), range_header=range_header, if_range=None)

    assert body is not None
    assert body.status == HTTPStatus.PARTIAL_CONTENT
    assert _read(body) == expected
    assert body.headers == {"Content-Range": content_range, "Content-Length": str(len(expected))}


@pytest.mark.parametrize(
    ("range_header", "if_range", "size"),
    [
        (None, None, 20),
        ("", None, 20),
        ("bytes=abc", None, 20),
        ("bytes=5-2", None, 20),
        ("items=0-4", None, 20),
        ("bytes=0-1,5-6", None, 20),
        ("bytes=0-4", '"etag"', 20),
        ("bytes=0-4", None, 0),
    ],
    ids=["missing", "empty", "malformed", "reversed", "other-unit", "multiple", "if-range", "unknown-size"],
)
def test_unusable_requests_send_the_whole_file(range_header: str | None, if_range: str | None, size: int) -> None:
    assert select_byte_range(_chunks(), size=size, range_header=range_header, if_range=if_range) is None


def test_range_past_the_end_is_unsatisfiable() -> None:
    body = select_byte_range(_chunks(), size=len(_FILE), range_header="bytes=20-", if_range=None)

    assert body == ByteRangeBody(
        content=b"",
        status=HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
        headers={"Content-Range": "bytes */20", "Content-Length": "0"},
    )


def test_stream_stops_reading_and_closes_after_the_range() -> None:
    read: list[bytes] = []
    closed: list[bool] = []

    def source() -> Iterator[bytes]:
        try:
            for chunk in _chunks():
                read.append(chunk)
                yield chunk
        finally:
            closed.append(True)

    body = select_byte_range(source(), size=len(_FILE), range_header="bytes=2-4", if_range=None)

    assert body is not None
    assert read == []
    assert _read(body) == b"234"
    assert read == [b"012", b"345"]
    assert closed == [True]


def test_apply_byte_range_replaces_body_status_and_range_headers() -> None:
    response = Response(_chunks(), mimetype="video/mp4", direct_passthrough=True)
    response.headers["Content-Length"] = "20"
    response.headers["Accept-Ranges"] = "bytes"
    body = select_byte_range(_FILE, size=len(_FILE), range_header="bytes=10-", if_range=None)
    assert body is not None

    apply_byte_range(response, body)

    assert response.status_code == HTTPStatus.PARTIAL_CONTENT
    assert response.get_data() == b"abcdefghij"
    assert response.headers["Content-Range"] == "bytes 10-19/20"
    assert response.headers["Content-Length"] == "10"
    assert response.headers["Accept-Ranges"] == "bytes"
