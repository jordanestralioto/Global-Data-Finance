"""Constrain redirect headers and bounded HTTP response bodies."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import cast

import httpx

from ..macro_exceptions import SecurityError

_PUBLIC_REDIRECT_HEADERS = frozenset(
    {
        'accept',
        'accept-encoding',
        'accept-language',
        'connection',
        'host',
        'user-agent',
    }
)


def redirect_target_hook(
    *, allow_cross_origin: bool
) -> Callable[[httpx.Request], Awaitable[None]]:
    """Reject an unsafe redirect hop of one request chain before it is sent.

    The first request sent defines the origin. A chain that starts on HTTPS
    never continues on another scheme; without cross-origin permission,
    every later hop also keeps the initial host and port.
    """
    initial: httpx.URL | None = None

    async def reject_unsafe_target(request: httpx.Request) -> None:
        nonlocal initial
        if initial is None:
            initial = request.url
            return
        target = request.url
        if initial.scheme == 'https' and target.scheme != 'https':
            raise SecurityError(
                f'redirect target {_display_origin(target)} leaves HTTPS'
            )
        if not allow_cross_origin and _origin(target) != _origin(initial):
            raise SecurityError(
                f'redirect target {_display_origin(target)} is outside the '
                f'requested origin {_display_origin(initial)}'
            )

    return reject_unsafe_target


def redirect_header_hook(
    url: str,
) -> Callable[[httpx.Request], Awaitable[None]]:
    """Keep credentials on the original scheme, host, and port only."""
    origin = _origin(httpx.URL(url))

    async def restrict_headers(request: httpx.Request) -> None:
        if _origin(request.url) != origin:
            for name in tuple(request.headers):
                if name not in _PUBLIC_REDIRECT_HEADERS:
                    del request.headers[name]

    return restrict_headers


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return (url.scheme, url.host, url.port)


def _display_origin(url: httpx.URL) -> str:
    """Render scheme, host, and port without credentials, path, or query."""
    return str(httpx.URL(scheme=url.scheme, host=url.host, port=url.port))


def bounded_download_headers(
    headers: Mapping[str, str] | None, max_bytes: int | None
) -> dict[str, str] | None:
    """Disable HTTP content decoding when the caller sets a byte budget."""
    if max_bytes is None:
        return dict(headers) if headers is not None else None
    return identity_headers(headers)


def identity_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Request unencoded content while retaining other caller headers."""
    merged = httpx.Headers(headers)
    merged['Accept-Encoding'] = 'identity'
    return dict(merged.items())


def validate_download_response_headers(
    headers: Mapping[str, str], max_bytes: int | None, output_path: str
) -> None:
    """Reject encoded or oversized bounded responses before body reading."""
    if max_bytes is None:
        return
    encoding = headers.get('content-encoding', '').strip().casefold()
    if encoding not in {'', 'identity'}:
        raise SecurityError(
            'bounded download requires identity Content-Encoding', output_path
        )
    length = declared_content_length(headers)
    if length is not None and length > max_bytes:
        raise SecurityError(
            'download Content-Length exceeds configured byte limit '
            f'({length} > {max_bytes})',
            output_path,
        )


def validate_download_response_length(
    headers: Mapping[str, str], written_bytes: int, output_path: str
) -> None:
    """Compare persisted identity bytes with their own GET declaration."""
    if headers.get('content-encoding', '').strip().casefold() not in {
        '',
        'identity',
    }:
        return
    expected = declared_content_length(headers)
    if expected is not None and written_bytes != expected:
        raise httpx.RemoteProtocolError(
            f'Download Content-Length mismatch for {output_path}: '
            f'expected {expected} bytes, received {written_bytes}'
        )


def declared_content_length(headers: Mapping[str, str]) -> int | None:
    """Return a ``Content-Length`` written only with ASCII digits, or ``None``.

    RFC 9110 defines the field as decimal digits, so a sign, separator,
    space, or non-ASCII digit never declares a length.
    """
    raw_length = headers.get('content-length')
    if raw_length is None or not (
        raw_length.isascii() and raw_length.isdigit()
    ):
        return None
    try:
        return int(raw_length)
    except ValueError:
        return None


def download_response_hook(
    max_bytes: int | None, output_path: str
) -> Callable[[httpx.Response], Awaitable[None]]:
    """Enforce the budget before HTTPX consumes redirect or final bodies.

    An HTTP error response keeps its status and headers, such as
    ``Retry-After``, for the caller even when its headers break the policy.
    HTTPX never reads an error body, and any later read is refused.
    """

    async def guard_response(response: httpx.Response) -> None:
        if max_bytes is None:
            return
        stream = cast(httpx.AsyncByteStream, response.stream)
        try:
            validate_download_response_headers(
                response.headers, max_bytes, output_path
            )
        except SecurityError as refusal:
            if not response.is_error:
                raise
            response.stream = _RefusedResponseStream(stream, refusal)
            return
        response.stream = _BoundedResponseStream(
            stream, max_bytes, output_path
        )

    return guard_response


class _RefusedResponseStream(httpx.AsyncByteStream):
    """Hold an error response whose body broke the download policy."""

    def __init__(
        self, stream: httpx.AsyncByteStream, refusal: SecurityError
    ) -> None:
        self._stream = stream
        self._refusal = refusal

    def __aiter__(self) -> AsyncIterator[bytes]:
        """Refuse every read before any transport byte is consumed."""
        raise self._refusal

    async def aclose(self) -> None:
        """Release the underlying response without reading its body."""
        await self._stream.aclose()


class _BoundedResponseStream(httpx.AsyncByteStream):
    """Count transport bytes before any HTTPX buffering or content decoding."""

    def __init__(
        self, stream: httpx.AsyncByteStream, limit: int, output_path: str
    ) -> None:
        self._stream = stream
        self._limit = limit
        self._output_path = output_path

    async def __aiter__(self) -> AsyncIterator[bytes]:
        received = 0
        async for chunk in self._stream:
            received += len(chunk)
            if received > self._limit:
                raise SecurityError(
                    'download exceeds configured byte limit '
                    f'({received} > {self._limit})',
                    self._output_path,
                )
            yield chunk

    async def aclose(self) -> None:
        """Release the underlying response even when its body is rejected."""
        await self._stream.aclose()
