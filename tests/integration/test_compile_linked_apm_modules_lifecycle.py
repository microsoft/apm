"""APMLifecycle: compile and audit --ci accept a user-owned apm_modules link (#7508).

PROMISE: P-LAW-links.scope_policy -- a project whose apm_modules is a link the user
owns (a shared store) compiles exactly as with a regular apm_modules, the same way
install reads and writes through it; a package that leaves the store is still
refused (source: issue #7508, path_security.ensure_modules_root_within)
CELL: OP=install|compile|audit SRC=local PRIM=instruction SCOPE=project
TGT=codex|claude MODULES=link-outside|link-inside GATE=policy-on
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-links.scope_policy"),
]

# An enforcing org policy (it denies nothing these cells install).
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_RULE = "---\napplyTo: '**/*.py'\ndescription: py rules\n---\n\nUse type hints.\n"
# Compile renders a dependency rule's link to its own context file (codex). Claude
# deploys rules at install, whose link rendering is out of this fix's scope.
_LINKED_RULE = _RULE.replace(
    "Use type hints.", "Use type hints. Follow [the style](../context/style.context.md)."
)
# Windows keeps refusing a linked apm_modules, as for -g links (path_security).
_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses the link")
_LATE_RULE = "---\napplyTo: '**/*.py'\ndescription: late\n---\n\nPrefer pathlib.\n"
_OWN_RULE = "---\napplyTo: '**/*.py'\ndescription: own\n---\n\nProject rule.\n"
_MEMORY = "# Shared memory\n\nPrefer small functions.\n"
# What compile writes from the store per target: the rule placed in src/AGENTS.md
# (codex, primitive discovery), or the package-root memory imported into CLAUDE.md
# (claude, its own dependency walk).
_OUTPUTS = {"codex": "src/AGENTS.md", "claude": "CLAUDE.md"}
_FROM_STORE = {"codex": b"Use type hints.", "claude": b"apm_modules/_local/shared/CLAUDE.md"}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, target: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        policy = tmp_path / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        # Policy ON: an explicit org policy source replaces discovery at project scope.
        self.env = {**self.isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        packages = LocalPackageFactory(self.isolated.work_root)
        self.package = packages.create("shared")
        packages.add_instruction(self.package, "py", _LINKED_RULE if target == "codex" else _RULE)
        style = self.package.root / ".apm" / "context" / "style.context.md"
        style.parent.mkdir(parents=True, exist_ok=True)
        style.write_text("# Style\n", encoding="ascii")
        (self.package.root / "CLAUDE.md").write_text(_MEMORY, encoding="ascii")
        self.project: LocalPackage = packages.create("consumer", targets=(target,))
        packages.add_relative_dependency(self.project, self.package)
        if target == "codex":
            # A rule of the project's own sorts beside the dependency's, and every
            # rendered rule names its source: both spell apm_modules/<rel>.
            self.exclude([])
            manifest = self.project.root / "apm.yml"
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            data["compilation"] = {"source_attribution": True}
            dump_yaml(data, manifest)
        (self.project.root / "src").mkdir()
        (self.project.root / "src" / "a.py").write_text("x = 1\n", encoding="ascii")
        self.target = target
        self.store = tmp_path / "store"

    def apm(self, *args: str) -> CommandResult:
        result = self.runner.run(args, cwd=self.project.root, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def exclude(self, patterns: list[str]) -> None:
        """Set the consumer's compilation.exclude, and give it a rule of its own."""
        manifest = self.project.root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["compilation"] = {**(data.get("compilation") or {}), "exclude": patterns}
        dump_yaml(data, manifest)
        own = self.project.root / ".apm" / "instructions" / "own.instructions.md"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text(_OWN_RULE, encoding="ascii")

    def remove_outputs(self) -> None:
        for rel in ("AGENTS.md", "CLAUDE.md", "src/AGENTS.md", "src/CLAUDE.md"):
            (self.project.root / rel).unlink(missing_ok=True)
        assert not (self.project.root / _OUTPUTS[self.target]).exists()

    def outputs(self) -> bytes:
        """Every context file compile writes, named: CLAUDE.md beside AGENTS.md too."""
        parts = [
            rel.encode() + b"\n" + (self.project.root / rel).read_bytes()
            for rel in ("AGENTS.md", "CLAUDE.md", "src/AGENTS.md", "src/CLAUDE.md")
            if (self.project.root / rel).is_file()
        ]
        assert (self.project.root / _OUTPUTS[self.target]).is_file(), parts
        return b"\0".join(parts)

    def link_modules(self, where: str) -> Path:
        """Move apm_modules to a store outside (or inside) the project and link it."""
        modules = self.project.root / "apm_modules"
        store = self.store if where == "outside" else self.project.root / ".store"
        store.mkdir()
        shutil.move(str(modules), str(store / "apm_modules"))
        modules.symlink_to(store / "apm_modules", target_is_directory=True)
        return store / "apm_modules"

    def snapshot(self, store: Path) -> tuple[LifecycleStateSnapshot, dict[str, bytes]]:
        files = {
            str(path.relative_to(store)): path.read_bytes()
            for path in sorted(store.rglob("*"))
            if path.is_file() and not path.is_symlink()
        }
        return LifecycleStateSnapshot.capture(self.project.root, targets=(self.target,)), files


@pytest.mark.parametrize("where", [pytest.param("outside", marks=_POSIX), "inside"])
@pytest.mark.parametrize("target", sorted(_OUTPUTS))
def test_a_linked_apm_modules_compiles_byte_equal_to_a_regular_one(
    tmp_path: Path, apm_binary_path: Path, target: str, where: str
) -> None:
    world = _World(tmp_path, apm_binary_path, target)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)
    plain = world.apm("compile")
    assert plain.returncode == 0, _evidence(plain)
    regular = world.outputs()
    assert _FROM_STORE[target] in regular, regular

    store = world.link_modules(where)
    world.remove_outputs()  # the linked compile must render on its own
    linked = world.apm("compile")
    # main: "Path '.../apm_modules' resolves to '...' which is outside the allowed base".
    assert linked.returncode == 0, _evidence(linked)
    assert "outside the allowed base directory" not in linked.stdout + linked.stderr
    if where == "outside":
        # Byte-equal: the dependency's own context link names apm_modules, never the
        # store's real location.
        assert world.outputs() == regular
        assert b"store" not in regular, regular
        if target == "codex":
            assert b"](../apm_modules/_local/shared/.apm/context/" in regular, regular
            assert b"<!-- Source: " in regular and b"apm_modules/_local/shared/" in regular
            assert regular.index(b"Project rule.") < regular.index(b"Use type hints."), regular
    else:
        # An inside link already compiled on main, through its in-project spelling.
        assert _FROM_STORE[target] in world.outputs(), world.outputs()
    assert (world.project.root / "apm_modules").is_symlink()

    if target == "codex":
        # A rule installed through the link after the move renders from the store.
        (world.package.root / ".apm" / "instructions" / "late.instructions.md").write_text(
            _LATE_RULE, encoding="ascii"
        )
        reinstalled = world.apm("install")
        assert reinstalled.returncode == 0, _evidence(reinstalled)
        assert (store / "_local" / "shared" / ".apm" / "instructions").is_dir()
        world.remove_outputs()
        late = world.apm("compile")
        assert late.returncode == 0, _evidence(late)
        rendered = world.outputs()
        assert b"Prefer pathlib." in rendered and b"Use type hints." in rendered, rendered

    # Converged: a second compile and the audit change no bytes (I2, I5).
    current = world.outputs()
    before = world.snapshot(store)
    again = world.apm("compile")
    assert again.returncode == 0, _evidence(again)
    audited = world.apm("audit", "--ci", "--no-fail-fast")
    out = audited.stdout + audited.stderr
    assert audited.returncode == 0, _evidence(audited)
    if target == "codex":
        assert "agents-md-current" in out and "Cannot check AGENTS.md" not in out, out
    assert world.snapshot(store) == before
    assert world.outputs() == current

    if target == "codex":
        # Negative control: a stale AGENTS.md under the linked store is still flagged.
        stale = world.project.root / _OUTPUTS[target]
        stale.write_bytes(stale.read_bytes().replace(b"Prefer pathlib.", b"Prefer os.path."))
        flagged = world.apm("audit", "--ci", "--no-fail-fast")
        out = flagged.stdout + flagged.stderr
        assert flagged.returncode == 1, _evidence(flagged)
        assert f"{_OUTPUTS[target]} is out of date" in out, out


@_POSIX
def test_an_excluded_linked_apm_modules_renders_like_an_excluded_regular_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The documented exclude of apm_modules drops dependency output, linked or not."""
    world = _World(tmp_path, apm_binary_path, "codex")
    world.exclude(["apm_modules/**"])
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    plain = world.apm("compile")
    assert plain.returncode == 0, _evidence(plain)
    regular = world.outputs()
    assert b"Project rule." in regular and _FROM_STORE["codex"] not in regular, regular

    world.link_modules("outside")
    world.remove_outputs()
    linked = world.apm("compile")
    assert linked.returncode == 0, _evidence(linked)
    assert world.outputs() == regular


@_POSIX
def test_a_package_that_leaves_a_linked_apm_modules_is_still_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "codex")
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    store = world.link_modules("outside")

    # A package directory in the store that links out of it: compile refuses it.
    package_dirs = [p.parent for p in store.rglob("apm.yml")]
    assert len(package_dirs) == 1, package_dirs
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "apm.yml").write_text("name: shared\nversion: 0.1.0\n", encoding="ascii")
    shutil.rmtree(package_dirs[0])
    package_dirs[0].symlink_to(outside, target_is_directory=True)
    world.remove_outputs()
    before = world.snapshot(store)
    refused = world.apm("compile")
    assert refused.returncode == 1, _evidence(refused)
    assert "which is outside the allowed base directory" in refused.stdout + refused.stderr
    assert world.snapshot(store) == before
    assert not (world.project.root / _OUTPUTS["codex"]).exists()

    # A link inside a package source that leaves the package: install refuses it,
    # names the way out, and writes nothing into the linked store.
    package_dirs[0].unlink()
    leaving = tmp_path / "leaving.md"
    leaving.write_text(_LATE_RULE, encoding="ascii")
    link = world.package.root / ".apm" / "instructions" / "late.instructions.md"
    link.symlink_to(leaving)
    before = world.snapshot(store)
    leaking = world.apm("install")
    out = leaking.stdout + leaking.stderr
    assert leaking.returncode == 1, _evidence(leaking)
    assert "escapes the package root" in out, out
    assert "Remove the symlink or replace it with a real file copy." in out, out
    assert world.snapshot(store) == before

    # The printed remedy, run as printed: a real file copy installs and compiles
    # through the linked store.
    link.unlink()
    shutil.copyfile(leaving, link)
    fixed = world.apm("install")
    assert fixed.returncode == 0, _evidence(fixed)
    world.remove_outputs()
    compiled = world.apm("compile")
    assert compiled.returncode == 0, _evidence(compiled)
    rendered = world.outputs()
    assert b"Prefer pathlib." in rendered and b"Use type hints." in rendered, rendered


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows refusal")
def test_windows_keeps_refusing_an_apm_modules_linked_outside(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Windows keeps main's refusal of an apm_modules linked outside the project."""
    world = _World(tmp_path, apm_binary_path, "codex")
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    world.link_modules("outside")
    world.remove_outputs()
    refused = world.apm("compile")
    assert refused.returncode == 1, _evidence(refused)
    assert "which is outside the allowed base directory" in refused.stdout + refused.stderr
    assert not (world.project.root / _OUTPUTS["codex"]).exists()
