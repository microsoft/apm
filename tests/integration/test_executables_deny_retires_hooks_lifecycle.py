"""Installed-CLI contract: a gated package's deployed hooks retire (#3924).

When the executables gate stops deploying a package's hooks -- ``apm deny``,
or an approval removed while the gate is on -- the next ``apm install`` must
remove the hook entries and copied scripts that package deployed earlier,
from every harness config, while user-authored hooks stay. ``apm audit --ci``
must agree with that state, and the skip message must name a denied package
as denied instead of telling the user to approve it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3", "P-OWN-frozen-install-mutation-eligibility"),
]

_SCRIPT = "hooky-guard.sh"
_USER_COMMAND = "echo user-owned-hook"


def _hook_package(root: Path) -> None:
    hooks = root / ".apm" / "hooks"
    (hooks / "scripts").mkdir(parents=True)
    dump_yaml({"name": "hooky", "version": "1.0.0"}, root / "apm.yml")
    document = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": f"bash ./scripts/{_SCRIPT}"}],
                }
            ]
        }
    }
    (hooks / "guard.json").write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
    (hooks / "scripts" / _SCRIPT).write_text("#!/bin/bash\necho guard\n", encoding="ascii")


def _project_files(project: Path) -> list[Path]:
    return [
        path
        for path in project.rglob("*")
        if path.is_file()
        and "apm_modules" not in path.relative_to(project).parts
        and path.name not in {"apm.yml", "apm.lock.yaml"}
    ]


def _hook_residue(project: Path) -> list[str]:
    """Return every deployed file that still names or is the package script."""
    residue = []
    for path in _project_files(project):
        rel = path.relative_to(project).as_posix()
        if path.name == _SCRIPT or _SCRIPT in path.read_text(encoding="utf-8"):
            residue.append(rel)
    return sorted(residue)


def _claude_commands(project: Path) -> list[str]:
    settings = project / ".claude" / "settings.json"
    if not settings.is_file():
        return []
    data = json.loads(settings.read_text(encoding="utf-8"))
    return [
        handler.get("command", "")
        for groups in data.get("hooks", {}).values()
        for group in groups
        for handler in group.get("hooks", [])
    ]


def _exec_status(project: Path) -> str | None:
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is not None
    (dependency,) = lock.dependencies.values()
    return dependency.exec_status


# Every hook-carrying target, from the registry; Windsurf left the set in #6694.
_GATED_HOOK_CASES = [
    *[
        (name, "deny")
        for name in sorted(KNOWN_TARGETS)
        if "hooks" in KNOWN_TARGETS[name].primitives
    ],
    ("claude", "revoke"),
]


@pytest.mark.parametrize(("target", "gate_off"), _GATED_HOOK_CASES, ids=lambda value: value)
def test_gating_a_package_retires_its_deployed_hooks(
    tmp_path: Path, apm_binary_path: Path, target: str, gate_off: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    _hook_package(isolated.work_root / "hooky")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": [target],
        "dependencies": {"apm": ["../hooky"]},
    }
    if gate_off == "revoke":
        manifest["executables"] = {"allow": {"../hooky": {"hooks": True}}}
    dump_yaml(manifest, project / "apm.yml")
    if target == "claude":
        user_hook = {"hooks": [{"type": "command", "command": _USER_COMMAND}]}
        (project / ".claude").mkdir()
        (project / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"PreToolUse": [user_hook]}}, indent=2) + "\n",
            encoding="ascii",
        )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str, expect: int = 0) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        return output

    apm("install", "--no-policy")
    assert _hook_residue(project), "the hook must deploy before it is gated"
    deployed_configs = {
        path: path.read_bytes() for path in _project_files(project) if path.suffix == ".json"
    }

    if gate_off == "deny":
        denied = " ".join(apm("deny", "../hooky").split())
        assert "Run 'apm install' to remove executables already deployed." in denied, denied
    else:
        dump_yaml({**manifest, "executables": {}}, project / "apm.yml")

    gated = " ".join(apm("install", "--no-policy").split())
    assert "hooks skipped" in gated, gated
    if gate_off == "deny":
        assert "hooks skipped (denied)" in gated, gated
        assert "apm approve" not in gated, gated
        assert _exec_status(project) == "denied"
    else:
        assert "not approved in executables.allow" in gated, gated
        assert _exec_status(project) == "gated_pending_approval"

    assert _hook_residue(project) == []
    if target == "claude":
        assert _claude_commands(project) == [_USER_COMMAND]

    audit = apm("audit", "--ci", "--no-policy")
    assert "Drift detected" not in audit, audit

    if target in _MERGE_HOOK_TARGETS:
        # A denied hook still registered in a shared config (e.g. by an older
        # CLI) fails the audit.
        for path, content in deployed_configs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        leftover = apm("audit", "--ci", "--no-policy", expect=1)
        assert "Drift detected" in leftover, leftover


@pytest.mark.parametrize("target", ["claude", "copilot", "cursor", "codex", "gemini", "kiro"])
def test_audit_and_update_honor_the_current_executables_decision(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A gated package audits green; ``apm update`` with no ref changes deploys
    an approval and retires a deny, which audits red until then (#3958)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    _hook_package(isolated.work_root / "hooky")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": [target],
        "dependencies": {"apm": ["../hooky"]},
        "executables": {},
    }
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str, expect: int = 0) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        return output

    apm("install", "--no-policy")
    assert _exec_status(project) == "gated_pending_approval"
    assert _hook_residue(project) == []
    apm("audit", "--ci", "--no-policy")

    apm("approve", "../hooky")
    approved = " ".join(apm("update", "--yes").split())
    assert "Reconciled executables without changing refs." in approved, approved
    assert _exec_status(project) == "deployed"
    assert _hook_residue(project)

    apm("deny", "../hooky")
    lingering = apm("audit", "--ci", "--no-policy", expect=1)
    assert "Drift detected" in lingering, lingering

    lock_bytes, residue = (project / "apm.lock.yaml").read_bytes(), _hook_residue(project)
    preview = " ".join(apm("update", "--dry-run").split())
    assert "Dry run: no changes applied" in preview, preview
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
    assert _hook_residue(project) == residue

    updated = " ".join(apm("update", "--yes").split())
    assert "already at their latest" not in updated, updated
    assert "hooks skipped (denied)" in updated, updated
    assert _exec_status(project) == "denied"
    assert _hook_residue(project) == []
    apm("audit", "--ci", "--no-policy")
    assert "already at their latest" in apm("update", "--yes")


@pytest.mark.parametrize("target", ["copilot", "claude", "cursor"])
def test_deny_names_each_retired_hook_file_and_never_reports_it_retained(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """After ``apm deny``, install names every hook file it deletes (#4173)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": "200"})
    _hook_package(isolated.work_root / "hooky")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": [target],
        "dependencies": {"apm": ["../hooky"]},
    }
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == 0, f"apm {' '.join(args)}\n{output}"
        assert output.isascii(), output
        status = [line for line in result.stdout.splitlines() if line.startswith("[")]
        assert len(status) == len(set(status)), output
        return output

    apm("install")
    apm("deny", "../hooky")
    before = {path.relative_to(project).as_posix() for path in _project_files(project)}

    output = apm("install", "--verbose")

    after = {path.relative_to(project).as_posix() for path in _project_files(project)}
    # apm-hooks.json is APM's ownership sidecar for merged configs, not a hook file.
    removed = sorted(path for path in before - after if not path.endswith("/apm-hooks.json"))
    assert removed, "the denied package's hook files must be deleted"
    assert _hook_residue(project) == []
    listed = [line[len("  - ") :] for line in output.splitlines() if line.startswith("  - ")]
    for path in removed:
        assert any(path == item or path.startswith(item) for item in listed), (
            f"{path} was deleted but not named\n{output}"
        )
    assert "Historical dependency claims retained" not in output, output
    assert _exec_status(project) == "denied"


@pytest.mark.parametrize("gate_off", ["deny", "revoke"])
def test_frozen_fails_when_a_gated_hook_retires_but_the_lock_still_claims_it(
    tmp_path: Path, apm_binary_path: Path, gate_off: str
) -> None:
    """Frozen refuses a gated hook before any write, as audit --ci does (#4043, RA-024)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    _hook_package(isolated.work_root / "hooky")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": ["copilot"],
        "dependencies": {"apm": ["../hooky"]},
    }
    if gate_off == "revoke":
        manifest["executables"] = {"allow": {"../hooky": {"hooks": True}}}
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    lock_path = project / "apm.lock.yaml"

    def apm(*args: str, expect: int = 0) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        return output

    def claimed() -> set[str]:
        lock = LockFile.read(lock_path)
        assert lock is not None
        (dependency,) = lock.dependencies.values()
        return set(dependency.deployed_files)

    apm("install", "--no-policy")
    hook_paths = set(_hook_residue(project))
    assert hook_paths, "the hook must deploy before it is gated"
    assert hook_paths <= claimed()

    if gate_off == "deny":
        apm("deny", "../hooky")
        source = "../hooky is denied locally"
    else:
        dump_yaml({**manifest, "executables": {}}, project / "apm.yml")
        source = "../hooky is no longer approved locally"
    lock_bytes = lock_path.read_bytes()

    # Read-only modes report the retirement without applying it.
    preview = " ".join(apm("install", "--dry-run", "--no-policy").split())
    assert "Executables that would be retired" in preview, preview
    assert f"- {source}" in preview, preview
    assert set(_hook_residue(project)) == hook_paths
    apm("audit", "--ci", "--no-policy", expect=1)

    # RA-024: frozen refuses the stale decision before any write, naming the
    # package and 'apm install --no-frozen' (plain install is frozen again
    # under CI, #5549); a second run fails the same way.
    for _attempt in range(2):
        frozen = " ".join(apm("install", "--frozen", "--no-policy", expect=1).split())
        assert "[x] --frozen: apm.lock.yaml records an executables decision" in frozen, frozen
        assert "../hooky: recorded " in frozen, frozen
        assert (
            "Run 'apm install --no-frozen' to record the executables decisions the gate "
            "makes now (keeping --root DIR or --global if specified), then commit "
            "apm.lock.yaml." in frozen
        ), frozen
        assert set(_hook_residue(project)) == hook_paths
        assert lock_path.read_bytes() == lock_bytes
        apm("audit", "--ci", "--no-policy", expect=1)

    apm("install", "--no-policy")
    assert not hook_paths & claimed()
    assert _exec_status(project) == ("denied" if gate_off == "deny" else "gated_pending_approval")
    apm("install", "--frozen", "--no-policy")
    apm("audit", "--ci", "--no-policy")


_ENTRY_REMEDY = (
    "Remove or restore the entry edited in .claude/settings.json yourself; keep the file. "
    "Then run 'apm install' to restore a removed entry."
)
_LOCAL_EDIT_ADVICE = ("local edit", "export-patch", "Move the edited files aside")
_RESYNC = "Run 'apm install' to re-sync deployed files with the lockfile."
_RETIRED_CAUSE = "APM-owned hook entries retired by an executables decision"


def _approved_hook_consumer(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> tuple[Path, object]:
    """A consumer whose approved hook package is deployed; returns (project, apm)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    _hook_package(isolated.work_root / "hooky")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": [target],
        "dependencies": {"apm": ["../hooky"]},
        "executables": {},
    }
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str, expect: int = 0) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        return output

    apm("install", "--no-policy")
    apm("approve", "../hooky")
    apm("update", "--yes")
    assert _exec_status(project) == "deployed"
    assert _hook_residue(project)
    return project, apm


@pytest.mark.parametrize("target", ["claude", "copilot", "cursor", "codex", "gemini", "kiro"])
def test_deny_residue_is_not_a_local_edit_and_its_remedy_converges(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """What a deny retires audits red without local-edit advice; 'apm install' fixes it."""
    project, apm = _approved_hook_consumer(tmp_path, apm_binary_path, target)

    apm("deny", "../hooky")
    lingering = apm("audit", "--ci", "--no-policy", expect=1)

    assert "Drift detected" in lingering, lingering
    for advice in _LOCAL_EDIT_ADVICE:
        assert advice not in lingering, lingering
    assert _RESYNC in lingering, lingering
    if target == "claude":
        assert f".claude/settings.json ({_RETIRED_CAUSE})" in lingering, lingering

    apm("install", "--no-policy")
    assert _hook_residue(project) == []
    converged = apm("audit", "--ci", "--no-policy")
    assert "Drift detected" not in converged, converged

    def snapshot() -> dict[str, bytes]:
        files = [*_project_files(project), project / "apm.yml", project / "apm.lock.yaml"]
        return {path.relative_to(project).as_posix(): path.read_bytes() for path in files}

    settled = snapshot()
    apm("install", "--no-policy")
    assert snapshot() == settled


def test_user_edit_to_an_apm_hook_entry_stays_a_local_edit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With no gate change, a user-edited APM hook entry is still reported as a local edit."""
    project, apm = _approved_hook_consumer(tmp_path, apm_binary_path, "claude")
    settings = project / ".claude" / "settings.json"
    edited = settings.read_text(encoding="utf-8").replace(_SCRIPT, "user-guard.sh")
    assert edited != settings.read_text(encoding="utf-8")
    settings.write_text(edited, encoding="utf-8")

    audit = apm("audit", "--ci", "--no-policy", expect=1)

    assert "Drift detected" in audit, audit
    # R191c (R126 rebind): a merged hook config gets the entry-level remedy, once.
    assert audit.count(_ENTRY_REMEDY) == 1, audit
    for advice in _LOCAL_EDIT_ADVICE:
        assert advice not in audit, audit
    assert _RETIRED_CAUSE not in audit, audit
    assert settings.read_text(encoding="utf-8") == edited


_INLINE = "echo hooky-inline-guard"


def _receiptless_consumer(
    tmp_path: Path, apm_binary_path: Path, *, inline: bool, target: str = "copilot"
) -> tuple[IsolatedApmEnvironment, Path, object]:
    """An approved hook deployed before APM wrote deployment receipts."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": "300"})
    package = isolated.work_root / "hooky"
    _hook_package(package)
    marker = isolated.work_root / "hook-ran"
    if inline:
        guard = package / ".apm" / "hooks" / "guard.json"
        guard.write_text(
            guard.read_text(encoding="ascii").replace(f"bash ./scripts/{_SCRIPT}", _INLINE),
            encoding="ascii",
        )
        (package / ".apm" / "hooks" / "scripts" / _SCRIPT).unlink()
    else:
        script = f'#!/bin/bash\ntouch "{marker.as_posix()}"\n'
        (package / ".apm" / "hooks" / "scripts" / _SCRIPT).write_text(script, encoding="ascii")
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": [target],
        "dependencies": {"apm": ["../hooky"]},
        "executables": {"allow": {"../hooky": {"hooks": True}}},
    }
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str, expect: int = 0) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        assert output.isascii(), output
        return " ".join(output.split())

    apm("install", "--no-policy")
    for receipts in isolated.config_root.glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    shutil.rmtree(project / ".apm-local", ignore_errors=True)
    return isolated, project, apm


def _live_hook_files(project: Path, inline: bool) -> list[str]:
    needle = _INLINE if inline else _SCRIPT
    return sorted(
        path.relative_to(project).as_posix()
        for path in _project_files(project)
        if ".git" not in path.relative_to(project).parts
        and (path.name == needle or needle in path.read_text(encoding="utf-8"))
    )


def _outside_project(isolated: IsolatedApmEnvironment, project: Path) -> dict[str, bytes]:
    skipped = (project, isolated.temp_root, isolated.cache_root, isolated.config_root)
    return {
        path.as_posix(): path.read_bytes()
        for path in isolated.root.rglob("*")
        if path.is_file() and not any(path.is_relative_to(root) for root in skipped)
    }


@pytest.mark.parametrize("withdraw", ["install", "uninstall"])
@pytest.mark.parametrize("inline", [False, True], ids=["script", "inline"])
@pytest.mark.parametrize("target", ["copilot", "kiro"])
def test_a_denied_hook_from_a_receiptless_tree_is_removed(
    tmp_path: Path, apm_binary_path: Path, target: str, inline: bool, withdraw: str
) -> None:
    """A deny retires a hook APM deployed before it wrote receipts; the lock proves it."""
    isolated, project, apm = _receiptless_consumer(
        tmp_path, apm_binary_path, inline=inline, target=target
    )
    deployed = _live_hook_files(project, inline)
    assert deployed, "positive control: the hook must be live before the deny"
    assert _exec_status(project) == "deployed"
    outside = _outside_project(isolated, project)

    apm("deny", "../hooky")
    if withdraw == "install":
        output = apm("install", "--no-policy")
    else:
        output = apm("uninstall", "../hooky")

    assert _live_hook_files(project, inline) == [], output
    assert "Dropped lock claim" not in output, output
    assert not (isolated.work_root / "hook-ran").exists()
    assert _outside_project(isolated, project) == outside
    assert not list(isolated.temp_root.glob("apm_drift_*"))
    if withdraw == "install":
        assert _exec_status(project) == "denied"
        settled = {path: path.read_bytes() for path in _project_files(project)}
        assert "Dropped lock claim" not in apm("install", "--no-policy")
        assert {path: path.read_bytes() for path in _project_files(project)} == settled
        assert "Drift detected" not in apm("audit", "--ci", "--no-policy")


def test_an_edited_hook_from_a_receiptless_tree_is_kept(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _isolated, project, apm = _receiptless_consumer(tmp_path, apm_binary_path, inline=False)
    (copy,) = [path for path in _project_files(project) if path.name == _SCRIPT]
    edited = copy.read_text(encoding="utf-8") + "echo user-edit\n"
    copy.write_text(edited, encoding="utf-8")
    rel = copy.relative_to(project).as_posix()

    apm("deny", "../hooky")
    output = apm("install", "--no-policy")

    assert copy.read_text(encoding="utf-8") == edited
    assert rel in output, output
    assert "edited" in output.lower(), output
    assert "Dropped lock claim" not in output, output


def test_a_receiptless_deny_still_audits_red_until_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Cleanup evidence never relaxes the audit: a pending deny is drift (#3958)."""
    _isolated, project, apm = _receiptless_consumer(tmp_path, apm_binary_path, inline=False)
    user_hook = project / ".github" / "hooks" / "mine.json"
    user_hook.write_text(
        json.dumps(
            {"version": 1, "hooks": {"preToolUse": [{"type": "command", "bash": _USER_COMMAND}]}}
        )
        + "\n",
        encoding="ascii",
    )
    user_bytes = user_hook.read_bytes()

    apm("deny", "../hooky")
    lingering = apm("audit", "--ci", "--no-policy", expect=1)
    assert "Drift detected" in lingering, lingering
    assert _live_hook_files(project, inline=False)

    apm("install", "--no-policy")
    assert _live_hook_files(project, inline=False) == []
    assert user_hook.read_bytes() == user_bytes


def _apm_at(apm_binary_path: Path, project: Path, env: dict[str, str]):
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str, expect: int = 0) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == expect, f"apm {' '.join(args)}\n{output}"
        assert output.isascii(), output
        return " ".join(output.split())

    return apm


def _git_clone(project: Path, clone: Path) -> None:
    """Commit the project and clone it: only committed files travel."""
    ignore = project / ".gitignore"
    kept = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    ignore.write_text(kept + "\napm_modules/\n.apm-local/\n", encoding="utf-8")
    git = ("git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=m")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "c")):
        subprocess.run([*git, "-C", str(project), *args], check=True, env=env)
    subprocess.run([*git, "clone", "-q", str(project), str(clone)], check=True, env=env)


def _relocated_consumer(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    inline: bool,
    how: str,
    target: str = "copilot",
    edit: bool = False,
) -> tuple[IsolatedApmEnvironment, Path, object, list[str]]:
    """An approved hook deployed, then the project renamed or cloned into a fresh home.

    ``moved`` keeps the home, whose receipts name the old project path.
    ``cloned`` carries only the committed files to a new home with no receipts.
    """
    isolated, project, apm = _receiptless_consumer(
        tmp_path, apm_binary_path, inline=inline, target=target
    )
    apm("install", "--no-policy")  # writes the receipts again, for this path
    # Kiro records no deployment receipt for an inline hook (no script file); every
    # other shape here has one, so the move below really strands a receipt.
    receipted = not (target == "kiro" and inline)
    assert bool(list(isolated.config_root.glob("deployment-receipts*/*"))) == receipted
    deployed = _live_hook_files(project, inline)
    assert deployed, "positive control: the hook must be live before the move"
    assert _exec_status(project) == "deployed"
    if edit:
        copy = project / _edited_hook_file(deployed)
        text = copy.read_text(encoding="utf-8")
        if copy.suffix == ".json":
            text = text.replace(_SCRIPT, f"{_SCRIPT} ")
        copy.write_text(text if copy.suffix == ".json" else text + "# user-edit\n", "utf-8")
    if how == "moved":
        moved = project.with_name("consumer-moved")
        project.rename(moved)
        project = moved
    else:
        fresh = IsolatedApmEnvironment.create(tmp_path / "clone", base_env=dict(os.environ))
        shutil.copytree(isolated.work_root / "hooky", fresh.work_root / "hooky")
        _git_clone(project, fresh.work_root / "consumer")
        isolated, project = fresh, fresh.work_root / "consumer"
        assert not list(isolated.config_root.glob("deployment-receipts*/*"))
    assert _live_hook_files(project, inline) == deployed, "the hook travels with the project"
    env = isolated.subprocess_env(overrides={"COLUMNS": "300"})
    return isolated, project, _apm_at(apm_binary_path, project, env), deployed


def _edited_hook_file(deployed: list[str]) -> str:
    """The deployed file a user edits: the script copy, else the hook document naming it."""
    scripts = [rel for rel in deployed if not rel.endswith(".json")]
    return (scripts or deployed)[0]


_RELOCATIONS = ["moved", "cloned"]
_RELOCATED_TARGETS = ["copilot", "kiro"]


@pytest.mark.parametrize("inline", [False, True], ids=["script", "inline"])
@pytest.mark.parametrize("how", _RELOCATIONS)
@pytest.mark.parametrize("target", _RELOCATED_TARGETS)
def test_a_denied_hook_in_a_moved_or_cloned_project_is_removed(
    tmp_path: Path, apm_binary_path: Path, target: str, how: str, inline: bool
) -> None:
    """No receipt names the project's new path; the lock and the render prove the hook."""
    isolated, project, apm, _deployed = _relocated_consumer(
        tmp_path, apm_binary_path, inline=inline, how=how, target=target
    )

    apm("deny", "../hooky")
    output = apm("install", "--no-policy")

    assert _live_hook_files(project, inline) == [], output
    assert "Dropped lock claim" not in output, output
    assert "APM did not write it" not in output, output
    assert not (isolated.work_root / "hook-ran").exists()
    assert _exec_status(project) == "denied"


@pytest.mark.parametrize("how", _RELOCATIONS)
@pytest.mark.parametrize("target", _RELOCATED_TARGETS)
def test_an_edited_hook_in_a_moved_or_cloned_project_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path, target: str, how: str
) -> None:
    _isolated, project, apm, deployed = _relocated_consumer(
        tmp_path, apm_binary_path, inline=False, how=how, target=target, edit=True
    )
    rel = _edited_hook_file(deployed)
    edited = (project / rel).read_bytes()

    apm("deny", "../hooky")
    output = apm("install", "--no-policy")

    assert (project / rel).read_bytes() == edited
    assert f"Kept {rel}: edited since APM deployed it" in output, output
    assert "Dropped lock claim" not in output, output


@pytest.mark.parametrize("how", _RELOCATIONS)
@pytest.mark.parametrize("target", _RELOCATED_TARGETS)
def test_a_users_own_file_at_a_withheld_hook_path_in_a_moved_or_cloned_project_is_kept(
    tmp_path: Path, apm_binary_path: Path, target: str, how: str
) -> None:
    _isolated, project, apm, deployed = _relocated_consumer(
        tmp_path, apm_binary_path, inline=True, how=how, target=target
    )
    (rel,) = [rel for rel in deployed if rel.endswith(".json")]
    apm("deny", "../hooky")
    apm("install", "--no-policy")
    assert not (project / rel).exists()
    mine = b'{"version": 1, "hooks": {"preToolUse": [{"type": "command", "bash": "echo mine"}]}}\n'
    (project / rel).parent.mkdir(parents=True, exist_ok=True)
    (project / rel).write_bytes(mine)

    output = apm("install", "--no-policy")

    assert (project / rel).read_bytes() == mine
    assert (
        f"Kept {rel}: APM has no record of who wrote this file (it may be yours), and any "
        f"hook in it still runs. If you do not want it to run, delete {rel}."
    ) in output, output
    assert "Dropped lock claim" not in output, output
