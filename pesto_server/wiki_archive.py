"""Extract bounded, untrusted wiki archives without following archive links."""

from __future__ import annotations

import asyncio
import gzip
import os
import shutil
import stat
import tarfile
import threading
import unicodedata
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from fastapi import HTTPException, UploadFile

DEFAULT_LIMIT = 25 * 1024 * 1024
MAX_FILES = 10000
WIKI_TIMEOUT_SECONDS = 120
_wiki_operation_lock = threading.Lock()


def archive_limit() -> int:
    try:
        limit = int(os.environ.get("PESTO_MAX_WIKI_ARCHIVE_BYTES", DEFAULT_LIMIT))
        if limit <= 0:
            raise ValueError
        return limit
    except ValueError as exc:
        raise RuntimeError("PESTO_MAX_WIKI_ARCHIVE_BYTES must be positive") from exc


async def save_upload(upload: UploadFile, path: Path, limit: int) -> None:
    total = 0
    with path.open("wb") as dest:
        while chunk := await upload.read(65536):
            total += len(chunk)
            if total > limit:
                raise HTTPException(status_code=413, detail="Archive too large")
            dest.write(chunk)


def _path(name: str) -> PurePosixPath:
    # Backslashes and drive prefixes are unsafe on Windows even when the
    # server extracts on POSIX; reject them consistently on every platform.
    if not name or "\\" in name or "\x00" in name or ":" in name:
        raise ValueError("Invalid archive path")
    parts = PurePosixPath(name)
    if parts.is_absolute() or any(part == ".." for part in name.split("/")):
        raise ValueError("Invalid archive path")
    return parts


class _BoundedReader:
    def __init__(self, source, limit: int):
        self.source = source
        self.limit = limit
        self.total = 0

    def read(self, size: int = -1) -> bytes:
        remaining = self.limit - self.total
        if size < 0 or size > remaining + 1:
            size = remaining + 1
        data = self.source.read(size)
        self.total += len(data)
        if self.total > self.limit:
            raise HTTPException(
                status_code=413, detail="Decompressed archive too large"
            )
        return data


def extract_archive(path: Path, root: Path, limit: int) -> None:
    count = 0
    total = 0
    seen: set[str] = set()

    def extract(name, size, is_dir, stream):
        nonlocal count, total
        rel = _path(name.rstrip("/"))
        key = unicodedata.normalize("NFC", str(rel)).casefold()
        if key in seen:
            raise ValueError("Duplicate archive path")
        seen.add(key)
        count += 1
        total += size
        if count > MAX_FILES or total > limit:
            raise HTTPException(status_code=413, detail="Extracted archive too large")
        dest = root.joinpath(*rel.parts)
        if is_dir:
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as target:
                shutil.copyfileobj(stream, target, 65536)

    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                for item in archive.infolist():
                    mode = item.external_attr >> 16
                    kind = stat.S_IFMT(mode)
                    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                        raise ValueError(
                            "Archive links and special files are forbidden"
                        )
                    with archive.open(item) as stream:
                        extract(item.filename, item.file_size, item.is_dir(), stream)
        else:
            # Bound the entire decompressed tar stream, including padding,
            # metadata and trailing bytes, not only declared file contents.
            with gzip.open(path, "rb") as compressed:
                bounded = _BoundedReader(compressed, limit + 1024 * 1024)
                with tarfile.open(fileobj=bounded, mode="r|") as archive:
                    for item in archive:
                        if not (item.isfile() or item.isdir()):
                            raise ValueError(
                                "Archive links and special files are forbidden"
                            )
                        stream = archive.extractfile(item) if item.isfile() else None
                        try:
                            extract(item.name, item.size, item.isdir(), stream)
                        finally:
                            if stream:
                                stream.close()
                while bounded.read(65536):
                    pass
    except HTTPException:
        raise
    except (
        ValueError,
        RuntimeError,
        OSError,
        EOFError,
        tarfile.TarError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        raise HTTPException(
            status_code=422, detail="Invalid or unsafe wiki archive"
        ) from exc


class WikiBodyLimitMiddleware:
    """Limit authenticated multipart requests before and during parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") not in (
            "/wiki/validate",
            "/wiki/import",
        ):
            await self.app(scope, receive, send)
            return
        maximum = archive_limit() + 1024 * 1024
        headers = dict(scope.get("headers", []))
        length = headers.get(b"content-length")
        if length is not None:
            try:
                declared = int(length)
            except ValueError:
                await self._error(send, 400, b"Invalid Content-Length")
                return
            if declared < 0 or declared > maximum:
                await self._error(send, 413, b"Archive request too large")
                return
        if not _wiki_operation_lock.acquire(blocking=False):
            await self._error(send, 429, b"Another wiki operation is running")
            return
        try:
            total = 0

            async def limited_receive():
                nonlocal total
                message = await receive()
                if message["type"] == "http.request":
                    total += len(message.get("body", b""))
                    if total > maximum:
                        raise HTTPException(
                            status_code=413, detail="Archive request too large"
                        )
                return message

            response_started = False

            async def tracked_send(message):
                nonlocal response_started
                if message["type"] == "http.response.start":
                    response_started = True
                await send(message)

            try:
                async with asyncio.timeout(WIKI_TIMEOUT_SECONDS):
                    await self.app(scope, limited_receive, tracked_send)
            except TimeoutError:
                if not response_started:
                    await self._error(send, 504, b"Wiki operation timed out")
        finally:
            _wiki_operation_lock.release()

    @staticmethod
    async def _error(send, status, detail):
        body = b'{"detail":"' + detail + b'"}'
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
