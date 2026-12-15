#!/usr/bin/env python3
"""Install a published apm release for the perf bench, verified against its digest (#6279).

The release budget measures what users install, so each side is a published
artifact, never a checkout build:

- ``pypi``: the ``apm-cli`` wheel of VERSION. The expected sha256 is PyPI's own
  ``digests.sha256`` for that exact filename (the release JSON API); the wheel
  goes into a clean venv and runs as its console script.
- ``binary``: the GitHub release bundle ``apm-<os>-<arch>`` of tag vVERSION. The
  expected sha256 is the release's ``<asset>.sha256`` asset.

The digest always comes from the publisher, never from the downloaded file. A
missing digest or a mismatch exits non-zero before anything is extracted or
run, and the downloaded file is deleted. Every request and every redirect hop
stays on https (a hop to http is refused before it is requested), and the wheel comes only from files.pythonhosted.org. The installed
``apm --version`` must name VERSION as a whole token. The last stdout line is
the absolute path of the installed ``apm``.

Limit: the digest and the file come from the same publisher, so this catches
transport or CDN corruption and a downgrade, not a compromised release. That
is the right oracle here: the budget measures what users install.

Usage::

    python scripts/perf/fetch_release_apm.py pypi 0.40.3 --dest build/new
    python scripts/perf/fetch_release_apm.py binary 0.40.3 --dest build/new
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

PYPI_JSON = "https://pypi.org/pypi/apm-cli/{version}/json"
RELEASE_ASSET = "https://github.com/microsoft/apm/releases/download/v{version}/{name}"
WHEEL_HOST = "https://files.pythonhosted.org/"
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.+-]*)?$")

Fetch = Callable[[str], bytes]


class ArtifactError(Exception):
    """A missing or mismatched digest, or an artifact that is not VERSION."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def require_https(url: str) -> str:
    """*url*, or an error unless it is https (a redirect must not downgrade it)."""
    if not url.startswith("https://"):
        raise ArtifactError(f"refusing a non-https URL: {url}", 2)
    return url


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect hop to a non-https URL before it is requested."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            fp.close()
            raise ArtifactError(
                f"refusing a redirect from {req.full_url} to a non-https URL: {newurl}", 2
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_url(url: str) -> bytes:
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)
    with opener.open(require_https(url), timeout=120) as response:
        require_https(response.geturl())  # the final URL, after every redirect
        return response.read()


def bundle_name(system: str | None = None, machine: str | None = None) -> str:
    """The release bundle for this OS and CPU (install.sh / install.ps1 names)."""
    system = (system or sys.platform).lower()
    machine = (machine or platform.machine()).lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x86_64"
    if system.startswith("win"):
        return "apm-windows-x86_64"
    return f"apm-{'darwin' if system == 'darwin' else 'linux'}-{arch}"


def pypi_wheel(metadata: dict) -> tuple[str, str, str]:
    """(filename, url, expected sha256) of the release's one wheel, from PyPI's JSON."""
    wheels = [u for u in metadata.get("urls", []) if u.get("packagetype") == "bdist_wheel"]
    if len(wheels) != 1:
        raise ArtifactError(f"expected one published wheel, found {len(wheels)}", 2)
    wheel = wheels[0]
    name, url = wheel.get("filename") or "", wheel.get("url") or ""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ArtifactError(f"refusing the wheel filename {name!r}", 2)
    if not url.startswith(WHEEL_HOST):
        raise ArtifactError(f"refusing a wheel outside {WHEEL_HOST}: {url}", 2)
    digest = (wheel.get("digests") or {}).get("sha256")
    if not digest:
        raise ArtifactError(f"PyPI publishes no sha256 for {wheel.get('filename')}", 2)
    return wheel["filename"], wheel["url"], digest.lower()


def release_digest(text: str, asset: str) -> str:
    """The expected sha256 of *asset* from its published ``.sha256`` asset."""
    fields = text.split()
    if not fields or not re.fullmatch(r"[0-9a-fA-F]{64}", fields[0]):
        raise ArtifactError(f"no sha256 published for {asset}", 2)
    if len(fields) > 1 and fields[1].lstrip("*") != asset:
        raise ArtifactError(f"{asset}.sha256 names {fields[1]}", 2)
    return fields[0].lower()


def verify(path: Path, expected: str) -> None:
    """Delete *path* and fail unless its sha256 equals the publisher's *expected*."""
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected:
        path.unlink(missing_ok=True)
        raise ArtifactError(f"sha256 mismatch for {path.name}: {actual} != {expected}", 3)


def _download(fetch: Fetch, url: str, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(fetch(url))
    return path


def install_pypi(version: str, dest: Path, fetch: Fetch = fetch_url) -> Path:
    metadata = json.loads(fetch(PYPI_JSON.format(version=version)))
    filename, url, expected = pypi_wheel(metadata)
    wheel = _download(fetch, url, dest / "dl" / filename)
    verify(wheel, expected)
    venv = dest / ".venv"
    uv = shutil.which("uv")
    if uv is None:
        raise ArtifactError("uv is not on PATH", 2)
    # Fixed argv: the verified wheel path and this interpreter, never shell text.
    subprocess.run([uv, "venv", "--quiet", str(venv), "--python", sys.executable], check=True)  # noqa: S603
    bindir = venv / ("Scripts" if sys.platform == "win32" else "bin")
    python = bindir / ("python.exe" if sys.platform == "win32" else "python")
    subprocess.run(  # noqa: S603
        [uv, "pip", "install", "--quiet", "--python", str(python), str(wheel)], check=True
    )
    return bindir / ("apm.exe" if sys.platform == "win32" else "apm")


def install_binary(version: str, dest: Path, fetch: Fetch = fetch_url, bundle: str = "") -> Path:
    bundle = bundle or bundle_name()
    asset = f"{bundle}.zip" if bundle.startswith("apm-windows") else f"{bundle}.tar.gz"
    expected = release_digest(
        fetch(RELEASE_ASSET.format(version=version, name=f"{asset}.sha256")).decode("utf-8"), asset
    )
    archive = _download(
        fetch, RELEASE_ASSET.format(version=version, name=asset), dest / "dl" / asset
    )
    verify(archive, expected)
    if asset.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle_zip:
            root = dest.resolve()
            for member in bundle_zip.namelist():
                target = (root / member).resolve()
                if target != root and root not in target.parents:
                    raise ArtifactError(f"{asset} member escapes the bundle: {member}", 2)
            bundle_zip.extractall(root)  # noqa: S202 - every member checked above
    else:
        with tarfile.open(archive) as bundle_tar:
            bundle_tar.extractall(dest, filter="data")
    exe = dest / bundle / ("apm.exe" if bundle.startswith("apm-windows") else "apm")
    if not exe.is_file():
        raise ArtifactError(f"{asset} has no {exe.relative_to(dest)}", 2)
    exe.chmod(0o755)
    return exe


def names_version(text: str, version: str) -> bool:
    """Whether *text* names *version* as a whole token (0.40.3 is not 0.40.30)."""
    return re.search(rf"(?<![\w.]){re.escape(version)}(?![\w.])", text) is not None


def check_version(apm: Path, version: str) -> None:
    # The verified artifact's own executable, fixed argv.
    out = subprocess.run([str(apm), "--version"], capture_output=True, text=True, check=False)  # noqa: S603
    if out.returncode != 0 or not names_version(out.stdout + out.stderr, version):
        raise ArtifactError(f"{apm} --version does not name {version}: {out.stdout.strip()}", 4)


def main(argv: list[str] | None = None, fetch: Fetch = fetch_url) -> int:
    parser = argparse.ArgumentParser(prog="fetch_release_apm.py")
    parser.add_argument("kind", choices=("pypi", "binary"))
    parser.add_argument("version")
    parser.add_argument("--dest", required=True)
    args = parser.parse_args(argv)
    if not VERSION_RE.fullmatch(args.version):
        print(f"[x] bad version '{args.version}'", file=sys.stderr)
        return 2
    dest = Path(args.dest).resolve()
    try:
        install = install_pypi if args.kind == "pypi" else install_binary
        apm = install(args.version, dest, fetch)
        check_version(apm, args.version)
    except ArtifactError as exc:
        print(f"[x] {exc}", file=sys.stderr)
        return exc.code
    print(apm)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
