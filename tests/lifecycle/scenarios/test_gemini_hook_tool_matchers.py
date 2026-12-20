"""A tool guard declared with Claude tool names runs on Gemini CLI's tools (#7270).

PROMISE: P-LAW-hooks.translatable_guard_kept -- a hook guard with a documented
native rendering runs on the target for exactly the documented tools: a
``PreToolUse`` guard on ``Bash`` is written for Gemini as a ``BeforeTool``
guard on ``run_shell_command``, each part of an alternation is translated, and
``*``, an empty matcher and a name outside Gemini CLI's mapping are written as
before. Every other target writes what it wrote before.
CELL: OP=install SRC=local PRIM=hook TARGET=gemini SCOPE=project

Every cell runs under an org policy with ``enforcement: block``, and the
``apm install`` that ``apm approve`` tells the user to run is run in every cell.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-hooks.translatable_guard_kept"),
]

_POLICY = (
    'name: org\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n"
    "      - gemini\n      - claude\n      - codex\n      - copilot\n"
    "      - kiro\n      - antigravity\n"
)
# Printed when the policy above would not be enforced.
_POLICY_NOT_APPLIED = ("no enforcement applied", "Org policy not applied")


def _guard_package(world: World, event: str, matcher: str) -> Path:
    """A local package whose only hook is one *event* guard on *matcher*."""
    factory = LocalPackageFactory(world.root / "gemini-matchers")
    package = factory.create("t-gemini-guard", version="1.0.0")
    hooks = package.root / ".apm" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    scripts = package.root / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    entry = {"matcher": matcher, "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
    declared = {"hooks": {event: [entry]}}
    (hooks / "guard.json").write_text(json.dumps(declared), encoding="ascii")
    return package.root


def _install(
    world: World, target: str, event: str, matcher: str
) -> tuple[list[CommandResult], Path]:
    """Declare *target*, then install, approve and reinstall the guard package under policy."""
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = [target]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    package = _guard_package(world, event, matcher)
    results = []
    for argv in (["install", str(package)], ["approve", str(package)], ["install"]):
        result = driver.run(world, argv)
        assert result.returncode == 0, result.stdout + result.stderr
        results.append(result)
    return results, package


def _matchers(path: Path) -> list[object]:
    """Every ``matcher`` value in the hook JSON at *path*, in file order."""
    found: list[object] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if "matcher" in node:
                found.append(node["matcher"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads(path.read_text("utf-8")))
    return found


@pytest.mark.parametrize(
    ("event", "matcher", "native_event", "expected"),
    [
        ("PreToolUse", "Bash", "BeforeTool", "run_shell_command"),
        ("PreToolUse", "Edit", "BeforeTool", "replace"),
        ("PreToolUse", "Read", "BeforeTool", "read_file"),
        ("PreToolUse", "Write", "BeforeTool", "write_file"),
        ("PreToolUse", "Glob", "BeforeTool", "glob"),
        ("PreToolUse", "Grep", "BeforeTool", "grep"),
        ("PreToolUse", "LS", "BeforeTool", "ls"),
        ("PostToolUse", "Edit|Write", "AfterTool", "replace|write_file"),
        ("PreToolUse", "Bash|mcp__x", "BeforeTool", "run_shell_command|mcp__x"),
        ("PreToolUse", "*", "BeforeTool", "*"),
        ("PreToolUse", "", "BeforeTool", None),
        ("PreToolUse", "mcp__x", "BeforeTool", "mcp__x"),
        ("PreToolUse", "run_shell_command", "BeforeTool", "run_shell_command"),
    ],
    ids=[
        "bash",
        "edit",
        "read",
        "write",
        "glob",
        "grep",
        "ls",
        "alternation",
        "alternation-unknown-part",
        "star",
        "empty",
        "unknown",
        "gemini-name",
    ],
)
def test_a_tool_guard_is_written_with_gemini_tool_names(
    lifecycle_world: World, event: str, matcher: str, native_event: str, expected: object
) -> None:
    results, _ = _install(lifecycle_world, "gemini", event, matcher)
    settings = lifecycle_world.project / ".gemini" / "settings.json"
    written = json.loads(settings.read_text("utf-8"))["hooks"]
    assert sorted(written) == [native_event], written
    assert [entry.get("matcher") for entry in written[native_event]] == [expected]
    output = "".join(result.stdout + result.stderr for result in results)
    assert not [text for text in _POLICY_NOT_APPLIED if text in output], output


def test_a_translated_guard_converges_and_uninstall_removes_it(lifecycle_world: World) -> None:
    _, package = _install(lifecycle_world, "gemini", "PreToolUse", "Bash|Edit")
    settings = lifecycle_world.project / ".gemini" / "settings.json"
    assert _matchers(settings) == ["run_shell_command|replace"]
    before = settings.read_bytes()
    again = driver.run(lifecycle_world, ["install"])
    assert again.returncode == 0, again.stdout + again.stderr
    assert settings.read_bytes() == before
    removed = driver.run(lifecycle_world, ["uninstall", str(package)])
    assert removed.returncode == 0, removed.stdout + removed.stderr
    left = json.loads(settings.read_text("utf-8")).get("hooks", {}) if settings.exists() else {}
    assert "BeforeTool" not in left, left


@pytest.mark.parametrize(
    ("target", "hook_glob", "expected"),
    [
        ("claude", ".claude/settings.json", ["Bash"]),
        ("codex", ".codex/hooks.json", ["Bash"]),
        ("kiro", ".kiro/hooks/*.json", ["Bash"]),
        ("copilot", ".github/hooks/*.json", ["bash|powershell"]),
        ("antigravity", ".agents/hooks.json", ["run_command"]),
    ],
    ids=["claude", "codex", "kiro", "copilot", "antigravity"],
)
def test_other_targets_write_the_matcher_they_wrote_before(
    lifecycle_world: World, target: str, hook_glob: str, expected: list[str]
) -> None:
    _install(lifecycle_world, target, "PreToolUse", "Bash")
    files = sorted(lifecycle_world.project.glob(hook_glob))
    assert files, hook_glob
    assert [matcher for path in files for matcher in _matchers(path)] == expected


def test_an_unattributed_translated_entry_of_a_denied_package_is_named(
    lifecycle_world: World,
) -> None:
    """After ``apm deny``, a put-back ``run_shell_command`` entry is still the denied hook's."""
    world = lifecycle_world
    _, package = _install(world, "gemini", "PreToolUse", "Bash")
    settings = world.project / ".gemini" / "settings.json"
    deployed = json.loads(settings.read_text("utf-8"))
    assert _matchers(settings) == ["run_shell_command"]
    for argv in (["deny", str(package)], ["install"]):
        result = driver.run(world, argv)
        assert result.returncode == 0, result.stdout + result.stderr
    retired = json.loads(settings.read_text("utf-8")) if settings.exists() else {}
    assert not (retired.get("hooks") or {}).get("BeforeTool"), retired
    (world.project / ".gemini" / "apm-hooks.json").unlink(missing_ok=True)
    put_back = json.dumps(deployed, indent=2).encode("ascii")
    settings.write_bytes(put_back)

    install = driver.run(world, ["install"])
    text = " ".join(f"{install.stdout} {install.stderr}".split())
    assert install.returncode == 0, text
    assert "Kept hook entry .gemini/settings.json: BeforeTool" in text, text
    assert settings.read_bytes() == put_back

    audit = driver.run(world, ["audit", "--ci"])
    audit_text = " ".join(f"{audit.stdout} {audit.stderr}".split())
    assert audit.returncode == 1, audit_text
    assert "hook-approval-pins" in audit_text, audit_text
    assert ".gemini/settings.json: BeforeTool: hook entry of" in audit_text, audit_text

    # Every command the two outputs tell the user to run runs, and names the deny.
    hints = sorted(set(re.findall(r"Run '(apm [^']+)'", f"{text} {audit_text}")))
    assert hints, f"{text} {audit_text}"
    for hint in hints:
        ran = driver.run(world, shlex.split(hint)[1:])
        ran_text = " ".join(f"{ran.stdout} {ran.stderr}".split())
        assert ran.returncode == 0, f"{hint}: {ran_text}"
        assert "denied" in ran_text.lower(), f"{hint}: {ran_text}"
    assert settings.read_bytes() == put_back
