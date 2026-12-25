from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from yt_hw.adapters.library_download import HttpLibraryDownloader
from yt_hw.adapters.storage import FileBlobStore
from yt_hw.domain.errors import LibraryResourceError

Handler = Callable[[httpx.Request], httpx.Response]
_HOSTS = frozenset({"a.example.invalid", "b.example.invalid"})


def _downloader(tmp_path: Path, handler: Handler) -> HttpLibraryDownloader:
    return HttpLibraryDownloader(
        FileBlobStore(tmp_path / "blobs"),
        transport=httpx.MockTransport(handler),
    )


class _Chunks(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks


def test_fetch_streams_public_bytes_hashes_and_reuses_clean_client(tmp_path: Path) -> None:
    payload = b"\xff\xd8synthetic-image-bytes"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={
                "content-type": "image/jpeg; charset=binary",
                "content-length": str(len(payload)),
            },
            content=payload,
        )

    downloader = _downloader(tmp_path, handler)
    try:
        first = downloader.fetch(
            "https://a.example.invalid/public/image",
            allowed_hosts=_HOSTS,
            max_bytes=100,
        )
        second = downloader.fetch(
            "https://a.example.invalid/public/image-2",
            allowed_hosts=_HOSTS,
            max_bytes=100,
        )
        assert first == second
        assert first.sha256 == hashlib.sha256(payload).hexdigest()
        assert first.size_bytes == len(payload)
        assert first.media_type == "image/jpeg"
        store = FileBlobStore(tmp_path / "blobs")
        assert store.get(first.sha256) == payload
        assert len(seen) == 2
        assert all(request.method == "GET" for request in seen)
        assert all("cookie" not in request.headers for request in seen)
        assert all("authorization" not in request.headers for request in seen)
    finally:
        downloader.close()
    assert downloader._client is None


def test_redirects_are_validated_per_hop_and_too_many_fail(tmp_path: Path) -> None:
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.host == "a.example.invalid":
            return httpx.Response(302, headers={"location": "https://b.example.invalid/final"})
        return httpx.Response(200, content=b"synthetic")

    downloader = _downloader(tmp_path, handler)
    try:
        receipt = downloader.fetch(
            "https://a.example.invalid/start",
            allowed_hosts=_HOSTS,
            max_bytes=100,
        )
        assert receipt.size_bytes == len(b"synthetic")
        assert seen_hosts == ["a.example.invalid", "b.example.invalid"]
    finally:
        downloader.close()

    disallowed_seen: list[str] = []

    def redirect_out(request: httpx.Request) -> httpx.Response:
        disallowed_seen.append(request.url.host)
        return httpx.Response(307, headers={"location": "https://evil.example.invalid/payload"})

    blocked = _downloader(tmp_path / "blocked", redirect_out)
    try:
        with pytest.raises(LibraryResourceError) as error:
            blocked.fetch(
                "https://a.example.invalid/start",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert error.value.code == "host_not_allowed"
        assert "evil.example.invalid" not in str(error.value)
        assert disallowed_seen == ["a.example.invalid"]
    finally:
        blocked.close()

    redirect_count = 0

    def always_redirect(request: httpx.Request) -> httpx.Response:
        nonlocal redirect_count
        redirect_count += 1
        return httpx.Response(301, headers={"location": f"/hop-{redirect_count}"})

    looping = _downloader(tmp_path / "loop", always_redirect)
    try:
        with pytest.raises(LibraryResourceError) as loop_error:
            looping.fetch(
                "https://a.example.invalid/start",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert loop_error.value.code == "too_many_redirects"
        assert redirect_count == 6
    finally:
        looping.close()


def test_size_limits_apply_to_headers_and_streamed_chunks_without_partial_blob(
    tmp_path: Path,
) -> None:
    def declared_too_large(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "image/png", "content-length": "101"},
            stream=_Chunks([b"x" * 101]),
        )

    downloader = _downloader(tmp_path, declared_too_large)
    try:
        with pytest.raises(LibraryResourceError) as error:
            downloader.fetch(
                "https://a.example.invalid/image.png",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert error.value.code == "too_large"
    finally:
        downloader.close()

    def chunked_too_large(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "image/png"},
            stream=_Chunks([b"x" * 60, b"y" * 41]),
        )

    streamed = _downloader(tmp_path, chunked_too_large)
    try:
        with pytest.raises(LibraryResourceError) as streamed_error:
            streamed.fetch(
                "https://a.example.invalid/image.png",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert streamed_error.value.code == "too_large"
    finally:
        streamed.close()
    assert list((tmp_path / "blobs").glob("*")) == []


def test_empty_mismatched_and_missing_resources_map_to_stable_codes(tmp_path: Path) -> None:
    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_Chunks([]))

    def empty_downloader() -> HttpLibraryDownloader:
        return _downloader(tmp_path, empty)

    downloader = empty_downloader()
    try:
        with pytest.raises(LibraryResourceError) as error:
            downloader.fetch(
                "https://a.example.invalid/empty",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert error.value.code == "empty_resource"
    finally:
        downloader.close()

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    not_found = _downloader(tmp_path, missing)
    try:
        with pytest.raises(LibraryResourceError) as error:
            not_found.fetch(
                "https://a.example.invalid/missing",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert error.value.code == "http_404"
    finally:
        not_found.close()

    def mismatched(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": "4", "content-type": "image/jpeg"},
            stream=_Chunks([b"abc"]),
        )

    short_body = _downloader(tmp_path, mismatched)
    try:
        with pytest.raises(LibraryResourceError) as error:
            short_body.fetch(
                "https://a.example.invalid/short",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert error.value.code == "length_mismatch"
    finally:
        short_body.close()
    assert list((tmp_path / "blobs").glob("*")) == []


def test_transport_errors_and_unapproved_urls_never_leak_urls(tmp_path: Path) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("synthetic network failure", request=request)

    downloader = _downloader(tmp_path, broken)
    try:
        with pytest.raises(LibraryResourceError) as error:
            downloader.fetch(
                "https://a.example.invalid/private-token-value",
                allowed_hosts=_HOSTS,
                max_bytes=100,
            )
        assert error.value.code == "transport_error"
        assert "private-token-value" not in str(error.value)
        for url, code in (
            ("http://a.example.invalid/file", "invalid_url"),
            ("https://evil.example.invalid/file", "host_not_allowed"),
            ("https://user@a.example.invalid/file", "invalid_url"),
            ("https://a.example.invalid:8443/file", "invalid_url"),
            ("https://a.example.invalid:notaport/file", "invalid_url"),
        ):
            with pytest.raises(LibraryResourceError) as invalid:
                downloader.fetch(url, allowed_hosts=_HOSTS, max_bytes=100)
            assert invalid.value.code == code
    finally:
        downloader.close()
