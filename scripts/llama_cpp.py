#!/usr/bin/env python3
"""Utilities for verifying user-supplied GGUF models and release downloads.

Install, run and inspect a local llama-server with a user-supplied model.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path

if sys.version_info < (3, 10):
    print(
        "Python 3.10 or newer is required "
        f"(found {sys.version_info[0]}.{sys.version_info[1]})",
        file=sys.stderr,
    )
    raise SystemExit(1)

# The pinned release was resolved against upstream's GitHub releases API.
DEFAULT_VERSION = "b12676"


def select_cpu_asset(assets: list[dict], system: str, machine: str) -> dict:
    os_name = {"Linux": "ubuntu", "Darwin": "macos"}.get(system)
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(
        machine.lower()
    )
    if not os_name or not arch:
        raise ValueError("No supported prebuilt release for this OS and architecture")
    pattern = re.compile(rf"^llama-.+-bin-{os_name}-{arch}\.tar\.gz$")
    candidates = [asset for asset in assets if pattern.fullmatch(asset.get("name", ""))]
    if len(candidates) != 1:
        raise ValueError("Expected exactly one CPU release asset")
    return candidates[0]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_digest(path: Path, digest: str | None) -> None:
    if not digest or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Release asset has no valid SHA-256 digest")
    if sha256_file(path) != digest[7:]:
        raise ValueError("Release asset SHA-256 mismatch")


def verify_gguf(path: Path) -> None:
    with path.open("rb") as stream:
        if stream.read(4) != b"GGUF":
            raise ValueError("File is not a GGUF model")


class HTTPSOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            raise ValueError("Only HTTPS redirects are allowed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_model(url: str, dest: Path, expected: str | None = None) -> tuple[Path, str]:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Model URL must be HTTPS without embedded credentials")
    if expected is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError("Invalid expected SHA-256")
    name = Path(urllib.parse.unquote(parsed.path)).name
    if not name or name in (".", "..") or not name.lower().endswith(".gguf"):
        raise ValueError("Model URL must end in a GGUF filename")
    dest.mkdir(parents=True, exist_ok=True)
    final = dest / name
    partial = dest / (name + ".part")
    if final.exists():
        raise ValueError("Model destination already exists")
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "pesto-llama-cpp"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(HTTPSOnlyRedirect())
    with opener.open(request, timeout=60) as response:
        if offset and response.status == 206:
            if not response.headers.get("Content-Range", "").startswith(
                f"bytes {offset}-"
            ):
                raise ValueError("Unexpected response to download resume")
            mode = "ab"
        elif response.status == 200:
            mode = "wb"
        else:
            raise ValueError("Unexpected download response")
        length = response.headers.get("Content-Length")
        if length and int(length) > shutil.disk_usage(dest).free:
            raise ValueError("Not enough free disk space for model download")
        if partial.is_symlink() or (partial.exists() and partial.stat().st_nlink != 1):
            raise ValueError("Unsafe partial model file")
        with partial.open(mode) as target:
            while chunk := response.read(1024 * 1024):
                target.write(chunk)
    try:
        verify_gguf(partial)
        digest = sha256_file(partial)
        if expected is not None and digest != expected.lower():
            raise ValueError("Model SHA-256 mismatch")
    except ValueError:
        partial.unlink(missing_ok=True)
        raise
    # Link is atomic and cannot replace an existing user file. If unsupported,
    # reserve the name exclusively and copy; never overwrite a user's file.
    try:
        os.link(partial, final)
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV):
            raise
        try:
            with final.open("xb") as target, partial.open("rb") as source:
                shutil.copyfileobj(source, target)
        except FileExistsError:
            raise ValueError("Model destination already exists") from exc
        except BaseException:
            final.unlink(missing_ok=True)
            raise
    partial.unlink()
    return final, digest


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("use-model", help="Verify a local GGUF file")
    inspect.add_argument("--path", type=Path, required=True)
    fetch = sub.add_parser(
        "fetch-model", help="Download a user-selected GGUF over HTTPS"
    )
    fetch.add_argument("--url", required=True)
    fetch.add_argument("--sha256")
    fetch.add_argument(
        "--dest", type=Path, default=Path.home() / ".local/share/pesto/models"
    )
    install = sub.add_parser("install")
    install.add_argument(
        "--method", choices=("auto", "release", "apt", "brew", "source"), default="auto"
    )
    install.add_argument("--version", default=DEFAULT_VERSION)
    install.add_argument("--prefix", type=Path)
    install.add_argument("--allow-sudo", action="store_true")
    install.add_argument("--jobs", type=int, help="maximum parallel source build jobs")
    install.add_argument(
        "--force",
        action="store_true",
        help="replace an existing installation after the new build succeeds",
    )
    serve = sub.add_parser("serve")
    serve.add_argument("--model", type=Path, required=True)
    serve.add_argument("--port", type=int, default=8081)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--ctx", type=int, default=4096)
    serve.add_argument("--threads", type=int, default=max(1, os.cpu_count() or 1))
    serve.add_argument("--alias")
    serve.add_argument("--prefix", type=Path)
    sub.add_parser("stop")
    sub.add_parser("status")
    env = sub.add_parser("env")
    env.add_argument("--docker", action="store_true")
    sub.add_parser("check")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "fetch-model":
            path, digest = fetch_model(args.url, args.dest, args.sha256)
            print(f"GGUF downloaded to {path}; SHA-256: {digest}")
        elif args.command == "use-model":
            verify_gguf(args.path)
            print(f"GGUF valid; SHA-256: {sha256_file(args.path)}")
        else:
            import llama_runtime as runtime

            if args.command == "install":
                runtime.install(args)
            elif args.command == "serve":
                runtime.serve(args)
            elif args.command == "stop":
                runtime.stop()
            elif args.command == "status":
                state = runtime.read_state()
                print("running" if runtime.matches_process(state) else "stopped")
            elif args.command == "env":
                print(runtime.environment(args.docker))
            elif args.command == "check":
                runtime.check()
        return 0
    except Exception as exc:
        # Never echo a user-provided URL, which may contain signed query secrets.
        message = str(exc)
        if args.command == "fetch-model":
            message = message.replace(args.url, "[model URL]")
            message = re.sub(r"https?://[^\s]+", "[URL]", message)
        print(f"llama.cpp: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
