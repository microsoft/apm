"""APMLifecycle: bare ``apm audit`` reports in JSON and text what it checked and found (#7591).

PROMISE: I8 -- ``apm audit -f json`` lists the drift that text and ``apm audit
--ci`` report, and a drift check that did not run makes ``coverage.complete``
false with a named reason. ``passed`` is false when drift is found or the check
failed to run, true when it was skipped by design, and matches ``apm audit --ci``
in every cell here. The exit code of bare ``apm audit`` stays 0 while drift is
advisory (source:
docs/src/content/docs/reference/cli/audit.md, "Output formats").
CELL: OP=audit SRC=git PRIM=plugin(native) SCOPE=project TGT=claude+cursor
DEPLOYED=clean|cursor-command-edited|native-root-edited|cache-removed
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._policy_scope_kit import (
    PolicyScopeWorld,
    PublishedPackage,
    output,
    run_step,
    tree_snapshot,
    write,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
    pytest.mark.promise("P-INV-I8"),
]

_PLUGIN = "kit"
_NATIVE_COMMAND = f".agents/plugins/{_PLUGIN}/commands/ship.md"
_CURSOR_COMMAND = ".cursor/commands/ship.md"
_CLEAN_SUMMARY = "no issues found"


class _AuditWorld:
    """A project whose lock records one native plugin for Claude and a Cursor copy."""

    def __init__(self, runner: ApmLifecycleRunner, project: Path, env: dict[str, str]) -> None:
        self.runner, self.project, self.env = runner, project, env

    def apm(self, *args: str, expected: int | tuple[int, ...] = 0) -> CommandResult:
        step = "-".join(args)
        return run_step(
            self.runner, args, cwd=self.project, env=self.env, step=step, expected=expected
        )

    def audit_json(self) -> dict:
        """The one JSON document a bare audit prints, at its unchanged exit code 0."""
        before = tree_snapshot(self.project)
        result = self.apm("audit", "-f", "json")
        assert result.stdout.isascii(), output(result)
        assert tree_snapshot(self.project) == before, "audit must not write"
        return json.loads(result.stdout)

    def ci_passes(self) -> bool:
        """The verdict of ``apm audit --ci`` on the same project."""
        return self.apm("audit", "--ci", expected=(0, 1)).returncode == 0

    def edit(self, relative: str) -> None:
        deployed = self.project / relative
        deployed.write_text(deployed.read_text(encoding="utf-8") + "local edit\n", "utf-8")


def _publish_plugin(world: PolicyScopeWorld) -> PublishedPackage:
    source = world.isolated.package_root / _PLUGIN
    write(source / ".claude-plugin/plugin.json", json.dumps({"name": _PLUGIN, "version": "1.0.0"}))
    write(source / "commands/ship.md", "---\ndescription: ship\n---\nShip it.\n")
    repository = world.repositories.create(_PLUGIN, source_tree=source)
    commit = world.repositories.commit(repository, message=_PLUGIN)
    world.repositories.tag(repository, "v1.0.0", commit)
    package = PublishedPackage(name=_PLUGIN, repository=repository, commit=commit)
    world.packages[_PLUGIN] = package
    return package


@pytest.fixture
def audit_world(tmp_path: Path, apm_binary_path: Path) -> Iterator[_AuditWorld]:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_policy({"name": "contoso-policy", "version": "1.0.0", "enforcement": "block"})
    package = _publish_plugin(world)
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=900)
    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        project = world.consumer(
            dependencies=(f"{package.slug}#v1.0.0",), targets=("claude", "cursor")
        )
        installed = _AuditWorld(runner, project, dict(fx.child_environment(world.git_env())))
        installed.apm("install")
        assert (project / _NATIVE_COMMAND).is_file()
        assert (project / _CURSOR_COMMAND).is_file()
        yield installed


def test_a_clean_project_passes_with_no_new_keys(audit_world: _AuditWorld) -> None:
    """Negative control: the drift keys appear only when there is something to say."""
    report = audit_world.audit_json()

    assert report["passed"] is True
    assert report["coverage"]["complete"] is True
    assert set(report["coverage"]) == {"complete", "primitives"}
    assert "drift" not in report
    assert audit_world.ci_passes()
    assert _CLEAN_SUMMARY in audit_world.apm("audit").stdout


def test_json_lists_the_drift_that_text_and_ci_report(audit_world: _AuditWorld) -> None:
    audit_world.edit(_CURSOR_COMMAND)

    report = audit_world.audit_json()
    ci = json.loads(audit_world.apm("audit", "--ci", "-f", "json", expected=1).stdout)
    text = audit_world.apm("audit").stdout

    assert report["passed"] is False
    assert report["exit_code"] == 0
    assert [(item["path"], item["kind"]) for item in report["drift"]["drift"]] == [
        (_CURSOR_COMMAND, "modified")
    ]
    assert report["drift"] == ci["drift"]
    assert report["coverage"]["complete"] is True  # the check ran, and found drift
    assert "[!] Drift detected: 1 file(s)" in text
    assert _CLEAN_SUMMARY not in text


@pytest.mark.parametrize("cause", ["native-root-edited", "cache-removed"])
def test_a_drift_check_that_did_not_run_is_named(audit_world: _AuditWorld, cause: str) -> None:
    """A failed check fails the verdict; one skipped by design does not. Both are named."""
    if cause == "native-root-edited":
        audit_world.edit(_NATIVE_COMMAND)
        named = f"Native plugin '{_PLUGIN}' deployed copy differs"
    else:
        shutil.rmtree(audit_world.project / "apm_modules")
        named = "the install cache is not populated"

    report = audit_world.audit_json()
    text = audit_world.apm("audit")

    assert report["passed"] is (cause == "cache-removed")
    assert report["passed"] is audit_world.ci_passes()
    assert report["exit_code"] == 0
    assert report["coverage"]["complete"] is False
    (gap,) = report["coverage"]["not_run"]
    assert gap["subject"] == "drift replay"
    assert named in gap["reason"]
    assert "drift" not in report  # nothing was compared, so no empty list claims "clean"
    warning = "drift check could not run" if cause == "native-root-edited" else "drift skipped"
    assert f"[!] {warning}: " in text.stderr
    assert "file(s) scanned -- no hidden characters found" in text.stdout
    assert _CLEAN_SUMMARY not in output(text)
