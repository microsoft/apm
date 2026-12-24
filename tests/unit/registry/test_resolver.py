"""End-to-end resolver tests with a fake HTTP client.

Confirms the install-side orchestration: list_versions -> pick best -> download
-> verify -> extract -> validate -> build PackageInfo. Failure paths checked:
hash mismatch, no matching version, 401/403 surfaces remediation, 404 surfaces
clear "no package" message.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.registry.client import RegistryClient, RegistryError, VersionEntry
from apm_cli.deps.registry.extractor import HashMismatchError
from apm_cli.deps.registry.resolver import (
    RegistryPackageResolver,
    RegistryResolutionError,
)
from apm_cli.models.dependency.reference import DependencyReference
from tests.utils.local_package_registry import flat_registry_archive

pytestmark = pytest.mark.component


def _make_apm_tarball(name: str = "acme-web-skills", version: str = "1.2.0"):
    """Build a minimal valid APM package tarball + return (bytes, sha256_hex)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        apm_yml = (f"name: {name}\nversion: {version}\ndescription: x\nauthor: a\n").encode()
        ti = tarfile.TarInfo(name="apm.yml")
        ti.size = len(apm_yml)
        tar.addfile(ti, io.BytesIO(apm_yml))
        keep = tarfile.TarInfo(name=".apm/.keep")
        keep.size = 0
        tar.addfile(keep, io.BytesIO(b""))
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def _make_apm_zip(name: str = "acme-skill", version: str = "1.0.0"):
    """Build a minimal valid APM package zip + return (bytes, sha256_hex)."""
    import zipfile as _zip

    buf = io.BytesIO()
    apm_yml = f"name: {name}\nversion: {version}\ndescription: x\nauthor: a\n"
    with _zip.ZipFile(buf, mode="w", compression=_zip.ZIP_DEFLATED) as zf:
        zf.writestr("apm.yml", apm_yml)
        zf.writestr(".apm/.keep", "")
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def _make_resolver(client_double):
    client_double.archive_url.side_effect = lambda owner, repo, version: (
        f"https://reg.example.com/apm/v1/packages/{owner}/{repo}/versions/{version}/download"
    )
    return RegistryPackageResolver(
        {"corp-main": "https://reg.example.com/apm"},
        client_factory=lambda url, auth: client_double,
    )


def _make_dep(version: str = "^1.2.0") -> DependencyReference:
    return DependencyReference(
        repo_url="acme/web-skills",
        reference=version,
        source="registry",
        registry_name="corp-main",
    )


class TestHappyPath:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [("1.7.0", "1.7.0"), ("=1.7.0", "1.7.0"), ("^1.7.0", "1.8.0")],
    )
    def test_refresh_keeps_constraint_even_when_outdated_reports_newer(
        self, tmp_path: Path, selector: str, expected: str
    ) -> None:
        """The install/update download boundary must not consume reporting latest."""
        from apm_cli.deps.lockfile import LockedDependency
        from apm_cli.deps.registry.outdated import (
            RegistryOutdatedContext,
            check_registry_locked_dep,
        )

        raw, digest = _make_apm_tarball(version=expected)
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(version=v, digest=f"sha256:{digest}", published_at="")
            for v in ["1.7.0", "1.8.0", "2.0.0"]
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        dep = _make_dep(selector)
        ctx = RegistryOutdatedContext(
            manifest_index={dep.get_unique_key(): dep},
            registries={"corp-main": "https://reg.example.com/apm"},
            default_registry="corp-main",
        )
        with patch("apm_cli.deps.registry.outdated.is_package_registry_enabled", return_value=True):
            row = check_registry_locked_dep(
                LockedDependency(repo_url=dep.repo_url, source="registry", version="1.7.0"),
                ctx,
                client_factory=lambda url, auth: fake,
            )
        assert row.latest == "2.0.0"
        assert row.wanted == expected

        resolver = _make_resolver(fake)
        info = resolver.download_package(dep, tmp_path / "package")

        fake.download_archive.assert_called_once_with("acme", "web-skills", expected)
        assert resolver.last_resolutions[dep.get_unique_key()].version == expected
        assert info.resolved_reference.ref_name == expected
        assert dep.reference == selector

    def test_install_full_package(self, tmp_path):
        raw, digest = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.2.0", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            )
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        fake.archive_url.return_value = (
            "https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        )

        resolver = _make_resolver(fake)
        target = tmp_path / "apm_modules" / "acme" / "web-skills"
        info = resolver.download_package(_make_dep(), target)

        assert info.install_path == target
        assert (target / "apm.yml").exists()
        assert (target / ".apm").is_dir()

        res = resolver.last_resolutions[_make_dep().get_unique_key()]
        assert res.version == "1.2.0"
        assert res.resolved_hash == f"sha256:{digest}"
        assert res.resolved_url.endswith("/versions/1.2.0/download")

    def test_install_zip_archive(self, tmp_path):
        # Anthropic skill format: zip with the same package shape.
        raw, digest = _make_apm_zip()
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.0.0", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            )
        ]
        fake.download_archive.return_value = (raw, "application/zip")
        fake.archive_url.return_value = (
            "https://reg.example.com/apm/v1/packages/acme/skill/versions/1.0.0/download"
        )

        resolver = _make_resolver(fake)
        target = tmp_path / "apm_modules" / "acme" / "skill"
        info = resolver.download_package(
            DependencyReference(
                repo_url="acme/skill",
                reference="^1.0.0",
                source="registry",
                registry_name="corp-main",
            ),
            target,
        )
        assert (target / "apm.yml").exists()
        assert (target / ".apm").is_dir()
        assert info.install_path == target

    def test_picks_highest_matching_version(self, tmp_path):
        raw, digest = _make_apm_tarball(version="1.5.3")
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.2.0", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            ),
            VersionEntry(
                version="1.5.3", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            ),
            VersionEntry(
                version="2.0.0", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            ),
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        fake.archive_url.return_value = "https://x/download"

        resolver = _make_resolver(fake)
        target = tmp_path / "p"
        resolver.download_package(_make_dep("^1.0.0"), target)

        # Confirm download_archive was asked for the highest matching version.
        fake.download_archive.assert_called_once_with("acme", "web-skills", "1.5.3")
        assert "version: 1.5.3" in (target / "apm.yml").read_text()

    def test_stable_range_skips_published_prerelease(self, tmp_path):
        """OpenAPM v0.1 section 7.3.1: a stable range never selects a pre-release (#3466)."""
        raw, digest = _make_apm_tarball(version="1.5.3")
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version=version, digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            )
            for version in ("1.5.3", "1.6.0-rc.1")
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        fake.archive_url.return_value = "https://x/download"

        resolver = _make_resolver(fake)
        resolver.download_package(_make_dep("^1.0.0"), tmp_path / "p")

        fake.download_archive.assert_called_once_with("acme", "web-skills", "1.5.3")
        assert "version: 1.5.3" in (tmp_path / "p" / "apm.yml").read_text()

    def test_build_metadata_selector_matches_exact_build(self, tmp_path):
        # Two published builds share the same major.minor.patch and differ only
        # by build metadata (e.g. a branch-build git hash). Range matching
        # ignores build metadata entirely, so without an exact-match check
        # first, this selector could resolve to the *other* build depending on
        # version-list order (microsoft/apm#2877). Each build gets its own
        # tarball (apm.yml version matches its VersionEntry) so a wrong pick
        # would surface as a hash/content mismatch, not just a mock-call check.
        raw_863e, digest_863e = _make_apm_tarball(version="1.0.2+863e11af")
        raw_fa16, digest_fa16 = _make_apm_tarball(version="1.0.2+fa163e16")
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.0.2+863e11af",
                digest=f"sha256:{digest_863e}",
                published_at="2026-01-01T00:00:00Z",
            ),
            VersionEntry(
                version="1.0.2+fa163e16",
                digest=f"sha256:{digest_fa16}",
                published_at="2026-01-02T00:00:00Z",
            ),
        ]
        archives = {
            "1.0.2+863e11af": (raw_863e, "application/gzip"),
            "1.0.2+fa163e16": (raw_fa16, "application/gzip"),
        }
        fake.download_archive.side_effect = lambda owner, repo, version: archives[version]
        fake.archive_url.return_value = "https://x/download"

        resolver = _make_resolver(fake)
        resolver.download_package(_make_dep("1.0.2+fa163e16"), tmp_path / "p")

        fake.download_archive.assert_called_once_with("acme", "web-skills", "1.0.2+fa163e16")
        assert "version: 1.0.2+fa163e16" in (tmp_path / "p" / "apm.yml").read_text()

    def test_bare_version_selector_unaffected_by_exact_match(self, tmp_path):
        # A selector with no build metadata still resolves via range matching
        # when no published version literally equals the selector string --
        # the exact-match fast path must not change this existing behavior.
        raw, digest = _make_apm_tarball(version="1.0.2+aaa")
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.0.2+aaa", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            ),
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        fake.archive_url.return_value = "https://x/download"

        resolver = _make_resolver(fake)
        resolver.download_package(_make_dep("1.0.2"), tmp_path / "p")

        fake.download_archive.assert_called_once_with("acme", "web-skills", "1.0.2+aaa")
        assert "version: 1.0.2+aaa" in (tmp_path / "p" / "apm.yml").read_text()


class TestFailurePaths:
    def test_hash_mismatch_fails_closed(self, tmp_path):
        raw, _ = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.2.0", digest="sha256:" + "0" * 64, published_at="2026-01-01T00:00:00Z"
            )
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        fake.archive_url.return_value = "https://x"

        resolver = _make_resolver(fake)
        with pytest.raises(HashMismatchError) as excinfo:
            resolver.download_package(_make_dep(), tmp_path / "p")
        # Either HashMismatchError or RegistryResolutionError wrapping it.
        assert "mismatch" in str(excinfo.value).lower() or "Hash" in type(excinfo.value).__name__

    def test_no_matching_version(self, tmp_path):
        _, digest = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="2.0.0", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            )
        ]
        resolver = _make_resolver(fake)
        with pytest.raises(RegistryResolutionError, match="no version"):
            resolver.download_package(_make_dep("^1.0.0"), tmp_path / "p")

    def test_empty_versions_list(self, tmp_path):
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = []
        resolver = _make_resolver(fake)
        with pytest.raises(RegistryResolutionError, match="no versions"):
            resolver.download_package(_make_dep(), tmp_path / "p")

    def test_401_includes_remediation(self, tmp_path):
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.side_effect = RegistryError(
            "auth required",
            status=401,
            url="https://reg.example.com/apm/v1/packages/acme/web-skills/versions",
        )
        resolver = _make_resolver(fake)
        with pytest.raises(RegistryResolutionError) as excinfo:
            resolver.download_package(_make_dep(), tmp_path / "p")
        msg = str(excinfo.value)
        assert "APM_REGISTRY_TOKEN_<NAME>" in msg
        assert "https://reg.example.com/apm" in msg

    def test_404_clear_message(self, tmp_path):
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.side_effect = RegistryError(
            "not found",
            status=404,
            url="https://reg.example.com/apm/v1/packages/acme/web-skills/versions",
        )
        resolver = _make_resolver(fake)
        with pytest.raises(RegistryResolutionError) as excinfo:
            resolver.download_package(_make_dep(), tmp_path / "p")
        assert "no package" in str(excinfo.value)

    def test_404_git_ref_hint_names_registry_first(self, tmp_path):
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.side_effect = RegistryError(
            "not found",
            status=404,
            url="https://reg.example.com/apm/v1/packages/acme/web-skills/versions",
        )
        resolver = _make_resolver(fake)

        with pytest.raises(RegistryResolutionError) as excinfo:
            resolver.download_package(_make_dep("main"), tmp_path / "p")

        msg = str(excinfo.value)
        assert "verify the package name and registry configuration" in msg
        assert "looks like a git ref" in msg
        assert "- git: acme/web-skills#main" in msg

    def test_unconfigured_registry_name(self, tmp_path):
        # Resolver knows about 'corp-main', dep references 'corp-other'.
        fake = MagicMock(spec=RegistryClient)
        resolver = RegistryPackageResolver(
            {"corp-main": "https://reg.example.com/apm"},
            client_factory=lambda url, auth: fake,
        )
        dep = DependencyReference(
            repo_url="acme/x",
            reference="1.0.0",
            source="registry",
            registry_name="corp-other",
        )
        with pytest.raises(RegistryResolutionError, match="not configured"):
            resolver.download_package(dep, tmp_path / "p")

    def test_non_registry_dep_rejected(self, tmp_path):
        fake = MagicMock(spec=RegistryClient)
        resolver = _make_resolver(fake)
        dep = DependencyReference(repo_url="acme/x", reference="1.0.0", source="git")
        with pytest.raises(RegistryResolutionError, match="non-registry"):
            resolver.download_package(dep, tmp_path / "p")

    def test_non_semver_ref_exact_matched(self, tmp_path):
        # Per the registry HTTP API spec (section 1.3), a non-semver selector
        # (branch name, opaque label) is matched EXACTLY against the published
        # version list -- it is not rejected.
        raw, digest = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="main", digest=f"sha256:{digest}", published_at="2026-01-01T00:00:00Z"
            )
        ]
        fake.download_archive.return_value = (raw, "application/gzip")
        fake.archive_url.return_value = (
            "https://reg.example.com/apm/v1/packages/acme/x/versions/main/download"
        )
        resolver = _make_resolver(fake)
        dep = DependencyReference(
            repo_url="acme/x",
            reference="main",
            source="registry",
            registry_name="corp-main",
        )
        target = tmp_path / "p"
        resolver.download_package(dep, target)
        assert (target / "apm.yml").exists()
        assert resolver.last_resolutions[dep.get_unique_key()].version == "main"

    def test_non_semver_ref_not_found_gives_clear_error(self, tmp_path):
        # An exact selector with no matching published version reports
        # "not found" with the available versions listed.
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.0.0", digest="sha256:" + "0" * 64, published_at="2026-01-01T00:00:00Z"
            )
        ]
        resolver = _make_resolver(fake)
        dep = DependencyReference(
            repo_url="acme/x",
            reference="main",
            source="registry",
            registry_name="corp-main",
        )
        with pytest.raises(RegistryResolutionError, match="not found"):
            resolver.download_package(dep, tmp_path / "p")

    def test_malformed_range_ref_rejected_at_resolve(self, tmp_path):
        # A range-shaped but malformed selector ('^1.0.a': a non-numeric part)
        # is a user error, not a literal tag -- the resolver rejects it with a
        # clear "invalid semver range" message rather than exact-matching it
        # into a "not found". A two-part '^1.0' is a valid range (#6702).
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(
                version="1.0.0", digest="sha256:" + "0" * 64, published_at="2026-01-01T00:00:00Z"
            )
        ]
        resolver = _make_resolver(fake)
        dep = DependencyReference(
            repo_url="acme/x",
            reference="^1.0.a",
            source="registry",
            registry_name="corp-main",
        )
        with pytest.raises(RegistryResolutionError, match="invalid semver range"):
            resolver.download_package(dep, tmp_path / "p")


class TestDownloadFromLockfile:
    """``download_from_lockfile`` — npm-style lockfile replay path.

    Verifies that the locked URL is fetched directly (no /versions call) and
    the bytes are verified against the locked hash, not the API's digest.
    """

    def test_happy_path_skips_versions_api(self, tmp_path):
        raw, digest = _make_apm_tarball()
        locked_url = (
            "https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        )
        locked_hash = f"sha256:{digest}"
        fake = MagicMock(spec=RegistryClient)
        fake.fetch_from_url.return_value = (raw, "application/gzip")

        resolver = _make_resolver(fake)
        target = tmp_path / "acme" / "web-skills"
        info = resolver.download_from_lockfile(
            _make_dep("^1.2.0"),
            target,
            resolved_url=locked_url,
            resolved_hash=locked_hash,
            version="1.2.0",
        )

        # Must NOT call list_versions
        fake.list_versions.assert_not_called()
        # Must call fetch_from_url with the locked URL
        fake.fetch_from_url.assert_called_once_with(locked_url)
        assert info.install_path == target
        assert (target / "apm.yml").exists()

    def test_foreign_locked_url_is_never_fetched(self, tmp_path):
        """req-rs-009: a locked URL no declared registry serves is never contacted."""
        raw, _ = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.fetch_from_url.return_value = (raw, "application/gzip")
        resolver = _make_resolver(fake)
        attacker = (
            "https://attacker.example/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        )
        configured = (
            "https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        )
        with pytest.raises(RegistryResolutionError) as excinfo:
            resolver.download_from_lockfile(
                _make_dep(),
                tmp_path / "p",
                resolved_url=attacker,
                resolved_hash="sha256:" + "a" * 64,
                version="1.2.0",
            )
        fake.fetch_from_url.assert_called_once_with(configured)
        message = str(excinfo.value)
        assert attacker in message and configured in message and "a" * 64 in message
        assert not (tmp_path / "p").exists(), "mismatch must not touch the install target"

    def test_moved_endpoint_with_matching_hash_keeps_locked_url(self, tmp_path, capsys):
        raw, digest = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.fetch_from_url.return_value = (raw, "application/gzip")
        resolver = _make_resolver(fake)
        old = "https://old.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        dep = _make_dep()
        resolver.download_from_lockfile(
            dep,
            tmp_path / "p",
            resolved_url=old,
            resolved_hash=f"sha256:{digest}",
            version="1.2.0",
        )
        assert (tmp_path / "p" / "apm.yml").exists()
        res = resolver.last_resolutions[dep.get_unique_key()]
        assert (res.resolved_url, res.resolved_hash) == (old, f"sha256:{digest}")
        assert "locked hash verified" in " ".join(capsys.readouterr().out.split())

    def test_declared_mirror_may_serve_but_the_locked_hash_decides(self, tmp_path):
        """req-rs-009 (#4278): each registry's client fetches only its own URL."""
        from apm_cli.deps.registry.extractor import HashMismatchError

        clients: dict[str, MagicMock] = {}

        def factory(url, auth):
            fake = MagicMock(spec=RegistryClient)
            fake.archive_url.side_effect = lambda owner, repo, version: (
                f"{url}/v1/packages/{owner}/{repo}/versions/{version}/download"
            )
            fake.fetch_from_url.return_value = (b"not the locked bytes", "application/gzip")
            clients[url] = fake
            return fake

        resolver = RegistryPackageResolver(
            {"corp-main": "https://reg.example.com/apm", "mirror": "https://mirror.example/apm"},
            client_factory=factory,
        )
        mirror_url = (
            "https://mirror.example/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        )
        with pytest.raises(HashMismatchError):
            resolver.download_from_lockfile(
                _make_dep(),
                tmp_path / "p",
                resolved_url=mirror_url,
                resolved_hash="sha256:" + "a" * 64,
                version="1.2.0",
            )
        clients["https://mirror.example/apm"].fetch_from_url.assert_called_once_with(mirror_url)
        clients["https://reg.example.com/apm"].fetch_from_url.assert_not_called()

    def test_last_resolutions_populated(self, tmp_path):
        raw, digest = _make_apm_tarball()
        locked_url = (
            "https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
        )
        fake = MagicMock(spec=RegistryClient)
        fake.fetch_from_url.return_value = (raw, "application/gzip")

        resolver = _make_resolver(fake)
        dep = _make_dep("^1.2.0")
        resolver.download_from_lockfile(
            dep,
            tmp_path / "p",
            resolved_url=locked_url,
            resolved_hash=f"sha256:{digest}",
            version="1.2.0",
        )

        res = resolver.last_resolutions[dep.get_unique_key()]
        assert res.version == "1.2.0"
        assert res.resolved_url == locked_url
        assert res.resolved_hash == f"sha256:{digest}"
        assert (tmp_path / "p" / "apm.yml").is_file()

    def test_hash_mismatch_fails_closed(self, tmp_path):
        raw, _ = _make_apm_tarball()
        fake = MagicMock(spec=RegistryClient)
        fake.fetch_from_url.return_value = (raw, "application/gzip")

        resolver = _make_resolver(fake)
        with pytest.raises(HashMismatchError) as excinfo:
            resolver.download_from_lockfile(
                _make_dep(),
                tmp_path / "p",
                resolved_url=(
                    "https://reg.example.com/apm/v1/packages/"
                    "acme/web-skills/versions/1.2.0/download"
                ),
                resolved_hash="sha256:" + "0" * 64,  # wrong hash
                version="1.2.0",
            )
        assert "mismatch" in str(excinfo.value).lower() or "Hash" in type(excinfo.value).__name__

    def test_http_error_surfaces_as_resolution_error(self, tmp_path):
        from apm_cli.deps.registry.client import RegistryError

        fake = MagicMock(spec=RegistryClient)
        fake.fetch_from_url.side_effect = RegistryError(
            "not found", status=404, url="https://reg.example.com/x"
        )

        resolver = _make_resolver(fake)
        with pytest.raises(RegistryResolutionError):
            resolver.download_from_lockfile(
                _make_dep(),
                tmp_path / "p",
                resolved_url="https://reg.example.com/x",
                resolved_hash="sha256:" + "a" * 64,
                version="1.2.0",
            )


def _path_dep(path: str) -> DependencyReference:
    dep = _make_dep("1.2.0")
    dep.virtual_path = path
    dep.is_virtual = True
    return dep


def _make_two_skill_archive(fmt: str) -> tuple[bytes, str, str]:
    """Return an archive holding skills ``a`` and ``b`` plus one instruction."""
    import zipfile

    files = {
        "apm.yml": "name: web-skills\nversion: 1.2.0\n",
        ".apm/skills/a/SKILL.md": "---\nname: a\ndescription: a\n---\na\n",
        ".apm/skills/b/SKILL.md": "---\nname: b\ndescription: b\n---\nb\n",
        ".apm/instructions/i.instructions.md": "---\napplyTo: '**'\n---\ni\n",
    }
    buf = io.BytesIO()
    if fmt == "zip":
        with zipfile.ZipFile(buf, "w") as archive:
            for name, text in files.items():
                archive.writestr(name, text)
        content_type = "application/zip"
    else:
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, text in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(text)
                tar.addfile(info, io.BytesIO(text.encode()))
        content_type = "application/gzip"
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest(), content_type


class TestPathSelection:
    """``path:`` places only the selected directory or file (#7643)."""

    @staticmethod
    def _client(fmt: str) -> tuple[MagicMock, str]:
        data, digest, content_type = _make_two_skill_archive(fmt)
        fake = MagicMock(spec=RegistryClient)
        fake.list_versions.return_value = [
            VersionEntry(version="1.2.0", digest=f"sha256:{digest}", published_at="2026-01-01")
        ]
        fake.download_archive.return_value = (data, content_type)
        fake.fetch_from_url.return_value = (data, content_type)
        return fake, digest

    @pytest.mark.parametrize("fmt", ["zip", "tar.gz"])
    @pytest.mark.parametrize(
        ("path", "placed"),
        [
            (".apm/skills/a", "SKILL.md"),
            (".apm/instructions/i.instructions.md", ".apm/instructions/i.instructions.md"),
        ],
    )
    def test_fresh_download_and_replay_place_the_same_selection(
        self, tmp_path: Path, fmt: str, path: str, placed: str
    ) -> None:
        fake, digest = self._client(fmt)
        resolver = _make_resolver(fake)
        dep = _path_dep(path)

        resolver.download_package(dep, tmp_path / "fresh")
        url = resolver.last_resolutions[dep.get_unique_key()].resolved_url
        resolver.download_from_lockfile(
            dep,
            tmp_path / "replay",
            resolved_url=url,
            resolved_hash=f"sha256:{digest}",
            version="1.2.0",
        )

        for target in (tmp_path / "fresh", tmp_path / "replay"):
            assert (target / placed).is_file()
            primitives = [p.name for p in target.rglob("*.md")]
            assert primitives == [Path(placed).name]

    def test_unrelated_locked_content_keeps_the_selection(self, tmp_path: Path) -> None:
        """Only a hash of the whole package replays it; the caller reports the rest."""
        fake, digest = self._client("zip")
        resolver = _make_resolver(fake)

        resolver.download_from_lockfile(
            _path_dep(".apm/skills/a"),
            tmp_path / "pkg",
            resolved_url="https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download",
            resolved_hash=f"sha256:{digest}",
            version="1.2.0",
            matches_lock=lambda _package_info: False,
        )

        assert not (tmp_path / "pkg" / ".apm" / "skills" / "b").exists()

    def test_the_whole_package_replay_reads_its_own_manifest(self, tmp_path: Path) -> None:
        """The selection tried first leaves nothing in the manifest cache."""
        manifest = "name: {}\nversion: 1.2.0\ndescription: fixture\n"
        skill = "---\nname: a\ndescription: a\n---\na\n"
        data = flat_registry_archive(
            [
                ("apm.yml", manifest.format("whole")),
                (".apm/skills/a/SKILL.md", skill),
                ("bundle/apm.yml", manifest.format("selected")),
                ("bundle/.apm/skills/a/SKILL.md", skill),
            ]
        )
        fake, _digest = self._client("zip")
        fake.fetch_from_url.return_value = (data, "application/zip")

        info = _make_resolver(fake).download_from_lockfile(
            _path_dep("bundle"),
            tmp_path / "pkg",
            resolved_url="https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download",
            resolved_hash=f"sha256:{hashlib.sha256(data).hexdigest()}",
            version="1.2.0",
            matches_lock=lambda package_info: (package_info.install_path / "bundle").is_dir(),
        )

        assert info.package.name == "whole"

    def test_a_folder_of_loose_files_is_refused_by_name(self, tmp_path: Path) -> None:
        fake, _digest = self._client("zip")
        with pytest.raises(RegistryResolutionError, match=r"path '\.apm/instructions' in the"):
            _make_resolver(fake).download_package(_path_dep(".apm/instructions"), tmp_path / "pkg")

    def test_missing_file_is_refused(self, tmp_path: Path) -> None:
        fake, _digest = self._client("zip")
        with pytest.raises(RegistryResolutionError, match=r"virtual sub-path .* not found"):
            _make_resolver(fake).download_package(
                _path_dep(".apm/instructions/absent.instructions.md"), tmp_path / "pkg"
            )
