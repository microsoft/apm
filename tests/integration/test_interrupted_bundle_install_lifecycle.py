"""APMLifecycle: an interrupted local-bundle install converges on one rerun (#7262).

PROMISE: P-INV-I7 -- a failed command preserves state: ``apm install <bundle>``
(project or ``-g``) interrupted at any point leaves the scope as it found it,
so one plain rerun leaves it byte-equal to a clean install, the per-file hook
record (``apm-hooks.json``) and the lockfile included.
PROMISE: P-INV-I2 -- a converged install repeated changes no bytes.
CELL: OP=install SRC=local-bundle PRIM={hook, skill, mcp} SCOPE={project, user}
      FAULT={interrupt after a named write, interrupt at the lockfile commit,
      org-policy refusal after a named write}
OWNER: install/transaction.py ``_local_bundle_journal`` (the local-bundle deploy
journal), bound through install/transaction_journal.py ``bind_bundle_journal``.

Red on main ab1a3638: the interrupted command keeps every write it made, with no
lockfile; the rerun then finds the Copilot per-file hook config unrecorded,
skips it as a user file, and never writes the hook record or its lock rows (an
MCP-only bundle keeps its servers unrecorded the same way).

The interrupt is deterministic: ``tests/integration/_deploy_kill/sitecustomize.py``
sends the engine process SIGINT once the named write is sealed
(``APM_TEST_INTERRUPT_AFTER``) or raises an org-policy refusal there
(``APM_TEST_REFUSE_AFTER``).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(os.name == "nt", reason="POSIX signals"),
    # The stops are a sitecustomize seam a Python entry point loads; a packaged
    # binary never imports it, so under that driver no stop would happen at all.
    pytest.mark.skipif(
        driver.selected_driver() == "binary",
        reason="engine-only: the interrupt seam (tests/integration/_deploy_kill) is a "
        "sitecustomize hook the packaged binary does not load",
    ),
    pytest.mark.promise("P-INV-I7", "P-INV-I2"),
]

_KILL_HOOK = Path(__file__).with_name("_deploy_kill")
_VAR = "${CLAUDE_PLUGIN_ROOT}"
# Never part of the converged state: per-run ids, receipts, journals, the module store.
_VOLATILE = (
    "apm_modules",
    ".apm/deployment-receipts",
    ".apm/install-snapshots",
    ".apm/previous",
    ".apm-local/installation",
)

# Every named write after which main left the rerun short of a clean install.
# -g takes the native route (#7186). Its registration (plugin copy, catalog, settings) is
# not journaled, so it is stopped at its phases; Copilot's loose hook and config by path.
# The registration runs after the lockfile commit, where one Ctrl+C lets the command
# finish and exit interrupted (#6519).
_NATIVE_PHASES = (
    "apm_cli.native_plugins.layout:deploy_plugin:after",
    "apm_cli.native_plugins.layout:write_catalog:after",
    "apm_cli.native_plugins.settings:write_declaration:after",
)
_USER_HOOKED = (
    *_NATIVE_PHASES,
    ".copilot/hooks/nb-hooked-1.0.0-hooks.json",
    ".copilot/hooks/scripts/nb-hooked-1.0.0/scripts/start.sh",
    ".copilot/mcp-config.json",
    "@commit",
)
_PROJECT_HOOKED = (
    ".github/hooks/nb-hooked-hooks.json",
    ".github/hooks/scripts/nb-hooked/scripts/start.sh",
    ".github/apm-hooks.json",
    ".mcp.json",
    ".apm-local/installation",
    "@commit",
)
_USER_MCP = (*_NATIVE_PHASES, ".copilot/mcp-config.json", "@commit")


def _evidence(result: CommandResult | subprocess.CompletedProcess) -> str:
    command = getattr(result, "command", getattr(result, "args", None))
    return (
        f"command={command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")
    if mode is not None:
        path.chmod(mode)


class _World:
    """One hermetic scope (project or user) and one packed bundle, hooked or MCP-only."""

    def __init__(self, tmp_path: Path, binary: Path, scope: str, shape: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.scope = scope
        self.home = self.isolated.home
        bundle = self._pack(shape, plain_server=scope == "project")
        if scope == "user":
            _write(
                self.home / ".apm" / "apm.yml",
                "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n",
            )
            self.cwd = self.isolated.work_root
            self.roots = (self.home,)
            self.args = ("install", "-g", str(bundle))
        else:
            self.cwd = self.isolated.work_root / "project"
            # No Claude target: the local-bundle route these cells prove (#7186 loads a
            # Claude-format bundle natively where Claude is targeted).
            _write(self.cwd / "apm.yml", "name: c\nversion: 1.0.0\ntargets: [copilot]\n")
            self.roots = (self.cwd, self.home)
            self.args = ("install", str(bundle))
        self._seed = self.isolated.root / "seed"
        for index, root in enumerate(self.roots):
            shutil.copytree(root, self._seed / str(index), symlinks=True)

    def _pack(self, shape: str, *, plain_server: bool = False) -> Path:
        """Author ``nb-<shape>`` (two skills, an MCP server, hooks if hooked) and pack it."""
        name = f"nb-{shape}"
        src = self.isolated.work_root / f"src-{shape}"
        _write(src / ".apm/skills/s/SKILL.md", f"---\nname: s\ndescription: {shape}\n---\nS.\n")
        _write(src / ".apm/skills/t/SKILL.md", "---\nname: t\ndescription: second\n---\nT.\n")
        _write(src / ".apm/skills/s/server.js", "// server\n")
        if shape == "hooked":
            _write(src / "scripts/start.sh", "#!/bin/sh\necho hi\n", 0o755)
            hook = {"type": "command", "command": f"{_VAR}/scripts/start.sh"}
            _write(
                src / ".apm/hooks/start.json",
                json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}),
            )
        server = {
            "name": f"{name}-mcp",
            "registry": False,
            "transport": "stdio",
            "command": "node",
            # The loose route skips a plugin-root server (#7186); a plain one it writes.
            "args": ["server.js" if plain_server else f"{_VAR}/skills/s/server.js"],
        }
        _write(
            src / "apm.yml",
            f"name: {name}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
            f"dependencies:\n  apm: []\n  mcp:\n    - {json.dumps(server)}\n",
        )
        packed = self.runner.run(
            ("pack", "--format", "claude-plugin", "-o", str(src / "dist")),
            cwd=src,
            env=self.env,
            scenario_id=f"pack {name}",
        )
        assert packed.returncode == 0, _evidence(packed)
        (bundle,) = sorted((src / "dist").iterdir())
        return bundle

    def reset(self) -> None:
        """Put every scope root back to its state before the first install."""
        for index, root in enumerate(self.roots):
            shutil.rmtree(root)
            shutil.copytree(self._seed / str(index), root, symlinks=True)

    def state(self) -> dict[str, str]:
        """relpath -> sha256 (or ``<dir>``) of the scope's durable state."""
        found: dict[str, str] = {}
        for index, root in enumerate(self.roots):
            for path in sorted(root.rglob("*")):
                rel = path.relative_to(root).as_posix()
                if rel.split("/")[0] in {".git", "Library", ".cache"} or any(
                    rel == v or rel.startswith(f"{v}/") or rel.endswith(f"/{v}") for v in _VOLATILE
                ):
                    continue
                if rel.endswith(".apm-lifecycle.lock") or (index and rel.startswith(".apm")):
                    continue
                if rel == ".apm-local" and {p.name for p in path.iterdir()} <= {
                    ".apm-lifecycle.lock"
                }:
                    continue  # the user-scope lifecycle lock's folder, not install state
                key = f"{index}:{rel}"
                if path.is_dir() and not path.is_symlink():
                    found[key] = "<dir>"
                else:
                    found[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def lockfile(self) -> bytes:
        lock = self.home / ".apm" if self.scope == "user" else self.cwd
        return (lock / "apm.lock.yaml").read_bytes()

    def install(self) -> CommandResult:
        result = self.runner.run(self.args, cwd=self.cwd, env=self.env, scenario_id="install")
        assert result.returncode == 0, _evidence(result)
        return result

    def faulted(
        self, seam: str, *, refuse: bool = False, phase: bool = False
    ) -> subprocess.CompletedProcess:
        """The install on the engine, stopped at *seam* (``path[#nth]``, ``@commit``,
        or with *phase* a ``module:function:before|after`` phase)."""
        path, _, nth = seam.partition("#")
        env = {**self.env, "APM_TEST_INTERRUPT_NTH": nth or "1"}
        if phase:
            env["APM_TEST_INTERRUPT_PHASE"] = seam
        else:
            env["APM_TEST_REFUSE_AFTER" if refuse else "APM_TEST_INTERRUPT_AFTER"] = path
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(_KILL_HOOK), env.get("PYTHONPATH", "")) if part
        )
        return subprocess.run(
            (*driver.driver_command(), *self.args),
            cwd=self.cwd,
            env=driver.driver_env(env),
            capture_output=True,
            text=True,
            timeout=180,
        )


def _clean(world: _World) -> tuple[dict[str, str], dict[str, str], bytes]:
    """(state before, state after a clean install, its lockfile); the world is reset."""
    before = world.state()
    world.install()
    clean, lock = world.state(), world.lockfile()
    world.reset()
    assert world.state() == before
    return before, clean, lock


def _assert_interrupt_converges(world: _World, seam: str) -> None:
    before, clean, lock = _clean(world)

    stopped = world.faulted(seam, phase=seam.startswith("apm_cli."))

    # I7: the interrupted command fails and leaves the scope as it found it, put back
    # once: no restore is reported as failed. After the commit it finishes first.
    assert stopped.returncode != 0, _evidence(stopped)
    assert "Traceback" not in stopped.stdout, _evidence(stopped)
    assert "Could not put" not in stopped.stdout + stopped.stderr, _evidence(stopped)
    if seam in _NATIVE_PHASES:
        assert world.state() == clean, _evidence(stopped)
        assert world.lockfile() == lock, _evidence(stopped)
    else:
        assert world.state() == before, _evidence(stopped)

    rerun = world.install()
    assert world.state() == clean, _evidence(rerun)
    assert world.lockfile() == lock, _evidence(rerun)
    assert "not managed by APM" not in rerun.stdout + rerun.stderr, _evidence(rerun)

    # I2: the converged install repeated changes no bytes.
    world.install()
    assert world.state() == clean


@pytest.mark.parametrize("seam", _USER_HOOKED)
def test_an_interrupted_user_scope_hooked_bundle_install_converges_on_one_rerun(
    tmp_path: Path, apm_binary_path: Path, seam: str
) -> None:
    world = _World(tmp_path, apm_binary_path, "user", "hooked")
    _assert_interrupt_converges(world, seam)
    # I1: the native route's lock row owns Copilot's loose hook files, with their hashes
    # (the per-file apm-hooks.json record is the lockless local-bundle route's).
    row = world.lockfile().decode("utf-8")
    for hook in (
        ".copilot/hooks/nb-hooked-1.0.0-hooks.json",
        ".copilot/hooks/scripts/nb-hooked-1.0.0/scripts/start.sh",
    ):
        digest = hashlib.sha256((world.home / hook).read_bytes()).hexdigest()
        assert f"{hook}: sha256:{digest}" in row, (hook, row)


@pytest.mark.parametrize("seam", _PROJECT_HOOKED)
def test_an_interrupted_project_hooked_bundle_install_converges_on_one_rerun(
    tmp_path: Path, apm_binary_path: Path, seam: str
) -> None:
    world = _World(tmp_path, apm_binary_path, "project", "hooked")
    _assert_interrupt_converges(world, seam)
    assert (world.cwd / ".github" / "apm-hooks.json").is_file()


@pytest.mark.parametrize("seam", _USER_MCP)
def test_an_interrupted_user_scope_bundle_without_hooks_converges_on_one_rerun(
    tmp_path: Path, apm_binary_path: Path, seam: str
) -> None:
    world = _World(tmp_path, apm_binary_path, "user", "mcp")
    _assert_interrupt_converges(world, seam)
    assert not (world.home / ".copilot" / "apm-hooks.json").exists()


def test_an_uninterrupted_bundle_without_hooks_installs_once_and_repeats_byte_equal(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: nothing interrupted, nothing restored; the install is the clean one."""
    world = _World(tmp_path, apm_binary_path, "user", "mcp")
    first = world.install()
    assert "restored" not in first.stdout + first.stderr, _evidence(first)
    # Native at -g (#7186): Claude reads the server from the plugin copy, Copilot from its config.
    plugin_mcp = world.home / ".agents" / "plugins" / "nb-mcp" / ".mcp.json"
    assert "nb-mcp-mcp" in plugin_mcp.read_text(encoding="utf-8")
    assert "nb-mcp-mcp" in (world.home / ".copilot" / "mcp-config.json").read_text(encoding="utf-8")
    state, lock = world.state(), world.lockfile()
    world.install()
    assert world.state() == state
    assert world.lockfile() == lock


@pytest.mark.parametrize("scope", ["user", "project"])
def test_an_org_policy_refusal_mid_bundle_install_leaves_the_scope_byte_identical(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """A check refusal commits nothing (#4085): what the install wrote goes back too."""
    world = _World(tmp_path, apm_binary_path, scope, "hooked")
    before, clean, lock = _clean(world)

    # After the deploy and its MCP wiring, which a refused deploy (#7229) never reaches.
    refused = world.faulted(".apm-local/installation", refuse=True)

    assert refused.returncode == 1, _evidence(refused)
    assert "injected org-policy refusal" in refused.stdout + refused.stderr, _evidence(refused)
    assert world.state() == before, _evidence(refused)
    world.install()
    assert world.state() == clean
    assert world.lockfile() == lock


_MARKER_PHASES = (
    "apm_cli.install.unfinished_marker:_fsync_dir:before",
    "apm_cli.install.unfinished_marker:mark:after",
    "apm_cli.install.unfinished_marker:clear:before",
    "apm_cli.install.unfinished_marker:_unlink_marker:after",
)


@pytest.mark.parametrize("phase", _MARKER_PHASES)
def test_the_install_after_an_interrupted_bundle_reinstall_removes_its_apm_modules(
    tmp_path: Path, apm_binary_path: Path, phase: str
) -> None:
    """A reinstall makes ``apm_modules`` for its marker and removes it. Stopped in
    between, it leaves at most the folder and its marker, never an empty folder, and
    the next install removes them: the project matches a clean install, which has no
    ``apm_modules``. On main the folder outlives the next install."""
    world = _World(tmp_path, apm_binary_path, "project", "hooked")
    world.install()
    clean, lock = world.state(), world.lockfile()
    modules = world.cwd / "apm_modules"
    assert not modules.exists()

    stopped = world.faulted(phase, phase=True)

    assert stopped.returncode != 0, _evidence(stopped)
    left = sorted(p.name for p in modules.iterdir()) if modules.is_dir() else None
    assert left in (None, [".apm-install-unfinished"]), (left, _evidence(stopped))
    rerun = world.install()
    assert not modules.exists(), _evidence(rerun)
    assert world.state() == clean
    assert world.lockfile() == lock


@pytest.mark.parametrize("declared", [False, True], ids=["bundle-install", "declared-install"])
def test_an_empty_apm_modules_a_user_made_survives_an_install(
    tmp_path: Path, apm_binary_path: Path, declared: bool
) -> None:
    """An ``apm_modules`` folder the user made before the install is theirs: an install
    whose journals each mark the folder (#6383) never removes it as a stopped run's.
    A forward guard on the CLI: the owner proof is the unit cell
    tests/unit/install/test_unfinished_marker.py::
    test_a_second_mark_in_one_run_keeps_an_apm_modules_the_user_made."""
    world = _World(tmp_path, apm_binary_path, "project", "hooked")
    if declared:
        bundle = world.args[-1]
        (world.cwd / "apm.yml").write_text(
            "name: c\nversion: 1.0.0\ntargets: [claude, copilot]\n"
            f"dependencies:\n  apm:\n    - {bundle}\n",
            encoding="utf-8",
        )
        world.args = ("install",)
    modules = world.cwd / "apm_modules"
    modules.mkdir()

    world.install()

    assert modules.is_dir()
    assert not (modules / ".apm-install-unfinished").exists()
