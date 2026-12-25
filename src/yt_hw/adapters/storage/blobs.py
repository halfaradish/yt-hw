"""Content-addressed immutable evidence blobs on the local filesystem."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path

from yt_hw.domain.errors import StorageError

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


class FileBlobStore:
    """Store immutable bytes under ``<root>/<first two hex>/<sha256>``.

    Writes go to a temporary file in the destination directory, are flushed and
    fsynced, then atomically renamed into place. An existing blob is never
    overwritten. Digests are validated before being used as path components.
    """

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """Directory that holds all content-addressed blobs."""

        return self._root

    def _resolve(self, sha256: str) -> Path:
        if _DIGEST_RE.fullmatch(sha256) is None:
            raise ValueError(
                "invalid SHA-256 digest: expected exactly 64 lowercase hexadecimal characters"
            )
        return self._root / sha256[:2] / sha256

    def put(self, data: bytes) -> str:
        """Store bytes and return their lowercase SHA-256 hex digest."""

        digest = hashlib.sha256(data).hexdigest()
        target = self._resolve(digest)
        if target.is_file():
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=target.parent,
                prefix=f".{digest}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
            self._fsync_directory(target.parent)
        except OSError as exc:
            if tmp_path is not None:
                with suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
            raise StorageError(f"cannot write blob {digest}: {exc}") from exc
        return digest

    def put_stream(self, chunks: Iterable[bytes]) -> str:
        """Stream chunks to a temporary file, hash them, then atomically publish.

        The iterable may raise while reading a network response; its failure is
        propagated after the temporary file is removed. No complete payload is
        retained in memory.
        """

        self._root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self._root,
                prefix=".incoming.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                for chunk in chunks:
                    if not chunk:
                        continue
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            sha256 = digest.hexdigest()
            target = self._resolve(sha256)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                tmp_path.unlink(missing_ok=True)
                return sha256
            os.replace(tmp_path, target)
            tmp_path = None
            self._fsync_directory(target.parent)
            return sha256
        except OSError as exc:
            raise StorageError(f"cannot stream blob into {self._root}: {exc}") from exc
        finally:
            if tmp_path is not None:
                with suppress(OSError):
                    tmp_path.unlink(missing_ok=True)

    def get(self, sha256: str) -> bytes:
        """Read bytes by digest or raise ``KeyError`` when absent."""

        target = self._resolve(sha256)
        try:
            data = target.read_bytes()
        except FileNotFoundError:
            raise KeyError(sha256) from None
        except OSError as exc:
            raise StorageError(f"cannot read blob {sha256}: {exc}") from exc
        actual = hashlib.sha256(data).hexdigest()
        if actual != sha256:
            raise StorageError(
                f"blob {sha256} failed its integrity check (content digest {actual})"
            )
        return data

    def path(self, sha256: str) -> Path:
        """Return the local path for an existing digest or raise ``KeyError``."""

        target = self._resolve(sha256)
        if not target.is_file():
            raise KeyError(sha256)
        return target

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        """Best-effort directory fsync; not every platform supports it."""

        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        try:
            fd = os.open(directory, flags)
        except OSError:
            return
        try:
            with suppress(OSError):
                os.fsync(fd)
        finally:
            os.close(fd)
