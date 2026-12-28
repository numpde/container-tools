"""Capture declared OS artifacts from an additive shared cache.

Admission and offline installation follow agent-mail tools/dependencies/checker.py
at 5b817df38da3d40857d30e55fdbb99022bb78a70. Per-file publication follows
pay-to-play tools/dependencies/wheel_pool.py at f3df825ef3e92f0873904694435ecdd43b5d87a2.
The shared directory has no receipt or closed inventory; only selected bytes count.
"""

from tools.container_guard import require_container

require_container()

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from tools.artifacts import fsync_directory, regular_file, require_download_proxy


def unique_fields(pairs):
    document = {}
    for name, value in pairs:
        if name in document:
            raise ValueError(f"Cannot admit checker dependencies: duplicate JSON field {name!r}.")
        document[name] = value
    return document


def declaration(path):
    with regular_file(path) as stream:
        document = json.load(stream, object_pairs_hook=unique_fields)
    if not isinstance(document, dict) or set(document) != {"platform", "packages"}:
        raise ValueError("Cannot admit checker dependencies: expected platform and packages fields.")
    if document["platform"] != "linux/amd64" or not isinstance(document["packages"], list):
        raise ValueError("Cannot admit checker dependencies: expected Linux/amd64 package list.")
    packages = document["packages"]
    if len(packages) != 1:
        raise ValueError("Cannot admit checker dependencies: this checker requires exactly GNU Make.")
    package = packages[0]
    if not isinstance(package, dict) or set(package) != {"name", "version", "file", "url", "size", "sha256"}:
        raise ValueError("Cannot admit checker dependency: package identity fields differ.")
    if not all(isinstance(package[key], str) for key in ("name", "version", "file", "url", "sha256")):
        raise ValueError("Cannot admit checker dependency: identity fields must be strings.")
    if package["name"] != "make" or re.fullmatch(r"[A-Za-z0-9.+:~_-]+", package["version"]) is None:
        raise ValueError("Cannot admit checker dependency: expected a GNU Make version.")
    filename = f"make_{package['version'].split(':', 1)[-1]}_amd64.deb"
    if package["file"] != filename or not re.fullmatch(
        r"https://snapshot\.debian\.org/archive/debian/[0-9]{8}T[0-9]{6}Z/pool/main/m/make-dfsg/" + re.escape(filename),
        package["url"],
    ):
        raise ValueError("The checker needs the declared GNU Make archive from a dated Debian snapshot.")
    if not (type(package["size"]) is int and 0 < package["size"] and re.fullmatch(r"[0-9a-f]{64}", package["sha256"]) is not None):
        raise ValueError("Cannot admit checker dependency: expected a positive byte count and SHA-256.")
    return packages


def archive_chunks(package, stream):
    """Read one extra byte to detect growth without copying an unbounded source."""
    expected_archive_size = package["size"]
    observed_archive_size = 0
    while chunk := stream.read(min(expected_archive_size - observed_archive_size + 1, 1024 * 1024)):
        observed_archive_size += len(chunk)
        if not (observed_archive_size <= expected_archive_size):
            raise ValueError(f"Cannot admit {package['file']}: archive exceeds declared size of {expected_archive_size} bytes.")
        yield chunk
    if not (observed_archive_size == expected_archive_size):
        raise ValueError(f"Cannot admit {package['file']}: {observed_archive_size=} should match {expected_archive_size=}.")


def verify(package, path):
    checksum = hashlib.sha256()
    with regular_file(path) as stream:
        for chunk in archive_chunks(package, stream):
            checksum.update(chunk)
    observed_sha256 = checksum.hexdigest()
    expected_sha256 = package["sha256"]
    if not (observed_sha256 == expected_sha256):
        raise ValueError(f"Cannot admit {path}: {observed_sha256=} differs from {expected_sha256=}.")


def require_pool(pool):
    if pool.is_symlink() or not pool.is_dir():
        raise ValueError(f"Cannot use checker cache {pool}: expected a directory without a symlink.")


def check(packages, pool):
    require_pool(pool)
    for package in packages:
        verify(package, pool / package["file"])


def capture(packages, pool, destination):
    """Hash copied bytes, so cache replacement cannot rebind build inputs."""
    if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):
        raise ValueError("Cannot capture checker dependencies: destination must be a private empty directory.")
    require_pool(pool)
    for package in packages:
        copied = destination / package["file"]
        with regular_file(pool / package["file"]) as source, copied.open("xb") as target:
            for chunk in archive_chunks(package, source):
                target.write(chunk)
            target.flush()
            os.fchmod(target.fileno(), 0o644)
            os.fsync(target.fileno())
        verify(package, copied)
    fsync_directory(destination)


def publish(package, staged, destination):
    """Publish without replacing an existing cache inode, including a peer's win."""
    verify(package, staged)
    with regular_file(staged) as stream:
        os.fchmod(stream.fileno(), 0o644)
        os.fsync(stream.fileno())
    try:
        os.link(staged, destination, follow_symlinks=False)
    except FileExistsError:
        verify(package, destination)
    fsync_directory(destination.parent)


class HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if urlsplit(new_url).scheme != "https":
            raise ValueError("Cannot download checker dependency: redirect left HTTPS.")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def download(packages, pool):
    require_download_proxy()
    require_pool(pool)
    for package in packages:
        destination = pool / package["file"]
        if destination.exists() or destination.is_symlink():
            verify(package, destination)
            continue
        print(f"Downloading {package['file']} into the shared wheelhouse.", flush=True)
        opener = urllib.request.build_opener(HttpsRedirects())
        try:
            with tempfile.NamedTemporaryFile(prefix=".checker-download-", suffix=".part", dir=pool) as target:
                with opener.open(package["url"], timeout=60) as response:
                    for chunk in archive_chunks(package, response):
                        target.write(chunk)
                target.flush()
                publish(package, Path(target.name), destination)
            # Persist the temporary name's removal after publication.
            fsync_directory(pool)
        except (OSError, http.client.HTTPException, ValueError) as error:
            error.add_note(f"Acquiring {package['name']}={package['version']} from {package['url']} into {pool}")
            raise


def install(packages, directory):
    check(packages, directory)
    subprocess.run(["dpkg", "--install", *[str(directory / package["file"]) for package in packages]], check=True)
    for package in packages:
        observed = subprocess.run(
            ["dpkg-query", "--show", "--showformat=${Version}", package["name"]],
            check=True, capture_output=True, text=True,
        ).stdout
        if not (observed == package["version"]):
            raise ValueError(f"Cannot admit checker image: installed {package['name']} version {observed!r} differs from {package['version']!r}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "capture", "download", "install"))
    parser.add_argument("--declaration", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    packages = declaration(args.declaration)
    if args.action == "capture":
        if args.destination is None:
            parser.error("capture requires --destination")
        capture(packages, args.directory, args.destination)
    elif args.action == "download":
        download(packages, args.directory)
    elif args.action == "install":
        install(packages, args.directory)
    else:
        check(packages, args.directory)


if __name__ == "__main__":
    main()
