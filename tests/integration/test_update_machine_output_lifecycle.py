"""APMLifecycle: ``apm update --format json`` plans, refuses and applies (#2070).

PROMISE: #2070 -- JSON dependency update writes one versioned document to
stdout for preview, refusal, apply and no-op; it never prompts (applying still
needs --yes), never forwards to 'apm self-update', reports planned changes
apart from outcomes observed in the lockfile, and keeps the text-mode exit
codes. (source: https://github.com/microsoft/apm/issues/2070)
CELL: OP=update SRC=git-branch SCOPE=project DRYRUN=on,off CONSENT=none,yes LOCK=present
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
    pytest.mark.promise("P-DOC-json-output-shapes"),
]

_REMOTE = "https://github.com/apm-fixture-org/moving-pkg.git"
_KEY = "apm-fixture-org/moving-pkg"
_ENVELOPE = ["schema_version", "command", "apm_version", "ok"]


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _document(result: CommandResult) -> dict:
    """I6/I8: stdout is exactly one ASCII JSON document with the shared envelope."""
    assert result.stdout.isascii() and "\x1b" not in result.stdout, _evidence(result)
    doc = json.loads(result.stdout)
    assert list(doc)[:4] == _ENVELOPE, doc
    assert (doc["schema_version"], doc["command"]) == (1, "update")
    return doc


def _locked_commit(project: Path) -> str:
    lock = load_yaml(project / "apm.lock.yaml")
    rows = lock["dependencies"]
    (row,) = [row for row in rows if row.get("repo_url") == _KEY]
    return row["resolved_commit"]


def test_json_update_previews_refuses_applies_and_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.package_root)
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())

    source = packages.create("moving-pkg", version="1.0.0")
    packages.add_skill(source, "moving", "---\nname: moving\ndescription: m\n---\nm\n")
    repo = repos.create("moving-pkg", source_tree=source.root)
    first = repos.commit(repo, message="first")
    repos.install_url_rewrite(repo, _REMOTE)

    project = packages.create("consumer", targets=("claude",))
    manifest = load_yaml(project.root / "apm.yml")
    manifest["dependencies"] = {"apm": [{"git": _REMOTE, "ref": "main"}]}
    dump_yaml(manifest, project.root / "apm.yml")
    outside = isolated.work_root / "no-project"
    outside.mkdir()

    env = isolated.subprocess_env()
    # CI=1 makes update print its banner: it must land on stderr, not stdout.
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200", CI="1")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str, cwd: Path = project.root) -> CommandResult:
        return runner.run(args, cwd=cwd, env=env, scenario_id=" ".join(args))

    # No project: JSON refuses instead of forwarding to 'apm self-update'.
    no_project = apm("update", "--format", "json", cwd=outside)
    assert no_project.returncode == 1, _evidence(no_project)
    doc = _document(no_project)
    assert doc["ok"] is False and "data" not in doc
    assert doc["errors"][0]["code"] == "project-scope-required"
    # The deprecated forward prints its warning before running the self-updater.
    assert "self-update" not in no_project.stderr, _evidence(no_project)

    check = apm("update", "--check", "-f", "json")
    assert check.returncode == 1, _evidence(check)
    assert _document(check)["errors"][0]["code"] == "self-update-forward-refused"

    install = apm("install")
    assert install.returncode == 0, _evidence(install)
    assert _locked_commit(project.root) == first.sha
    lock_bytes = (project.root / "apm.lock.yaml").read_bytes()

    (repo.worktree / "NOTES.md").write_text("second\n", encoding="utf-8")
    second = repos.commit(repo, message="second")

    # Preview: the plan, no observed outcome, nothing written.
    preview = apm("update", "--dry-run", "-f", "json")
    assert preview.returncode == 0, _evidence(preview)
    doc = _document(preview)
    data = doc["data"]
    assert (data["outcome"], data["dry_run"], data["scope"]) == ("preview", True, "project")
    (change,) = data["plan"]["changes"]
    assert (change["lock_key"], change["action"]) == (_KEY, "update")
    assert change["from"]["commit"] == first.sha and change["to"]["commit"] == second.sha
    assert change["observed"] is None and data["observed"]["attempted"] is False
    assert (project.root / "apm.lock.yaml").read_bytes() == lock_bytes
    assert "Dry run" not in preview.stdout

    # Consent: JSON never prompts; without --yes it refuses and writes nothing.
    refused = apm("update", "-f", "json")
    assert refused.returncode == 1, _evidence(refused)
    doc = _document(refused)
    assert doc["ok"] is False and doc["errors"][0]["code"] == "consent-required"
    assert doc["data"]["outcome"] == "failed"
    assert doc["data"]["observed"]["attempted"] is False
    assert (project.root / "apm.lock.yaml").read_bytes() == lock_bytes

    # Apply: the outcome is observed in the lockfile, not assumed from the plan.
    applied = apm("update", "--yes", "-f", "json")
    assert applied.returncode == 0, _evidence(applied)
    doc = _document(applied)
    data = doc["data"]
    assert data["outcome"] == "applied" and data["assume_yes"] is True
    (change,) = data["plan"]["changes"]
    assert change["observed"] == "applied"
    assert data["observed"] == {"applied": 1, "not-applied": 0, "unknown": 0, "attempted": True}
    assert _locked_commit(project.root) == second.sha
    assert str(isolated.work_root) not in applied.stdout

    # Converged: a repeat is a no-op report and writes no bytes (I2).
    converged_bytes = (project.root / "apm.lock.yaml").read_bytes()
    again = apm("update", "--yes", "-f", "json")
    assert again.returncode == 0, _evidence(again)
    doc = _document(again)
    assert doc["data"]["outcome"] == "no-changes" and doc["data"]["plan"]["changes"] == []
    assert (project.root / "apm.lock.yaml").read_bytes() == converged_bytes

    # A missing module copy is restored, and only then reported as restored (#6441).
    import shutil

    shutil.rmtree(project.root / "apm_modules" / "apm-fixture-org" / "moving-pkg")
    restored = apm("update", "--yes", "-f", "json")
    assert restored.returncode == 0, _evidence(restored)
    assert _document(restored)["data"]["cache_restored"] is True
    assert (project.root / "apm_modules" / "apm-fixture-org" / "moving-pkg").is_dir()

    # Text stays the default.
    text = apm("update", "--dry-run")
    assert text.returncode == 0, _evidence(text)
    assert not text.stdout.lstrip().startswith("{")


def test_json_update_reconciling_approvals_restores_no_cache(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6441: an approval-only reconciliation with intact copies reports cache_restored false."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    hooky = isolated.work_root / "hooky"
    hooks = hooky / ".apm" / "hooks"
    (hooks / "scripts").mkdir(parents=True)
    dump_yaml({"name": "hooky", "version": "1.0.0"}, hooky / "apm.yml")
    command = {"type": "command", "command": "bash ./scripts/guard.sh"}
    document = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [command]}]}}
    (hooks / "guard.json").write_text(json.dumps(document) + "\n", encoding="ascii")
    (hooks / "scripts" / "guard.sh").write_text("#!/bin/bash\necho guard\n", encoding="ascii")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["../hooky"]},
        "executables": {},
    }
    dump_yaml(manifest, project / "apm.yml")
    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=project, env=env, scenario_id=" ".join(args))

    assert apm("install", "--no-policy").returncode == 0
    assert apm("approve", "../hooky").returncode == 0

    reconciled = apm("update", "--yes", "-f", "json")

    assert reconciled.returncode == 0, _evidence(reconciled)
    data = _document(reconciled)["data"]
    assert data["cache_restored"] is False
    lock = load_yaml(project / "apm.lock.yaml")
    (row,) = lock["dependencies"]
    assert row["exec_status"] == "deployed"  # the reconciliation itself ran


@pytest.mark.parametrize("form", [(), ("--format", "json")], ids=["text", "json"])
def test_update_adding_an_unpinned_git_dependency_is_observed_applied(
    tmp_path: Path, apm_binary_path: Path, form: tuple[str, ...]
) -> None:
    """A Git dependency added without a ref follows the remote default branch:
    the lockfile records no ref, and JSON reports the addition as applied."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.package_root)
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    source = packages.create("moving-pkg", version="1.0.0")
    packages.add_skill(source, "moving", "---\nname: moving\ndescription: m\n---\nm\n")
    repo = repos.create("moving-pkg", source_tree=source.root)
    head = repos.commit(repo, message="first")
    repos.install_url_rewrite(repo, _REMOTE)
    project = packages.create("consumer", targets=("claude",))
    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=project.root, env=env, scenario_id=" ".join(args))

    assert apm("install").returncode == 0
    manifest = load_yaml(project.root / "apm.yml")
    manifest["dependencies"] = {"apm": [{"git": _REMOTE}]}
    dump_yaml(manifest, project.root / "apm.yml")

    added = apm("update", "--yes", *form)

    assert added.returncode == 0, _evidence(added)
    lock = load_yaml(project.root / "apm.lock.yaml")
    (row,) = [row for row in lock["dependencies"] if row.get("repo_url") == _KEY]
    assert row["resolved_commit"] == head.sha
    assert row.get("resolved_ref") is None
    if form:
        (change,) = _document(added)["data"]["plan"]["changes"]
        assert change["action"] == "add", change
        assert change["to"] == {"ref": None, "commit": head.sha}, change
        assert change["observed"] == "applied", change
    else:
        # The text plan says the same: no ref, the commit, added; never "unknown".
        assert f"ref: - ({head.sha[:7]}, new)" in added.stdout, _evidence(added)
        assert "1 added" in added.stdout, _evidence(added)
        assert "unknown" not in added.stdout + added.stderr, _evidence(added)


def test_a_named_update_reports_no_restore_for_an_unselected_stale_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """cache_restored names only the selected packages: a named update of unchanged
    moving-pkg never restores other-pkg's stale copy, so it reports none."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.package_root)
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    remotes = {}
    for name in ("moving-pkg", "other-pkg"):
        source = packages.create(name, version="1.0.0")
        packages.add_skill(source, name, f"---\nname: {name}\ndescription: m\n---\nm\n")
        repo = repos.create(name, source_tree=source.root)
        repos.commit(repo, message="first")
        remote = f"https://github.com/apm-fixture-org/{name}.git"
        repos.install_url_rewrite(repo, remote)
        remotes[name] = remote
    project = packages.create("consumer", targets=("claude",))
    manifest = load_yaml(project.root / "apm.yml")
    manifest["dependencies"] = {
        "apm": [{"git": remote, "ref": "main"} for remote in remotes.values()]
    }
    dump_yaml(manifest, project.root / "apm.yml")
    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=project.root, env=env, scenario_id=" ".join(args))

    assert apm("install").returncode == 0
    stale = project.root / "apm_modules" / "apm-fixture-org" / "other-pkg" / "apm.yml"
    stale.write_text(stale.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")

    named = apm("update", _KEY, "--yes", "-f", "json")

    assert named.returncode == 0, _evidence(named)
    assert _document(named)["data"]["cache_restored"] is False, _evidence(named)


# -- #6586: the report claims exactly what the lockfile records ----------------


def _report_world(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    child: bool = False,
    parent_path: str | None = None,
    other: bool = False,
):
    """moving-pkg (optionally depending on child-pkg) behind local Git rewrites.

    With *parent_path*, moving-pkg lives in that subdirectory of its repository;
    with *other*, an unrelated other-pkg is served too.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.package_root)
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    child_dep = {"git": "https://github.com/apm-fixture-org/child-pkg.git", "ref": "main"}
    plan = [("child-pkg", ()), ("moving-pkg", (child_dep,))] if child else [("moving-pkg", ())]
    if other:
        plan.append(("other-pkg", ()))
    made = {}
    for name, deps in plan:
        source = packages.create(name, version="1.0.0", dependencies=deps)
        packages.add_skill(source, name, f"---\nname: {name}\ndescription: m\n---\nm\n")
        tree = source.root
        if name == "moving-pkg" and parent_path is not None:
            tree = isolated.package_root / "moving-pkg-tree"
            shutil.copytree(source.root, tree / parent_path)
        repo = repos.create(name, source_tree=tree)
        first = repos.commit(repo, message="first")
        repos.install_url_rewrite(repo, f"https://github.com/apm-fixture-org/{name}.git")
        made[name] = (repo, first)
    project = packages.create("consumer", targets=("claude",))
    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=project.root, env=env, scenario_id=" ".join(args))

    return project.root, repos, made, apm


def _declare(root: Path, ref: str | None, *extra: dict, path: str | None = None) -> None:
    manifest = load_yaml(root / "apm.yml")
    entry = {"git": _REMOTE} if ref is None else {"git": _REMOTE, "ref": ref}
    if path is not None:
        entry["path"] = path
    manifest["dependencies"] = {"apm": [entry, *extra]}
    dump_yaml(manifest, root / "apm.yml")


def _locked_row(root: Path, key: str = _KEY) -> dict:
    lock = load_yaml(root / "apm.lock.yaml")
    (row,) = [row for row in lock["dependencies"] if row.get("repo_url") == key]
    return row


def test_removing_a_locked_ref_reports_the_lock_entry_it_writes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 1: ref main locked at A, ref removed, default branch at B: the
    report's target is the written entry (no ref, B), observed applied."""
    root, repos, made, apm = _report_world(tmp_path, apm_binary_path)
    repo, _first = made["moving-pkg"]
    _declare(root, "main")
    assert apm("install").returncode == 0
    (repo.worktree / "NOTES.md").write_text("second\n", encoding="utf-8")
    second = repos.commit(repo, message="second")
    _declare(root, None)

    result = apm("update", "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    row = _locked_row(root)
    assert (row.get("resolved_ref"), row["resolved_commit"]) == (None, second.sha), row
    (change,) = _document(result)["data"]["plan"]["changes"]
    assert change["to"] == {"ref": None, "commit": second.sha}, change
    assert change["observed"] == "applied", change


def test_removing_a_locked_ref_at_the_same_commit_is_observed_applied(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 1: ref main locked at A, ref removed, default branch still at A:
    the lock drops the ref and the report observes that as applied."""
    root, _repos, made, apm = _report_world(tmp_path, apm_binary_path)
    _repo, first = made["moving-pkg"]
    _declare(root, "main")
    assert apm("install").returncode == 0
    _declare(root, None)

    result = apm("update", "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    row = _locked_row(root)
    assert (row.get("resolved_ref"), row["resolved_commit"]) == (None, first.sha), row
    (change,) = _document(result)["data"]["plan"]["changes"]
    assert change["to"] == {"ref": None, "commit": first.sha}, change
    assert change["observed"] == "applied", change


def test_an_unpinned_dependency_locked_without_a_ref_stays_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: declared and locked without a ref, same commit: no change reported."""
    root, _repos, _made, apm = _report_world(tmp_path, apm_binary_path)
    _declare(root, None)
    assert apm("install").returncode == 0
    before = (root / "apm.lock.yaml").read_bytes()

    result = apm("update", "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    data = _document(result)["data"]
    assert data["outcome"] == "no-changes" and data["plan"]["changes"] == [], data
    assert (root / "apm.lock.yaml").read_bytes() == before


def test_a_ref_only_update_between_masked_refs_is_observed_applied(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 2: two refs that mask alike, same commit: observed matches the
    lockfile (applied) while the output keeps both refs masked."""
    root, repos, made, apm = _report_world(tmp_path, apm_binary_path)
    repo, first = made["moving-pkg"]
    for name in ("release=2026.01", "release=2026.02"):
        repos.tag(repo, name, first)
    _declare(root, "release=2026.01")
    assert apm("install").returncode == 0
    _declare(root, "release=2026.02")

    result = apm("update", "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    assert _locked_row(root)["resolved_ref"] == "release=2026.02"
    (change,) = _document(result)["data"]["plan"]["changes"]
    assert change["observed"] == "applied", change
    assert "2026.0" not in result.stdout, result.stdout


def test_a_named_update_reports_a_restored_transitive_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 3: updating the parent restores its child's stale copy, and the
    report says so."""
    root, _repos, _made, apm = _report_world(tmp_path, apm_binary_path, child=True)
    _declare(root, "main")
    assert apm("install").returncode == 0
    stale = root / "apm_modules" / "apm-fixture-org" / "child-pkg" / "apm.yml"
    stale.write_text(stale.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")

    result = apm("update", _KEY, "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    assert "# edited" not in stale.read_text(encoding="utf-8")
    assert _document(result)["data"]["cache_restored"] is True, _evidence(result)


_CHILD = {"git": "https://github.com/apm-fixture-org/child-pkg.git", "ref": "main"}


def _stale_child(root: Path, name: str = "child-pkg") -> Path:
    stale = root / "apm_modules" / "apm-fixture-org" / name / "apm.yml"
    stale.write_text(stale.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    return stale


def test_a_named_update_reports_a_restored_child_also_declared_at_the_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 3: the child is the parent's and the project's, so its lock row
    names no parent; restoring it under the parent's update is still reported."""
    root, _repos, _made, apm = _report_world(tmp_path, apm_binary_path, child=True)
    _declare(root, "main", _CHILD)
    assert apm("install").returncode == 0
    stale = _stale_child(root)

    result = apm("update", _KEY, "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    assert "# edited" not in stale.read_text(encoding="utf-8")
    assert _document(result)["data"]["cache_restored"] is True, _evidence(result)


def test_a_named_update_of_a_subdirectory_parent_reports_its_restored_child(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 3: a subdirectory parent's child records the parent's repository,
    not its lock key; restoring it under the parent's update is still reported."""
    root, _repos, _made, apm = _report_world(
        tmp_path, apm_binary_path, child=True, parent_path="sub"
    )
    _declare(root, "main", path="sub")
    assert apm("install").returncode == 0
    stale = _stale_child(root)

    result = apm("update", f"{_KEY}/sub", "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    assert "# edited" not in stale.read_text(encoding="utf-8")
    assert _document(result)["data"]["cache_restored"] is True, _evidence(result)


def test_a_named_update_reports_a_restored_parent_beside_an_intact_child(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6586 case 3: the named parent's copy is missing, its child is intact and an
    unrelated copy is stale: the parent is restored and reported, the unrelated
    copy stays as found."""
    root, _repos, _made, apm = _report_world(tmp_path, apm_binary_path, child=True, other=True)
    other = {"git": "https://github.com/apm-fixture-org/other-pkg.git", "ref": "main"}
    _declare(root, "main", other)
    assert apm("install").returncode == 0
    parent = root / "apm_modules" / "apm-fixture-org" / "moving-pkg"
    shutil.rmtree(parent)
    unrelated = _stale_child(root, "other-pkg")

    result = apm("update", _KEY, "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    assert (parent / "apm.yml").is_file()
    assert "# edited" in unrelated.read_text(encoding="utf-8")
    assert _document(result)["data"]["cache_restored"] is True, _evidence(result)


def test_an_unchanged_named_update_with_intact_copies_reports_no_restore(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: parent and child copies intact, nothing to update: no restore claimed."""
    root, _repos, _made, apm = _report_world(tmp_path, apm_binary_path, child=True)
    _declare(root, "main")
    assert apm("install").returncode == 0

    result = apm("update", _KEY, "--yes", "-f", "json")

    assert result.returncode == 0, _evidence(result)
    assert _document(result)["data"]["cache_restored"] is False, _evidence(result)


_IGNORED_SOURCE = "APM_POLICY_SOURCE does not apply to user-scope (-g) commands"


# Every Click spelling of a -g JSON update; "-gf json" groups the flags (#6912).
_FORMAT_ARGV = {
    "format-json": ("-g", "--format", "json"),
    "format-equals-json": ("-g", "--format=json"),
    "grouped-gf-json": ("-gf", "json"),
    "text": ("-g", "--format", "text"),
}


@pytest.mark.parametrize("spelling", sorted(_FORMAT_ARGV))
def test_the_user_scope_policy_notice_never_breaks_the_json_document(
    tmp_path: Path, apm_binary_path: Path, spelling: str
) -> None:
    """#6659 Copilot (_helpers.py:734): with APM_POLICY_SOURCE set and no user policy
    source, a -g update notes once that the variable does not apply. Under every
    Click spelling of JSON output, grouped short flags included (#6912), the note
    stays off stdout, so stdout is still one JSON document; the text run still
    shows it exactly once."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text('name: org\nversion: "1.0"\n', encoding="utf-8")
    env = isolated.subprocess_env()
    env["APM_POLICY_SOURCE"] = str(policy)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    result = runner.run(
        ("update", *_FORMAT_ARGV[spelling], "--dry-run"),
        scenario_id="update-global-policy-notice",
        cwd=isolated.work_root,
        env=env,
    )

    if spelling != "text":
        _document(result)
        assert _IGNORED_SOURCE not in result.stdout, _evidence(result)
        assert result.stderr.count(_IGNORED_SOURCE) == 1, _evidence(result)
    else:
        assert (result.stdout + result.stderr).count(_IGNORED_SOURCE) == 1, _evidence(result)


def test_a_no_project_json_preview_never_widens_the_user_selection(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6923: the printed preview keeps the user's selection or names a placeholder.

    An unprintable selection never prints the bare all-dependencies preview (its
    apply step would update every dependency), and an option-like operand keeps
    its '--', so the printed preview runs as printed and prints itself.
    """
    import re
    import shlex

    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    outside = isolated.work_root / "no-project"
    outside.mkdir()
    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def preview(*args: str) -> list[str]:
        result = runner.run(args, cwd=outside, env=env, scenario_id=" ".join(args))
        assert result.returncode == 1, _evidence(result)
        error = _document(result)["errors"][0]
        assert error["code"] == "project-scope-required", _evidence(result)
        command = re.search(r"run '(apm update[^']*)' to preview", error["message"])
        assert command is not None, _evidence(result)
        return shlex.split(command.group(1))

    spaced = preview("update", "--format", "json", "acme/my kit")
    assert spaced == ["apm", "update", "<packages>", "--dry-run", "--format", "json"]

    dashed = preview("update", "--format", "json", "--", "-weird")
    assert dashed == ["apm", "update", "--dry-run", "--format", "json", "--", "-weird"]
    assert preview(*dashed[1:]) == dashed

    named = preview("update", "--format", "json", "acme/release-kit")
    assert named == ["apm", "update", "acme/release-kit", "--dry-run", "--format", "json"]
