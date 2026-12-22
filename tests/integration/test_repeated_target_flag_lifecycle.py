"""A repeated ``--target`` flag means what the comma form means (#7405).

PROMISE: P-INV-I8 -- ``-t X -t Y`` is ``-t X,Y`` on every command that takes
``--target``: the same files, apm.yml, lockfile and output, and ``all`` mixed
with another target is refused the same way (source: #7405 scope record; the
install help "Use commas or repeat the flag").
CELL: OP={install,update,deps update,compile,lock,init,plugin init,pack}
      SRC=local PRIM={skill,instruction} SCOPE=project TGT=claude+codex
      FORM={repeated,comma} GATE={none, org policy allowing only claude}
OWNER: core/target_detection.merge_repeated_target_option (the one place a
       repeated flag becomes the comma form's value, through parse_target_field)

Each form runs in its own world built at the SAME path, so the two worlds are
compared byte for byte; only per-world identity and wall-clock durations are left
out (see ``_UNCOMPARED``, ``_NAMED_ONLY``, ``_DURATION``). Policy is on (no
``--no-policy``), and the policy cell proves the merge happens before policy judges
the target set.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I8"),
    pytest.mark.promise("P-INV-I5"),
]

_SKILL = "---\nname: kit\ndescription: Kit skill\n---\nVersion one.\n"
_SKILL_V2 = "---\nname: kit\ndescription: Kit skill\n---\nVersion two.\n"
_RULE = '---\napplyTo: "**/*.py"\ndescription: Style\n---\nPrefer small functions.\n'
# Per-world secrets and caches: random by design, never a target decision.
_UNCOMPARED = (
    "cache",
    "tmp",
    "network_guard",
    "home/.apm/verdicts",
    "home/.apm/verdict.key",
    "home/.cache/apm/last_version_check",
    # Empty process locks a command takes even when it then refuses.
    "home/.apm/.apm-lifecycle.lock",
    "home/.apm-local/.apm-lifecycle.lock",
)
# Per-world identity: a random installation id, and receipts that bind the run's
# mtimes and inodes. Their names (the receipt key) are compared, not their bytes.
_NAMED_ONLY = ("work/proj/.apm-local/installation", "home/.apm/deployment-receipts/")
# Wall-clock durations ("in 0.8s", "6ms") are the only bytes two runs may differ by.
_DURATION = re.compile(r"\b\d+(?:\.\d+)?\s?m?s\b")
# pack stamps packed_at with the current time; every other lock byte is compared.
_PACKED_AT = re.compile(rb"^(\s*packed_at:\s*).*$", re.MULTILINE)


def _shown(text: str) -> str:
    return _DURATION.sub("<t>", text)


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


class _World:
    """One project depending on one local package (a skill and an instruction)."""

    def __init__(
        self, root: Path, apm_binary_path: Path, *, manifest: bool = True, policy: str = ""
    ) -> None:
        self.root = root
        self.isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
        self.env = self.isolated.subprocess_env()
        if policy:
            source = self.isolated.work_root / "org-policy.yml"
            source.write_text(policy, encoding="utf-8")
            self.env["APM_POLICY_SOURCE"] = str(source)
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.project = self.isolated.work_root / "proj"
        self.project.mkdir()
        packages = LocalPackageFactory(self.isolated.package_root)
        package = packages.create("kit-pkg")
        self.skill = packages.add_skill(package, "kit", _SKILL)
        packages.add_instruction(package, "style", _RULE)
        if manifest:
            (self.project / "apm.yml").write_text(
                "name: proj\nversion: 1.0.0\ndependencies:\n"
                f"  apm:\n    - {package.root.as_posix()}\n",
                encoding="utf-8",
            )

    def apm(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.project, env=self.env)

    def ok(self, *args: str) -> CommandResult:
        result = self.apm(*args)
        assert result.returncode == 0, _evidence(result)
        return result

    def tree(self) -> dict[str, bytes]:
        files = {}
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root).as_posix()
            if path.is_file() and not rel.startswith(_UNCOMPARED):
                data = path.read_bytes()
                if rel.endswith("apm.lock.yaml"):
                    data = _PACKED_AT.sub(rb"\1<packed_at>", data)
                files[rel] = b"<named>" if rel.startswith(_NAMED_ONLY) else data
        return files


def _installed(world: _World) -> None:
    # One allowed target, so the setup also runs under the claude-only policy cell.
    world.ok("install", "-t", "claude")


def _installed_then_changed(world: _World) -> None:
    _installed(world)
    world.skill.write_text(_SKILL_V2, encoding="utf-8")


def _nothing(world: _World) -> None:
    return None


def _self_contained(world: _World) -> None:
    """pack refuses local-path dependencies: a package with its own primitive only."""
    (world.project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\nlicense: MIT\ntargets: [claude]\n", encoding="utf-8"
    )
    rules = world.project / ".apm" / "instructions"
    rules.mkdir(parents=True)
    (rules / "style.instructions.md").write_text(_RULE, encoding="utf-8")


# (command, setup, needs apm.yml, short flag): every command family that takes --target,
# the deprecated ``deps update`` and ``pack`` spellings included.
_FAMILIES: dict[str, tuple[tuple[str, ...], Callable[[_World], None], bool, str]] = {
    "install": (("install",), _nothing, True, "-t"),
    "update": (("update", "--yes"), _installed_then_changed, True, "-t"),
    "deps-update": (("deps", "update"), _installed_then_changed, True, "-t"),
    "compile": (("compile",), _installed, True, "-t"),
    "lock": (("lock",), _nothing, True, "-t"),
    "init": (("init", "--yes"), _nothing, False, "--target"),
    "plugin-init": (("plugin", "init", "--yes"), _nothing, False, "--target"),
    "pack": (("pack",), _self_contained, True, "-t"),
}


def _flags(family: str, *values: str) -> tuple[str, ...]:
    """*values* as repeated flags, alternating the short and long spelling."""
    short = _FAMILIES[family][3]
    return tuple(
        token
        for index, value in enumerate(values)
        for token in ((short if index % 2 == 0 else "--target"), value)
    )


def _run_form(
    root: Path,
    apm_binary_path: Path,
    family: str,
    targets: tuple[str, ...],
    *,
    policy: str = "",
) -> tuple[CommandResult, dict[str, bytes], dict[str, bytes]]:
    """Build the family's world at *root*, run it with *targets*; return the
    result and the world's bytes before and after."""
    command, setup, manifest, _short = _FAMILIES[family]
    if root.exists():
        shutil.rmtree(root)
    world = _World(root, apm_binary_path, manifest=manifest, policy=policy)
    setup(world)
    before = world.tree()
    result = world.apm(*command, *targets)
    return result, before, world.tree()


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_a_repeated_target_flag_writes_and_prints_what_the_comma_form_does(
    tmp_path: Path, apm_binary_path: Path, family: str
) -> None:
    root = tmp_path / "world"
    comma, _, comma_after = _run_form(root, apm_binary_path, family, _flags(family, "claude,codex"))
    assert comma.returncode == 0, _evidence(comma)
    repeated, _, repeated_after = _run_form(
        root, apm_binary_path, family, _flags(family, "claude", "codex")
    )

    assert repeated.returncode == comma.returncode == 0, _evidence(repeated)
    assert _shown(repeated.stdout) == _shown(comma.stdout), _evidence(repeated)
    assert _shown(repeated.stderr) == _shown(comma.stderr), _evidence(repeated)
    assert repeated_after == comma_after
    # Both targets took effect: the last flag did not win (#7405).
    project = root / "work" / "proj"
    if family in ("init", "plugin-init"):
        manifest = (project / "apm.yml").read_text(encoding="utf-8")
        assert "claude" in manifest and "codex" in manifest, manifest
    if family == "install":
        assert (project / ".claude/skills/kit/SKILL.md").is_file()
        assert (project / ".agents/skills/kit/SKILL.md").is_file()
    if family == "compile":
        assert (project / "CLAUDE.md").is_file() and (project / "AGENTS.md").is_file()
    if family in ("install", "update", "deps-update", "compile"):
        assert "Targets: claude, codex" in repeated.stdout, _evidence(repeated)


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_all_with_another_repeated_target_is_refused_like_the_comma_form(
    tmp_path: Path, apm_binary_path: Path, family: str
) -> None:
    root = tmp_path / "world"
    comma, comma_before, comma_after = _run_form(
        root, apm_binary_path, family, _flags(family, "all,claude")
    )
    repeated, repeated_before, repeated_after = _run_form(
        root, apm_binary_path, family, _flags(family, "all", "claude")
    )

    assert comma.returncode == 2, _evidence(comma)
    assert repeated.returncode == comma.returncode, _evidence(repeated)
    assert _shown(repeated.stdout) == _shown(comma.stdout), _evidence(repeated)
    assert _shown(repeated.stderr) == _shown(comma.stderr), _evidence(repeated)
    assert "all" in repeated.stderr, _evidence(repeated)
    # I7: a refused command writes nothing.
    assert comma_after == comma_before
    assert repeated_after == repeated_before


def test_a_repeated_deprecated_alias_warns_once(tmp_path: Path, apm_binary_path: Path) -> None:
    root = tmp_path / "world"
    comma, _, comma_after = _run_form(root, apm_binary_path, "install", ("-t", "vscode,claude"))
    repeated, _, repeated_after = _run_form(
        root, apm_binary_path, "install", ("-t", "vscode", "-t", "vscode", "-t", "claude")
    )

    assert comma.returncode == repeated.returncode == 0, _evidence(repeated)
    warnings = [line for line in repeated.stderr.splitlines() if "vscode" in line]
    assert len(warnings) == 1, _evidence(repeated)
    assert _shown(repeated.stderr) == _shown(comma.stderr), _evidence(repeated)
    assert _shown(repeated.stdout) == _shown(comma.stdout), _evidence(repeated)
    assert repeated_after == comma_after


_CLAUDE_ONLY = (
    'name: org\nversion: "1.0"\nenforcement: block\ncompilation:\n  target:\n    allow: [claude]\n'
)


# compile does not judge the org target policy (comma form included), so it has no leg.
@pytest.mark.parametrize("family", ["install", "update"])
def test_policy_judges_the_merged_repeated_target_set(
    tmp_path: Path, apm_binary_path: Path, family: str
) -> None:
    """An org policy allowing only claude refuses ``-t claude -t codex`` exactly as it
    refuses ``-t claude,codex``: the flags merge before policy judges the set."""
    root = tmp_path / "world"
    comma, comma_before, comma_after = _run_form(
        root, apm_binary_path, family, _flags(family, "claude,codex"), policy=_CLAUDE_ONLY
    )
    repeated, repeated_before, repeated_after = _run_form(
        root, apm_binary_path, family, _flags(family, "claude", "codex"), policy=_CLAUDE_ONLY
    )

    assert comma.returncode != 0, _evidence(comma)
    assert repeated.returncode == comma.returncode, _evidence(repeated)
    assert _shown(repeated.stdout) == _shown(comma.stdout), _evidence(repeated)
    assert _shown(repeated.stderr) == _shown(comma.stderr), _evidence(repeated)
    assert "codex" in _shown(repeated.stdout + repeated.stderr), _evidence(repeated)
    assert "block" in repeated.stdout + repeated.stderr, _evidence(repeated)
    assert repeated_after == comma_after
    assert repeated_after == repeated_before and comma_after == comma_before

    # Control: the same flag twice dedupes to the allowed set and runs.
    same, _, _ = _run_form(
        root, apm_binary_path, family, _flags(family, "claude", "claude"), policy=_CLAUDE_ONLY
    )
    assert same.returncode == 0, _evidence(same)


def test_mixed_comma_and_repeated_target_flags_merge(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``-t claude,codex --target cursor`` is ``-t claude,codex,cursor``."""
    root = tmp_path / "world"
    comma, _, comma_after = _run_form(
        root, apm_binary_path, "install", ("-t", "claude,codex,cursor")
    )
    mixed, _, mixed_after = _run_form(
        root, apm_binary_path, "install", ("-t", "claude,codex", "--target", "cursor")
    )

    assert comma.returncode == mixed.returncode == 0, _evidence(mixed)
    assert _shown(mixed.stdout) == _shown(comma.stdout), _evidence(mixed)
    assert _shown(mixed.stderr) == _shown(comma.stderr), _evidence(mixed)
    assert mixed_after == comma_after


def test_reversed_repeated_target_order_matches_the_comma_form(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``-t codex -t claude`` is ``-t codex,claude``: order is kept, not sorted."""
    root = tmp_path / "world"
    comma, _, comma_after = _run_form(root, apm_binary_path, "install", ("-t", "codex,claude"))
    repeated, _, repeated_after = _run_form(
        root, apm_binary_path, "install", _flags("install", "codex", "claude")
    )

    assert comma.returncode == repeated.returncode == 0, _evidence(repeated)
    assert _shown(repeated.stdout) == _shown(comma.stdout), _evidence(repeated)
    assert _shown(repeated.stderr) == _shown(comma.stderr), _evidence(repeated)
    assert repeated_after == comma_after


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_all_in_second_repeated_position_is_refused_like_the_comma_form(
    tmp_path: Path, apm_binary_path: Path, family: str
) -> None:
    """``-t claude -t all`` is refused exactly as ``-t claude,all`` is."""
    root = tmp_path / "world"
    comma, comma_before, comma_after = _run_form(
        root, apm_binary_path, family, _flags(family, "claude,all")
    )
    repeated, repeated_before, repeated_after = _run_form(
        root, apm_binary_path, family, _flags(family, "claude", "all")
    )

    assert comma.returncode == 2, _evidence(comma)
    assert repeated.returncode == comma.returncode, _evidence(repeated)
    assert _shown(repeated.stdout) == _shown(comma.stdout), _evidence(repeated)
    assert _shown(repeated.stderr) == _shown(comma.stderr), _evidence(repeated)
    assert "all" in repeated.stderr, _evidence(repeated)
    assert comma_after == comma_before
    assert repeated_after == repeated_before
