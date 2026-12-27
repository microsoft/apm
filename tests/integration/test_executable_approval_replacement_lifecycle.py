"""Installed-CLI contract: ``apm approve`` unlocks a replaced dependency (#3710).

The executable gate keys consent by the source a ``replace:`` rule selects, so
an upstream grant never unlocks the replacement. The remediation install
prints -- ``apm approve <original>`` -- must write that selected-source key so
the next ``apm install`` deploys the replacement's hooks, for a local path and
for a fork. ``apm deny <original>`` then re-gates the replacement.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_evidence import expect_output_violation
from tests.utils.local_git_repository import LocalGitRepositoryFactory

_TWO_NAMES_ONE_SOURCE = (
    "replace: two names, one source prints the block per name; not planned (#7450, D23)"
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
]

_UPSTREAM = "https://github.com/acme/hooky.git"
_FORK = "https://github.com/my-org/hooky-fork.git"
_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)
_UPSTREAM_COMMAND = "echo upstream-hook"
_REPLACEMENT_COMMAND = "echo replacement-hook"


def _hook_package(root: Path, command: str) -> None:
    (root / ".apm" / "hooks").mkdir(parents=True)
    dump_yaml({"name": "hooky", "version": "1.0.0"}, root / "apm.yml")
    document = {
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
        }
    }
    (root / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps(document, indent=2) + "\n", encoding="ascii"
    )


def _claude_hook_commands(project: Path) -> list[str]:
    settings = project / ".claude" / "settings.json"
    if not settings.is_file():
        return []
    data = json.loads(settings.read_text(encoding="utf-8"))
    return [
        handler.get("command", "")
        for group in data.get("hooks", {}).get("PreToolUse", [])
        for handler in group.get("hooks", [])
    ]


def _exec_status(project: Path) -> str | None:
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is not None
    (dependency,) = lock.dependencies.values()
    return dependency.exec_status


@pytest.mark.parametrize(
    ("kind", "expected_grant"),
    [("local", "../local-hooky"), ("fork", "my-org/hooky-fork#patched")],
    ids=["local-path", "fork"],
)
def test_approve_original_name_unlocks_replacement_hooks(
    tmp_path: Path,
    apm_binary_path: Path,
    kind: str,
    expected_grant: str,
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    upstream_source = isolated.package_root / "hooky"
    _hook_package(upstream_source, _UPSTREAM_COMMAND)
    upstream = repositories.create("hooky", source_tree=upstream_source)
    repositories.tag(upstream, "v1.0.0", repositories.commit(upstream, message="v1"))
    rewrites = [(upstream, _UPSTREAM)]

    project = isolated.work_root / "consumer"
    project.mkdir()
    if kind == "local":
        _hook_package(isolated.work_root / "local-hooky", _REPLACEMENT_COMMAND)
        with_source: dict[str, str] = {"path": "../local-hooky"}
    else:
        fork_source = isolated.package_root / "hooky-fork"
        _hook_package(fork_source, _REPLACEMENT_COMMAND)
        fork = repositories.create("hooky-fork", source_tree=fork_source)
        repositories.tag(fork, "patched", repositories.commit(fork, message="fork"))
        rewrites.append((fork, _FORK))
        with_source = {"git": _FORK, "ref": "patched"}
    env = repositories.url_rewrite_subprocess_env_many(rewrites)

    dump_yaml(
        {
            "$schema": _SCHEMA,
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["acme/hooky#v1.0.0"]},
            # An upstream grant must not unlock the selected source.
            "executables": {"allow": {"acme/hooky": {"hooks": True}}},
            "replace": [{"for": {"git": _UPSTREAM}, "with": with_source}],
        },
        project / "apm.yml",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> str:
        result = runner.run(args, cwd=project, env=env)
        output = result.stdout + result.stderr
        assert result.returncode == 0, f"apm {' '.join(args)}\n{output}"
        return output

    gated = apm("install", "--no-policy")
    assert "hooks skipped" in gated, gated
    assert "apm approve acme/hooky" in " ".join(gated.split())
    assert _claude_hook_commands(project) == []
    assert _exec_status(project) == "gated_pending_approval"

    apm("approve", "acme/hooky")
    allow = load_yaml(project / "apm.yml")["executables"]["allow"]
    # The selected source is pinned per hook file under its version-blind key.
    selected = expected_grant.split("#", 1)[0]
    assert allow["acme/hooky"] == {"hooks": True}
    assert set(allow) == {"acme/hooky", selected}
    [(item, pin)] = allow[selected]["hooks"].items()
    assert item == ".apm/hooks/guard.json" and pin.startswith("sha256:") and len(pin) == 71
    explained = apm("policy", "explain", "acme/hooky")
    assert "verdict: allowed" in explained, explained

    approved = apm("install", "--no-policy")
    assert "hooks skipped" not in approved, approved
    assert _claude_hook_commands(project) == [_REPLACEMENT_COMMAND]
    assert _exec_status(project) == "deployed"
    assert "hooky" not in apm("approve", "--pending")

    # Deny by the declared name re-gates the replacement and also blocks the
    # upstream, so removing the replace: rule cannot revive an old grant.
    apm("deny", "acme/hooky")
    executables = load_yaml(project / "apm.yml")["executables"]
    assert set(executables["deny"]) == {expected_grant, "acme/hooky"}
    assert executables.get("allow", {}) == {}

    denied = apm("install", "--no-policy")
    assert "hooks skipped" in denied, denied
    assert _exec_status(project) == "denied"


def _replaced_world(tmp_path: Path) -> tuple[IsolatedApmEnvironment, Path, dict[str, str]]:
    """A consumer whose declared ``acme/hooky`` a ``replace:`` rule points at ../local-hooky."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    _hook_package(isolated.work_root / "local-hooky", _REPLACEMENT_COMMAND)
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "$schema": _SCHEMA,
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["acme/hooky#v1.0.0"]},
            "replace": [{"for": {"git": _UPSTREAM}, "with": {"path": "../local-hooky"}}],
        },
        project / "apm.yml",
    )
    return isolated, project, isolated.subprocess_env()


_ORIGINAL, _SELECTED = "acme/hooky", "../local-hooky"


# A user-store grant alone leaves the gate off (it opens through a project
# executables block, a user deny or org policy), so the grant-only controls run
# against the project store.
@pytest.mark.parametrize(
    ("store", "allowed", "denied", "deploys"),
    [
        ("project", _SELECTED, _ORIGINAL, False),
        ("user", _SELECTED, _ORIGINAL, False),
        ("project", _SELECTED, f"{_ORIGINAL}#v1.0.0", False),
        ("user", _SELECTED, f"{_ORIGINAL}#v1.0.0", False),
        ("project", _ORIGINAL, _SELECTED, False),
        ("user", _ORIGINAL, _SELECTED, False),
        ("project", _SELECTED, None, True),
        ("project", _ORIGINAL, None, False),
    ],
    ids=[
        "deny-declared-project",
        "deny-declared-user",
        "deny-declared-versioned-project",
        "deny-declared-versioned-user",
        "deny-selected-project",
        "deny-selected-user",
        "allow-selected",
        "allow-declared",
    ],
)
def test_a_deny_for_the_declared_name_holds_when_replace_redirects_it(
    tmp_path: Path,
    apm_binary_path: Path,
    store: str,
    allowed: str,
    denied: str | None,
    deploys: bool,
) -> None:
    """Grants stay keyed by the selected source; a deny for either the selected source
    or the name apm.yml declares withholds the hooks, and every reader says so."""
    isolated, project, env = _replaced_world(tmp_path)
    executables: dict[str, dict] = {"allow": {allowed: {"hooks": True}}, "deny": {}}
    if denied is not None:
        executables["deny"][denied] = {"hooks": True}
    if store == "project":
        manifest = load_yaml(project / "apm.yml")
        manifest["executables"] = executables
        dump_yaml(manifest, project / "apm.yml")
    else:
        config = isolated.home / ".apm" / "config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"executables": executables}) + "\n", encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    installed = apm("install")
    out = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, out
    assert out.isascii(), out
    commands = _claude_hook_commands(project)
    hook_dir = project / ".claude" / "hooks"
    if deploys:
        assert commands == [_REPLACEMENT_COMMAND], out
        assert _exec_status(project) == "deployed"
        return
    assert commands == [], out
    assert not hook_dir.exists() or not any(hook_dir.rglob("*")), out
    assert "hooks skipped" in out, out
    if denied is None:
        assert _exec_status(project) == "gated_pending_approval", out
        return

    # Every reader agrees with the install: the hooks are denied, and by which entry.
    assert _exec_status(project) == "denied", out
    assert "denied" in out, out
    explained = apm("policy", "explain", _ORIGINAL)
    text = " ".join((explained.stdout + explained.stderr).split())
    assert explained.returncode == 0, text
    assert "verdict: allowed" not in text, text
    assert f"layer: {store}-deny" in text, text
    # The entry as written, version included.
    assert f"the executables.deny entry for {denied})" in text, text
    # The command names the installed package; approving it lifts every name's deny.
    lift = f"apm approve {'--user ' if store == 'user' else ''}{_ORIGINAL}"
    assert f"remove that entry, or run: {lift}" in text, text  # one shell line, no nesting
    pending = apm("approve", "--pending")
    assert "All packages with executables are approved" not in pending.stdout, pending.stdout
    frozen = apm("install", "--frozen")
    assert frozen.returncode == 0 and _claude_hook_commands(project) == [], frozen.stdout
    audit = apm("audit", "--ci")
    assert audit.returncode == 0, audit.stdout + audit.stderr

    # The printed way out, run verbatim, lifts that entry and the hooks deploy.
    lifted = apm(*shlex.split(lift)[1:])
    assert lifted.returncode == 0, lifted.stdout + lifted.stderr
    again = apm("install")
    assert again.returncode == 0, again.stdout + again.stderr
    assert _claude_hook_commands(project) == [_REPLACEMENT_COMMAND], again.stdout


@pytest.mark.parametrize("store", ["project", "user"])
def test_a_deny_for_one_declared_name_holds_for_a_source_two_names_share(
    tmp_path: Path, apm_binary_path: Path, store: str
) -> None:
    """Two declared names a replace: table points at one source are one package to
    trust: a deny for either holds for both, explain names it, and the printed
    approve lifts it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    _hook_package(isolated.work_root / "local-hooky", _REPLACEMENT_COMMAND)
    project = isolated.work_root / "consumer"
    project.mkdir()
    executables = {"allow": {_SELECTED: {"hooks": True}}, "deny": {"acme/other": {"hooks": True}}}
    manifest = {
        "$schema": _SCHEMA,
        "name": "consumer",
        "version": "0.1.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["acme/hooky#v1.0.0", "acme/other#v1.0.0"]},
        "replace": [
            {"for": {"git": _UPSTREAM}, "with": {"path": _SELECTED}},
            {"for": {"git": "https://github.com/acme/other.git"}, "with": {"path": _SELECTED}},
        ],
    }
    if store == "project":
        manifest["executables"] = executables
    else:
        config = isolated.home / ".apm" / "config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"executables": executables}) + "\n", encoding="ascii")
    dump_yaml(manifest, project / "apm.yml")
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    with expect_output_violation("I9", reason=_TWO_NAMES_ONE_SOURCE):
        installed = apm("install")
    out = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, out
    assert _claude_hook_commands(project) == [], out
    assert "acme/hooky: hooks skipped (denied)" in out, out
    explained = apm("policy", "explain", "acme/other")
    text = " ".join((explained.stdout + explained.stderr).split())
    assert explained.returncode == 0, text
    assert f"layer: {store}-deny" in text and "entry for acme/other" in text, text
    # The printed approve names the installed package; it lifts the deny on either name.
    lift = f"apm approve {'--user ' if store == 'user' else ''}{_ORIGINAL}"
    assert f"remove that entry, or run: {lift}" in text, text
    lifted = apm(*shlex.split(lift)[1:])
    assert lifted.returncode == 0, lifted.stdout + lifted.stderr
    with expect_output_violation("I9", reason=_TWO_NAMES_ONE_SOURCE):
        again = apm("install")
    assert again.returncode == 0, again.stdout + again.stderr
    # Which hooks run, not how often: the duplicate registration is #7450.
    assert set(_claude_hook_commands(project)) == {_REPLACEMENT_COMMAND}, again.stdout


@pytest.mark.parametrize("store", ["project", "user"])
def test_a_deny_under_an_unused_replace_name_is_lifted_by_the_printed_command(
    tmp_path: Path, apm_binary_path: Path, store: str
) -> None:
    """A replace: rule no dependency uses still names the source it selects, so its deny
    holds; explain cites that entry but prints the approve for the installed package,
    which converges when run verbatim."""
    isolated, project, env = _replaced_world(tmp_path)
    manifest = load_yaml(project / "apm.yml")
    unused = {"for": {"git": "https://github.com/acme/two.git"}, "with": {"path": _SELECTED}}
    manifest["replace"].append(unused)
    executables = {"allow": {_SELECTED: {"hooks": True}}, "deny": {"acme/two": {"hooks": True}}}
    if store == "project":
        manifest["executables"] = executables
    else:
        config = isolated.home / ".apm" / "config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"executables": executables}) + "\n", encoding="ascii")
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    installed = apm("install")
    out = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, out
    assert _claude_hook_commands(project) == [], out
    explained = apm("policy", "explain", _ORIGINAL)
    text = " ".join((explained.stdout + explained.stderr).split())
    assert explained.returncode == 0, text
    assert "the executables.deny entry for acme/two)" in text, text
    lift = f"apm approve {'--user ' if store == 'user' else ''}{_ORIGINAL}"
    assert f"remove that entry, or run: {lift}" in text, text
    lifted = apm(*shlex.split(lift)[1:])
    assert lifted.returncode == 0, lifted.stdout + lifted.stderr
    again = apm("install")
    assert again.returncode == 0, again.stdout + again.stderr
    assert _claude_hook_commands(project) == [_REPLACEMENT_COMMAND], again.stdout
    rerun = apm("install")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert _claude_hook_commands(project) == [_REPLACEMENT_COMMAND], rerun.stdout


def test_the_pin_hint_names_a_replacement_whose_original_name_holds_a_deny_it_lifts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Thread 5045313940: ``replace:`` points acme/hooky at ../local-hooky, apm.yml's
    executables.deny names acme/hooky for mcp, and ../local-hooky holds a content-blind
    hooks grant. Approving ../local-hooky clears that deny, so install's 'Pin:' names
    it; run as printed it exits 0 and a rerun changes no byte. Red on 1d8b4aba: the
    hint leaves it out."""
    isolated, project, env = _replaced_world(tmp_path)
    replacement = isolated.work_root / "local-hooky" / "apm.yml"
    data = load_yaml(replacement)
    server = {"name": "hooky-srv", "registry": False, "transport": "stdio", "command": "echo"}
    data["dependencies"] = {"mcp": [server]}
    dump_yaml(data, replacement)
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {
        "allow": {_SELECTED: {"hooks": True}},
        "deny": {_ORIGINAL: {"mcp": True}},
    }
    dump_yaml(manifest, project / "apm.yml")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    installed = apm("install")

    out = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, out
    pins = re.findall(r"Pin: (apm approve \S+)", out)
    assert [shlex.split(pin)[2:] for pin in pins] == [[_SELECTED]], out
    first = apm(*shlex.split(pins[0])[1:])
    assert first.returncode == 0, first.stdout + first.stderr
    pinned = (project / "apm.yml").read_bytes()
    again = apm(*shlex.split(pins[0])[1:])
    assert again.returncode == 0, again.stdout + again.stderr
    assert (project / "apm.yml").read_bytes() == pinned


def test_two_names_sharing_one_source_get_one_pin_under_a_blocking_dependency_policy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Threads 5054966304 and 5054966356: two declared names a replace: table points at
    one source are one package to approve, as `apm approve` treats them. Under a
    blocking dependency deny list, install and audit --ci never crash: install's
    'Pin:' names the source once, the printed command runs as printed (exit 0), and the
    rerun converges. Red on fa0d6bc3: the two rows read as ambiguous, and the policy
    check reads that marker as a package (AttributeError)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    _hook_package(isolated.work_root / "local-hooky", _REPLACEMENT_COMMAND)
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "$schema": _SCHEMA,
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["acme/hooky#v1.0.0", "acme/other#v1.0.0"]},
            "replace": [
                {"for": {"git": _UPSTREAM}, "with": {"path": _SELECTED}},
                {"for": {"git": "https://github.com/acme/other.git"}, "with": {"path": _SELECTED}},
            ],
            "executables": {"allow": {_SELECTED: {"hooks": True}}},
        },
        project / "apm.yml",
    )
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        'name: org\nversion: "1.0"\nenforcement: block\n'
        "dependencies:\n  deny:\n    - contoso/forbidden\n",
        encoding="ascii",
    )
    env = {**isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    with expect_output_violation("I9", reason=_TWO_NAMES_ONE_SOURCE):
        first = apm("install")
    assert first.returncode == 0, first.stdout + first.stderr
    with expect_output_violation("I9", reason=_TWO_NAMES_ONE_SOURCE):
        installed = apm("install")  # the hint judges what is installed
    out = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0 and "Traceback" not in out, out
    pins = re.findall(r"Pin: (apm approve \S+)", out)
    assert [shlex.split(pin)[2:] for pin in pins] == [[_SELECTED]], out
    audited = apm("audit", "--ci")
    said = " ".join((audited.stdout + audited.stderr).split())
    assert "Traceback" not in said and "AttributeError" not in said, said
    assert audited.returncode in (0, 1), said

    pinned = apm(*shlex.split(pins[0])[1:])
    assert pinned.returncode == 0, pinned.stdout + pinned.stderr
    with expect_output_violation("I9", reason=_TWO_NAMES_ONE_SOURCE):
        again = apm("install")
    text = " ".join((again.stdout + again.stderr).split())
    assert again.returncode == 0 and "Pin: apm approve" not in text, text
    assert set(_claude_hook_commands(project)) == {_REPLACEMENT_COMMAND}, text


def test_the_parked_summary_names_no_trust_command_a_user_deny_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot 5054966385: ../local-hooky ships a hook and an MCP server; the hook parks,
    and a --user executables.deny covers its MCP type, which a plain approve never
    clears. The parked summary names no 'Trust one:' approve for it, only why; every
    approve that summary prints runs as printed (exit 0). Red on fa0d6bc3: it prints
    'Trust one: apm approve ../local-hooky', which exits 1."""
    isolated, project, env = _replaced_world(tmp_path)
    replacement = isolated.work_root / "local-hooky" / "apm.yml"
    data = load_yaml(replacement)
    server = {"name": "hooky-srv", "registry": False, "transport": "stdio", "command": "echo"}
    data["dependencies"] = {"mcp": [server]}
    dump_yaml(data, replacement)
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, project / "apm.yml")
    config = isolated.home / ".apm" / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    denied = {"executables": {"deny": {_SELECTED: {"mcp": True}}}}
    config.write_text(json.dumps(denied) + "\n", encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        return runner.run(args, cwd=project, env=env)

    installed = apm("install")

    out = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, out
    assert "parked pending approval" in out, out
    assert "Trust one:" not in out, out
    assert "your --user executables.deny denies it" in out, out
    # The parked summary's own steps (the per-package skip line is not this summary's).
    summary = out.split("parked pending approval", 1)[1]
    for command in sorted(set(re.findall(r"(apm approve (?:--user )?[^\s'\"`|]+)", summary))):
        ran = apm(*shlex.split(command)[1:])
        assert ran.returncode == 0, (command, ran.stdout + ran.stderr)
