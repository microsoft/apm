"""Every experimental surface stays gated behind its opt-in (#6302).

PROMISE: P-OWN-experimental-flag-registry -- with its experimental flag disabled, each
experimental surface refuses or hides itself, prints the documented enable hint
(``apm experimental enable <flag>``) and deploys nothing to the disabled target or its
native configuration; with the flag enabled it proceeds (source: #6302 scope record,
amended; whether a disabled first install may write apm.lock.yaml and apm_modules is
#6328).
CELL: OP=install|config set|audit SRC=local PRIM=skill SCOPE={project, user}
GATE=experimental-flag{off, on} SURFACE=closed world of the code's own registries:
targets with an ``experimental_flag`` (core/target_catalog.py), gated config keys
(commands/config.py ``_CONFIG_KEYS``) and every CLI option whose help is marked
``[experimental]``.

The rows are a hand-written table so each one names its argv and flag. The closed-world
cell derives the same surfaces from the registries, so a new experimental target,
config key or ``[experimental]`` option without a row fails here.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import click
import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.copilot_app_db import seed_copilot_app_db
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-experimental-flag-registry", "P-INV-I7"),
]

_SKILL = b"---\nname: kit-skill\ndescription: Kit\n---\nBody\n"
# The success line an audit scan prints; a refused option must never get there.
_SCANNED = "file(s) scanned"
_PROMPT_BODY = "Say hello."
_PROMPT = b"---\ndescription: Hello\ninterval: manual\n---\n" + _PROMPT_BODY.encode() + b"\n"
# Each enabled row's own artifact, never "some path with this suffix changed".
# Targets: (root, destination) of the deployed skill; copilot-app writes a workflow row.
_DEPLOYED = {
    "target:copilot-cowork": ("cowork", "kit-skill/SKILL.md"),
    "target:grok-cloud": ("project", ".grok/skills/kit-skill/SKILL.md"),
    "target:openclaw": ("project", ".agents/skills/kit-skill/SKILL.md"),
}
# Config keys: the config.json key path and the value the row opted in.
_CONFIGURED = {
    "config:audit-on-install": (("audit_on_install",), "warn"),
    "config:external.<name>.llm": (("external_scanners", "skillspector", "llm"), True),
    "config:external.<name>.args": (("external_scanners", "skillspector", "args"), ["x"]),
    "config:copilot-cowork-skills-dir": (("copilot_cowork_skills_dir",), "{root}/cowork-elsewhere"),
    "config:registry.<name>.url": (
        ("registries", "corp", "url"),
        "https://registry.example.invalid",
    ),
    "config:registry.<name>.token": (("registries", "corp", "token"), "t"),
    "config:registry.<name>.default": (("registries", "corp", "default"), True),
}
_SARIF = '{"version": "2.1.0", "runs": []}\n'
# Paths a disabled install may still write (#6328 tracks the lockfile and apm_modules);
# none of them is a target deployment or a harness's native configuration.
_STATE = ("apm.lock.yaml", "apm_modules/", ".gitignore", ".apm-local/", ".cache/")


@dataclass(frozen=True)
class _Row:
    surface: str  # "target:<name>", "config:<key>" or "option:<command> <option>"
    flag: str  # the registry name in core/experimental.py
    argv: tuple[str, ...]

    @property
    def hint(self) -> str:
        return f"apm experimental enable {self.flag.replace('_', '-')}"


_AUDIT = ("audit", "--external", "sarif", "--external-sarif", "report.sarif")
_ROWS = (
    _Row("target:copilot-app", "copilot_app", ("install", "--target", "copilot-app")),
    _Row(
        "target:copilot-cowork", "copilot_cowork", ("install", "-g", "--target", "copilot-cowork")
    ),
    _Row("target:grok-cloud", "grok_cloud", ("install", "--target", "grok-cloud")),
    _Row("target:openclaw", "openclaw", ("install", "--target", "openclaw")),
    _Row(
        "config:audit-on-install",
        "external_scanners",
        ("config", "set", "audit-on-install", "warn"),
    ),
    _Row(
        "config:external.<name>.llm",
        "external_scanners",
        ("config", "set", "external.skillspector.llm", "true"),
    ),
    _Row(
        "config:external.<name>.args",
        "external_scanners",
        ("config", "set", "external.skillspector.args", "x"),
    ),
    _Row(
        "config:copilot-cowork-skills-dir",
        "copilot_cowork",
        ("config", "set", "copilot-cowork-skills-dir", "{root}/cowork-elsewhere"),
    ),
    _Row(
        "config:registry.<name>.url",
        "registries",
        ("config", "set", "registry.corp.url", "https://registry.example.invalid"),
    ),
    _Row(
        "config:registry.<name>.token", "registries", ("config", "set", "registry.corp.token", "t")
    ),
    _Row(
        "config:registry.<name>.default",
        "registries",
        ("config", "set", "registry.corp.default", "true"),
    ),
    _Row("option:audit --external", "external_scanners", _AUDIT),
    _Row("option:audit --external-sarif", "external_scanners", _AUDIT),
    _Row("option:audit --external-llm", "external_scanners", (*_AUDIT, "--external-llm")),
    _Row("option:audit --external-args", "external_scanners", (*_AUDIT, "--external-args", "x")),
)


def _workflow_prompts(database: Path) -> list[str]:
    """The prompts of the workflows in the Copilot app database (absent: none)."""
    if not database.is_file():
        return []
    connection = sqlite3.connect(str(database))
    try:
        return [row[0].strip() for row in connection.execute("SELECT prompt FROM workflows")]
    finally:
        connection.close()


def _evidence(result: CommandResult) -> str:
    return f"argv={result.command!r} exit={result.returncode}\n{result.stdout}\n{result.stderr}"


def _snapshot(*roots: Path) -> dict[str, bytes | None]:
    return {
        path.as_posix(): (path.read_bytes() if path.is_file() else None)
        for root in roots
        for path in sorted(root.rglob("*"))
    }


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(
            tmp_path.resolve() / "world", base_env=dict(os.environ)
        )
        self.home = self.isolated.home
        self.cowork = self.isolated.root / "cowork-skills"
        self.cowork.mkdir()
        self.env = {
            **self.isolated.subprocess_env(),
            "COLUMNS": "400",
            "APM_COPILOT_COWORK_SKILLS_DIR": str(self.cowork),
        }
        self.project = self.isolated.work_root / "project"
        kit = self.project / "kit"
        (kit / ".apm" / "skills" / "kit-skill").mkdir(parents=True)
        (kit / ".apm" / "skills" / "kit-skill" / "SKILL.md").write_bytes(_SKILL)
        (kit / ".apm" / "prompts").mkdir()
        (kit / ".apm" / "prompts" / "hello.prompt.md").write_bytes(_PROMPT)
        dump_yaml({"name": "kit", "version": "1.0.0"}, kit / "apm.yml")
        for manifest, dep in (
            (self.project / "apm.yml", "./kit"),
            (self.isolated.config_root / "apm.yml", str(kit)),
        ):
            dump_yaml(
                {"name": "consumer", "version": "1.0.0", "dependencies": {"apm": [dep]}},
                manifest,
            )
        (self.project / "report.sarif").write_text(_SARIF, encoding="utf-8")
        # The copilot-app target deploys only where the desktop app's data file exists.
        seed_copilot_app_db(self.home / ".copilot" / "data.db")
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(self, *args: str) -> CommandResult:
        extra = ("--no-policy",) if args[0] == "install" else ()
        argv = tuple(arg.replace("{root}", self.isolated.root.as_posix()) for arg in args)
        result = self.runner.run((*argv, *extra), cwd=self.project, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def flag(self, state: str, flag: str) -> None:
        result = self.apm("experimental", state, flag.replace("_", "-"))
        assert result.returncode == 0, _evidence(result)

    def state(self) -> dict[str, bytes | None]:
        return _snapshot(self.project, self.home, self.cowork)

    def changed(self, before: dict[str, bytes | None]) -> list[str]:
        """Paths created or rewritten since *before*, outside APM's own install state."""
        after = self.state()
        roots = [f"{root.as_posix()}/" for root in (self.project, self.home, self.cowork)]
        changed = []
        absent = b"\0absent"
        # The union of both snapshots: a deleted path is a change too.
        for path in sorted(before.keys() | after.keys()):
            if before.get(path, absent) == after.get(path, absent):
                continue
            rel = next((path[len(r) :] for r in roots if path.startswith(r)), path)
            if rel.startswith(".apm/") and not rel.startswith(".apm/config.json"):
                rel = rel[len(".apm/") :]  # the user-scope manifest root keeps state too
            if rel.endswith(".apm-lifecycle.lock") or any(
                rel in (s, s.rstrip("/")) or rel.startswith(s) for s in _STATE
            ):
                continue
            changed.append(rel)
        return changed


@pytest.mark.parametrize("row", _ROWS, ids=[row.surface for row in _ROWS])
def test_an_experimental_surface_is_gated_until_its_flag_is_enabled(
    tmp_path: Path, apm_binary_path: Path, row: _Row
) -> None:
    world = _World(tmp_path, apm_binary_path)
    before = world.state()

    refused = world.apm(*row.argv)
    output = refused.stdout + refused.stderr
    assert row.hint in output, _evidence(refused)
    if row.surface.startswith("target:"):
        # A disabled --target is skipped with an info line and exits 0 (#6353).
        assert refused.returncode == 0, _evidence(refused)
    else:
        assert refused.returncode != 0, _evidence(refused)
        assert _SCANNED not in output and " set" not in output, _evidence(refused)
    assert world.changed(before) == [], _evidence(refused)

    world.flag("enable", row.flag)
    allowed = world.apm(*row.argv)
    assert allowed.returncode == 0, _evidence(allowed)
    assert row.hint not in allowed.stdout + allowed.stderr, _evidence(allowed)
    if row.surface == "target:copilot-app":
        # The deployment is a workflow row in the app's database, not just any change.
        assert _workflow_prompts(world.home / ".copilot" / "data.db") == [_PROMPT_BODY], _evidence(
            allowed
        )
    elif row.surface.startswith("target:"):
        base, destination = _DEPLOYED[row.surface]
        deployed = (world.project if base == "project" else world.cowork) / destination
        assert deployed.read_bytes() == _SKILL, _evidence(allowed)
    elif row.surface.startswith("config:"):
        keys, expected = _CONFIGURED[row.surface]
        value = json.loads((world.home / ".apm" / "config.json").read_text(encoding="utf-8"))
        for key in keys:
            value = value[key]
        if isinstance(expected, str) and "{root}" in expected:
            # A filesystem path: config stores it os.path-normalized (backslashes on Windows).
            expected = os.path.normpath(expected.replace("{root}", world.isolated.root.as_posix()))
        assert value == expected, _evidence(allowed)
    elif row.surface.startswith("option:"):
        assert _SCANNED in allowed.stdout + allowed.stderr, _evidence(allowed)


def _experimental_options(command: click.Command, path: tuple[str, ...]) -> set[str]:
    found = {
        f"option:{' '.join(path)} {param.opts[0]}"
        for param in command.params
        if "[experimental]" in (getattr(param, "help", None) or "")
    }
    if "[experimental]" in (command.help or ""):
        found.add(f"command:{' '.join(path)}")
    if isinstance(command, click.Group):
        ctx = click.Context(command, info_name=path[-1] if path else "apm")
        for name in command.list_commands(ctx):
            child = command.get_command(ctx, name)
            if child is not None:
                found |= _experimental_options(child, (*path, name))
    return found


def _registered_surfaces() -> dict[str, str | None]:
    """Every experimental surface the code registers, with its flag where it names one."""
    from apm_cli.cli import cli
    from apm_cli.commands.config import _CONFIG_KEYS
    from apm_cli.core.target_catalog import TARGET_CAPABILITIES

    surfaces: dict[str, str | None] = {
        f"target:{name}": cap.experimental_flag
        for name, cap in TARGET_CAPABILITIES.items()
        if cap.experimental_flag
    }
    surfaces.update({f"config:{name}": flag for name, flag, _ in _CONFIG_KEYS if flag})
    surfaces.update(dict.fromkeys(_experimental_options(cli, ()), None))
    return surfaces


def test_every_registered_experimental_surface_has_a_gate_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Closed world: the table names exactly the surfaces the registries declare, each
    under the flag its registry names, and every row's flag is one the CLI lists."""
    registered = _registered_surfaces()
    rows = {row.surface: row.flag for row in _ROWS}
    assert sorted(registered) == sorted(rows), (
        f"missing rows: {sorted(set(registered) - set(rows))}; "
        f"rows for no registered surface: {sorted(set(rows) - set(registered))}"
    )
    named = {surface: flag for surface, flag in registered.items() if flag is not None}
    assert named == {surface: rows[surface] for surface in named}
    listed = _World(tmp_path, apm_binary_path).apm("experimental", "list", "--json")
    assert listed.returncode == 0, _evidence(listed)
    flags = {entry["name"] for entry in json.loads(listed.stdout)}
    assert {row.flag for row in _ROWS} <= flags, (sorted(flags), _evidence(listed))


def test_the_state_oracle_reports_a_deleted_native_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control for ``_World.changed``: a command that deletes the seeded Copilot
    app database is a change, never "nothing changed"."""
    world = _World(tmp_path, apm_binary_path)
    database = world.home / ".copilot" / "data.db"
    before = world.state()

    database.unlink()

    assert not database.exists()
    assert ".copilot/data.db" in world.changed(before)


def test_an_inherited_copilot_app_db_never_receives_a_test_workflow(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A developer's APM_COPILOT_APP_DB (the resolver prefers it over HOME) is stripped
    by the isolation owner: the enabled copilot-app row writes only the sandbox DB."""
    outside = seed_copilot_app_db(tmp_path / "machine" / "data.db")
    before = outside.read_bytes()
    monkeypatch.setenv("APM_COPILOT_APP_DB", str(outside))
    world = _World(tmp_path, apm_binary_path)
    # .get, not "in": a failure must never print the whole child environment.
    assert world.env.get("APM_COPILOT_APP_DB") is None
    world.flag("enable", "copilot_app")

    installed = world.apm("install", "--target", "copilot-app")

    assert installed.returncode == 0, _evidence(installed)
    assert outside.read_bytes() == before, _evidence(installed)
    assert _workflow_prompts(world.home / ".copilot" / "data.db") == [_PROMPT_BODY]
