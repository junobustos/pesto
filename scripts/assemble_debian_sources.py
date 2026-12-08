#!/usr/bin/env python3
"""Bounded Debian source-sidecar assembly. Never executes downloaded code."""

import datetime
import email.utils
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

MAX_DIFF_LINE_BYTES = 1024**2
MAX_DIFF_BYTES = 256 * 1024**2
MAX_TAR_MEMBERS = 250_000
MAX_TAR_BYTES = 8 * 1024**3
MAX_TAR_METADATA_BYTES = 16 * 1024**2
MAX_TAR_EXTENSION_DEPTH = 32


def authenticate_release(directory, keyring):
    """Authenticate the Sources index through a trusted image-supplied keyring."""
    release = directory / "InRelease"
    result = subprocess.run(
        ["gpgv", "--status-fd", "1", "--keyring", str(keyring.resolve()), str(release)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode or "[GNUPG:] VALIDSIG " not in result.stdout:
        raise ValueError(f"Debian archive signature rejected: {directory}")
    fields = control(release.read_bytes())
    now = datetime.datetime.now(datetime.timezone.utc)
    if fields.get("Origin") != "Debian" or not fields.get("Codename", "").startswith(
        "trixie"
    ):
        raise ValueError("unexpected archive identity")
    if email.utils.parsedate_to_datetime(fields["Date"]) > now + datetime.timedelta(
        minutes=5
    ):
        raise ValueError("future archive metadata")
    if (
        "Valid-Until" in fields
        and email.utils.parsedate_to_datetime(fields["Valid-Until"]) < now
    ):
        raise ValueError("expired archive metadata")
    entries = [line.split() for line in fields["SHA256"].strip().splitlines()]
    matches = [row for row in entries if row[2] == "main/source/Sources.xz"]
    if len(matches) != 1:
        raise ValueError("missing/duplicate Sources index")
    digest, size, _ = matches[0]
    verify_file(directory / "Sources.xz", {"size": int(size), "sha256": digest})
    return {
        "codename": fields["Codename"],
        "date": fields["Date"],
        "valid_until": fields.get("Valid-Until"),
        "sources_sha256": digest,
        "inrelease_sha256": hashlib.sha256(release.read_bytes()).hexdigest(),
        "signers": [
            line.split()[2]
            for line in result.stdout.splitlines()
            if line.startswith("[GNUPG:] VALIDSIG ")
        ],
    }


def verify_file(path, expected):
    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_size != expected["size"]
    ):
        raise ValueError(f"size/type mismatch: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected["sha256"]:
        raise ValueError(f"SHA256 mismatch: {path}")
    return digest.hexdigest()


def https_url(url):
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("source URL must be HTTPS without credentials")
    return url


def store_stream(stream, target, expected, floor=5 * 1024**3):
    """Exact-size streaming with atomic promotion and no partial trust."""
    filename(target.name)
    if target.exists() or target.is_symlink():
        raise ValueError(f"target already exists: {target}")
    fd, name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".part", dir=target.parent
    )
    part = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            size = 0
            while True:
                if shutil.disk_usage(target.parent).free < floor:
                    raise OSError("host disk floor breached")
                chunk = stream.read(min(1024 * 1024, expected["size"] - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > expected["size"]:
                    raise ValueError("download exceeds declared size")
                output.write(chunk)
        verify_file(part, expected)
        os.replace(part, target)
    finally:
        if part.exists():
            part.unlink()


def identity(name, version):
    """Validate original identifiers without repairing or stripping anything."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", name):
        raise ValueError(f"invalid original source name: {name!r}")
    if not re.fullmatch(r"(?:[0-9]+:)?[0-9][A-Za-z0-9.+~\-]*", version):
        raise ValueError(f"invalid original source version: {version!r}")
    return name, version


def control(data):
    """Parse one Debian control paragraph, optionally OpenPGP clear-signed."""
    text = data.decode("utf-8")
    if text.startswith("-----BEGIN PGP SIGNED MESSAGE-----"):
        text = text.split("\n\n", 1)[1].split("-----BEGIN PGP SIGNATURE-----", 1)[0]
        text = "\n".join(
            line[2:] if line.startswith("- ") else line for line in text.splitlines()
        )
    result = {}
    key = None
    for line in text.splitlines():
        if not line:
            continue
        if line[0].isspace():
            if key is None:
                raise ValueError("orphan continuation")
            result[key] += "\n" + line[1:]
        else:
            if ":" not in line:
                raise ValueError("invalid control field")
            key, value = line.split(":", 1)
            if key in result:
                raise ValueError(f"duplicate control field: {key}")
            result[key] = value.strip()
    return result


def filename(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_~\-]*", value):
        raise ValueError(f"unsafe original filename: {value!r}")
    return value


def checksums(fields, key="Checksums-Sha256"):
    result = []
    seen = set()
    for line in fields[key].strip().splitlines():
        digest, size, name = line.split()
        filename(name)
        if (
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not size.isdigit()
            or name in seen
        ):
            raise ValueError("invalid or duplicate checksum")
        seen.add(name)
        result.append({"filename": name, "sha256": digest, "size": int(size)})
    if not result:
        raise ValueError("empty checksum list")
    return result


def source_record(row, base):
    name, version = identity(row["Package"], row["Version"])
    directory = row["Directory"]
    if not directory.startswith("pool/") or any(
        not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", part) or part in (".", "..")
        for part in directory.split("/")
    ):
        raise ValueError("invalid source pool directory")
    files = [
        dict(a, url=https_url(f"{base}/{directory}/{a['filename']}"))
        for a in checksums(row)
    ]
    dscs = [a for a in files if a["filename"].endswith(".dsc")]
    if len(dscs) != 1:
        raise ValueError("source index must contain exactly one DSC")
    return {
        "name": name,
        "version": version,
        "dsc": dscs[0],
        "artifacts": [a for a in files if a not in dscs],
    }


def bind_plan(planned, authenticated):
    if identity(planned["name"], planned["version"]) != identity(
        authenticated["name"], authenticated["version"]
    ):
        raise ValueError("source plan identity mismatch")

    def signature(items):
        return sorted((filename(a["filename"]), a["size"], a["sha256"]) for a in items)

    if signature([planned["dsc"]] + planned["artifacts"]) != signature(
        [authenticated["dsc"]] + authenticated["artifacts"]
    ):
        raise ValueError("source plan not bound to authenticated archive metadata")


def obtain(artifact, cache, floor):
    import time
    import urllib.request

    target = cache / f"{artifact['sha256']}-{artifact['size']}"
    if target.exists():
        verify_file(target, artifact)
        return target
    error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(
                https_url(artifact["url"]), timeout=60
            ) as stream:
                https_url(stream.geturl())
                store_stream(stream, target, artifact, floor)
            return target
        except (OSError, ValueError) as exc:
            error = exc
            if "floor" in str(exc):
                raise
            if attempt < 2:
                time.sleep(1)
    raise ValueError(f"bounded download failed: {artifact['filename']}: {error}")


def assemble_tree(packages, metadata, output, cache, floor=5 * 1024**3):
    if output.exists():
        raise ValueError("assembly requires a fresh output directory")
    output.mkdir(parents=True)
    cache.mkdir(parents=True, exist_ok=True)
    index = []
    for package in sorted(packages, key=lambda p: (p["name"], p["version"])):
        name, version = identity(package["name"], package["version"])
        directory = output / "sources" / name / version
        directory.mkdir(parents=True)
        dsc = package["dsc"]
        source = metadata / filename(dsc["filename"])
        verify_file(source, dsc)
        match_dsc(source.read_bytes(), name, version, package["artifacts"])
        for artifact in [dsc] + package["artifacts"]:
            target = directory / filename(artifact["filename"])
            origin = source if artifact is dsc else obtain(artifact, cache, floor)
            os.link(origin, target)
            verify_file(target, artifact)
            index.append(
                {
                    "path": target.relative_to(output).as_posix(),
                    "size": artifact["size"],
                    "sha256": artifact["sha256"],
                }
            )
    return index


def build_tar(tree, output, floor=5 * 1024**3):
    """Canonical uncompressed PAX archive; sources are already compressed."""
    import tarfile

    if output.exists() or output.is_relative_to(tree):
        raise ValueError("archive output must be fresh and outside tree")
    paths = sorted(tree.rglob("*"), key=lambda p: p.relative_to(tree).as_posix())
    if any(p.is_symlink() or not (p.is_dir() or p.is_file()) for p in paths):
        raise ValueError("sidecar contains nonregular content")
    required = (
        sum(p.stat().st_size for p in paths if p.is_file()) + len(paths) * 4096 + 10240
    )
    if shutil.disk_usage(output.parent).free - required < floor:
        raise OSError("archive reservation violates disk floor")
    fd, name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".part", dir=output.parent
    )
    partial = Path(name)
    try:
        with (
            os.fdopen(fd, "wb") as stream_out,
            tarfile.open(
                fileobj=stream_out, mode="w", format=tarfile.PAX_FORMAT
            ) as tar,
        ):
            for path in paths:
                if shutil.disk_usage(output.parent).free < floor:
                    raise OSError("archive disk floor breached")
                info = tarfile.TarInfo(path.relative_to(tree).as_posix())
                info.uid = info.gid = info.mtime = 0
                info.uname = info.gname = ""
                info.mode = 0o755 if path.is_dir() else 0o644
                if path.is_dir():
                    info.type = tarfile.DIRTYPE
                    tar.addfile(info)
                else:
                    info.size = path.stat().st_size
                    with path.open("rb") as stream:
                        tar.addfile(info, stream)
        os.replace(partial, output)
    finally:
        partial.unlink(missing_ok=True)
    digest = hashlib.sha256()
    with output.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_tar(archive, tree):
    """Stream-verify exact regular-file contents and normalized headers."""
    import tarfile

    expected = {p.relative_to(tree).as_posix(): p for p in tree.rglob("*")}
    seen = set()
    count = 0
    with tarfile.open(archive, "r|*") as tar:
        for member in tar:
            if member.name not in expected or member.name in seen:
                raise ValueError("unexpected or duplicate archive member")
            seen.add(member.name)
            path = expected[member.name]
            if member.uid or member.gid or member.mtime or member.uname or member.gname:
                raise ValueError("noncanonical archive metadata")
            if path.is_dir() and member.isdir():
                continue
            if not member.isfile() or not path.is_file() or path.is_symlink():
                raise ValueError("archive member type mismatch")
            stream = tar.extractfile(member)
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            verify_file(path, {"size": member.size, "sha256": digest.hexdigest()})
            count += 1
    if seen != set(expected):
        raise ValueError("archive omits sidecar content")
    return {"files": count, "members": len(seen), "verified_without_extraction": True}


def inspect_packaging(
    paths,
    source_format,
    *,
    max_diff_line_bytes=None,
    max_diff_bytes=None,
    max_tar_members=None,
    max_tar_bytes=None,
    max_tar_metadata_bytes=None,
    max_tar_extension_depth=None,
):
    """Read archive directories and bounded patch metadata; never extract/run."""
    import bz2
    import gzip
    import lzma
    import tarfile
    from pathlib import PurePosixPath

    max_diff_line_bytes = (
        MAX_DIFF_LINE_BYTES if max_diff_line_bytes is None else max_diff_line_bytes
    )
    max_diff_bytes = MAX_DIFF_BYTES if max_diff_bytes is None else max_diff_bytes
    max_tar_members = MAX_TAR_MEMBERS if max_tar_members is None else max_tar_members
    max_tar_bytes = MAX_TAR_BYTES if max_tar_bytes is None else max_tar_bytes
    max_tar_metadata_bytes = (
        MAX_TAR_METADATA_BYTES
        if max_tar_metadata_bytes is None
        else max_tar_metadata_bytes
    )
    max_tar_extension_depth = (
        MAX_TAR_EXTENSION_DEPTH
        if max_tar_extension_depth is None
        else max_tar_extension_depth
    )
    extension_depth = 0
    tar_metadata_bytes = 0
    tar_members = 0
    tar_bytes = 0
    diff_bytes = 0

    class LimitedReader:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size=-1):
            nonlocal tar_bytes
            size = min(
                1024 * 1024,
                max_tar_bytes - tar_bytes + 1,
                size if size >= 0 else 1024 * 1024,
            )
            data = self.stream.read(size)
            tar_bytes += len(data)
            if tar_bytes > max_tar_bytes:
                raise ValueError("tar expansion exceeds inspection limit")
            return data

    class LimitedTarInfo(tarfile.TarInfo):
        # Sparse metadata can trigger further parser reads outside the PAX body.
        # Source inspection does not need sparse file support; fail closed.
        def _reject_sparse(self, *args):
            raise ValueError("unsupported sparse source archive member")

        _proc_sparse = _reject_sparse
        _proc_gnusparse_00 = _reject_sparse
        _proc_gnusparse_01 = _reject_sparse
        _proc_gnusparse_10 = _reject_sparse

        def _proc_member(self, archive):
            nonlocal tar_members, tar_metadata_bytes, extension_depth
            tar_members += 1
            if tar_members > max_tar_members:
                raise ValueError("tar member count exceeds inspection limit")
            extension = self.type in (
                tarfile.GNUTYPE_LONGNAME,
                tarfile.GNUTYPE_LONGLINK,
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
                tarfile.SOLARIS_XHDTYPE,
            )
            if extension:
                # Enforce before tarfile reads/allocates extension-header payloads.
                tar_metadata_bytes += self.size
                if self.size < 0 or tar_metadata_bytes > max_tar_metadata_bytes:
                    raise ValueError("tar metadata exceeds inspection limit")
                extension_depth += 1
                if extension_depth > max_tar_extension_depth:
                    raise ValueError("tar extension depth exceeds inspection limit")
            try:
                return super()._proc_member(archive)
            finally:
                if extension:
                    extension_depth -= 1

    members = set()
    series = []
    archives = []
    for path in paths:
        if path.name.endswith(".asc"):
            archives.append(
                {
                    "filename": path.name,
                    "kind": "detached-signature",
                    "upstream_signature_verification": (
                        "not claimed; archive-index authenticated"
                    ),
                }
            )
            continue
        if path.name.endswith(".diff.gz"):
            # Format 1.0 Debian packaging is represented by unified diff paths.
            with gzip.open(path, "rb") as stream:
                while line := stream.readline(
                    min(max_diff_line_bytes, max_diff_bytes - diff_bytes) + 1
                ):
                    diff_bytes += len(line)
                    if diff_bytes > max_diff_bytes:
                        raise ValueError("diff expansion exceeds inspection limit")
                    if len(line) > max_diff_line_bytes:
                        raise ValueError("diff line exceeds inspection limit")
                    if line.startswith(b"+++ "):
                        name = line[4:].split()[0].decode("utf-8")
                        parts = PurePosixPath(name).parts
                        if "debian" in parts:
                            members.add("/".join(parts[parts.index("debian") :]))
            archives.append({"filename": path.name, "kind": "unified-diff"})
            continue
        if ".tar." not in path.name:
            raise ValueError(f"unsupported source artifact: {path.name}")
        count = 0
        with path.open("rb") as probe:
            magic = probe.read(6)
        opener = (
            gzip.open
            if magic.startswith(b"\x1f\x8b")
            else bz2.open
            if magic.startswith(b"BZh")
            else lzma.open
            if magic.startswith(b"\xfd7zXZ\x00")
            else open
        )
        with (
            opener(path, "rb") as decompressed,
            tarfile.open(
                fileobj=(bounded := LimitedReader(decompressed)),
                mode="r|",
                tarinfo=LimitedTarInfo,
            ) as tar,
        ):
            for entry in tar:
                count += 1
                parts = PurePosixPath(entry.name).parts
                if entry.name.startswith("/") or ".." in parts:
                    raise ValueError("unsafe source archive member path")
                if parts and parts[0] == "debian":
                    relative = "/".join(parts)
                elif len(parts) > 1 and parts[1] == "debian":
                    relative = "/".join(parts[1:])
                else:
                    continue
                if (
                    relative in {"debian/rules", "debian/changelog"}
                    and not entry.isfile()
                ):
                    raise ValueError(
                        f"required packaging file must be regular: {relative}"
                    )
                if entry.isfile() or entry.issym() or entry.islnk():
                    members.add(relative)
                if relative == "debian/patches/series" and entry.isfile():
                    if entry.size > 4 * 1024**2:
                        raise ValueError("oversized patch series")
                    stream = tar.extractfile(entry)
                    assert stream is not None
                    for line in stream.read().decode("utf-8").splitlines():
                        words = line.split("#", 1)[0].split()
                        if words:
                            patch = PurePosixPath(words[0])
                            if patch.is_absolute() or ".." in patch.parts:
                                raise ValueError("unsafe patch series reference")
                            series.append("debian/patches/" + str(patch))
            # Account for padding, concatenated compressed streams, and trailing data.
            while bounded.read(1024 * 1024):
                pass
        archives.append({"filename": path.name, "kind": "tar", "members": count})
    if source_format not in ("3.0 (quilt)", "3.0 (native)", "1.0"):
        raise ValueError("unsupported source format")
    if not {"debian/rules", "debian/changelog"}.issubset(members):
        raise ValueError("source packaging lacks build rules or changelog")
    if not set(series).issubset(members):
        raise ValueError("source packaging lacks a listed patch")
    return {
        "format": source_format,
        "archives": archives,
        "patches": len(series),
        "build_rules_present": True,
        "changelog_present": True,
        "inspection": "streamed-no-extraction-no-execution",
        "dpkg_source_full_reconstruction": "not performed",
    }


def match_dsc(data, name, version, artifacts):
    identity(name, version)
    fields = control(data)
    if (fields["Source"], fields["Version"]) != (name, version):
        raise ValueError("DSC original source identity mismatch")
    if checksums(fields) != [
        {k: a[k] for k in ("filename", "sha256", "size")} for a in artifacts
    ]:
        raise ValueError("DSC artifact list mismatch")
    return fields


def main(argv=None):
    """Archive an already authenticated tree, or verify its retained archive."""
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("archive", help="archive an already authenticated tree")
    build.add_argument("--tree", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--floor-bytes", type=int, default=5 * 1024**3)
    verify = commands.add_parser(
        "verify-tar", help="compare every member without extraction"
    )
    verify.add_argument("--tree", type=Path, required=True)
    verify.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "archive":
        digest = build_tar(args.tree.resolve(), args.output.resolve(), args.floor_bytes)
        result = {"sha256": digest, **verify_tar(args.output, args.tree)}
    else:
        result = verify_tar(args.archive, args.tree)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
