"""Tests for the content-addressed file blob store using synthetic bytes only."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from yt_hw.adapters.storage import FileBlobStore
from yt_hw.domain.errors import StorageError


def _temporary_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return [path for path in root.rglob("*") if path.is_file() and path.name.endswith(".tmp")]


def test_put_get_path_roundtrip(tmp_path: Path) -> None:
    root = tmp_path / "blobs"
    store = FileBlobStore(root)
    data = b"synthetic evidence \x00\x01\xff payload"
    digest = store.put(data)

    assert digest == hashlib.sha256(data).hexdigest()
    assert len(digest) == 64
    assert digest == digest.lower()
    assert store.get(digest) == data
    location = store.path(digest)
    assert location.is_relative_to(root)
    assert location.name == digest
    assert location.read_bytes() == data

    # Re-putting identical bytes is idempotent and never rewrites the blob.
    assert store.put(data) == digest
    assert store.path(digest) == location
    assert location.read_bytes() == data
    assert _temporary_files(root) == []


def test_empty_and_distinct_blobs_survive_reopen(tmp_path: Path) -> None:
    root = tmp_path / "blobs"
    store = FileBlobStore(root)
    empty_digest = store.put(b"")
    assert empty_digest == hashlib.sha256(b"").hexdigest()

    payloads = [
        b"\x00\x01\x02",
        b"\xff" * 64,
        "合成证据：仅用于测试".encode(),
        b"a" * 1024,
    ]
    digests = [store.put(payload) for payload in payloads]
    assert len(set(digests)) == len(payloads)
    assert empty_digest not in digests

    reopened = FileBlobStore(root)
    assert reopened.get(empty_digest) == b""
    for digest, payload in zip(digests, payloads, strict=True):
        assert reopened.get(digest) == payload
        assert reopened.path(digest).read_bytes() == payload
    assert _temporary_files(root) == []


def test_missing_digest_raises_key_error_without_side_effects(tmp_path: Path) -> None:
    root = tmp_path / "blobs"
    store = FileBlobStore(root)
    missing = hashlib.sha256(b"never stored").hexdigest()

    with pytest.raises(KeyError):
        store.get(missing)
    with pytest.raises(KeyError):
        store.path(missing)
    assert list(root.rglob("*")) == []


@pytest.mark.parametrize(
    "bad_digest",
    [
        "",
        "abc",
        "A" * 64,
        "g" * 64,
        "a" * 63,
        "a" * 65,
        "a" * 64 + "\n",
        "../" + "a" * 61,
        "a" * 31 + "/" + "a" * 32,
        "a" * 31 + "\\" + "a" * 32,
        ".." + "a" * 62,
    ],
)
def test_invalid_digest_is_rejected(tmp_path: Path, bad_digest: str) -> None:
    store = FileBlobStore(tmp_path / "blobs")

    with pytest.raises(ValueError, match="SHA-256"):
        store.get(bad_digest)
    with pytest.raises(ValueError, match="SHA-256"):
        store.path(bad_digest)


def test_tampered_blob_is_detected(tmp_path: Path) -> None:
    store = FileBlobStore(tmp_path / "blobs")
    digest = store.put(b"original synthetic evidence")
    location = store.path(digest)
    location.write_bytes(b"tampered synthetic evidence")

    with pytest.raises(StorageError, match="integrity"):
        store.get(digest)


def test_failed_atomic_rename_leaves_no_partial_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "blobs"
    store = FileBlobStore(root)
    data = b"payload whose rename will fail"
    digest = hashlib.sha256(data).hexdigest()

    def _fail_replace(src: object, dst: object) -> None:
        raise OSError("simulated rename failure")

    monkeypatch.setattr("yt_hw.adapters.storage.blobs.os.replace", _fail_replace)

    with pytest.raises(StorageError, match="cannot write blob"):
        store.put(data)

    with pytest.raises(KeyError):
        store.get(digest)
    with pytest.raises(KeyError):
        store.path(digest)
    assert _temporary_files(root) == []
