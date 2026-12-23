"""Public-resource downloader for fonts and question images."""

from __future__ import annotations

from dataclasses import dataclass

import httpx


@dataclass(frozen=True, slots=True)
class DownloadedResource:
    data: bytes
    content_type: str


class HttpxDownloader:
    """Small synchronous GET client with size and URL-scheme guards."""

    def __init__(
        self,
        *,
        timeout_s: float = 30.0,
        max_bytes: int = 20 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._timeout_s = timeout_s
        self._max_bytes = max_bytes
        self._transport = transport

    def get(self, url: str) -> DownloadedResource:
        if not url.startswith(("https://", "http://")):
            raise ValueError("resource URL must be http(s)")
        with (
            httpx.Client(
                follow_redirects=True,
                timeout=self._timeout_s,
                transport=self._transport,
                headers={"User-Agent": "yt-hw/0.1 (+local public resource fetch)"},
            ) as client,
            client.stream("GET", url) as response,
        ):
            response.raise_for_status()
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > self._max_bytes:
                    raise httpx.HTTPError("resource exceeds download size limit")
                chunks.append(chunk)
            content_type = response.headers.get("content-type", "").split(";")[0].strip()
        return DownloadedResource(data=b"".join(chunks), content_type=content_type)
