"""Installed-CLI contract: a ``replace:`` source installs under one declared name (#7450).

Two declared dependencies that ``replace:`` points at one local source would
install that source, and register its hooks, once per name. ``apm install``
refuses at resolution time instead, before anything is written, naming both
rules and the command that keeps one name; ``--dry-run`` refuses the same way,
and the printed command converges. A single declared name, and rules that
select different sources, install as before.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_executable_approval_replacement_lifecycle import (
    _REPLACEMENT_COMMAND,
    _SCHEMA,
    _claude_hook_commands,
    _hook_package,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.durable_tree import is_lifecycle_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I3", "P-INV-I5", "P-INV-I7"),
]

_POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/never']\n"
_REMEDY = re.compile(
    r"run '(apm uninstall [^']+)' to keep \S+ \(or '(apm uninstall [^']+)' to keep"
)


def _world(tmp_path: Path, apm_binary_path: Path, sources: dict[str, str], *, user: bool = False):
    """A manifest declaring each name, ``replace:``d to its local source; hooks allowed.

    At user scope the manifest is ``$APM_HOME/apm.yml`` and every command runs with -g.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    root = isolated.home / ".apm" if user else isolated.work_root / "consumer"
    root.mkdir(parents=True, exist_ok=True)
    for folder in dict.fromkeys(sources.values()):
        _hook_package(root.parent / folder, _REPLACEMENT_COMMAND)
    # User scope accepts only absolute local paths.
    paths = {f: str(root.parent / f) if user else f"../{f}" for f in sources.values()}
    dump_yaml(
        {
            "$schema": _SCHEMA,
            "name": "consumer",
            "version": "0.1.0",
            "targets": ["claude"],
            "dependencies": {"apm": [f"{name}#v1.0.0" for name in sources]},
            "replace": [
                {"for": {"git": f"https://github.com/{name}.git"}, "with": {"path": paths[path]}}
                for name, path in sources.items()
            ],
            "executables": {
                "allow": {paths[path]: {"hooks": True} for path in dict.fromkeys(sources.values())}
            },
        },
        root / "apm.yml",
    )
    policy = tmp_path / "policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    env = {**isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
    if user:
        env["CLAUDE_CONFIG_DIR"] = str(isolated.home / ".claude")
    cwd = isolated.work_root if user else root
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str):
        argv = (args[0], "-g", *args[1:]) if user and args[0] in _SCOPED else args
        result = runner.run(argv, cwd=cwd, env=env)
        return result, " ".join((result.stdout + result.stderr).split())

    if user:  # -g commands read the policy-source setting, not the variable
        selected, text = apm("config", "set", "policy-source", str(policy))
        assert selected.returncode == 0, text
    return isolated, root, apm


_SCOPED = frozenset({"install", "uninstall"})


def _hooks(isolated: IsolatedApmEnvironment, root: Path, *, user: bool) -> list[str]:
    return _claude_hook_commands(isolated.home if user else root)


def _state(isolated: IsolatedApmEnvironment, project: Path) -> dict[str, bytes]:
    roots = (project, isolated.home / ".claude", isolated.home / ".apm")
    return {
        str(path): path.read_bytes()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not is_lifecycle_lock(path)
    }


@pytest.mark.parametrize(
    ("user", "choice", "kept"),
    [
        (False, 1, "acme/hooky"),
        (False, 2, "acme/other"),
        (True, 1, "acme/hooky"),
    ],
    ids=["project-keep-first", "project-keep-second", "user-keep-first"],
)
def test_two_names_replaced_to_one_source_refuse_before_any_write(
    tmp_path: Path, apm_binary_path: Path, user: bool, choice: int, kept: str
) -> None:
    isolated, root, apm = _world(
        tmp_path,
        apm_binary_path,
        {"acme/hooky": "local-hooky", "acme/other": "local-hooky"},
        user=user,
    )
    if not user:
        status, text = apm("policy", "status", "--json")
        payload = json.loads(status.stdout[status.stdout.find("{") :])
        assert payload["enforcement"] == "block", text
    source = str(isolated.home / "local-hooky") if user else "../local-hooky"
    before = _state(isolated, root)

    for args in (("install",), ("install", "--dry-run")):
        refused, text = apm(*args)
        assert refused.returncode == 1, text
        assert text.isascii(), text
        assert f"replace: rules for acme/hooky and acme/other both select {source};" in text
        assert text.count(f"both select {source};") == 1, text  # I9: said once
        assert "does not apply to user-scope" not in text, text  # policy is on
        assert _state(isolated, root) == before, text  # I7: nothing written
    remedy = _REMEDY.search(text)
    assert remedy, text
    flag = "-g " if user else ""
    assert remedy.groups() == (f"apm uninstall {flag}acme/other", f"apm uninstall {flag}acme/hooky")

    # Either printed command, run verbatim, keeps one name; the hook registers once.
    step, text = apm(*shlex.split(remedy.group(choice))[1:])
    assert step.returncode == 0, text
    installed, text = apm("install")
    assert installed.returncode == 0, text
    assert _hooks(isolated, root, user=user) == [_REPLACEMENT_COMMAND], text
    assert kept in (root / "apm.yml").read_text(encoding="utf-8"), text
    converged = _state(isolated, root)
    again, text = apm("install")
    assert again.returncode == 0, text
    assert _state(isolated, root) == converged, text  # I2


@pytest.mark.parametrize(
    "sources",
    [
        {"acme/hooky": "local-hooky"},
        {"acme/hooky": "local-hooky", "acme/other": "local-other"},
    ],
    ids=["one-name", "two-sources"],
)
def test_names_that_select_different_sources_install_as_before(
    tmp_path: Path, apm_binary_path: Path, sources: dict[str, str]
) -> None:
    isolated, project, apm = _world(tmp_path, apm_binary_path, sources)
    installed, text = apm("install")
    assert installed.returncode == 0, text
    assert "both select" not in text, text
    assert _claude_hook_commands(project) == [_REPLACEMENT_COMMAND] * len(sources), text
    converged = _state(isolated, project)
    frozen, text = apm("install", "--frozen")
    assert frozen.returncode == 0, text
    audit, text = apm("audit", "--ci")
    assert audit.returncode == 0, text
    assert _state(isolated, project) == converged, text


def _renamed(node: object, old: str, new: str) -> object:
    if isinstance(node, str):
        return node.replace(old, new)
    if isinstance(node, list):
        return [_renamed(item, old, new) for item in node]
    if isinstance(node, dict):
        return {key: _renamed(value, old, new) for key, value in node.items()}
    return node


def test_a_v1_0_0_lock_with_both_rows_gets_one_answer_from_frozen_and_audit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A lockfile v1.0.0 wrote for both names (one row each, both rules locked): install
    --frozen and audit --ci both refuse with the same line, and its step converges (I3)."""
    isolated, project, apm = _world(tmp_path, apm_binary_path, {"acme/hooky": "local-hooky"})
    installed, text = apm("install")
    assert installed.returncode == 0, text
    manifest = load_yaml(project / "apm.yml")
    manifest["dependencies"]["apm"].append("acme/other#v1.0.0")
    other_rule = _renamed(manifest["replace"][0], "acme/hooky", "acme/other")
    manifest["replace"].append(other_rule)
    dump_yaml(manifest, project / "apm.yml")
    lock = load_yaml(project / "apm.lock.yaml")
    (row,) = lock["dependencies"]
    lock["dependencies"].append(_renamed(row, "acme/hooky", "acme/other"))
    lock["replacements"].append(_renamed(lock["replacements"][0], "acme/hooky", "acme/other"))
    lock["apm_version"] = "1.0.0"
    dump_yaml(lock, project / "apm.lock.yaml")
    before = _state(isolated, project)

    frozen, text = apm("install", "--frozen")
    assert frozen.returncode == 1, text
    assert _state(isolated, project) == before, text
    audit, audited = apm("audit", "--ci", "--format", "json")
    assert audit.returncode == 1, audited
    assert _state(isolated, project) == before, audited
    failed = [c for c in json.loads(audit.stdout)["checks"] if not c["passed"]]
    assert [c["name"] for c in failed] == ["replace-one-source"], failed
    (check,) = failed
    assert check["name"] == "replace-one-source", audited
    assert check["message"] in text, (check["message"], text)  # one answer, one remedy
    remedy = _REMEDY.search(check["message"])
    assert remedy and remedy.group(1) == "apm uninstall acme/other", text

    kept, text = apm(*shlex.split(remedy.group(1))[1:])
    assert kept.returncode == 0, text
    installed, text = apm("install")
    assert installed.returncode == 0, text
    assert _claude_hook_commands(project) == [_REPLACEMENT_COMMAND], text
    for args in (("install", "--frozen"), ("audit", "--ci")):
        passed, text = apm(*args)
        assert passed.returncode == 0, text
