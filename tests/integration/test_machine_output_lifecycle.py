"""APMLifecycle: ``--format json`` on ``apm deps list`` and ``apm outdated`` (#2070).

PROMISE: #2070 -- machine stdout carries exactly one versioned JSON document
for every handled outcome (empty, inventory, freshness, handled failure),
notices stay off stdout, exit codes keep their text-mode meaning (outdated
exits 0 with unknown or skipped entries) and the default text output is
unchanged. (source: https://github.com/microsoft/apm/issues/2070)
CELL: OP=deps-list,outdated SRC=git-tag,local SCOPE=project,user LOCK=absent,present
"""

from __future__ import annotations

import json
import os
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

_REMOTE = "https://github.com/apm-fixture-org/tagged-pkg.git"
_KEY = "apm-fixture-org/tagged-pkg"
_ENVELOPE = ("schema_version", "command", "apm_version", "ok")


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _document(result: CommandResult, command: str) -> dict:
    """I6/I8: stdout is exactly one ASCII JSON document with the shared envelope."""
    assert result.stdout.isascii(), _evidence(result)
    assert "\x1b" not in result.stdout, _evidence(result)
    doc = json.loads(result.stdout)
    assert tuple(doc)[:4] == _ENVELOPE, doc
    assert doc["schema_version"] == 1
    assert doc["command"] == command
    return doc


def test_json_reports_inventory_and_freshness_on_clean_stdout(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.package_root)
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())

    tagged = packages.create("tagged-pkg", version="1.0.0")
    packages.add_skill(tagged, "tagged", "---\nname: tagged\ndescription: t\n---\nt\n")
    repo = repos.create("tagged-pkg", source_tree=tagged.root)
    first = repos.commit(repo, message="v1.0.0")
    repos.tag(repo, "v1.0.0", first)
    repos.install_url_rewrite(repo, _REMOTE)

    local = packages.create("local-pkg", version="2.0.0")
    packages.add_skill(local, "local", "---\nname: local\ndescription: l\n---\nl\n")
    project = packages.create("consumer", targets=("claude",))
    packages.add_relative_dependency(project, local)
    manifest_path = project.root / "apm.yml"
    manifest = load_yaml(manifest_path)
    manifest["dependencies"]["apm"].append({"git": _REMOTE, "ref": "v1.0.0"})
    dump_yaml(manifest, manifest_path)

    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(*args: str, cwd: Path = project.root) -> CommandResult:
        return runner.run(args, cwd=cwd, env=env, scenario_id=" ".join(args))

    # Empty: nothing installed yet is a report, not an error.
    empty = apm("deps", "list", "--format", "json")
    assert empty.returncode == 0, _evidence(empty)
    doc = _document(empty, "deps list")
    assert doc["ok"] is True
    assert doc["data"]["scopes"] == [
        {"scope": "project", "installed": False, "packages": [], "orphaned": [], "uninspected": []}
    ]

    # Handled failure: no lockfile yet is still one JSON document, exit 1.
    missing = apm("outdated", "-f", "json")
    assert missing.returncode == 1, _evidence(missing)
    doc = _document(missing, "outdated")
    assert doc["ok"] is False
    assert [error["code"] for error in doc["errors"]] == ["lockfile-not-found"]

    install = apm("install")
    assert install.returncode == 0, _evidence(install)

    # Inventory: canonical identities, versions and recorded targets.
    listed = apm("deps", "list", "-f", "json")
    assert listed.returncode == 0, _evidence(listed)
    doc = _document(listed, "deps list")
    (scope,) = doc["data"]["scopes"]
    by_name = {pkg["name"]: pkg for pkg in scope["packages"]}
    assert set(by_name) == {_KEY, "_local/local-pkg"}, by_name
    assert by_name[_KEY]["version"] == "1.0.0"
    assert by_name[_KEY]["source"] == "github"
    assert by_name[_KEY]["targets"] == {"evidence": "known", "names": ["claude"], "notes": []}
    assert by_name["_local/local-pkg"]["source"] == "local"
    assert doc["data"]["complete"] is True

    # Filter: --insecure keeps the scope and reports no packages.
    insecure = _document(apm("deps", "list", "--insecure", "-f", "json"), "deps list")
    assert insecure["data"]["filters"] == {"insecure": True}
    assert insecure["data"]["scopes"][0]["packages"] == []

    # Freshness: a newer tag upstream; the local dependency is skipped, not hidden.
    (repo.worktree / "CHANGELOG.md").write_text("1.1.0\n", encoding="utf-8")
    second = repos.commit(repo, message="v1.1.0")
    repos.tag(repo, "v1.1.0", second)
    checked = apm("outdated", "--format", "json", "--verbose")
    assert checked.returncode == 0, _evidence(checked)
    doc = _document(checked, "outdated")
    assert doc["ok"] is True
    data = doc["data"]
    assert data["scope"] == "project"
    rows = {row["lock_key"]: row for row in data["packages"]}
    tag_row = rows[_KEY]
    assert tag_row["status"] == "outdated"
    assert tag_row["basis"] == "tag"
    assert (tag_row["current"], tag_row["latest"]) == ("v1.0.0", "v1.1.0")
    assert tag_row["locked"] == {"version": "1.0.0", "ref": "v1.0.0", "commit": first.sha}
    assert "v1.1.0" in tag_row["available_tags"]
    (local_row,) = [row for row in data["packages"] if row["status"] == "skipped"]
    assert local_row["reason"] == "local-source"
    assert data["coverage"] == {"locked": 2, "compared": 1, "not_compared": 1, "complete": False}
    assert data["summary"]["outdated"] == 1 and data["summary"]["skipped"] == 1
    # Progress and notices go to stderr; no world path leaks into the report.
    assert "Checking" in checked.stderr
    assert str(isolated.work_root) not in checked.stdout

    # Text stays the default and keeps its table.
    text = apm("outdated")
    assert text.returncode == 0, _evidence(text)
    assert not text.stdout.lstrip().startswith("{")
    assert "outdated" in text.stdout and _KEY in text.stdout

    # User scope keeps its own lockfile: none exists there, so a handled error.
    user = apm("outdated", "-g", "-f", "json")
    assert user.returncode == 1, _evidence(user)
    assert _document(user, "outdated")["errors"][0]["code"] == "lockfile-not-found"
    assert str(isolated.home) not in user.stdout
