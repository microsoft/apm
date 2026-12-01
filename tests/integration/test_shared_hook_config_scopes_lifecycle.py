"""Two install scopes that share one merged hook config own their entries apart (#5595).

PROMISE: P-LAW-ownership.preserve_unowned -- a project rooted at the home
directory and user scope (``-g``) both merge hooks into
``~/.claude/settings.json``. Uninstall and prune in one scope remove only the
entries that scope's lockfile owns; the other scope's entries, its manifest and
lockfile stay byte-identical, and the shared file is never deleted while the
other scope still has entries in it (source: #5595 apm-scope:v1 record).
CELL: OP=uninstall|prune|install-orphan SRC=local PRIM=hook(merged) SCOPE=project@HOME x user
ORDER=project-first|user-first TGT=claude
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I1", "P-INV-I5"),
]

_TARGET = "claude"
_ORDERS = ("project-first", "user-first")


def _hook_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    command = f"bash ./scripts/{name}.sh"
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


class SharedWorld:
    """pkga declared by the project rooted at HOME, pkgb by user scope."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.home = self.world.isolated.home
        self.user_dir = self.world.isolated.config_root
        self.pkga = self.world.isolated.package_root / "pkga"
        self.pkgb = self.world.isolated.package_root / "pkgb"
        _hook_package(self.pkga, "pkga")
        _hook_package(self.pkgb, "pkgb")
        self._manifest(self.home, "home", self.pkga)
        self._manifest(self.user_dir, "user", self.pkgb)
        root = KNOWN_TARGETS[_TARGET].for_scope(user_scope=True).root_dir
        assert root == KNOWN_TARGETS[_TARGET].root_dir  # the precondition of a shared file
        self.config = self.home / root / _MERGE_HOOK_TARGETS[_TARGET].config_filename
        self.sidecar = self.config.parent / _APM_HOOKS_SIDECAR

    @staticmethod
    def _manifest(directory: Path, name: str, package: Path | None) -> None:
        dependencies = [str(package)] if package else []
        allow = {str(package): {"hooks": True}} if package else {}
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": [_TARGET],
                "dependencies": {"apm": dependencies},
                "executables": {"allow": allow},
            },
            directory / "apm.yml",
        )

    def drop_from_manifest(self, *, user: bool) -> None:
        if user:
            self._manifest(self.user_dir, "user", None)
        else:
            self._manifest(self.home, "home", None)

    def apm(self, *args: str):
        return self.world.apm(*args, cwd=self.home)

    def install(self, order: str) -> None:
        commands = [("install",), ("install", "-g")]
        for command in reversed(commands) if order == "user-first" else commands:
            self.apm(*command)

    def scope_state(self, *, user: bool) -> dict[str, bytes | None]:
        """Manifest and lockfile bytes of one scope."""
        directory = self.user_dir if user else self.home
        return {
            name: (directory / name).read_bytes() if (directory / name).exists() else None
            for name in ("apm.yml", "apm.lock.yaml")
        }

    def entries(self, name: str) -> list[dict]:
        """The PreToolUse entries in the shared config that run *name*'s script."""
        if not self.config.exists():
            return []
        hooks = json.loads(self.config.read_text(encoding="utf-8")).get("hooks", {})
        return [e for e in hooks.get("PreToolUse", []) if f"{name}.sh" in json.dumps(e)]

    def owned(self, name: str) -> list[dict]:
        """The sidecar ownership rows for *name*'s entries."""
        if not self.sidecar.exists():
            return []
        rows = json.loads(self.sidecar.read_text(encoding="utf-8")).get("PreToolUse", [])
        return [row for row in rows if f"{name}.sh" in json.dumps(row)]


def _user_form(entries: list) -> list:
    """The -g renderings among *entries*: a project rendering names ${CLAUDE_PROJECT_DIR}."""
    return [entry for entry in entries if "CLAUDE_PROJECT_DIR" not in json.dumps(entry)]


def _assert_other_scope_kept(
    shared: SharedWorld, *, kept: str, before: dict, entries: list, owned: list, user: bool
) -> None:
    assert shared.config.is_file(), "the shared config was deleted"
    assert shared.entries(kept) == entries, "the other scope's hook entry changed"
    assert shared.owned(kept) == owned, "the other scope's ownership record changed"
    assert shared.scope_state(user=user) == before, "the other scope's manifest/lockfile changed"


@pytest.mark.parametrize("order", _ORDERS)
def test_project_uninstall_keeps_user_scope_entries(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """apm uninstall pkga at HOME removes pkga's entry; pkgb's entry, record and file stay."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    entries, owned = shared.entries("pkgb"), shared.owned("pkgb")
    assert entries and owned and shared.entries("pkga")
    user_before = shared.scope_state(user=True)

    shared.apm("uninstall", str(shared.pkga))

    assert shared.entries("pkga") == [] and shared.owned("pkga") == []
    _assert_other_scope_kept(
        shared, kept="pkgb", before=user_before, entries=entries, owned=owned, user=True
    )
    # The kept record still lets user scope retire its own entry, and then the file goes.
    shared.apm("uninstall", "-g", str(shared.pkgb))
    assert shared.entries("pkgb") == [] and not shared.sidecar.exists()


@pytest.mark.parametrize("order", _ORDERS)
def test_user_uninstall_keeps_project_entries(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """apm uninstall -g pkgb removes pkgb's entry; the HOME project's pkga entry stays."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    entries, owned = shared.entries("pkga"), shared.owned("pkga")
    assert entries and owned and shared.entries("pkgb")
    project_before = shared.scope_state(user=False)

    shared.apm("uninstall", "-g", str(shared.pkgb))

    assert shared.entries("pkgb") == [] and shared.owned("pkgb") == []
    _assert_other_scope_kept(
        shared, kept="pkga", before=project_before, entries=entries, owned=owned, user=False
    )


@pytest.mark.parametrize("user", [False, True], ids=["project-prune", "user-orphan-install"])
def test_removing_one_scopes_package_keeps_the_other_scope(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """prune at HOME, or install -g after pkgb leaves the user manifest, keeps the other scope."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    gone, kept = ("pkgb", "pkga") if user else ("pkga", "pkgb")
    entries, owned = shared.entries(kept), shared.owned(kept)
    assert entries and owned and shared.entries(gone)
    other_before = shared.scope_state(user=not user)

    shared.drop_from_manifest(user=user)
    if user:
        shared.apm("install", "-g")
    else:
        shared.apm("prune")

    assert shared.entries(gone) == [] and shared.owned(gone) == []
    _assert_other_scope_kept(
        shared, kept=kept, before=other_before, entries=entries, owned=owned, user=not user
    )


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_home_project_refuses_a_linked_shared_config(tmp_path: Path, apm_binary_path: Path) -> None:
    """At a HOME-rooted project a linked shared config is refused; -g's entries stay (A2)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    real = shared.home / "dotfiles" / shared.config.name
    real.parent.mkdir()
    real.write_text("{}\n", encoding="utf-8")
    shared.config.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(real, shared.config)
    pointer = os.readlink(shared.config)
    shared.apm("install", "-g")  # user scope writes through the link (R45)
    assert "pkgb.sh" in real.read_text(encoding="utf-8")
    before, user_before = real.read_bytes(), shared.scope_state(user=True)

    result = shared.world.apm("install", cwd=shared.home, expect=None)

    assert result.returncode != 0, result.stdout + result.stderr
    assert shared.config.is_symlink() and os.readlink(shared.config) == pointer
    assert real.read_bytes() == before, "the linked shared config changed"
    assert shared.scope_state(user=True) == user_before
    assert shared.config.name in " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("kind", ["malformed", "dangling"])
@pytest.mark.parametrize("user", [False, True], ids=["project-uninstall", "user-uninstall"])
def test_unreadable_other_scope_lockfile_refuses_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, user: bool, kind: str
) -> None:
    """When the other scope's lockfile is unreadable or a dangling link, uninstall fails
    closed: it refuses, names the lockfile and changes nothing (#5595)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    other_lock = (shared.home if user else shared.user_dir) / "apm.lock.yaml"
    if kind == "malformed":
        other_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    else:
        other_lock.unlink()
        os.symlink(shared.home / "moved-away.lock.yaml", other_lock)
    hooks_dir = shared.config.parent / "hooks"
    watched = [
        shared.config,
        shared.sidecar,
        *(p for p in sorted(hooks_dir.rglob("*")) if p.is_file()),
        *(d / n for d in (shared.home, shared.user_dir) for n in ("apm.yml", "apm.lock.yaml")),
    ]

    def state() -> dict:
        return {
            p: ("link", os.readlink(p))
            if p.is_symlink()
            else (p.read_bytes() if p.exists() else None)
            for p in watched
        }

    before = state()

    args = ("uninstall", "-g", str(shared.pkgb)) if user else ("uninstall", str(shared.pkga))
    result = shared.world.apm(*args, cwd=shared.home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert state() == before
    assert str(other_lock) in output and "nothing was changed" in output, output


def _project_form(entries: list) -> list:
    return [entry for entry in entries if "CLAUDE_PROJECT_DIR" in json.dumps(entry)]


def _retire(shared: SharedWorld, *, user: bool, phase: str, package: Path):
    """Retire *package* from one scope by uninstall, or by dropping it and reinstalling."""
    if phase == "uninstall":
        return shared.apm(*(("uninstall", "-g") if user else ("uninstall",)), str(package))
    shared.drop_from_manifest(user=user)
    return shared.apm(*(("install", "-g") if user else ("install",)))


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("retiring", ["project", "user"])
@pytest.mark.parametrize("order", _ORDERS)
def test_same_package_in_both_scopes_each_retires_only_its_rendering(
    tmp_path: Path, apm_binary_path: Path, order: str, retiring: str, phase: str
) -> None:
    """pkga (a script hook) in the HOME project and at -g: both renderings coexist in the
    shared config, and each scope retires only its own; the shared script stays (#5595)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared._manifest(shared.user_dir, "user", shared.pkga)
    shared._manifest(shared.home, "home", shared.pkga)
    shared.install(order)
    entries, owned = shared.entries("pkga"), shared.owned("pkga")
    project, user = _project_form(entries), _user_form(entries)
    assert len(project) == 1 and len(user) == 1, f"one rendering per scope expected: {entries}"
    scripts = sorted(p for p in shared.home.joinpath(".claude").rglob("pkga.sh") if p.is_file())
    script_bytes = {p: p.read_bytes() for p in scripts}
    assert script_bytes
    retiring_user = retiring == "user"
    other_before = shared.scope_state(user=not retiring_user)

    _retire(shared, user=retiring_user, phase=phase, package=shared.pkga)

    kept = project if retiring_user else user
    assert shared.entries("pkga") == kept, "the retiring scope left its entry or took the other's"
    keep_rows = _project_form(owned) if retiring_user else _user_form(owned)
    assert shared.owned("pkga") == keep_rows, "the ownership rows do not match the kept entry"
    assert {p: p.read_bytes() for p in scripts if p.is_file()} == script_bytes, (
        "a script the other scope still records was deleted"
    )
    assert shared.scope_state(user=not retiring_user) == other_before


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize("shape", ["inline", "script"])
def test_user_retirement_keeps_the_home_projects_own_hooks(
    tmp_path: Path, apm_binary_path: Path, shape: str, order: str, phase: str
) -> None:
    """-g uninstall or drop keeps the HOME-rooted project's root-local (_local/<name>) hook.

    A root-local script makes the HOME lockfile record local_deployed_files, so
    it reads back a synthesized "." self-entry; that valid lockfile is never
    taken for an unreadable one (no false refusal).
    """
    shared = SharedWorld(tmp_path, apm_binary_path)
    marker = "home-root-local"
    hooks_dir = shared.home / ".apm" / "hooks"
    if shape == "script":
        write(hooks_dir / "scripts" / f"{marker}.sh", "#!/bin/bash\nexit 0\n")
        command = {"type": "command", "command": f"bash ./scripts/{marker}.sh"}
    else:
        command = {"type": "command", "command": f"echo {marker}"}
    root_hooks = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [command]}]}}
    write(hooks_dir / "home.json", json.dumps(root_hooks))
    shared.install(order)

    def own(rows: list) -> list:
        mine = [row for row in rows if marker in json.dumps(row)]
        return _project_form(mine) if shape == "script" else mine

    def state() -> tuple[list, list]:
        config = json.loads(shared.config.read_text(encoding="utf-8"))
        sidecar = json.loads(shared.sidecar.read_text(encoding="utf-8"))
        project_rows = [r for r in sidecar["PreToolUse"] if r["_apm_source"] == "_local/home"]
        return own(config["hooks"]["PreToolUse"]), own(project_rows)

    entries, owned = state()
    assert entries and owned, "the HOME project's own hook was not deployed"
    project_before = shared.scope_state(user=False)

    result = _retire(shared, user=True, phase=phase, package=shared.pkgb)

    assert result.returncode == 0, result.stdout + result.stderr
    assert state() == (entries, owned), "the project's own hook entry or row changed"
    assert shared.entries("pkgb") == []
    assert shared.scope_state(user=False) == project_before


def test_other_scope_targeting_elsewhere_protects_nothing_here(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """-g declares pkga for codex only: a HOME uninstall of pkga retires its Claude entry."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["codex"],
            "dependencies": {"apm": [str(shared.pkga)]},
            "executables": {"allow": {str(shared.pkga): {"hooks": True}}},
        },
        shared.user_dir / "apm.yml",
    )
    shared.install("project-first")
    assert shared.entries("pkga"), "pkga's Claude entry was not deployed"
    user_before = shared.scope_state(user=True)

    result = shared.apm("uninstall", str(shared.pkga))

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries("pkga") == [] and shared.owned("pkga") == []
    assert shared.scope_state(user=True) == user_before


_HOME_NOTE = "~/.apm/ primitives belong to the project rooted at your home directory"


def _home_root_local_hook(shared: SharedWorld, marker: str) -> None:
    """A script hook in the HOME project's own .apm/hooks, which is also ~/.apm/hooks."""
    hooks_dir = shared.home / ".apm" / "hooks"
    write(hooks_dir / "scripts" / f"{marker}.sh", "#!/bin/bash\nexit 0\n")
    command = {"type": "command", "command": f"bash ./scripts/{marker}.sh"}
    root_hooks = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [command]}]}}
    write(hooks_dir / "home.json", json.dumps(root_hooks))


@pytest.mark.parametrize("order", _ORDERS)
def test_home_root_local_hook_is_deployed_once_by_project_scope(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """#5646: ~/.apm/hooks is the HOME project's .apm/; -g never deploys it again.

    In either order the shared config holds exactly one entry for the hook, in
    the project form, owned by the project; the user lock claims none of it, and
    -g says once that the content is the project's.
    """
    shared = SharedWorld(tmp_path, apm_binary_path)
    marker = "home-only"
    _home_root_local_hook(shared, marker)
    commands = [("install",), ("install", "-g")]
    results = [
        shared.apm(*command) for command in (commands[::-1] if order == "user-first" else commands)
    ]
    user_result = results[1] if order == "project-first" else results[0]

    assert all(result.returncode == 0 for result in results), [r.stderr for r in results]
    entries = shared.entries(marker)
    assert len(entries) == 1, f"one entry expected: {entries}"
    assert "CLAUDE_PROJECT_DIR" in json.dumps(entries[0]), entries
    assert [row["_apm_source"] for row in shared.owned(marker)] == ["_local/home"]
    user_lock = (shared.user_dir / "apm.lock.yaml").read_text(encoding="utf-8")
    assert marker not in user_lock, user_lock
    output = " ".join((user_result.stdout + user_result.stderr).split())
    assert output.count(_HOME_NOTE) == 1, output

    before = shared.config.read_bytes()
    again = shared.apm("install", "-g")  # I2: converged, -g leaves the project's entry alone
    assert again.returncode == 0, again.stdout + again.stderr
    assert shared.config.read_bytes() == before


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_home_root_local_hook_survives_the_other_scopes_uninstall(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """#5646: uninstall in one scope removes only that scope's entries.

    A -g uninstall leaves the project's root-local entry byte-identical. A project
    uninstall re-integrates its remaining dependencies, not its root-local content,
    so the next `apm install` restores that entry; neither command ever leaves a
    user-form copy of it, and the other scope's package entry stays.
    """
    shared = SharedWorld(tmp_path, apm_binary_path)
    marker = "home-only"
    _home_root_local_hook(shared, marker)
    shared.install("project-first")
    entries = shared.entries(marker)
    assert len(entries) == 1, entries
    package, kept = (shared.pkga, "pkgb") if retiring == "project" else (shared.pkgb, "pkga")
    kept_entries, kept_rows = shared.entries(kept), shared.owned(kept)
    other_before = shared.scope_state(user=retiring == "project")

    args = (
        ("uninstall", str(package)) if retiring == "project" else ("uninstall", "-g", str(package))
    )
    result = shared.apm(*args)

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries(kept) == kept_entries, "the other scope's package entry changed"
    assert shared.owned(kept) == kept_rows, "the other scope's ownership rows changed"
    assert shared.scope_state(user=retiring == "project") == other_before  # I5
    assert shared.entries(package.name) == []
    if retiring == "user":
        assert shared.entries(marker) == entries, "the project's root-local entry changed"
        return
    assert all(entry == entries[0] for entry in shared.entries(marker)), shared.entries(marker)
    restored = shared.apm("install")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert shared.entries(marker) == entries, "exactly the project's entry is restored"


@pytest.mark.parametrize("ownership", ["sidecar", "legacy-inline"])
def test_upgrade_retires_the_user_scope_copy_of_a_home_root_local_hook(
    tmp_path: Path, apm_binary_path: Path, ownership: str
) -> None:
    """#5646 upgrade: v0.39.2 `-g` had replaced the HOME project's root-local entry with
    its own user-form copy and recorded the script in the user lock. The upgraded `-g`
    retires that copy and its lock row; the `apm install` its [i] line names restores
    exactly one entry, in project form (I1)."""
    from apm_cli.utils.yaml_io import load_yaml

    shared = SharedWorld(tmp_path, apm_binary_path)
    marker = "home-only"
    _home_root_local_hook(shared, marker)
    shared.install("project-first")
    (entry,) = shared.entries(marker)
    script = next(shared.home.joinpath(".claude").rglob(f"{marker}.sh"))
    # The v0.39.2 state: the shared config and sidecar hold -g's form; the user lock claims it.
    for path in (shared.config, shared.sidecar):
        path.write_text(
            path.read_text(encoding="utf-8").replace("${CLAUDE_PROJECT_DIR}", "$HOME"),
            encoding="utf-8",
        )
    assert "CLAUDE_PROJECT_DIR" not in json.dumps(shared.entries(marker)), shared.entries(marker)
    if ownership == "legacy-inline":
        # A config from before the sidecar: the marker sits on the entry itself.
        config = json.loads(shared.config.read_text(encoding="utf-8"))
        for row in config["hooks"]["PreToolUse"]:
            if f"{marker}.sh" in json.dumps(row):
                row["_apm_source"] = "_local/home"
        shared.config.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        shared.sidecar.unlink()
    user_lock = shared.user_dir / "apm.lock.yaml"
    data = load_yaml(user_lock)
    project_rows = load_yaml(shared.home / "apm.lock.yaml")["local_deployed_files"]
    data["local_deployed_files"] = sorted({*data.get("local_deployed_files", []), *project_rows})
    dump_yaml(data, user_lock)

    project_before = shared.scope_state(user=False)
    upgraded = shared.apm("install", "-g")

    output = " ".join((upgraded.stdout + upgraded.stderr).split())
    assert upgraded.returncode == 0, output
    assert shared.entries(marker) == [], "the -g copy of the project's hook was kept"
    assert marker not in user_lock.read_text(encoding="utf-8"), "the user lock still claims it"
    assert script.is_file(), "a script the project lock records was deleted"
    assert output.count(_HOME_NOTE) == 1, output
    assert "Kept " not in output, output  # a clean retirement keeps nothing
    assert shared.scope_state(user=False) == project_before  # I5

    restored = shared.apm("install")  # the [i] line's hint

    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert shared.entries(marker) == [entry], shared.entries(marker)


def test_home_project_audit_replays_its_hooks_only_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5646: the user-scope replay gate never hides a HOME project's own hooks-only
    ~/.apm/ from the project's audit: install, then audit --ci, is clean."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    _home_root_local_hook(shared, "home-only")
    installed = shared.apm("install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert len(shared.entries("home-only")) == 1

    audit = shared.world.apm("audit", "--ci", cwd=shared.home, expect=None)

    assert audit.returncode == 0, audit.stdout + audit.stderr


@pytest.mark.parametrize("change", ["changed", "removed"])
def test_same_named_manifests_never_pin_the_projects_stale_root_local_hook(
    tmp_path: Path, apm_binary_path: Path, change: str
) -> None:
    """#5646: with the HOME project and user manifests both named "home", user scope
    claims none of ~/.apm/ (install -g skips it), so a root-local inline hook the
    project changes or removes is retired, never kept as -g's."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared._manifest(shared.user_dir, "home", shared.pkgb)
    hooks_dir = shared.home / ".apm" / "hooks"

    def root_hook(command: str) -> None:
        entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
        write(hooks_dir / "home.json", json.dumps({"hooks": {"PreToolUse": [entry]}}))

    def commands() -> str:
        return shared.config.read_text(encoding="utf-8") if shared.config.exists() else ""

    root_hook("echo home-v1")
    shared.install("project-first")
    assert commands().count("echo home-v1") == 1, commands()

    if change == "changed":
        root_hook("echo home-v2")
    else:
        (hooks_dir / "home.json").unlink()
    result = shared.apm("install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "echo home-v1" not in commands(), "the project's stale root-local hook was kept"
    assert commands().count("echo home-v2") == (1 if change == "changed" else 0), commands()
