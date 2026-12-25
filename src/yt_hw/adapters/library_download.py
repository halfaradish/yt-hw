"""Bounded streaming GET for public course resources (never sends cookies)."""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import urljoin

import httpx

from yt_hw.adapters.storage import FileBlobStore
from yt_hw.application.ports.library import FetchReceipt
from yt_hw.domain.errors import LibraryResourceError
from yt_hw.domain.rules.library import public_host

_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 5


class HttpLibraryDownloader:
    """Stream approved public hosts into immutable blobs with size/time budgets."""

    def __init__(
        self,
        blob_store: FileBlobStore,
        *,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._blobs = blob_store
        self._timeout_s = timeout_s
        self._transport = transport
        # One pooled client per sync command keeps TLS connections warm. The
        # client is deliberately cookie-free; reusing it adds no credentials.
        self._client: httpx.Client | None = None

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                follow_redirects=False,
                timeout=self._timeout_s,
                transport=self._transport,
                headers={
                    "User-Agent": "yt-hw-library/0.1 (public course resource; no cookies)",
                    "Accept-Encoding": "identity",
                },
            )
        return self._client

    def fetch(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        max_bytes: int,
    ) -> FetchReceipt:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        current = url
        self._validate_url(current, allowed_hosts)
        try:
            client = self._http()
            for _ in range(_MAX_REDIRECTS + 1):
                with client.stream("GET", current) as response:
                    if response.status_code in _REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location:
                            raise LibraryResourceError("redirect_without_location")
                        current = urljoin(current, location)
                        self._validate_url(current, allowed_hosts)
                        continue
                    if response.status_code != 200:
                        raise LibraryResourceError(f"http_{response.status_code}")
                    media_type = (
                        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    )
                    declared_length = _content_length(response)
                    if declared_length is not None and declared_length > max_bytes:
                        raise LibraryResourceError("too_large")
                    seen = 0

                    def chunks(declared: int | None = declared_length) -> Iterator[bytes]:
                        nonlocal seen
                        for chunk in response.iter_bytes(chunk_size=64 * 1024):
                            seen += len(chunk)
                            if seen > max_bytes:
                                raise LibraryResourceError("too_large")
                            yield chunk
                        if declared is not None and seen != declared:
                            raise LibraryResourceError("length_mismatch")
                        if seen == 0:
                            raise LibraryResourceError("empty_resource")

                    sha256 = self._blobs.put_stream(chunks())
                    return FetchReceipt(
                        sha256=sha256,
                        size_bytes=seen,
                        media_type=media_type or "application/octet-stream",
                    )
            raise LibraryResourceError("too_many_redirects")
        except LibraryResourceError:
            raise
        except httpx.HTTPError as exc:
            raise LibraryResourceError("transport_error") from exc
        except ValueError as exc:
            raise LibraryResourceError("invalid_redirect") from exc

    @staticmethod
    def _validate_url(url: str, allowed_hosts: frozenset[str]) -> None:
        host = public_host(url)
        if host is None:
            raise LibraryResourceError("invalid_url")
        if host not in allowed_hosts:
            raise LibraryResourceError("host_not_allowed")


def _content_length(response: httpx.Response) -> int | None:
    raw = response.headers.get("content-length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None
