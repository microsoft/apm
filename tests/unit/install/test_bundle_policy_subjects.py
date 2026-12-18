"""The identities a local bundle presents to org dependency policy, and how they are judged."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.command_logger import InstallLogger
from apm_cli.core.remediation import BUNDLE_PACKAGES_UNRECORDED
from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.bundle_admission import admit_bundle, bundle_policy_subjects
from apm_cli.install.errors import PolicyViolationError
from apm_cli.install.local_bundle_pending import BundleRecordStage, recorded_bundle
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-policy-violation-subjects")]


def _bundle(root: Path, lock: str | None) -> SimpleNamespace:
    root.mkdir()
    if lock is not None:
        (root / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    return SimpleNamespace(
        source_dir=root, package_id="tool-id", plugin_json={"name": "tool"}, lockfile=None
    )


@pytest.mark.parametrize(
    "lock",
    ["dependencies: [unclosed\n", "lockfile_version: '1'\ndependencies: not-a-list\n"],
)
def test_unreadable_bundle_lockfile_refuses_the_bundle(tmp_path: Path, lock: str) -> None:
    bundle = _bundle(tmp_path / "b", lock)

    with pytest.raises(ValueError, match=r"apm\.lock\.yaml"):
        bundle_policy_subjects(bundle)


# -- dependencies.allow for a local bundle (#4646) -----------------------------
# Ruling: allow matches only the packages the bundle's embedded lockfile
# records, never the author-chosen ``_local/<name>``; under an allow list a
# bundle that records no package is refused; deny matches name and packages.


def _bundle_with_packages(root: Path, name: str, packages: list[str] | None) -> SimpleNamespace:
    root.mkdir()
    if packages is not None:
        lock = LockFile()
        for repo in packages:
            lock.add_dependency(LockedDependency(repo_url=repo, resolved_commit="a" * 40))
        (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    return SimpleNamespace(source_dir=root, package_id=name, plugin_json={"name": name})


def test_pending_record_preserves_bundle_policy_subjects(
    tmp_path: Path,
) -> None:
    bundle = _bundle_with_packages(tmp_path / "bundle", "tool", ["acme/lib"])
    subjects = bundle_policy_subjects(bundle)
    scope = tmp_path / "scope"
    key = "tool#1.0@sha256:abc123"

    BundleRecordStage(scope, "tool", key, ("hooks",), subjects).commit()

    record_path = scope / "apm_modules" / ".local-bundle-pending.json"
    assert record_path.is_file()
    assert (
        json.loads(record_path.read_text(encoding="utf-8"))["bundles"]["tool"]["policy_subjects"][
            "packages"
        ][0]["canonical_ref"]
        == subjects.packages[0].get_canonical_dependency_string()
    )
    stored = recorded_bundle(scope, key)
    assert stored is not None
    assert stored.policy_subjects is not None
    assert [
        subject.get_canonical_dependency_string() for subject in stored.policy_subjects.packages
    ] == [subject.get_canonical_dependency_string() for subject in subjects.packages]


def _admit(bundle: SimpleNamespace, project: Path, **dependencies: object) -> None:
    policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(**dependencies))
    fetch = PolicyFetchResult(policy=policy, source="org:acme/.github", outcome="found")
    project.mkdir(exist_ok=True)
    admit_bundle(
        policy_root=project,
        apm_deps=(),
        mcp_deps=(),
        target_decision=EffectiveTargetDecision(None, "test"),
        integrity_check=lambda _require_hashes: None,
        no_policy=False,
        logger=InstallLogger(),
        dry_run=False,
        fetch_result=fetch,
        bundled_deps=bundle_policy_subjects(bundle),
    )


def _violations(capsys: pytest.CaptureFixture[str]) -> list[str]:
    captured = capsys.readouterr()
    return re.findall(r"Policy violation: (.+)", f"{captured.out}\n{captured.err}")


def _refused(
    capsys: pytest.CaptureFixture[str], bundle: SimpleNamespace, project: Path, **deps: object
) -> list[str]:
    with pytest.raises(PolicyViolationError):
        _admit(bundle, project, **deps)
    return _violations(capsys)


def test_bundle_whose_packages_the_allow_list_names_is_admitted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle_with_packages(tmp_path / "b", "tool", ["acme/lib", "acme/other"])

    _admit(bundle, tmp_path / "p", allow=("acme/**",))

    assert _violations(capsys) == []


def test_bundle_package_outside_the_allow_list_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle_with_packages(tmp_path / "b", "tool", ["acme/lib", "evil/pkg"])

    refused = _refused(capsys, bundle, tmp_path / "p", allow=("acme/**",))

    assert refused == ["github.com/evil/pkg -- not in allowed sources"]


@pytest.mark.parametrize("packages", [[], None], ids=["empty-lockfile", "no-lockfile"])
def test_bundle_recording_no_package_is_refused_under_an_allow_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], packages: list[str] | None
) -> None:
    # The allow list names the bundle; its name still never admits it.
    bundle = _bundle_with_packages(tmp_path / "b", "tool", packages)

    with pytest.raises(PolicyViolationError):
        _admit(bundle, tmp_path / "p", allow=("**/tool", "acme/**"))

    captured = capsys.readouterr()
    text = " ".join(f"{captured.out} {captured.err}".split())
    assert (
        "Policy violation: _local/tool -- the bundle records no packages for "
        "dependencies.allow to match, and a bundle name never satisfies the allow list. "
        f"{BUNDLE_PACKAGES_UNRECORDED.sentence()}"
    ) in text, text
    assert text.count("Policy violation:") == 1, text


def test_bundle_named_like_an_allowed_package_is_judged_by_its_packages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle_with_packages(tmp_path / "b", "lib", ["evil/pkg"])

    refused = _refused(capsys, bundle, tmp_path / "p", allow=("**/lib", "acme/lib"))

    assert refused == ["github.com/evil/pkg -- not in allowed sources"]


def test_deny_still_matches_the_bundle_name_under_an_allow_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle_with_packages(tmp_path / "b", "tool", ["acme/lib"])

    refused = _refused(capsys, bundle, tmp_path / "p", allow=("acme/**",), deny=("**/tool",))

    assert refused == ["_local/tool -- denied by pattern: **/tool"]


def test_bundle_recording_no_package_is_admitted_without_an_allow_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle_with_packages(tmp_path / "b", "tool", [])

    _admit(bundle, tmp_path / "p", deny=("evil/**",))

    assert _violations(capsys) == []


# -- deny on a GHES package a bundle embeds (#5965) ----------------------------
# A deny matches repository coordinates in any case outside the fold set, on
# the install path and on the approve path that reads the pending record. A
# record written before the deny prefix was stored derives it through the
# identity owner, or needs a reinstall; it never falls back to exact case.


def _ghes_bundle(root: Path) -> SimpleNamespace:
    root.mkdir()
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="Org/Repo", host="ghes.corp.test", resolved_commit="a" * 40)
    )
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    return SimpleNamespace(source_dir=root, package_id="tool", plugin_json={"name": "tool"})


def _record_ghes_bundle(
    tmp_path: Path, *, legacy: bool, host: str | None = None, edit: dict | None = None
) -> Path:
    """Record the bundle; ``legacy`` drops the deny key as v0.40.1 wrote it."""
    scope = tmp_path / "scope"
    BundleRecordStage(
        scope,
        "tool",
        "tool#1.0@sha256:abc123",
        ("hooks",),
        bundle_policy_subjects(_ghes_bundle(tmp_path / "b")),
    ).commit()
    record_path = scope / "apm_modules" / ".local-bundle-pending.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    subjects = record["bundles"]["tool"]["policy_subjects"]
    for item in subjects["names"] + subjects["packages"]:
        if legacy:
            del item["deny_case_insensitive_identity_prefix_segments"]
        if host is not None and item["canonical_ref"] == "Org/Repo":
            item["host"] = host
        if edit and item["canonical_ref"] == "Org/Repo":
            item.update(edit)
    record_path.write_text(json.dumps(record), encoding="utf-8")
    return scope


def test_install_path_denies_a_respelled_ghes_package_in_a_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = _refused(
        capsys, _ghes_bundle(tmp_path / "b"), tmp_path / "p", deny=("ghes.corp.test/org/*",)
    )

    assert refused == ["ghes.corp.test/Org/Repo -- denied by pattern: ghes.corp.test/org/*"]


@pytest.mark.parametrize("legacy", [False, True], ids=["current-record", "v0.40.1-record"])
def test_pending_record_keeps_deny_matching_any_case(tmp_path: Path, legacy: bool) -> None:
    from apm_cli.policy.policy_checks import _check_dependency_denylist

    scope = _record_ghes_bundle(tmp_path, legacy=legacy)

    stored = recorded_bundle(scope, "tool#1.0@sha256:abc123")
    assert stored is not None
    assert stored.policy_subjects is not None
    packages = stored.policy_subjects.packages
    assert [p.get_canonical_dependency_string() for p in packages] == ["Org/Repo"]
    assert [p.deny_case_insensitive_identity_prefix_segments for p in packages] == [2]
    assert not _check_dependency_denylist(
        packages, DependencyPolicy(deny=("ghes.corp.test/org/*",))
    ).passed
    assert [
        n.deny_case_insensitive_identity_prefix_segments for n in stored.policy_subjects.names
    ] == [0]


def test_v0401_record_that_cannot_be_rebuilt_needs_a_reinstall(tmp_path: Path) -> None:
    # The recorded host no longer rebuilds the recorded identity, so the
    # deny prefix is unknown: the record is refused, never matched exactly.
    scope = _record_ghes_bundle(tmp_path, legacy=True, host="not a host")

    stored = recorded_bundle(scope, "tool#1.0@sha256:abc123")
    assert stored is not None
    assert stored.policy_subjects is None
    record = (scope / "apm_modules" / ".local-bundle-pending.json").read_text(encoding="utf-8")
    assert "deny_case_insensitive_identity_prefix_segments" not in record


@pytest.mark.parametrize(
    "edit",
    [
        {"case_insensitive_identity_prefix_segments": 2},
        {"host": "github.com"},
    ],
    ids=["identity-prefix-disagrees", "canonical-ref-rebuilds-differently"],
)
def test_v0401_record_that_parses_but_disagrees_needs_a_reinstall(
    tmp_path: Path, edit: dict
) -> None:
    # The subject rebuilds, but not to the recorded identity, so the owner's
    # deny prefix would describe another package: re-capture instead.
    scope = _record_ghes_bundle(tmp_path, legacy=True, edit=edit)

    stored = recorded_bundle(scope, "tool#1.0@sha256:abc123")
    assert stored is not None
    assert stored.policy_subjects is None
    record = (scope / "apm_modules" / ".local-bundle-pending.json").read_text(encoding="utf-8")
    assert "deny_case_insensitive_identity_prefix_segments" not in record


@pytest.mark.parametrize("stored", ["current", "before-virtual-path"])
def test_a_recorded_bundle_package_at_a_virtual_path_is_denied_by_its_repository(
    stored: str,
) -> None:
    """req-pl-018 (a): a parked bundle's recorded package keeps its virtual path, so a
    deny naming the repository matches it; a record written before the field derives it."""
    from apm_cli.install.local_bundle_pending import (
        _deserialize_policy_subjects,
        _serialize_policy_subjects,
    )
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.policy.matcher import check_dependency_allowed
    from apm_cli.policy.models import LocalBundleSubjects
    from apm_cli.policy.schema import DependencyPolicy

    name = DependencyReference(repo_url="_local/bun", is_local=True, source="local")
    package = DependencyReference.parse("github.com/contoso/kit/skills/lint")
    record = _serialize_policy_subjects(LocalBundleSubjects((name,), (package,)))
    if stored == "before-virtual-path":
        for item in record["packages"]:
            item.pop("virtual_path")

    (subject,) = _deserialize_policy_subjects(record).packages
    allowed, reason = check_dependency_allowed(subject, DependencyPolicy(deny=("contoso/kit",)))

    assert subject.virtual_path == "skills/lint"
    assert not allowed, reason


@pytest.mark.parametrize(
    ("canonical_ref", "host", "deny_prefix", "deny"),
    [
        ("org/repo/skills/lint", "ghes.corp.test", 2, "org/repo"),
        ("grp/sub/proj/skills/lint", "gitlab.example.com", 3, "grp/sub/proj"),
    ],
    ids=["ghes", "gitlab"],
)
def test_an_older_bundle_record_keeps_the_virtual_path_on_any_host(
    canonical_ref: str, host: str, deny_prefix: int, deny: str
) -> None:
    """A record written before virtual_path was stored derives it from the stored
    repository prefix, with no re-parse, so the deny matches on every host."""
    from apm_cli.install.local_bundle_pending import _deserialize_policy_subjects
    from apm_cli.policy.matcher import check_dependency_allowed

    def item(ref: str, prefix: int) -> dict:
        return {
            "canonical_ref": ref,
            "host": host,
            "case_insensitive_identity_prefix_segments": 0,
            "unique_key": f"{host}/{ref}",
            "deny_case_insensitive_identity_prefix_segments": prefix,
        }

    record = {"names": [item("_local/bun", 1)], "packages": [item(canonical_ref, deny_prefix)]}

    (subject,) = _deserialize_policy_subjects(record).packages
    allowed, reason = check_dependency_allowed(subject, DependencyPolicy(deny=(deny,)))

    assert subject.virtual_path == "skills/lint"
    assert not allowed, reason
