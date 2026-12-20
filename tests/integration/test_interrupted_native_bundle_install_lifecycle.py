"""APMLifecycle: a hooked bundle on the native route keeps the bundle route's I7 (#7186).

PROMISE: P-INV-I7 -- a failed command preserves state: ``apm install <bundle>``
(project or ``-g``) of a packed Claude plugin with hooks, which the candidate
installs as a native plugin, interrupted at any native write leaves the scope as
it found it, and one plain rerun leaves it byte-equal to a clean install.
PROMISE: P-INV-I2 -- a converged install repeated changes no bytes.
PROMISE: P-INV-I4 -- an org policy that denies the bundle (by its name, or by a
path pattern) or its executables refuses the install with rc 1 and the cause,
and the scope is byte-identical.
CELL: OP=install SRC=local-bundle PRIM={hook, skill, mcp} SCOPE={project, user}
      ROUTE=native FAULT={interrupt after a native write, interrupt at the lockfile
      commit, injected refusal, org dependencies.deny, org executables.deny_all}
OWNER: install/transaction.py (the deploy journal) and the native-plugin
registrar; policy: install/bundle_admission.py ``bundle_policy_subjects``.

These twin the loose-route cells of test_interrupted_bundle_install_lifecycle.py
and test_org_dependency_deny_bundle_pack_lifecycle.py for the native route, which
the same fixture (packed claude-plugin, targets [claude, copilot], no executables
gate) takes since #7186. The interrupt is ``tests/integration/_deploy_kill``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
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
    pytest.mark.skipif(
        driver.selected_driver() == "binary",
        reason="engine-only: the interrupt seam (tests/integration/_deploy_kill) is a "
        "sitecustomize hook the packaged binary does not load",
    ),
    pytest.mark.promise("P-INV-I7", "P-INV-I2", "P-INV-I4"),
]

_KILL_HOOK = Path(__file__).with_name("_deploy_kill")
_VAR = "${CLAUDE_PLUGIN_ROOT}"
_NAME = "nb-hooked"
_PLUGIN = f".agents/plugins/{_NAME}/.claude-plugin/plugin.json"
# Never part of the converged state: per-run ids, receipts, journals, the module store.
_VOLATILE = (
    "apm_modules",
    ".apm/deployment-receipts",
    ".apm/install-snapshots",
    ".apm/previous",
    ".apm-local/installation",
)

# The native registration is not journaled: it is stopped at its phases (SIGINT). It runs
# after the lockfile commit (pipeline: "native plugin registration, LAST"), where one Ctrl+C
# lets the command finish and exit interrupted (#6519); @commit is still before it.
_NATIVE_PHASES = (
    "apm_cli.native_plugins.layout:deploy_plugin:after",
    "apm_cli.native_plugins.layout:write_catalog:after",
    "apm_cli.native_plugins.settings:write_declaration:after",
)
_PROJECT_SEAMS = (*_NATIVE_PHASES, "@commit")


def _evidence(result: CommandResult | subprocess.CompletedProcess) -> str:
    command = getattr(result, "command", getattr(result, "args", None))
    return (
        f"command={command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _text(result: CommandResult | subprocess.CompletedProcess) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")
    if mode is not None:
        path.chmod(mode)


class _NativeWorld:
    """One hermetic scope and one packed hooked Claude plugin the install routes natively."""

    def __init__(self, tmp_path: Path, binary: Path, scope: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.scope = scope
        self.home = self.isolated.home
        bundle = self._pack()
        manifest = "name: {}\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        if scope == "user":
            _write(self.home / ".apm" / "apm.yml", manifest.format("user"))
            self.cwd = self.isolated.work_root
            self.roots = (self.home,)
            self.args = ("install", "-g", str(bundle))
        else:
            self.cwd = self.isolated.work_root / "project"
            _write(self.cwd / "apm.yml", manifest.format("c"))
            self.roots = (self.cwd, self.home)
            self.args = ("install", str(bundle))
        self._seed = self.isolated.root / "seed"
        for index, root in enumerate(self.roots):
            shutil.copytree(root, self._seed / str(index), symlinks=True)

    def _pack(self) -> Path:
        src = self.isolated.work_root / "src"
        _write(src / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: hooked\n---\nS.\n")
        _write(src / ".apm/skills/t/SKILL.md", "---\nname: t\ndescription: second\n---\nT.\n")
        _write(src / ".apm/skills/s/server.js", "// server\n")
        _write(src / "scripts/start.sh", "#!/bin/sh\necho hi\n", 0o755)
        hook = {"type": "command", "command": f"{_VAR}/scripts/start.sh"}
        _write(
            src / ".apm/hooks/start.json",
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}),
        )
        server = {
            "name": f"{_NAME}-mcp",
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": [f"{_VAR}/skills/s/server.js"],
        }
        _write(
            src / "apm.yml",
            f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
            f"dependencies:\n  apm: []\n  mcp:\n    - {json.dumps(server)}\n",
        )
        packed = self.runner.run(
            ("pack", "--format", "claude-plugin", "-o", str(src / "dist")),
            cwd=src,
            env=self.env,
            scenario_id=f"pack {_NAME}",
        )
        assert packed.returncode == 0, _evidence(packed)
        (bundle,) = sorted((src / "dist").iterdir())
        return bundle

    def use_policy(self, body: str) -> None:
        """Govern the scope by an org policy file, read by the real discovery owner:
        ``APM_POLICY_SOURCE`` in a project, the ``policy-source`` key at ``-g``."""
        policy = self.isolated.root / "org-policy.yml"
        _write(policy, f"name: org\nversion: 1.0.0\nenforcement: block\n{body}")
        if self.scope == "project":
            self.env["APM_POLICY_SOURCE"] = str(policy)
            return
        configured = self.runner.run(
            ("config", "set", "policy-source", str(policy)),
            cwd=self.cwd,
            env=self.env,
            scenario_id="config set policy-source",
        )
        assert configured.returncode == 0, _evidence(configured)
        for index, root in enumerate(self.roots):  # the configured key is the scope's start
            shutil.rmtree(self._seed / str(index))
            shutil.copytree(root, self._seed / str(index), symlinks=True)

    def reset(self) -> None:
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
                    continue
                key = f"{index}:{rel}"
                if path.is_dir() and not path.is_symlink():
                    found[key] = "<dir>"
                else:
                    found[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def lockfile(self) -> bytes:
        lock = self.home / ".apm" if self.scope == "user" else self.cwd
        return (lock / "apm.lock.yaml").read_bytes()

    def run(self) -> CommandResult:
        return self.runner.run(self.args, cwd=self.cwd, env=self.env, scenario_id="install")

    def install(self) -> CommandResult:
        result = self.run()
        assert result.returncode == 0, _evidence(result)
        return result

    def faulted(
        self, seam: str, *, refuse: bool = False, kill: bool = False, presses: int = 1
    ) -> subprocess.CompletedProcess:
        """The install stopped at *seam*: a journaled path suffix (SIGINT, or with
        *refuse* an injected refusal), or with *kill* a ``module:function:side`` phase
        where the process dies as SIGKILL would (``os._exit``), with no rollback.
        *presses* Ctrl+C in a row at a phase."""
        path, _, nth = seam.partition("#")
        env = {
            **self.env,
            "APM_TEST_INTERRUPT_NTH": nth or "1",
            "APM_TEST_INTERRUPT_PRESSES": str(presses),
        }
        if kill:
            env["APM_TEST_KILL_PHASE"] = seam
        elif seam.startswith("apm_cli."):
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


def _clean(world: _NativeWorld) -> tuple[dict[str, str], dict[str, str], bytes]:
    """(state before, state after a clean native install, its lockfile); world reset."""
    before = world.state()
    first = world.install()
    clean, lock = world.state(), world.lockfile()
    # The twin is only a twin if the install took the native route.
    assert "0:" + _PLUGIN in clean, _evidence(first)
    world.reset()
    assert world.state() == before
    return before, clean, lock


# The -g cells are test_interrupted_bundle_install_lifecycle.py's, converted in place.
@pytest.mark.parametrize("seam", _PROJECT_SEAMS)
def test_an_interrupted_native_project_bundle_install_converges_on_one_rerun(
    tmp_path: Path, apm_binary_path: Path, seam: str
) -> None:
    world = _NativeWorld(tmp_path, apm_binary_path, "project")
    before, clean, lock = _clean(world)

    stopped = world.faulted(seam)

    # I7: the interrupted command fails. Before the lockfile commit it leaves the scope as it
    # found it; after it (the native phases) the command finishes first (#6519).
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


@pytest.mark.parametrize("seam", _NATIVE_PHASES)
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_second_ctrl_c_during_native_registration_leaves_no_half_declaration(
    tmp_path: Path, apm_binary_path: Path, scope: str, seam: str
) -> None:
    """After the lockfile commit the second Ctrl+C stops at once (#6519): the registrar
    undoes its half declaration, and one plain rerun converges byte-identical."""
    world = _NativeWorld(tmp_path, apm_binary_path, scope)
    _, clean, lock = _clean(world)

    stopped = world.faulted(seam, presses=2)

    assert stopped.returncode != 0, _evidence(stopped)
    assert "Traceback" not in stopped.stdout + stopped.stderr, _evidence(stopped)
    assert "Could not put" not in stopped.stdout + stopped.stderr, _evidence(stopped)
    # No half declaration: no plugin copy, and no settings file names the plugin.
    stopped_state = world.state()
    assert "0:" + _PLUGIN not in stopped_state, _evidence(stopped)
    for root in world.roots:
        for settings in (".claude/settings.json", ".github/copilot/settings.json"):
            path = root / settings
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            assert f'"{_NAME}@' not in text, (settings, text, _evidence(stopped))

    rerun = world.install()
    assert world.state() == clean, _evidence(rerun)
    assert world.lockfile() == lock, _evidence(rerun)
    assert "not managed by APM" not in rerun.stdout + rerun.stderr, _evidence(rerun)
    world.install()
    assert world.state() == clean


def test_a_refusal_after_the_native_project_registration_leaves_the_scope_byte_identical(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A check refusal after the plugin is declared commits nothing (#4085)."""
    world = _NativeWorld(tmp_path, apm_binary_path, "project")
    before, clean, lock = _clean(world)

    # At the lockfile commit point: before the plugin is copied and declared.
    refused = world.faulted("@commit", refuse=True)

    assert refused.returncode == 1, _evidence(refused)
    assert "injected org-policy refusal" in _text(refused), _evidence(refused)
    assert world.state() == before, _evidence(refused)
    world.install()
    assert world.state() == clean
    assert world.lockfile() == lock


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize(
    "pattern", [f"_local/{_NAME}", f"**/{_NAME}"], ids=["by-name", "by-path-pattern"]
)
def test_an_org_denied_native_bundle_is_refused_before_any_write(
    tmp_path: Path, apm_binary_path: Path, scope: str, pattern: str
) -> None:
    world = _NativeWorld(tmp_path, apm_binary_path, scope)
    world.use_policy(f"dependencies:\n  deny:\n    - '{pattern}'\n")
    before = world.state()

    result = world.run()

    text = _text(result)
    assert result.returncode == 1, _evidence(result)
    assert f"_local/{_NAME} -- denied by pattern: {pattern}" in text, text
    assert "Install blocked by org policy" in text, text
    assert world.state() == before, _evidence(result)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_org_executables_deny_keeps_the_hooked_bundle_off_the_native_route(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """``executables.deny_all`` admits no executable: the bundle is not registered as a
    plugin (its hooks would run), no hook or script lands anywhere, the install names
    the policy and exits 0 with the skills only, as the bundle route parks it."""
    world = _NativeWorld(tmp_path, apm_binary_path, scope)
    world.use_policy("executables:\n  deny_all: true\n")

    result = world.run()

    text = _text(result)
    assert result.returncode == 0, _evidence(result)
    assert "Policy: file:" in text, text
    # B5: no approval lifts an org deny, so none is offered; the bundle route names the
    # rule, the declared route (-g) points at `apm policy explain`. Each printed hint,
    # run verbatim, exits 0 and names the deny.
    assert "apm approve" not in text, text
    if scope == "project":
        assert "denied by your organization's policy (executables.deny_all)" in text, text
    hints = re.findall(r"Run '(apm [^']+)'", text)
    assert scope == "project" or hints, text
    for hint in hints:
        ran = world.runner.run(
            tuple(shlex.split(hint)[1:]), cwd=world.cwd, env=world.env, scenario_id=hint
        )
        assert ran.returncode == 0, _evidence(ran)
        assert "deny" in _text(ran).lower(), _evidence(ran)
    # The module store (apm_modules) holds the source, never a deployment.
    state = {k: v for k, v in world.state().items() if "apm_modules/" not in k}
    assert not [key for key in state if "/.agents/plugins/" in f"/{key.split(':', 1)[1]}"], state
    assert not [key for key in state if key.endswith(("start.sh", "hooks.json"))], state
    assert any(key.endswith("skills/s/SKILL.md") for key in state), state


_REGISTRATION_KILLS = (
    "apm_cli.native_plugins.layout:deploy_plugin:after",
    "apm_cli.native_plugins.settings:write_declaration:after",
)


@pytest.mark.parametrize("phase", _REGISTRATION_KILLS, ids=["plugin-copied", "declared"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_install_killed_mid_registration_converges_on_one_rerun(
    tmp_path: Path, apm_binary_path: Path, scope: str, phase: str
) -> None:
    """QL 18:42 (C): the process dies (SIGKILL, no rollback) after the plugin copy or
    after its declaration, before the lock commits; one plain rerun converges to the
    clean install, byte for byte, and a repeat changes nothing."""
    world = _NativeWorld(tmp_path, apm_binary_path, scope)
    _before, clean, lock = _clean(world)

    killed = world.faulted(phase, kill=True)

    assert killed.returncode != 0, _evidence(killed)
    rerun = world.install()
    assert world.state() == clean, _evidence(rerun)
    assert world.lockfile() == lock, _evidence(rerun)
    assert "not managed by APM" not in rerun.stdout + rerun.stderr, _evidence(rerun)
    world.install()
    assert world.state() == clean
