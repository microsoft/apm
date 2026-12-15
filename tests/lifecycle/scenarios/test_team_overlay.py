"""The personal harness overlay through the real CLI (team adoption S4, Refs #5955).

The team decides WHAT (apm.yml and apm.lock.yaml) and may name its harnesses
in apm.yml ``targets:``. Each developer adds WHERE ELSE: their own harness, as
a personal overlay that never edits a shared file. Personal outputs are
tracked only in local receipts, kept out of git by one APM-managed block in
.git/info/exclude, and cleaned on their own. Every cell fails on main for one
known reason and turns green when the overlay lands.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_BLOCK_START = "# >>> apm personal harness"
_BLOCK_END = "# <<< apm personal harness"


def _known(reason: str, match: str) -> pytest.MarkDecorator:
    return KnownFailure("#5955", reason, match, kind="deferred-design").mark()


def _team_project(world: TeamWorld, *, declared: tuple[str, ...] = ("claude",)) -> Dev:
    """Ana (Claude Code) sets up the shared project and pushes it with its lockfile.

    *declared* is apm.yml ``targets:``; ``()`` declares the empty team set.
    """
    ana = world.dev("ana", harness="claude")
    targets = f"targets: [{', '.join(declared)}]\n"
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{targets}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-2:],
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def _exclude_block(dev: Dev) -> list[str] | None:
    """The lines inside the APM-managed block of .git/info/exclude, or None."""
    common = dev.git("rev-parse", "--git-common-dir").stdout.strip()
    exclude = (dev.project / common / "info" / "exclude").resolve()
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.is_file() else []
    starts = [i for i, line in enumerate(lines) if line.startswith(_BLOCK_START)]
    if not starts:
        return None
    end = next(i for i in range(starts[0], len(lines)) if lines[i].startswith(_BLOCK_END))
    return [line for line in lines[starts[0] + 1 : end] if line.strip()]


def test_a_personal_harness_gets_the_team_skill_and_names_its_source(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.no_personal_files(bob, ["cursor"], args=args)
    oracles.no_foreign_harness_writes(
        before, bob.snapshot(), own=["cursor"], team=["claude"], args=args
    )
    oracles.selection_names_source(result, ["claude", "cursor"], args=args)
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1 and "cursor yours" in selection[0], (selection, args)


@_known(
    "an empty declared team set is refused as an empty targets list",
    r"'targets:' in apm\.yml is empty",
)
def test_two_personal_harnesses_both_deploy_beside_an_empty_team_set(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world, declared=())
    bob = world.dev("bob", harness=("cursor", "codex"))
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, f"install exited {result.returncode}: {args}"
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    for harness in ("cursor", "codex"):
        oracles.harness_receives(bob, harness, ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor", "codex"], args=args)
    oracles.selection_names_source(result, ["cursor", "codex"], args=args)


def test_a_target_flag_outside_the_team_set_deploys_personally(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, f"install --target cursor exited {result.returncode}: {args}"
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], args=args)


def test_personal_outputs_are_kept_out_of_git_by_one_managed_block(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    block = _exclude_block(bob)
    assert block is not None, f"no apm personal harness block in .git/info/exclude: {args}"
    for line in block:
        # Exact anchored file paths, never folders or globs.
        assert line.startswith("/") and not line.endswith("/"), (line, args)
        assert not any(char in line for char in "*?["), (line, args)
        assert (bob.project / line[1:]).is_file(), (line, args)
    assert bob.status() == [], args


def test_a_personal_output_never_overwrites_a_tracked_file(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    tracked = ".agents/skills/review/SKILL.md"
    ana.write(tracked, "# The team's own copy\n")
    ana.commit_push("team keeps its own skill copy")
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    output = f"{result.stdout}\n{result.stderr}"
    assert tracked in output and "[!]" in output, f"no skipped-tracked line: {args}"
    assert (bob.project / tracked).read_text(encoding="utf-8") == "# The team's own copy\n"
    assert bob.status() == [], args


def test_removing_a_personal_harness_cleans_only_its_files(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    install = bob.apm("install")
    assert install.returncode == 0, _args(bob, install)
    # Precondition: the overlay deployed, so the removal below has something to retire.
    oracles.harness_receives(bob, "cursor", ["review"], args=_args(bob, install))
    team_before = {
        path: digest
        for path, digest in bob.snapshot().items()
        if not path.startswith((".agents/", ".cursor/"))
    }
    lock_before = world.lock_bytes(bob)

    result = bob.apm("targets", "remove", "cursor", "--local")

    args = _args(bob, result)
    assert result.returncode == 0, f"targets remove cursor --local exited {result.returncode}"
    after = bob.snapshot()
    assert not [path for path in after if path.startswith((".agents/", ".cursor/"))], args
    assert {p: d for p, d in after.items() if p in team_before} == team_before, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert _exclude_block(bob) is None, args
    oracles.no_cross_dev_deletes(bob, args=args)


def test_a_tracked_shared_config_withholds_only_that_output(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write(".cursor/mcp.json", '{"mcpServers": {}}\n')
    ana.write(".cursor/hooks.json", '{"version": 1, "hooks": {}}\n')
    ana.commit_push("team shares Cursor config files")
    bob = world.dev("bob", harness="cursor")
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    output = f"{result.stdout}\n{result.stderr}"
    for path in (".cursor/mcp.json", ".cursor/hooks.json"):
        assert f"git tracks {path}" in output, (path, args)
        assert bob.snapshot()[path] == before[path], (path, args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args


def test_promoting_a_personal_harness_retires_its_receipt_and_exclude_lines(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    assert _exclude_block(bob), _args(bob, first)

    add = bob.apm("targets", "add", "cursor")
    result = bob.apm("install")

    args = (_args(bob, add), _args(bob, result))
    assert add.returncode == 0 and result.returncode == 0, args
    receipt = bob.project / ".git" / "apm" / "personal-receipt.json"
    files = json.loads(receipt.read_text(encoding="utf-8"))["files"] if receipt.is_file() else {}
    assert not [p for p, e in files.items() if e["harness"] == "cursor"], (files, args)
    assert not _exclude_block(bob), args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)


def test_a_harness_installed_later_is_named_once_and_never_picked_up(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    quiet = bob.apm("install")
    assert "Found " not in quiet.stdout, _args(bob, quiet)  # control: nothing new
    (bob.home / ".codex").mkdir()

    later = bob.apm("install")
    again = bob.apm("install")

    args = (_args(bob, later), _args(bob, again))
    hints = [line for line in later.stdout.splitlines() if "Found codex" in line]
    assert len(hints) == 1 and "apm targets add codex --local" in hints[0], args
    assert "Found codex" not in again.stdout, args
    assert not (bob.project / ".codex").exists(), args


def test_a_personal_claude_merges_hooks_into_its_own_local_settings_file(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/gate/apm.yml", "name: gate\nversion: 1.0.0\n")
    hook = {
        "hooks": {
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo gate"}]}]
        }
    }
    ana.write("packages/gate/.apm/hooks/gate.json", json.dumps(hook, indent=2) + "\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/gate\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.write(".claude/settings.json", '{"permissions": {}}\n')
    ana.commit_push("team setup, sharing its Claude settings")
    bob = world.dev("bob", harness="claude")
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    after = bob.snapshot()
    assert after[".claude/settings.json"] == before[".claude/settings.json"], args
    local = json.loads((bob.project / ".claude/settings.local.json").read_text(encoding="utf-8"))
    assert "PreToolUse" in local.get("hooks", {}), (local, args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args


def test_a_personal_claude_never_doubles_a_team_cursor_hook(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="cursor")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/gate/apm.yml", "name: gate\nversion: 1.0.0\n")
    hook = {
        "hooks": {
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo gate"}]}]
        }
    }
    ana.write("packages/gate/.apm/hooks/gate.json", json.dumps(hook, indent=2) + "\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [cursor]\n"
        "dependencies:\n  apm:\n    - path: ./packages/gate\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Not writing your claude hooks: the team's cursor also runs" in result.stdout, args
    assert not (bob.project / ".claude/settings.local.json").exists(), args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args


def test_removing_a_personal_claude_takes_out_only_apm_hook_entries(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/gate/apm.yml", "name: gate\nversion: 1.0.0\n")
    hook = {
        "hooks": {
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo gate"}]}]
        }
    }
    ana.write("packages/gate/.apm/hooks/gate.json", json.dumps(hook, indent=2) + "\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/gate\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    assert bob.apm("install").returncode == 0
    local = bob.project / ".claude/settings.local.json"
    data = json.loads(local.read_text(encoding="utf-8"))
    data["permissions"] = {"allow": ["Bash(ls)"]}  # the user's own setting
    local.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    result = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, result)
    assert result.returncode == 0, args
    after = json.loads(local.read_text(encoding="utf-8"))
    assert after.get("permissions") == {"allow": ["Bash(ls)"]}, (after, args)
    assert "PreToolUse" not in after.get("hooks", {}), (after, args)
    assert bob.status() == [], args


def test_removing_a_personal_claude_keeps_and_names_a_hook_entry_the_user_edited(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/gate/apm.yml", "name: gate\nversion: 1.0.0\n")
    hook = {
        "hooks": {
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo gate"}]}]
        }
    }
    ana.write("packages/gate/.apm/hooks/gate.json", json.dumps(hook, indent=2) + "\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/gate\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    assert bob.apm("install").returncode == 0
    local = bob.project / ".claude/settings.local.json"
    local.write_text(
        local.read_text(encoding="utf-8").replace("echo gate", "echo gate --mine"),
        encoding="utf-8",
    )

    result = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "echo gate --mine" in local.read_text(encoding="utf-8"), args
    output = f"{result.stdout}\n{result.stderr}"
    assert "[!]" in output and "PreToolUse hook entries" in output, args


def test_a_personal_claude_gets_mcp_servers_in_its_local_scope_only(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  mcp:\n"
        "    - name: echo-srv\n      registry: false\n      transport: stdio\n"
        "      command: echo\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    user_json = bob.home / "claude" / ".claude.json"
    user_json.parent.mkdir(parents=True, exist_ok=True)
    user_json.write_text('{"numStartups": 7}\n', encoding="utf-8")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    data = json.loads(user_json.read_text(encoding="utf-8"))
    project_key = str(bob.project.resolve())
    assert "echo-srv" in data["projects"][project_key]["mcpServers"], (data, args)
    assert data["numStartups"] == 7, args
    assert not (bob.project / ".mcp.json").exists(), args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args
