"""Serve one byte range of a stored file whose size is known.

Preview endpoints advertise ``Accept-Ranges: bytes`` for audio and video so
players can seek. Storage streams have no offset support, so a range is cut
from the stream while it is read.

Invariant: a partial body holds exactly the bytes ``start`` to ``stop - 1`` of
the file, so its length always equals the ``Content-Length`` sent with it, and
``Content-Range`` always names the file size the caller supplied.
"""

from collections.abc import Generator, Iterable, Iterator
from dataclasses import dataclass
from http import HTTPStatus

from flask import Response
from werkzeug.http import parse_range_header


@dataclass(frozen=True)
class ByteRangeBody:
    """A 206 or 416 response body and the headers that describe it."""

    content: bytes | Iterator[bytes]
    status: HTTPStatus
    headers: dict[str, str]


def select_byte_range(
    content: bytes | Iterable[bytes],
    *,
    size: int,
    range_header: str | None,
    if_range: str | None,
) -> ByteRangeBody | None:
    """Choose what to send for a request's ``Range`` header.

    Preconditions: ``content`` is the whole file, unread, and ``size`` is its
    stored length in bytes (zero or less when unknown).

    Postconditions: None means send the whole file unchanged, and ``content``
    is untouched. That happens when the size is unknown, the header is missing
    or malformed, it uses another unit, it asks for several ranges, or an
    ``If-Range`` validator is present (these responses carry no ETag or
    Last-Modified, so no validator can match). A single range starting at or
    past the end gives a 416 body with ``Content-Range: bytes */size``. Any
    other single range gives a 206 body whose stream, when read, yields only
    the requested bytes and then closes the source stream. Nothing is read
    from ``content`` until the returned stream is iterated.
    """
    if size <= 0 or not range_header or if_range:
        return None
    requested = parse_range_header(range_header)
    if requested is None or requested.units != "bytes" or len(requested.ranges) != 1:
        return None

    bounds = requested.range_for_length(size)
    if bounds is None:
        return ByteRangeBody(
            content=b"",
            status=HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
            headers={"Content-Range": f"bytes */{size}", "Content-Length": "0"},
        )

    start, stop = bounds
    body = content[start:stop] if isinstance(content, bytes) else _slice_stream(content, start, stop)
    return ByteRangeBody(
        content=body,
        status=HTTPStatus.PARTIAL_CONTENT,
        headers={"Content-Range": f"bytes {start}-{stop - 1}/{size}", "Content-Length": str(stop - start)},
    )


def _slice_stream(chunks: Iterable[bytes], start: int, stop: int) -> Iterator[bytes]:
    """Yield the bytes from ``start`` up to ``stop`` of a chunked stream.

    Preconditions: ``0 <= start < stop``. Postconditions: chunks before the
    range are read and dropped, no chunk after the one holding ``stop - 1`` is
    read, and a generator source is closed when the slice finishes or is
    abandoned. A short source yields fewer bytes without raising.
    """
    iterator = iter(chunks)
    offset = 0
    try:
        chunk = next(iterator, None)
        while chunk is not None:
            chunk_end = offset + len(chunk)
            if chunk_end > start:
                yield chunk[max(start - offset, 0) : min(stop - offset, len(chunk))]
            offset = chunk_end
            chunk = next(iterator, None) if offset < stop else None
    finally:
        if isinstance(iterator, Generator):
            iterator.close()


def apply_byte_range(response: Response, byte_range: ByteRangeBody) -> None:
    """Replace a whole-file response's body, status and range headers in place.

    Preconditions: ``response`` was built for the same file and has not been
    sent. Postconditions: the body, status, ``Content-Range`` and
    ``Content-Length`` match ``byte_range``; every other header is kept.
    """
    if isinstance(byte_range.content, bytes):
        response.set_data(byte_range.content)
    else:
        response.response = byte_range.content
    response.status_code = byte_range.status
    response.headers.update(byte_range.headers)
