"""Reading HTTP response bodies with a size limit.

``requests`` reads the whole body into memory on ``resp.content`` /
``resp.json()``; an endless or huge response would exhaust memory. Requests
are therefore sent with ``stream=True`` and the body is read here in chunks,
up to a limit.
"""

from __future__ import annotations

import codecs
import json
from typing import Any

import requests

from .exceptions import PolonConnectionError, PolonResponseTooLarge

CHUNK_SIZE = 64 * 1024


def _content_length(resp) -> int | None:
    value = (getattr(resp, "headers", None) or {}).get("Content-Length")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None  # malformed header: rely on counting the bytes read


def read_body(resp, url: str, limit: int) -> bytes:
    """Read the body of a streamed response, at most ``limit`` bytes.

    The response is always closed (the connection goes back to the pool or,
    when reading was aborted, is dropped).

    :raises PolonResponseTooLarge: ``Content-Length`` or the bytes actually
        read (after decompression) exceed ``limit``,
    :raises PolonConnectionError: network error or timeout while reading.
    """
    try:
        length = _content_length(resp)
        if length is not None and length > limit:
            raise PolonResponseTooLarge(url, limit, length)
        chunks = []
        total = 0
        try:
            for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                total += len(chunk)
                if total > limit:
                    raise PolonResponseTooLarge(url, limit)
                chunks.append(chunk)
        except requests.RequestException as e:
            raise PolonConnectionError(
                f"Connection error while reading the response from {url}: {e}"
            ) from e
        return b"".join(chunks)
    finally:
        resp.close()


def body_text(body: bytes, resp) -> str:
    """The body decoded with the response's charset (UTF-8 if unknown)."""
    encoding = getattr(resp, "encoding", None) or "utf-8"
    try:
        codecs.lookup(encoding)
    except LookupError:
        encoding = "utf-8"  # unknown charset in Content-Type
    return body.decode(encoding, errors="replace")


def body_json(body: bytes) -> Any:
    """The body decoded as JSON.

    :raises ValueError: not valid JSON (or not valid UTF-8/16/32).
    """
    return json.loads(body)
