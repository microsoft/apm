"""APMLifecycle: a local-bundle install that fails after its deploy leaves nothing (#7290).

PROMISE: P-INV-I7 -- a failed command preserves state: ``apm install -g <bundle>``
that fails after it deployed the bundle's hooks and skills (the MCP stage
cannot write a target's config) exits non-zero and leaves HOME as it found it:
no skill, no live hook, no hook record, no receipt that claims a file.
PROMISE: P-INV-I1 -- the lockfile matches the deployed files: a failure that
records no lockfile row leaves no deployed file and no "created" receipt.
CELL: OP=install SRC=local-bundle PRIM={hook, skill, mcp} SCOPE={user, project}
      TGT=every MCP-capable KNOWN_TARGETS value
      FAULT={MCP config path is a folder, MCP stage fails, org-policy refusal
      after the hook write, interrupt before the MCP stage, MCP stage fails
      on an upgrade over a locked earlier version, MCP stage fails after the
      scope re-check retired a denied bundle's hooks (#7294)}
OWNER: install/transaction.py ``_local_bundle_journal`` (the local-bundle deploy
journal), settled through install/transaction_journal.py ``bind_bundle_journal``.

Red on main bb21d378: the failed install exits 1 but keeps the bundle's skills,
its hook config (live), the hook script, the per-file hook record and the
config-file receipts that claim them "created", with no lockfile row.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from apm_cli.factory import ClientFactory
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(os.name == "nt", reason="POSIX signals and paths"),
    pytest.mark.promise("P-INV-I7", "P-INV-I1"),
]

_KILL_HOOK = Path(__file__).with_name("_deploy_kill")
_NAME = "nb-hooked"
_MCP_STAGE = "apm_cli.install.local_bundle_handler:_wire_legacy_bundle_mcp_servers"
_RESTORED = "Deployed files restored to their previous state."
_NOT_PUT_BACK = "Could not put"
_OTHER = "nb-other"
_AFTER_LOCK_STAGE = "apm_cli.install.local_bundle_handler:report_skill_read_overlap"
_SENTINEL = "***REDACTED***"
_KEPT_WARNING = "Bundle MCP config deploys ***REDACTED***"
_RERUN_WARNING = (
    "Bundle MCP config holds ***REDACTED***, the placeholder its packer wrote in place of"
    " a value: nb-other-mcp.args[2]. When a rerun of this failed install succeeds"
)


def _mcp_targets() -> list[str]:
    """Registry targets whose MCP adapter writes at user scope."""
    return [
        name
        for name in sorted(KNOWN_TARGETS)
        if name in ClientFactory.supported_clients()
        and ClientFactory.create_client(name).supports_user_scope
    ]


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
    """One hermetic HOME (and project), a packed hooked MCP bundle, one target."""

    def __init__(self, tmp_path: Path, binary: Path, target: str, *, user: bool = True) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.home = self.isolated.home
        self.target = target
        self.bundle = self._pack()
        self.user = user
        if user:
            _write(self.home / ".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [{target}]\n")
            self.cwd = self.home
        else:
            self.cwd = self.isolated.work_root / "project"
            _write(self.cwd / "apm.yml", f"name: p\nversion: 1.0.0\ntargets: [{target}]\n")
        self.use(self.bundle)
        self.roots = (self.home,) if user else (self.cwd, self.home)

    def use(self, bundle: Path) -> None:
        """Point later runs at *bundle*."""
        self.bundle = bundle
        scope = ("-g",) if self.user else ()
        self.args = ("install", *scope, "--target", self.target, str(bundle))

    def _pack(self, version: str = "1.0.0", skill: str = "S.") -> Path:
        """Author ``nb-hooked`` (two skills, a SessionStart hook, one MCP server), pack it."""
        src = self.isolated.work_root / f"src-{version}"
        _write(src / ".apm/skills/s/SKILL.md", f"---\nname: s\ndescription: hooked\n---\n{skill}\n")
        _write(src / ".apm/skills/t/SKILL.md", "---\nname: t\ndescription: second\n---\nT.\n")
        _write(src / "scripts/start.sh", "#!/bin/sh\necho hi\n", 0o755)
        hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}
        _write(
            src / ".apm/hooks/start.json",
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}),
        )
        server = {
            "name": f"{_NAME}-mcp",
            "registry": False,
            "transport": "stdio",
            "command": "node",
            "args": ["server.js"],
        }
        _write(
            src / "apm.yml",
            f"name: {_NAME}\nversion: {version}\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
            f"dependencies:\n  apm: []\n  mcp:\n    - {json.dumps(server)}\n",
        )
        packed = self.runner.run(
            ("pack", "--format", "claude-plugin", "-o", str(src / "dist")),
            cwd=src,
            env=self.env,
            scenario_id="pack",
        )
        assert packed.returncode == 0, _evidence(packed)
        (bundle,) = sorted((src / "dist").iterdir())
        return bundle

    def mcp_config(self, *, user_scope: bool = True) -> Path:
        """The target's MCP config path under this HOME (or the project at *user_scope* False)."""
        saved = {key: os.environ.get(key) for key in ("HOME", "CODEX_HOME")}
        os.environ["HOME"] = str(self.home)
        if self.env.get("CODEX_HOME"):
            os.environ["CODEX_HOME"] = self.env["CODEX_HOME"]
        else:
            os.environ.pop("CODEX_HOME", None)
        try:
            client = ClientFactory.create_client(
                self.target,
                project_root=self.home if user_scope else self.cwd,
                user_scope=user_scope,
            )
            return Path(client.peek_config_path())
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def state(self) -> dict[str, str]:
        """relpath -> sha256, ``<dir>`` or ``-> target`` of every scope root, receipts
        included; APM's per-run lifecycle bookkeeping and caches are not state."""
        found: dict[str, str] = {}
        for index, root in enumerate((*self.roots, *self._extra_roots())):
            for path in sorted(root.rglob("*")):
                rel = path.relative_to(root).as_posix()
                if rel.split("/")[0] in {"Library", ".cache"}:
                    continue
                if rel.endswith(".apm-lifecycle.lock"):
                    continue
                if rel == ".apm-local" or rel.startswith(".apm-local/"):
                    continue  # the user-scope lifecycle lock's folder and run id
                key = f"{index}:{rel}"
                if path.is_symlink():
                    found[key] = f"-> {os.readlink(path)}"
                elif path.is_dir():
                    found[key] = "<dir>"
                else:
                    found[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def _extra_roots(self) -> tuple[Path, ...]:
        relocated = self.env.get("CODEX_HOME")
        if relocated and not Path(relocated).is_relative_to(self.home):
            return (Path(relocated),)
        return ()

    def run(self, *extra: str) -> CommandResult:
        return self.runner.run(
            (*self.args, *extra), cwd=self.cwd, env=self.env, scenario_id=" ".join(extra)
        )

    def faulted(self, **seams: str) -> subprocess.CompletedProcess:
        """The install on the engine with #7283's fault seams set."""
        env = {**self.env, **seams}
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(_KILL_HOOK), env.get("PYTHONPATH", "")) if part
        )
        return subprocess.run(
            (*driver.driver_command("engine"), *self.args),
            cwd=self.cwd,
            env=driver.driver_env(env, "engine"),
            capture_output=True,
            text=True,
            timeout=180,
        )


def _claimed_files(home: Path) -> list[Path]:
    """Every file a deployment receipt names as created or written by APM."""
    receipts = home / ".apm" / "deployment-receipts"
    claimed: list[Path] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("origin") == "created" and isinstance(node.get("path"), str):
                claimed.append(Path(node["path"]))
            if isinstance(node.get("config"), str) and "runtime" in node:
                claimed.append(Path(node["config"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for receipt in sorted(receipts.rglob("*.json")) if receipts.is_dir() else ():
        walk(json.loads(receipt.read_text(encoding="utf-8")))
    return claimed


@pytest.mark.parametrize("target", _mcp_targets())
def test_a_bundle_install_whose_mcp_config_is_a_folder_leaves_home_as_it_was(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The MCP stage cannot write the target's config (a folder sits at its path): the
    install fails and HOME is byte-identical; once the config is fixed, a rerun installs."""
    world = _World(tmp_path, apm_binary_path, target)
    config = world.mcp_config()
    config.mkdir(parents=True)
    before = world.state()

    failed = world.run()

    said = failed.stdout + failed.stderr
    assert failed.returncode == 1, _evidence(failed)
    assert "Traceback" not in said, _evidence(failed)
    assert _NOT_PUT_BACK not in said, _evidence(failed)
    assert world.state() == before, _evidence(failed)
    assert not (world.home / ".apm" / "apm.lock.yaml").exists(), _evidence(failed)
    assert _claimed_files(world.home) == [], _evidence(failed)

    config.rmdir()
    fixed = world.run()
    assert fixed.returncode == 0, _evidence(fixed)
    assert config.is_file(), _evidence(fixed)
    assert f"{_NAME}-mcp" in config.read_text(encoding="utf-8"), _evidence(fixed)
    lock = (world.home / ".apm" / "apm.lock.yaml").read_text(encoding="utf-8")
    assert _NAME in lock, lock
    claimed = _claimed_files(world.home)
    assert claimed and all(path.exists() for path in claimed), claimed

    settled = world.state()
    again = world.run()
    assert again.returncode == 0, _evidence(again)
    assert world.state() == settled, _evidence(again)


@pytest.mark.parametrize("placement", ["within-home", "outside-home"])
def test_a_failed_bundle_install_under_a_relocated_codex_home_leaves_both_roots(
    tmp_path: Path, apm_binary_path: Path, placement: str
) -> None:
    """CODEX_HOME away from ~/.codex, inside HOME or outside it: the same failure leaves
    HOME and CODEX_HOME as they were."""
    world = _World(tmp_path, apm_binary_path, "codex")
    base = world.home if placement == "within-home" else world.isolated.root
    relocated = base / "elsewhere" / "codex-root"
    assert relocated.is_relative_to(world.home) == (placement == "within-home"), relocated
    relocated.mkdir(parents=True)
    world.env["CODEX_HOME"] = str(relocated)
    config = world.mcp_config()
    assert config.is_relative_to(relocated), config
    config.mkdir()
    before = world.state()

    failed = world.run()

    assert failed.returncode == 1, _evidence(failed)
    assert _NOT_PUT_BACK not in failed.stdout + failed.stderr, _evidence(failed)
    assert world.state() == before, _evidence(failed)
    assert _claimed_files(world.home) == [], _evidence(failed)
    assert sorted(path.name for path in relocated.iterdir()) == ["config.toml"], _evidence(failed)


@pytest.mark.parametrize(
    "seams",
    [
        {"APM_TEST_FAIL_PHASE": _MCP_STAGE},
        {"APM_TEST_REFUSE_AFTER": "apm-hooks.json"},
        {"APM_TEST_INTERRUPT_PHASE": f"{_MCP_STAGE}:before"},
    ],
    ids=["mcp-stage-fails", "refused-after-hook-record", "interrupted-before-mcp"],
)
@pytest.mark.parametrize("user", [True, False], ids=["user", "project"])
def test_a_bundle_install_stopped_after_its_hook_and_skill_writes_leaves_the_scope(
    tmp_path: Path, apm_binary_path: Path, user: bool, seams: dict[str, str]
) -> None:
    """Stopped after the hook and skill writes (a failing MCP stage, an org-policy
    refusal, an interrupt), the install fails and leaves the scope byte-identical."""
    world = _World(tmp_path, apm_binary_path, "copilot", user=user)
    before = world.state()

    stopped = world.faulted(**seams)

    assert stopped.returncode != 0, _evidence(stopped)
    assert "Traceback" not in stopped.stdout, _evidence(stopped)
    assert _NOT_PUT_BACK not in stopped.stdout + stopped.stderr, _evidence(stopped)
    assert world.state() == before, _evidence(stopped)
    assert _claimed_files(world.home) == [], _evidence(stopped)


@pytest.mark.parametrize("user", [True, False], ids=["user", "project"])
def test_a_failed_bundle_upgrade_puts_the_installed_version_back(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """An earlier version is installed and locked; installing a newer one fails at the
    MCP stage: the earlier files come back byte-same and the lockfile is unchanged."""
    world = _World(tmp_path, apm_binary_path, "copilot", user=user)
    first = world.run()
    assert first.returncode == 0, _evidence(first)
    lock = (world.home / ".apm" if user else world.cwd) / "apm.lock.yaml"
    locked = lock.read_bytes()
    assert _NAME.encode() in locked, locked
    skills = [path for root in world.roots for path in root.rglob("skills/s/SKILL.md")]
    assert skills and all(path.read_text(encoding="ascii").endswith("S.\n") for path in skills)
    before = world.state()
    world.use(world._pack("2.0.0", "S two."))

    stopped = world.faulted(APM_TEST_FAIL_PHASE=_MCP_STAGE)

    said = stopped.stdout + stopped.stderr
    assert stopped.returncode != 0, _evidence(stopped)
    assert "Traceback" not in stopped.stdout, _evidence(stopped)
    assert _RESTORED in said, _evidence(stopped)
    assert _NOT_PUT_BACK not in said, _evidence(stopped)
    assert lock.read_bytes() == locked, _evidence(stopped)
    assert all(path.read_text(encoding="ascii").endswith("S.\n") for path in skills), skills
    assert world.state() == before, _evidence(stopped)


def test_a_clean_bundle_install_and_its_dry_run_are_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the dry run writes nothing; the install succeeds, every receipt claim
    is on disk, and a rerun is a no-op."""
    world = _World(tmp_path, apm_binary_path, "copilot")
    before = world.state()

    planned = world.run("--dry-run")

    assert planned.returncode == 0, _evidence(planned)
    assert world.state() == before, _evidence(planned)
    installed = world.run()
    assert installed.returncode == 0, _evidence(installed)
    assert _RESTORED not in installed.stdout, _evidence(installed)
    after = world.state()
    assert after != before, after
    claimed = _claimed_files(world.home)
    assert claimed and all(path.exists() for path in claimed), claimed
    again = world.run()
    assert again.returncode == 0, _evidence(again)
    assert world.state() == after, _evidence(again)


def _pack_other(world: _World) -> Path:
    """Author and pack a second bundle, ``nb-other`` (one skill, one MCP server)."""
    src = world.isolated.work_root / "src-other"
    _write(src / ".apm/skills/o/SKILL.md", "---\nname: o\ndescription: other\n---\nO.\n")
    server = {"name": f"{_OTHER}-mcp", "registry": False, "transport": "stdio"}
    # An older APM packed this value as its placeholder (#7314).
    server |= {"command": "node", "args": ["o.js", "--token", _SENTINEL]}
    _write(
        src / "apm.yml",
        f"name: {_OTHER}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        f"dependencies:\n  apm: []\n  mcp:\n    - {json.dumps(server)}\n",
    )
    packed = world.runner.run(
        ("pack", "--format", "claude-plugin", "-o", str(src / "dist")),
        cwd=src,
        env=world.env,
        scenario_id="pack-other",
    )
    assert packed.returncode == 0, _evidence(packed)
    (bundle,) = sorted((src / "dist").iterdir())
    return bundle


def _install_admitted_hooks(world: _World, *, deny: bool) -> Path:
    """Gate hooks in the manifest, admit ``nb-hooked``'s hooks, then deny them when
    *deny*; returns the scope's lockfile, which still records the hooks."""
    manifest = world.home / ".apm/apm.yml" if world.user else world.cwd / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="ascii"))
    data["executables"] = {"allow": {}}
    manifest.write_text(yaml.safe_dump(data), encoding="ascii")
    gated = world.run()
    found = re.search(r'"(nb-hooked#[^"]+@sha256:[0-9a-f]+)"', gated.stdout + gated.stderr)
    assert found, _evidence(gated)
    data["executables"]["allow"][found.group(1)] = {"hooks": True}
    manifest.write_text(yaml.safe_dump(data), encoding="ascii")
    admitted = world.run()
    assert admitted.returncode == 0, _evidence(admitted)
    if deny:
        scope = ("-g",) if world.user else ()
        denied = world.runner.run(
            ("deny", *scope, found.group(1)), cwd=world.cwd, env=world.env, scenario_id="deny"
        )
        assert denied.returncode == 0, _evidence(denied)
    lock = (world.home / ".apm" if world.user else world.cwd) / "apm.lock.yaml"
    assert "start.sh" in lock.read_text(encoding="utf-8"), lock.read_text(encoding="utf-8")
    return lock


def _admit(world: _World, manifest_key: str, grant: str) -> None:
    """Add the exact key the gate printed for *grant* to the scope manifest."""
    manifest = world.home / ".apm/apm.yml" if world.user else world.cwd / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="ascii"))
    data["executables"].setdefault("allow", {})[manifest_key] = {grant: True}
    manifest.write_text(yaml.safe_dump(data), encoding="ascii")


def _approve_other_mcp(world: _World) -> None:
    """Point at ``nb-other`` and admit its MCP server, read from a dry run."""
    world.use(_pack_other(world))
    planned = world.run("--dry-run")
    found = re.search(r'"(nb-other#[^"]+@sha256:[0-9a-f]+)"', planned.stdout + planned.stderr)
    assert planned.returncode == 0 and found, _evidence(planned)
    _admit(world, found.group(1), "mcp")


# Where ``nb-other``'s install fails, and whether its own lockfile record was staged
# by then (#7294): only that record commits what the install wrote.
# The placeholder warning names only a server this run wrote (#7335): none when the
# MCP stage fails first; otherwise its wording follows what stays on disk (#7294).
_STOPS = {
    "mcp-stage-fails": ({"APM_TEST_FAIL_PHASE": _MCP_STAGE}, False, None),
    "lsp-fails-after-mcp": (
        {"APM_TEST_FAIL_PHASE": "apm_cli.install.local_bundle_handler:_wire_bundle_lsp_servers"},
        False,
        _RERUN_WARNING,
    ),
    "mcp-owner-staged-then-raised": (
        {"APM_TEST_RAISE_PHASE": "apm_cli.install.mcp.integration:run_owned_mcp_integration"},
        False,
        _RERUN_WARNING,
    ),
    "after-its-lock-record": ({"APM_TEST_FAIL_PHASE": _AFTER_LOCK_STAGE}, True, _KEPT_WARNING),
    # The warning's writer raises (a closed output pipe): the put-back still runs.
    "warning-write-raises": (
        {
            "APM_TEST_FAIL_PHASE": "apm_cli.install.local_bundle_handler:_wire_bundle_lsp_servers",
            "APM_TEST_RAISE_PHASE": "apm_cli.models.dependency.mcp:warn_pack_redacted",
        },
        False,
        _RERUN_WARNING,
    ),
    # Its record staged, the lockfile commit fails: put back, so the rerun wording.
    "lock-commit-fails": (
        {"APM_TEST_FAIL_PHASE": "apm_cli.deps.lockfile_write_authority:_commit"},
        False,
        _RERUN_WARNING,
    ),
}


@pytest.mark.parametrize("stop", sorted(_STOPS))
@pytest.mark.parametrize("deny", [True, False], ids=["retired", "control-not-denied"])
@pytest.mark.parametrize("user", [True, False], ids=["user", "project"])
def test_a_failed_bundle_install_keeps_only_what_its_own_lock_record_commits(
    tmp_path: Path, apm_binary_path: Path, user: bool, deny: bool, stop: str
) -> None:
    """#7294: ``nb-hooked``'s hooks were admitted (then denied, so installing another
    bundle re-checks the scope and retires them); ``nb-other``, MCP admitted, fails.
    Before its own lockfile record is staged nothing is recorded: the retirement,
    the MCP writes and the services the MCP owner staged go back, and the scope's
    files, lock and receipts are byte-same. After it, the install commits. Its MCP
    value is a pack placeholder: the one warning says what stays on disk (#7294)."""
    seams, recorded, warning = _STOPS[stop]
    world = _World(tmp_path, apm_binary_path, "copilot", user=user)
    lock = _install_admitted_hooks(world, deny=deny)
    _approve_other_mcp(world)
    locked = lock.read_bytes()
    before = world.state()

    stopped = world.faulted(**seams)

    said = stopped.stdout + stopped.stderr
    assert stopped.returncode == 1, _evidence(stopped)
    assert "injected failure" in stopped.stderr, _evidence(stopped)
    assert "Traceback" not in said, _evidence(stopped)
    assert _NOT_PUT_BACK not in said, _evidence(stopped)
    words = " ".join(said.split())
    for line in (_KEPT_WARNING, _RERUN_WARNING):
        assert words.count(line) == (line == warning), _evidence(stopped)
    config = world.mcp_config(user_scope=user)
    if not recorded:
        # A failed lockfile commit puts back with the lockfile, not the journal's line.
        assert (_RESTORED in said) is (stop != "lock-commit-fails"), _evidence(stopped)
        assert lock.read_bytes() == locked, _evidence(stopped)
        assert world.state() == before, _evidence(stopped)
        # The printed next step, run as printed: the rerun deploys the placeholder.
        rerun = world.run()
        assert rerun.returncode == 0, _evidence(rerun)
        assert " ".join((rerun.stdout + rerun.stderr).split()).count(_KEPT_WARNING) == 1, _evidence(
            rerun
        )
        assert _SENTINEL in config.read_text(encoding="utf-8"), _evidence(rerun)
        assert f"{_OTHER}-mcp" in lock.read_text(encoding="utf-8"), _evidence(rerun)
        return
    assert _RESTORED not in said, _evidence(stopped)
    record = lock.read_text(encoding="utf-8")
    assert "skills/o/SKILL.md" in record and f"{_OTHER}-mcp" in record, record
    assert ("start.sh" in record) is not deny, record
    assert _SENTINEL in config.read_text(encoding="utf-8"), _evidence(stopped)
    claimed = _claimed_files(world.home)
    assert all(path.exists() for path in claimed), claimed
