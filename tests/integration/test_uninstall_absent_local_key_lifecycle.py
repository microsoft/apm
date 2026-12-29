"""APMLifecycle: ``apm uninstall`` of an absent ``_local/`` key says it is not installed (#7534).

PROMISE: uninstall of a local key that neither apm.yml nor the lockfile records says
the package is not installed in the scope it ran in, exits 1, suggests no action and
changes nothing (I7, I8). While a local bundle is deployed (project scope), its name
or key is never called not installed: the line says hooks are what track it and prints
``apm uninstall <name>`` only for a bundle with hooks (source: issue #7534,
commands/uninstall/engine.py, commands/uninstall/local_bundle.py).
CELL: OP=uninstall SRC=local SCOPE=project|user LOCK=present(one local dep)
SELECT=_local/<absent key> | bare name matching nothing | installed key POLICY=enforcing(block)
CELL: OP=uninstall SRC=local-bundle(path) SCOPE=project HOOKS=none|present
SELECT=kit | _local/kit-1.0.0, then the printed step
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-INV-I8"),
]

_ABSENT = "_local/ghost-pkg-1.0.0"
_SKILL = "---\nname: s0\ndescription: d\n---\nBody\n"
_POLICY = (
    "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
    "dependencies:\n  deny: ['blocked-org/**']\n"
)


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_absent_local_key_is_not_installed_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    policy = isolated.work_root / "org-policy.yml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(_POLICY, encoding="utf-8")
    env = isolated.subprocess_env(overrides={"APM_POLICY_SOURCE": str(policy)})
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    user = scope == "user"
    home = isolated.home
    root = home / ".apm" if user else isolated.work_root / "project"
    cwd = home if user else root
    flags = ("-g",) if user else ()

    def apm(*args: str, expect: int = 0) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        assert result.returncode == expect, _evidence(result)
        return result

    if user:  # user scope reads its own policy source, not APM_POLICY_SOURCE
        apm("config", "set", "policy-source", str(policy))
    package = isolated.work_root / "local-pkg"
    (package / ".apm" / "skills" / "s0").mkdir(parents=True)
    (package / "apm.yml").write_text("name: local-pkg\nversion: 1.0.0\n", encoding="utf-8")
    (package / ".apm" / "skills" / "s0" / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    root.mkdir(parents=True, exist_ok=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - path: {package.as_posix()}\n",
        encoding="utf-8",
    )
    if not user:
        (root / ".claude").mkdir()
    apm("install", *flags)
    roots = {"home": home} if user else {"home": home, "project": root}
    before = ArtifactSnapshotSet.capture(roots)

    # WHEN: a local key that neither apm.yml nor the lockfile records.
    absent = apm("uninstall", *flags, _ABSENT, expect=1)

    # THEN: one line says it is not installed in this scope; no remedy, no write.
    where = "in the user scope" if user else "in this project"
    said = " ".join((absent.stdout + absent.stderr).split())
    assert said == f"[x] {_ABSENT} is not installed {where}.", _evidence(absent)
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))

    # Control: a bare name that matches nothing keeps its message.
    bare = apm("uninstall", *flags, "ghost-pkg", expect=1)
    assert (
        "ghost-pkg is not installed: no apm.yml dependency or local bundle has that name."
        in bare.stdout + bare.stderr
    ), _evidence(bare)
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))

    # Control: a lock row whose declaration was removed keeps main's mapping guidance.
    manifest = root / "apm.yml"
    declared = manifest.read_text(encoding="utf-8")
    manifest.write_text("name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8")
    undeclared = ArtifactSnapshotSet.capture(roots)
    lock_only = apm("uninstall", *flags, "_local/local-pkg", expect=1)
    assert "_local/local-pkg could not be mapped to one declared local dependency." in " ".join(
        (lock_only.stdout + lock_only.stderr).split()
    ), _evidence(lock_only)
    assert "is not installed" not in lock_only.stdout + lock_only.stderr, _evidence(lock_only)
    assert_snapshot_set_unchanged(undeclared, ArtifactSnapshotSet.capture(roots))
    manifest.write_text(declared, encoding="utf-8")

    # Control: the installed key still uninstalls.
    removed = apm("uninstall", *flags, "_local/local-pkg")
    assert "local-pkg" in removed.stdout, _evidence(removed)
    deployed = home if user else root
    assert not (deployed / ".claude" / "skills" / "s0" / "SKILL.md").exists(), _evidence(removed)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_declared_local_alias_without_a_lockfile_keeps_the_mapping_message(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Control: a ``_local/`` alias a declared dependency answers to, with no lockfile to
    map it, keeps main's mapping guidance byte for byte and changes nothing (#7534)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    policy = isolated.work_root / "org-policy.yml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(_POLICY, encoding="utf-8")
    env = isolated.subprocess_env(overrides={"APM_POLICY_SOURCE": str(policy)})
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    user = scope == "user"
    home = isolated.home
    root = home / ".apm" if user else isolated.work_root / "project"
    cwd = home if user else root
    root.mkdir(parents=True, exist_ok=True)
    if user:
        configured = runner.run(("config", "set", "policy-source", str(policy)), cwd=cwd, env=env)
        assert configured.returncode == 0, _evidence(configured)
    (root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ../packages/local-pkg\n",
        encoding="utf-8",
    )
    roots = {"home": home} if user else {"home": home, "project": root}
    before = ArtifactSnapshotSet.capture(roots)

    result = runner.run(
        ("uninstall", *(("-g",) if user else ()), "_local/local-pkg"), cwd=cwd, env=env
    )

    assert result.returncode == 1, _evidence(result)
    assert result.stdout.isascii() and result.stderr.isascii(), _evidence(result)
    said = " ".join((result.stdout + result.stderr).split())
    assert (
        "_local/local-pkg could not be mapped to one declared local dependency. "
        f"Run '{'apm install -g' if user else 'apm install'}' to regenerate apm.lock.yaml, "
        "or use one exact path from apm.yml."
    ) in said, _evidence(result)
    assert "is not installed" not in said, _evidence(result)
    after = ArtifactSnapshotSet.capture(roots)
    for name in roots:
        diff = before.snapshot(name).diff(after.snapshot(name))
        # The command's own lifecycle lock is the only state it may leave behind; the
        # daily update-check stamp is not state (CI skips it with APM_E2E_TESTS).
        lifecycle = {".apm-local", ".apm-local/.apm-lifecycle.lock", ".apm/.apm-lifecycle.lock"}
        lifecycle |= {".cache", ".cache/apm", ".cache/apm/last_version_check"}
        assert diff.added <= lifecycle, (name, diff, _evidence(result))
        assert not diff.removed and not diff.changed, (name, diff, _evidence(result))


_SCOPED_MANIFESTS = {
    # A list written as one value: the manifest read refuses it, as on main.
    "malformed": "name: c\nversion: 1.0.0\ndependencies:\n  apm: ../pkg\n",
    # Shorthand under default_host: the key is a declared remote dependency.
    "default-host": "name: c\nversion: 1.0.0\ndefault_host: gitlab.com\n"
    "dependencies:\n  apm:\n    - _local/pkg\n",
    # A newer 1.x contract: an unknown field leaves the local entry selectable.
    "newer-contract": "$schema: https://microsoft.github.io/apm/specs/schemas/"
    "manifest-1.1.0.schema.json\nname: c\nversion: 1.0.0\n"
    "dependencies:\n  apm:\n    - path: ../pkg\n      future_field: 1\n",
}


@pytest.mark.parametrize("shape", sorted(_SCOPED_MANIFESTS))
def test_a_key_the_manifest_scopes_answer_to_is_never_called_absent(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """Control (#7534 review): with no lockfile, ``_local/pkg`` is judged inside the
    manifest's read checks, host and contract scopes, as the normal path judges it: a
    malformed manifest keeps its read error, and a key a scoped declaration answers to
    is never reported as not installed."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    policy = isolated.work_root / "org-policy.yml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(_POLICY, encoding="utf-8")
    env = isolated.subprocess_env(overrides={"APM_POLICY_SOURCE": str(policy)})
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "project"
    project.mkdir()
    (project / "apm.yml").write_text(_SCOPED_MANIFESTS[shape], encoding="utf-8")

    result = runner.run(("uninstall", "_local/pkg"), cwd=project, env=env)

    said = " ".join((result.stdout + result.stderr).split())
    assert result.stdout.isascii() and result.stderr.isascii(), _evidence(result)
    assert "is not installed" not in said, _evidence(result)
    if shape == "malformed":
        # Pinned (QL 10:50): main's read error alone, no progress line before it.
        assert result.returncode == 1, _evidence(result)
        expected = (
            f"[x] Failed to read apm.yml: {project.resolve() / 'apm.yml'}: 'dependencies.apm' on line 4 "
            "must be a list, but it is a single value, so nothing in it would install. "
            """Write it as a list: 'apm: ["../pkg"]', then retry."""
        )
        # Compared without whitespace: the terminal may wrap the long path anywhere.
        assert "".join(said.split()) == "".join(expected.split()), _evidence(result)


def test_a_local_spelled_path_on_disk_is_not_an_absent_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (#7534 review): ``_local/demo`` that exists on disk is a path, not a lock
    key: it keeps main's path handling and is never reported as not installed."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    policy = isolated.work_root / "org-policy.yml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(_POLICY, encoding="utf-8")
    env = isolated.subprocess_env(overrides={"APM_POLICY_SOURCE": str(policy)})
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "project"
    (project / "_local" / "demo").mkdir(parents=True)
    (project / "apm.yml").write_text("name: c\nversion: 1.0.0\n", encoding="utf-8")

    result = runner.run(("uninstall", "_local/demo"), cwd=project, env=env)

    said = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, _evidence(result)
    assert "is not installed in this project" not in said, _evidence(result)


_TRACKED = (
    "Bundles installed from a path are tracked only by their hooks; their other files are "
    "listed under local_deployed_files in apm.lock.yaml and stay until removed by hand."
)


def _pack_bundle(world, tmp_path: Path, name: str, hooks: bool) -> tuple[Path, str]:
    """Pack bundle *name* 1.0.0 (a skill, plus a hook when *hooks*); its path and key."""
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key
    from tests.integration._marketplace_pack_kit import write

    producer = world.isolated.work_root / name
    write(
        producer / "apm.yml",
        f"name: {name}\nversion: 1.0.0\ndescription: k\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(producer / ".apm" / "skills" / "s0" / "SKILL.md", _SKILL)
    if hooks:
        hook = {"type": "command", "command": "./scripts/x.sh"}
        config = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}
        write(producer / ".apm" / "hooks" / "hooks.json", json.dumps(config))
        write(producer / ".apm" / "hooks" / "scripts" / "x.sh", f"#!/bin/sh\necho {name}\n")
    (producer / ".claude").mkdir()
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / f"{name}-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def _hooked_bundle_world(
    tmp_path: Path, apm_binary_path: Path, hooks: bool, *, approve: bool = True, alias: str = ""
):
    """Pack bundle ``kit`` 1.0.0 (a skill, plus a hook when *hooks*) and install it
    from its path into a project that allows its hooks."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml
    from tests.integration._marketplace_pack_kit import MarketplacePackWorld

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _pack_bundle(world, tmp_path, "kit", hooks)
    consumer = world.consumer("consumer", targets=("claude",))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}} if approve else {}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(
        consumer, "install", str(bundle), "--no-policy", *((f"--as={alias}",) if alias else ())
    )
    return world, consumer


@pytest.mark.parametrize("hooks", [False, True], ids=["no-hooks", "hooks"])
def test_a_deployed_local_bundle_is_never_called_not_installed(
    tmp_path: Path, apm_binary_path: Path, hooks: bool
) -> None:
    """A bundle installed from a path is deployed, so neither its name nor its
    ``_local/`` key says "not installed" (#7534). Project scope only (user scope: #7830).

    Without hooks both forms say what tracks the bundle, exit 1 and change nothing.
    With hooks the key form prints ``apm uninstall kit``; that step, run as printed,
    removes the hooks and leaves the skill.
    """
    world, consumer = _hooked_bundle_world(tmp_path, apm_binary_path, hooks)
    skill = consumer / ".claude" / "skills" / "s0" / "SKILL.md"
    hook_script = consumer / ".claude" / "hooks" / "kit" / "hooks" / "scripts" / "x.sh"
    assert skill.is_file() and hook_script.is_file() is hooks
    roots = {"project": consumer}
    forms = ("_local/kit-1.0.0",) if hooks else ("kit", "_local/kit-1.0.0")
    for form in forms:
        before = ArtifactSnapshotSet.capture(roots)
        result = world.apm(consumer, "uninstall", form, expect=1)
        said = " ".join((result.stdout + result.stderr).split())
        assert result.stdout.isascii() and result.stderr.isascii(), _evidence(result)
        assert "not installed" not in said, _evidence(result)
        assert f"{form} is not an APM dependency" in said, _evidence(result)
        assert _TRACKED in said, _evidence(result)
        assert ("Run 'apm uninstall kit'" in said) is hooks, _evidence(result)
        assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))
    if hooks:
        step = world.apm(consumer, "uninstall", "kit")
        assert "Removed hooks from local bundle 'kit'" in step.stdout, _evidence(step)
        assert not hook_script.exists() and skill.is_file(), _evidence(step)


@pytest.mark.parametrize(
    ("case", "package", "step"),
    [
        ("lost-lockfile", "_local/kit-1.0.0", "Run 'apm uninstall kit'"),
        ("unapproved-hooks", "_local/kit-1.0.0", None),
        ("bare-suffix", "kit-1", None),
        ("option-alias", "_local/-g-1.0.0", "Run 'apm uninstall -- -g'"),
    ],
)
def test_the_bundle_line_prints_only_a_step_that_removes_that_bundles_hooks(
    tmp_path: Path, apm_binary_path: Path, case: str, package: str, step: str | None
) -> None:
    """#7534 review: a bundle whose hooks are deployed is present even when
    apm.lock.yaml is lost; a recorded bundle with no hooks deployed, or a bare name
    that only starts with a bundle's name, gets no step; an option-shaped bundle name
    is never printed as a command option (#7944: ``--`` ends the options, and the step,
    run as printed, removes that bundle's hooks). Every case exits 1 and changes
    nothing."""
    world, consumer = _hooked_bundle_world(
        tmp_path,
        apm_binary_path,
        True,
        approve=case != "unapproved-hooks",
        alias="-g" if case == "option-alias" else "",
    )
    if case == "lost-lockfile":
        (consumer / "apm.lock.yaml").unlink()
    before = ArtifactSnapshotSet.capture({"project": consumer})

    result = world.apm(consumer, "uninstall", package, expect=1)

    said = " ".join((result.stdout + result.stderr).split())
    assert result.stdout.isascii() and result.stderr.isascii(), _evidence(result)
    assert "not installed" not in said, _evidence(result)
    assert f"{package} is not an APM dependency" in said, _evidence(result)
    if step is None:
        assert "Run 'apm uninstall" not in said, _evidence(result)
    else:
        assert step in said, _evidence(result)
    assert "apm uninstall -g'" not in said, _evidence(result)
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture({"project": consumer}))
    if case == "option-alias":
        done = world.apm(consumer, "uninstall", "--", "-g")
        assert "Removed hooks from local bundle '-g'" in done.stdout, _evidence(done)
        assert not (consumer / ".claude" / "hooks" / "-g").exists(), _evidence(done)


def test_the_printed_step_never_selects_a_same_named_bundle_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7944: bundle kit has hooks, and the folder ./kit holds another bundle (okit),
    installed as 'other'. A bare 'apm uninstall kit' would select that folder as a
    path, so the line for ``_local/kit-1.0.0`` says to move it aside first. Doing what
    it says removes kit's hooks only: other's hooks and record, the user's own hook
    and key, and the folder stay byte for byte. (The step without a same-named folder
    is pinned by test_a_deployed_local_bundle_is_never_called_not_installed.)"""
    import re
    import shutil

    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world, consumer = _hooked_bundle_world(tmp_path, apm_binary_path, True)
    okit, key = _pack_bundle(world, tmp_path, "okit", True)
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"]["allow"][key] = {"hooks": True}
    dump_yaml(manifest, consumer / "apm.yml")
    shutil.copytree(okit, consumer / "kit")
    world.apm(consumer, "install", "./kit", "--as=other", "--no-policy")
    settings = consumer / ".claude" / "settings.json"
    config = json.loads(settings.read_text(encoding="utf-8"))
    mine = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]}
    config["hooks"]["PreToolUse"].append(mine)
    config["userKey"] = "kept"
    settings.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    kit_hooks, other_hooks = (consumer / ".claude" / "hooks" / n for n in ("kit", "other"))
    assert kit_hooks.is_dir() and other_hooks.is_dir()
    record = consumer / "apm_modules" / ".local-bundle-pending.json"

    def other_state() -> tuple:
        bundles = json.loads(record.read_text(encoding="utf-8"))["bundles"]
        files = {
            p.relative_to(consumer).as_posix(): p.read_bytes()
            for p in other_hooks.rglob("*")
            if p.is_file()
        }
        hooks = json.loads(settings.read_text(encoding="utf-8"))
        merged = [e for e in hooks["hooks"]["PreToolUse"] if "other" in json.dumps(e)]
        return bundles.get("other"), files, merged

    folder = {
        p.relative_to(consumer).as_posix(): p.read_bytes()
        for p in (consumer / "kit").rglob("*")
        if p.is_file()
    }
    before_other = other_state()
    assert all(before_other), before_other  # other's record, hook files and merged entry
    before = ArtifactSnapshotSet.capture({"project": consumer})

    result = world.apm(consumer, "uninstall", "_local/kit-1.0.0", expect=1)

    said = " ".join((result.stdout + result.stderr).split())
    assert "Rename or move ./kit, then run 'apm uninstall kit'" in said, _evidence(result)
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture({"project": consumer}))
    moved = tmp_path / "moved-kit"
    shutil.move(str(consumer / "kit"), str(moved))
    step = re.search(r"then run '(apm uninstall [^']+)'", said).group(1)
    done = world.apm(consumer, *step.split()[1:])
    assert "Removed hooks from local bundle 'kit'" in done.stdout, _evidence(done)
    assert not kit_hooks.exists(), _evidence(done)
    assert other_state() == before_other, _evidence(done)
    kept = json.loads(settings.read_text(encoding="utf-8"))
    assert kept["userKey"] == "kept" and mine in kept["hooks"]["PreToolUse"], _evidence(done)
    assert {
        p.relative_to(moved).as_posix(): p.read_bytes() for p in moved.rglob("*") if p.is_file()
    } == {rel.removeprefix("kit/"): data for rel, data in folder.items()}, _evidence(done)
