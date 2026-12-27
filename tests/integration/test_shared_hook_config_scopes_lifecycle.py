"""Two install scopes that share one merged hook config own their entries apart (#5595, #5658).

PROMISE: P-LAW-ownership.preserve_unowned -- a project rooted at the home
directory and user scope (``-g``) both merge hooks into
``~/.claude/settings.json``. Uninstall and prune in one scope remove only the
entries that scope's lockfile owns; the other scope's entries, its manifest and
lockfile stay byte-identical, and the shared file is never deleted while the
other scope still has entries in it (source: #5595 apm-scope:v1 record).
CELL: OP=uninstall|prune|install-orphan|audit SRC=local PRIM=hook(merged) SCOPE=project@HOME x user
ORDER=project-first|user-first TGT=claude|codex|gemini|cursor|antigravity
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.integration.cleanup_verdict import KEPT_FILE_NEXT_STEP, shared_entry_next_step
from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write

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

    def apm(self, *args: str, expect: int | None = 0):
        return self.world.apm(*args, cwd=self.home, expect=expect)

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

    def entries_matching(self, text: str) -> list[dict]:
        """The PreToolUse entries in the shared config whose JSON contains *text*."""
        if not self.config.exists():
            return []
        hooks = json.loads(self.config.read_text(encoding="utf-8")).get("hooks", {})
        return [e for e in hooks.get("PreToolUse", []) if text in json.dumps(e)]

    def owned(self, name: str) -> list[dict]:
        """The sidecar ownership rows for *name*'s entries."""
        if not self.sidecar.exists():
            return []
        rows = json.loads(self.sidecar.read_text(encoding="utf-8")).get("PreToolUse", [])
        return [row for row in rows if f"{name}.sh" in json.dumps(row)]


def _home_state(shared: SharedWorld) -> dict[str, object]:
    """Every entry under HOME (both scopes, apm_modules, hook scripts, every target root),
    by lstat: file bytes, link targets, directories, other kinds by type. A FIFO is never
    opened.
    ``.apm-local`` holds only the host lifecycle lock, which every command takes."""
    state: dict[str, object] = {}
    for path in sorted(shared.home.rglob("*")):
        relative = path.relative_to(shared.home).as_posix()
        if relative.split("/")[0] == ".apm-local":
            continue
        mode = os.lstat(path).st_mode
        if stat.S_ISLNK(mode):
            state[relative] = ("link", os.readlink(path))
        elif stat.S_ISREG(mode):
            state[relative] = path.read_bytes()
        elif stat.S_ISDIR(mode):
            state[relative] = ("dir",)
        else:
            state[relative] = ("special", stat.S_IFMT(mode))
    return state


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


_needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")


@pytest.mark.parametrize(
    "kind",
    [
        "malformed",
        "dangling",
        # A FIFO (or a link to one) is never waited on: it is unreadable (R122).
        pytest.param("fifo", marks=_needs_fifo),
        pytest.param("link-to-fifo", marks=_needs_fifo),
    ],
)
@pytest.mark.parametrize("user", [False, True], ids=["project-uninstall", "user-uninstall"])
def test_unreadable_other_scope_lockfile_refuses_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, user: bool, kind: str
) -> None:
    """When the other scope's lockfile is unreadable, a dangling link or not a regular
    file, uninstall fails closed: it refuses, names the lockfile and changes nothing
    (#5595); it never blocks on a FIFO (R122)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    other_lock = (shared.home if user else shared.user_dir) / "apm.lock.yaml"
    if kind == "malformed":
        other_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    elif kind == "dangling":
        other_lock.unlink()
        os.symlink(shared.home / "moved-away.lock.yaml", other_lock)
    elif kind == "fifo":
        other_lock.unlink()
        os.mkfifo(other_lock)
    else:
        other_lock.unlink()
        os.mkfifo(tmp_path / "pipe")
        os.symlink(tmp_path / "pipe", other_lock)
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
            else ("fifo" if p.is_fifo() else (p.read_bytes() if p.exists() else None))
            for p in watched
        }

    before = state()
    home_before = _home_state(shared)

    args = ("uninstall", "-g", str(shared.pkgb)) if user else ("uninstall", str(shared.pkga))
    result = shared.world.apm(*args, cwd=shared.home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert state() == before
    assert _home_state(shared) == home_before, "a refused command left a change"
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

    Either scope's uninstall leaves the project's root-local entry byte-identical
    (#5655), never adds a user-form copy of it, and keeps the other scope's
    package entry, rows, manifest and lock.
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
    # Either scope's uninstall leaves the project's root-local entry byte-identical (#5655).
    assert shared.entries(marker) == entries, "the project's root-local entry changed"


_KEPT_LINE = "[!] Kept the hook entries in .claude/settings.json"


@pytest.mark.parametrize(
    "command",
    [
        "bash ~/mine/b.sh",
        # Lookalikes of the project's recorded pkga script: never the project's.
        "bash $HOME/.claude/hooks/pkga/scripts/pkga.sh.bak",
        "bash /tmp/.claude/hooks/pkga/scripts/pkga.sh",
    ],
    ids=["own-script", "backup-name", "other-root"],
)
@pytest.mark.parametrize("record", ["missing", "corrupt"])
def test_user_scope_still_names_the_users_entry_in_a_shared_config(
    tmp_path: Path, apm_binary_path: Path, record: str, command: str
) -> None:
    """R133 + #5646: in the config a HOME project shares with -g, the R133 file-level
    note skips only entries running a script the project's lock records (its entries,
    not -g's to name), matched by whole resolved path. The user's own entry, running a
    script no scope records or a lookalike of the project's, is still named once.
    (An unreadable project lockfile stops -g before any merge, nothing changed, so
    it never reaches this note.)"""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    doc = json.loads(shared.config.read_text(encoding="utf-8"))
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    doc["hooks"].setdefault("PreToolUse", []).append(mine)
    shared.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    if record == "corrupt":
        # #7843: refused by name with the shared config untouched, until the printed step.
        shared.sidecar.write_text("{not json", encoding="utf-8")
        before = shared.config.read_bytes()
        refused = shared.world.apm("install", "-g", cwd=shared.home, expect=None)
        refusal = " ".join((refused.stdout + refused.stderr).split())
        assert refused.returncode != 0, refusal
        assert "Fix or remove" in refusal and shared.sidecar.name in refusal, refusal
        assert shared.config.read_bytes() == before
    shared.sidecar.unlink()

    result = shared.apm("install", "-g")

    output = " ".join((result.stdout + result.stderr).split())
    assert output.count(_KEPT_LINE) == 1, output
    assert shared.entries_matching(command) == [mine], shared.config.read_text("utf-8")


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


def _unshared_hook_target() -> str:
    """A target whose user root differs from its project root, from the owner table."""
    return next(
        name
        for name, profile in sorted(KNOWN_TARGETS.items())
        if name in _MERGE_HOOK_TARGETS
        and (user := profile.for_scope(user_scope=True)) is not None
        and not os.path.isabs(str(user.root_dir))
        and user.root_dir != profile.root_dir
    )


def test_an_unreadable_user_lock_never_blocks_a_prune_of_unshared_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5678 review (R184e): a HOME project whose targets share no merged hook config with
    user scope prunes while the user lockfile is unreadable; the user scope's
    ~/.claude/settings.json it never reconciles does not block it and stays byte-identical."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.apm("install", "-g")
    target = _unshared_hook_target()
    dump_yaml(
        {"name": "home", "version": "1.0.0", "targets": [target], "dependencies": {"apm": []}},
        shared.home / "apm.yml",
    )
    user_lock = shared.user_dir / "apm.lock.yaml"
    user_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    watched = [shared.config, shared.sidecar, user_lock, shared.user_dir / "apm.yml"]
    before = {path: path.read_bytes() for path in watched}

    result = shared.world.apm("prune", cwd=shared.home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "another install scope shares" not in output, output
    assert {path: path.read_bytes() for path in watched} == before


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


@pytest.mark.parametrize(
    ("case", "refuses"),
    [
        ("shared-hook-package", True),
        ("hookless-package-shared-target", True),
        ("unshared-target", False),
        ("nothing-to-prune", False),
    ],
)
def test_prune_under_a_corrupt_user_lock_refuses_only_a_shared_reconcile(
    tmp_path: Path, apm_binary_path: Path, case: str, refuses: bool
) -> None:
    """R188 interplay of #5602 (a prune that prunes nothing never refuses, R132r), #5595
    (a shared config whose other lock is unreadable refuses) and #5622 (only the configs
    prune reconciles count). With a corrupt user lock, prune refuses byte-identical when it
    reconciles the shared claude config for a pruned package, hooks or not; it proceeds when
    it prunes only an unshared target's package (changes stay in the project's own write
    set) or prunes nothing (no file under HOME changes)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    target = _unshared_hook_target() if case == "unshared-target" else _TARGET
    package = shared.pkga
    if case in ("hookless-package-shared-target", "nothing-to-prune"):
        package = shared.world.isolated.package_root / "pkgc"
        write(package / "apm.yml", "name: pkgc\nversion: 1.0.0\n")
        write(
            package / ".apm" / "instructions" / "c.instructions.md", "---\napplyTo: '**'\n---\nC\n"
        )
    manifest = {"name": "home", "version": "1.0.0", "targets": [target]}
    declared = {"dependencies": {"apm": [str(package)]}}
    allow = {"executables": {"allow": {str(package): {"hooks": True}}}}
    dump_yaml({**manifest, **declared, **allow}, shared.home / "apm.yml")
    shared.apm("install")
    shared.apm("install", "-g")
    if case != "nothing-to-prune":
        dump_yaml({**manifest, "dependencies": {"apm": []}}, shared.home / "apm.yml")
    user_lock = shared.user_dir / "apm.lock.yaml"
    user_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    before = _tree_bytes(shared.home)

    result = shared.world.apm("prune", cwd=shared.home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    after = _tree_bytes(shared.home)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    if refuses:
        assert result.returncode == 1, output
        # #5645 (I9): ONE refusal line naming the config, the lockfile and the remedy.
        assert output.count("another install scope shares") == 1, output
        assert "Refusing to clean a hook config" not in output, output
        assert changed == set(), sorted(changed)
        return
    assert result.returncode == 0, output
    assert "another install scope shares" not in output, output
    if case == "nothing-to-prune":
        assert changed == set(), sorted(changed)
        return
    root = str(KNOWN_TARGETS[target].root_dir).rstrip("/") + "/"
    own = [
        path
        for path in changed
        if path == "apm.lock.yaml"
        # This deploy's own receipts in the machine store retire with its files.
        or path.startswith(("apm_modules/", root, ".apm/deployment-receipts/"))
    ]
    assert sorted(changed) == sorted(own), sorted(changed)
    assert not changed & {".apm/apm.yml", ".apm/apm.lock.yaml"}, sorted(changed)
    assert any(path.startswith(root) for path in changed), "the pruned package was not cleaned"


# -- #5595 amended record (7295155713): ownership comes from the recording scope ----------


def _inline_package(root: Path, name: str, command: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))


def _runs(config: Path, needle: str) -> bool:
    return config.exists() and needle in config.read_text(encoding="utf-8")


def _rows(path: Path, needle: str, *, config: bool) -> list:
    """The PreToolUse entries (config) or ownership rows (sidecar) mentioning *needle*."""
    if not path.exists():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    rows = (doc.get("hooks", {}) if config else doc).get("PreToolUse", [])
    return [row for row in rows if needle in json.dumps(row)]


_PROJECT_DIR_TEXTS = {
    "dollar": 'echo "$CLAUDE_PROJECT_DIR" > /dev/null # pkgg-marker',
    "braced": 'echo "${CLAUDE_PROJECT_DIR}" > /dev/null # pkgg-marker',
    "settings-path": "echo .claude/settings.json > /dev/null # pkgg-marker",
}


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("text", sorted(_PROJECT_DIR_TEXTS))
def test_a_user_hook_naming_the_project_dir_stays_a_user_entry(
    tmp_path: Path, apm_binary_path: Path, text: str, phase: str
) -> None:
    """(1) dl1: a -g-only hook whose command names the project dir or .claude/ is kept,
    with its ownership row, when the HOME project retires pkga, and removed by the -g
    uninstall: its text never decides its scope."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgg = shared.world.isolated.package_root / "pkgg"
    _inline_package(pkgg, "pkgg", _PROJECT_DIR_TEXTS[text])
    shared._manifest(shared.user_dir, "user", pkgg)
    shared.install("user-first")
    g_entries = _rows(shared.config, "pkgg-marker", config=True)
    g_rows = _rows(shared.sidecar, "pkgg-marker", config=False)
    assert len(g_entries) == 1 and len(g_rows) == 1, "pkgg's -g entry or row is missing"
    assert shared.entries("pkga") and shared.owned("pkga")
    user_before = shared.scope_state(user=True)

    result = _retire(shared, user=False, phase=phase, package=shared.pkga)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(shared.config, "pkgg-marker", config=True) == g_entries, (
        "a HOME retirement deleted or changed the -g-only entry (#5650)"
    )
    assert _rows(shared.sidecar, "pkgg-marker", config=False) == g_rows, (
        "a HOME retirement deleted or changed the -g ownership row (#5650)"
    )
    assert shared.entries("pkga") == [] and shared.owned("pkga") == []
    assert shared.scope_state(user=True) == user_before
    home_after = shared.scope_state(user=False)["apm.lock.yaml"] or b""
    assert b"pkga" not in home_after, "the HOME lockfile still records pkga"
    assert "pkgg-marker" not in result.stdout + result.stderr, "the kept -g entry was named"

    shared.apm("uninstall", "-g", str(pkgg))

    assert not _runs(shared.config, "pkgg-marker"), "the -g uninstall left its own entry"


_FLIPS = [
    ("same", "user", "uninstall"),
    ("same", "user", "cleanup"),
    ("same", "project", "uninstall"),
    ("same", "project", "cleanup"),
    ("distinct", "user", "uninstall"),
    ("distinct", "project", "uninstall"),
    ("distinct", "user", "prune"),
]


@pytest.mark.parametrize(("pkgs", "flipped", "action"), _FLIPS, ids=["-".join(f) for f in _FLIPS])
def test_a_targets_edit_without_reinstall_keeps_the_other_scopes_entries(
    tmp_path: Path, apm_binary_path: Path, pkgs: str, flipped: str, action: str
) -> None:
    """(2) dl2: one scope's manifest flips claude to codex without a reinstall; its
    recorded Claude entries still belong to it, so the other scope's uninstall, drop
    cleanup or prune keeps them."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    flipped_user = flipped == "user"
    if pkgs == "same":
        shared._manifest(shared.user_dir, "user", shared.pkga)
        kept_name = retired_name = "pkga"
    else:
        kept_name, retired_name = ("pkgb", "pkga") if flipped_user else ("pkga", "pkgb")
    shared.install("project-first")
    own_form = _user_form if flipped_user else _project_form
    entries = own_form(shared.entries(kept_name))
    owned = own_form(shared.owned(kept_name))
    assert entries and owned, "the flipped scope deployed nothing"
    manifest = (shared.user_dir if flipped_user else shared.home) / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("- claude", "- codex"), encoding="utf-8"
    )
    flipped_before = shared.scope_state(user=flipped_user)
    package = shared.pkga if retired_name == "pkga" else shared.pkgb

    if action == "prune":
        shared.drop_from_manifest(user=not flipped_user)
        result = shared.apm("prune")
    else:
        phase = "uninstall" if action == "uninstall" else "drop"
        result = _retire(shared, user=not flipped_user, phase=phase, package=package)

    assert result.returncode == 0, result.stdout + result.stderr
    if pkgs == "same":
        assert shared.entries("pkga") == entries, "a rendering survived or the kept one changed"
        assert shared.owned("pkga") == owned
    else:
        assert shared.entries(retired_name) == []
        _assert_other_scope_kept(
            shared,
            kept=kept_name,
            before=flipped_before,
            entries=entries,
            owned=owned,
            user=flipped_user,
        )
    assert shared.scope_state(user=flipped_user) == flipped_before


_PRUNE_TARGETS = sorted(
    name for name in _MERGE_HOOK_TARGETS if name in {"codex", "gemini", "cursor", "antigravity"}
)


@pytest.mark.parametrize("user", [False, True], ids=["project-prune", "user-orphan-install"])
@pytest.mark.parametrize("target", _PRUNE_TARGETS)
def test_prune_keeps_the_other_scopes_entries_on_every_merged_target(
    tmp_path: Path, apm_binary_path: Path, target: str, user: bool
) -> None:
    """(3) Removing one scope's package keeps the other scope's entry on each merged target,
    whether both scopes share the config file or not."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    packages = {name: world.isolated.package_root / name for name in ("pkga", "pkgb")}
    for name, root in packages.items():
        _inline_package(root, name, f"echo {name}-marker")
    profile = KNOWN_TARGETS[target]
    config_name = _MERGE_HOOK_TARGETS[target].config_filename
    project_config = home / profile.root_dir / config_name
    user_config = home / profile.for_scope(user_scope=True).root_dir / config_name
    for config in (project_config, user_config):
        config.parent.mkdir(parents=True, exist_ok=True)

    def manifest(directory: Path, name: str, package: Path | None) -> None:
        deps = [str(package)] if package else []
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": [target],
                "dependencies": {"apm": deps},
                "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
            },
            directory / "apm.yml",
        )

    manifest(home, "home", packages["pkga"])
    manifest(user_dir, "user", packages["pkgb"])
    world.apm("install", cwd=home)
    world.apm("install", "-g", cwd=home)
    # A target that offers no hooks at user scope (antigravity) deploys pkgb nowhere.
    user_hooks = "hooks" not in profile.unsupported_user_primitives
    assert _runs(project_config, "pkga-marker")
    if user_hooks:
        assert _runs(user_config, "pkgb-marker"), f"{target}: -g did not deploy pkgb's hook"
    else:
        # This target offers no hooks at user scope: -g deploys pkgb's hook NOWHERE.
        deployed = [
            p
            for p in home.rglob("*.json")
            if "apm_modules" not in p.parts and _runs(p, "pkgb-marker")
        ]
        assert deployed == [], f"{target}: -g deployed a hook it does not offer: {deployed}"
    gone, kept, kept_config = (
        ("pkgb", "pkga", project_config) if user else ("pkga", "pkgb", user_config)
    )
    kept_bytes = kept_config.read_bytes() if kept_config.exists() else None

    if user:
        manifest(user_dir, "user", None)
        world.apm("install", "-g", cwd=home)
    else:
        manifest(home, "home", None)
        world.apm("prune", cwd=home)

    if user_hooks or kept == "pkga":
        assert _runs(kept_config, f"{kept}-marker"), (
            f"{target}: the other scope's entry was removed"
        )
    assert not _runs(project_config, f"{gone}-marker") and not _runs(
        user_config, f"{gone}-marker"
    ), f"{target}: the pruned scope left its entry"
    if project_config != user_config:
        after = kept_config.read_bytes() if kept_config.exists() else None
        assert after == kept_bytes, f"{target}: the other scope's file changed"


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("target", _PRUNE_TARGETS)
def test_a_no_op_prune_ignores_a_link_apm_never_wrote(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A linked hook config with no APM entry is not refused by a prune that has nothing to do."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    profile = KNOWN_TARGETS[target]
    config = world.project / profile.root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    config.parent.mkdir(parents=True, exist_ok=True)
    real = tmp_path / "dotfiles" / config.name
    write(real, '{"hooks": {}}\n')
    os.symlink(real, config)
    dump_yaml(
        {"name": "proj", "version": "1.0.0", "targets": [target], "dependencies": {"apm": []}},
        world.project / "apm.yml",
    )
    pointer, before = os.readlink(config), real.read_bytes()

    result = world.apm("prune", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert config.is_symlink() and os.readlink(config) == pointer
    assert real.read_bytes() == before


def _mark_inline(events: dict, marker: str) -> None:
    """Put a legacy inline ``_apm_source`` where APM wrote it: on each event-level entry
    running pkga's command (the matcher group on nested formats, never its handler)."""
    for entries in events.values():
        for entry in entries:
            if "pkga-marker" in json.dumps(entry):
                entry["_apm_source"] = marker


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("record", ["sidecar", "legacy-inline"])
@pytest.mark.parametrize("target", _PRUNE_TARGETS)
def test_prune_refuses_a_linked_config_holding_this_scopes_entry(
    tmp_path: Path, apm_binary_path: Path, target: str, record: str
) -> None:
    """(3) Positive twin of the no-op cell: a linked merged config holding this scope's APM
    entry (a sidecar row, or a legacy inline marker with no sidecar) makes prune refuse
    before any change: exit 1, the link named, every byte unchanged."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    pkga = world.isolated.package_root / "pkga"
    _inline_package(pkga, "pkga", "echo pkga-marker")
    config = (
        world.project / KNOWN_TARGETS[target].root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    )
    sidecar = config.parent / _APM_HOOKS_SIDECAR

    def manifest(deps: list[str]) -> None:
        dump_yaml(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": [target],
                "dependencies": {"apm": deps},
                "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
            },
            world.project / "apm.yml",
        )

    manifest([str(pkga)])
    world.apm("install")
    assert _runs(config, "pkga-marker"), f"{target}: pkga's hook was not deployed"
    if record == "sidecar":
        assert sidecar.is_file(), f"{target}: no ownership sidecar was written"
    elif sidecar.is_file():
        rows = json.loads(sidecar.read_text(encoding="utf-8"))
        (marker,) = {row["_apm_source"] for row in _marked_rows(rows)}
        doc = json.loads(config.read_text(encoding="utf-8"))
        _mark_inline(doc[_MERGE_HOOK_TARGETS[target].event_container_key], marker)
        write(config, json.dumps(doc, indent=2) + "\n")
        sidecar.unlink()
    if record == "legacy-inline":
        assert not sidecar.exists() and '"_apm_source"' in config.read_text(encoding="utf-8")
    real = tmp_path / "dotfiles" / config.name
    real.parent.mkdir(parents=True)
    shutil.move(config, real)
    os.symlink(real, config)
    manifest([])
    before, real_before, pointer = (
        tree_digest(world.project),
        real.read_bytes(),
        os.readlink(config),
    )
    modules = sorted(p.name for p in (world.project / "apm_modules").rglob("*"))

    result = world.apm("prune", expect=None)
    text = " ".join((result.stdout + result.stderr).split())

    assert result.returncode == 1, text
    shown = f"{KNOWN_TARGETS[target].root_dir}/{config.name}"
    assert text.count(f"Refusing to rewrite a linked hook config: {shown}") == 1, text
    assert "nothing was changed" in text, text
    assert config.is_symlink() and os.readlink(config) == pointer
    assert real.read_bytes() == real_before
    assert tree_digest(world.project) == before
    assert sorted(p.name for p in (world.project / "apm_modules").rglob("*")) == modules


def _marked_rows(value: object):
    if isinstance(value, dict):
        if "_apm_source" in value:
            yield value
        for item in value.values():
            yield from _marked_rows(item)
    elif isinstance(value, list):
        for item in value:
            yield from _marked_rows(item)


def test_prune_of_an_orphan_with_a_corrupt_sidecar_keeps_it_and_names_it_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R132r G2(b): pkga is orphaned but its ownership sidecar is corrupt. Keeping its
    entry is housekeeping (class 3): prune exits 0, names the sidecar in exactly one
    [!] line with a remedy, and the entry and the sidecar bytes stay (R134)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.apm("install")
    entries = shared.entries("pkga")
    assert entries, "pkga's entry was not deployed"
    shared.sidecar.write_text("{not json", encoding="utf-8")
    sidecar_bytes = shared.sidecar.read_bytes()
    shared.drop_from_manifest(user=False)

    result = shared.apm("prune")
    text = " ".join((result.stdout + result.stderr).split())

    assert result.returncode == 0, text
    warned = [part for part in text.split("[!]")[1:] if "apm-hooks.json" in part]
    assert len(warned) == 1, text
    assert "manually" in warned[0] or "apm " in warned[0], f"no remedy: {warned[0]}"
    assert "Traceback" not in text, text
    assert shared.entries("pkga") == entries, "the unprovable entry was removed"
    assert shared.sidecar.read_bytes() == sidecar_bytes


@pytest.mark.parametrize("how", ["edit-in-place", "new-path"])
@pytest.mark.parametrize("changing", ["project", "user"])
def test_an_inline_copy_is_retired_only_when_no_scope_ships_it(
    tmp_path: Path, apm_binary_path: Path, changing: str, how: str
) -> None:
    """#5641: both scopes hold inline X; one scope updates to Y -> {X (other), Y (changer)};
    the other scope's uninstall then removes X and keeps Y."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgc = shared.world.isolated.package_root / "pkgc"
    _inline_package(pkgc, "pkgc", "echo pkgc-x")
    shared._manifest(shared.home, "home", pkgc)
    shared._manifest(shared.user_dir, "user", pkgc)
    shared.install("project-first")

    def commands() -> list[str]:
        config = json.loads(shared.config.read_text(encoding="utf-8"))
        entries = config.get("hooks", {}).get("PreToolUse", [])
        found = [
            h["command"] for e in entries for h in e.get("hooks", []) if "pkgc-" in json.dumps(h)
        ]
        return sorted(found)

    def owned() -> list[str]:
        if not shared.sidecar.exists():
            return []
        rows = json.loads(shared.sidecar.read_text(encoding="utf-8")).get("PreToolUse", [])
        return sorted(
            h["command"] for r in rows for h in r.get("hooks", []) if "pkgc-" in json.dumps(h)
        )

    assert commands() == ["echo pkgc-x"], "both scopes render X alike: one entry"

    # The changing scope's installed copy moves to Y; the other scope keeps X installed.
    # new-path: the same package name at a new local path (the same hook marker).
    changer_is_user = changing == "user"
    if how == "edit-in-place":
        _inline_package(pkgc, "pkgc", "echo pkgc-y")
    else:
        moved = shared.world.isolated.package_root / "packages-y" / "pkgc"
        _inline_package(moved, "pkgc", "echo pkgc-y")
        directory = shared.user_dir if changer_is_user else shared.home
        shared._manifest(directory, "user" if changer_is_user else "home", moved)
    shared.apm(*(("install", "-g") if changer_is_user else ("install",)))
    assert commands() == ["echo pkgc-x", "echo pkgc-y"], "the other scope's X must stay"
    assert owned() == ["echo pkgc-x", "echo pkgc-y"]
    changer_before = shared.scope_state(user=changer_is_user)

    # The other scope retires: X (only it still ships X) goes, Y (the changer's) stays.
    result = shared.world.apm(
        *(("uninstall",) if changer_is_user else ("uninstall", "-g")),
        str(pkgc),
        cwd=shared.home,
        expect=None,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert commands() == ["echo pkgc-y"], "X outlived every scope that ships it, or Y was lost"
    assert owned() == ["echo pkgc-y"]
    assert shared.scope_state(user=changer_is_user) == changer_before


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_an_inline_copy_whose_other_source_is_unreadable_is_kept_and_named(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """#5641 (R130): the other scope's installed copy is gone, so APM cannot tell whether
    it still ships the shared inline entry: uninstall keeps it, names it once with the
    reason and a remedy, exits 1 (partial outcome), and commits the rest."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgc = shared.world.isolated.package_root / "pkgc"
    _inline_package(pkgc, "pkgc", "echo pkgc-x")
    shared._manifest(shared.home, "home", pkgc)
    shared._manifest(shared.user_dir, "user", pkgc)
    shared.install("project-first")
    retiring_user = retiring == "user"
    other_dir = shared.home if retiring_user else shared.user_dir
    _remove_installed_copy(other_dir)
    config_before = shared.config.read_bytes()
    owned_before = shared.owned("pkgc")
    other_before = shared.scope_state(user=not retiring_user)

    args = ("uninstall", "-g") if retiring_user else ("uninstall",)
    result = shared.world.apm(*args, str(pkgc), cwd=shared.home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    named = [
        line
        for line in output.splitlines()
        if line.lstrip().startswith("[!]") and "echo pkgc-x" in line
    ]
    assert len(named) == 1, output
    assert "cannot be read" in named[0] and "Reinstall the package" in output, output
    assert shared.config.read_bytes() == config_before, "the kept entry or the config changed"
    assert shared.owned("pkgc") == owned_before, "the kept entry's ownership row changed"
    assert shared.scope_state(user=not retiring_user) == other_before
    # The rest of the retirement commits: the retiring scope no longer declares or locks pkgc.
    retiring_dir = shared.user_dir if retiring_user else shared.home
    declared = (load_yaml(retiring_dir / "apm.yml") or {}).get("dependencies", {}).get("apm") or []
    assert not any("pkgc" in str(dep) for dep in declared), declared
    lock_path = retiring_dir / "apm.lock.yaml"
    locked = (load_yaml(lock_path) or {}).get("dependencies", []) if lock_path.exists() else []
    assert not any("pkgc" in json.dumps(row) for row in locked or []), locked


def _both_ship_inline_x(tmp_path: Path, apm_binary_path: Path) -> tuple[SharedWorld, Path]:
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgc = shared.world.isolated.package_root / "pkgc"
    _inline_package(pkgc, "pkgc", "echo pkgc-x")
    shared._manifest(shared.home, "home", pkgc)
    shared._manifest(shared.user_dir, "user", pkgc)
    shared.install("project-first")
    assert shared.entries_matching("pkgc-x")
    return shared, pkgc


def _remove_installed_copy(scope_dir: Path) -> None:
    """Make the scope's installed pkgc copy unreadable (missing): its claims are unknown."""
    installed = sorted((scope_dir / "apm_modules").rglob("pkgc.json"))
    assert installed, "the scope's installed pkgc copy was not found"
    shutil.rmtree(installed[0].parents[2])  # .../pkgc/.apm/hooks/pkgc.json


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_an_inline_copy_the_other_scope_no_longer_ships_any_hook_for_is_removed(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """AUD (A): the other scope updated pkgc to a hook-less version (readable, no hooks):
    nothing claims X any more, so the retiring uninstall removes it and succeeds."""
    shared, pkgc = _both_ship_inline_x(tmp_path, apm_binary_path)
    retiring_user = retiring == "user"
    hookless = shared.world.isolated.package_root / "hookless" / "pkgc"
    write(hookless / "apm.yml", "name: pkgc\nversion: 2.0.0\n")
    other_dir = shared.home if retiring_user else shared.user_dir
    shared._manifest(other_dir, "home" if retiring_user else "user", hookless)
    shared.apm(*(("install",) if retiring_user else ("install", "-g")))
    assert shared.entries_matching("pkgc-x"), "X must survive while the retiring scope ships it"

    result = shared.world.apm(
        *(("uninstall", "-g") if retiring_user else ("uninstall",)),
        str(pkgc),
        cwd=shared.home,
        expect=None,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "pkgc-x" not in shared.config.read_text(encoding="utf-8"), "X outlived its scopes"


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_a_corrupt_hook_file_in_the_other_scopes_copy_keeps_and_names_the_entry(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """AUD (A): a corrupt hook file beside a good one makes the other scope's claims unknown:
    the shared inline entry is kept and named once, and uninstall exits 1 (fail closed)."""
    shared, pkgc = _both_ship_inline_x(tmp_path, apm_binary_path)
    retiring_user = retiring == "user"
    other_dir = shared.home if retiring_user else shared.user_dir
    installed = sorted((other_dir / "apm_modules").rglob("pkgc.json"))
    assert installed, "the other scope's installed copy was not found"
    write(installed[0].parent / "broken.json", "{not json")
    config_before = shared.config.read_bytes()
    owned_before = shared.owned("pkgc")
    other_before = shared.scope_state(user=not retiring_user)

    args = ("uninstall", "-g") if retiring_user else ("uninstall",)
    result = shared.world.apm(*args, str(pkgc), cwd=shared.home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    named = [
        line
        for line in output.splitlines()
        if line.lstrip().startswith("[!]") and "echo pkgc-x" in line
    ]
    assert len(named) == 1 and "cannot be read" in named[0], output
    assert "Reinstall the package" in output, output  # the remedy
    assert shared.config.read_bytes() == config_before
    assert shared.owned("pkgc") == owned_before, "the kept entry's ownership row changed"
    assert shared.scope_state(user=not retiring_user) == other_before


def test_a_dropped_target_keep_is_named_as_kept_not_as_an_unreadable_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """AUD (B): the project drops claude while the other scope's copy is unreadable: the
    shared inline entry is kept and named once as kept, never as an unreadable config."""
    shared, _pkgc = _both_ship_inline_x(tmp_path, apm_binary_path)
    _remove_installed_copy(shared.user_dir)
    manifest = load_yaml(shared.home / "apm.yml")
    manifest["targets"] = ["codex"]
    dump_yaml(manifest, shared.home / "apm.yml")
    config_before = shared.config.read_bytes()

    result = shared.world.apm("install", cwd=shared.home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output  # R132r class 3: housekeeping keep, exit 0
    # The install tree may also list the entry; the kept notice is the one [!] line.
    named = [
        line
        for line in output.splitlines()
        if line.lstrip().startswith("[!]") and "echo pkgc-x" in line
    ]
    assert len(named) == 1 and "Kept" in named[0], output
    assert "Reinstall the package" in output, output  # the remedy
    assert "unreadable or malformed" not in output and "unreadable config" not in output, output
    assert shared.config.read_bytes() == config_before


@pytest.mark.parametrize("kind", ["malformed", "dangling"])
@pytest.mark.parametrize("installing", ["project", "user"])
def test_install_refuses_while_the_other_scopes_lockfile_is_unreadable(
    tmp_path: Path, apm_binary_path: Path, installing: str, kind: str
) -> None:
    """T1 (R130 class 2, state unknown): install in one scope while the other scope's
    lockfile is unreadable never touches the shared config: it refuses before any write,
    names the lockfile once with a remedy, exits 1 and changes nothing."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared._manifest(shared.user_dir, "user", shared.pkga)
    shared.install("project-first")
    installing_user = installing == "user"
    other_lock = (shared.home if installing_user else shared.user_dir) / "apm.lock.yaml"
    if kind == "malformed":
        other_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    else:
        other_lock.unlink()
        os.symlink(shared.home / "moved-away.lock.yaml", other_lock)
    # The installing scope changes something, so a merge would rewrite the shared config.
    _hook_package(shared.pkgb, "pkgb")
    directory = shared.user_dir if installing_user else shared.home
    shared._manifest(directory, "user" if installing_user else "home", shared.pkgb)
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
    home_before = _home_state(shared)

    args = ("install", "-g") if installing_user else ("install",)
    result = shared.world.apm(*args, cwd=shared.home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert state() == before, "a refused install changed state"
    assert _home_state(shared) == home_before, "a refused command left a change"
    assert output.count(str(other_lock)) == 1, output
    assert "nothing was changed" in output and "aside" in output, output  # remedy


def _bash_key_package(root: Path, command: str) -> None:
    write(root / "apm.yml", "name: pkgd\nversion: 1.0.0\n")
    hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "bash": command}]}]}
    write(root / ".apm" / "hooks" / "pkgd.json", json.dumps({"hooks": hooks}))


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_an_inline_bash_key_copy_the_other_scope_ships_is_kept(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """T2 (data loss): a source declaring its command under "bash" still ships it, so the
    other scope's identical inline entry stays when one scope uninstalls (exit 0)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgd = shared.world.isolated.package_root / "pkgd"
    _bash_key_package(pkgd, "echo pkgd-b")
    shared._manifest(shared.home, "home", pkgd)
    shared._manifest(shared.user_dir, "user", pkgd)
    shared.install("project-first")
    entries = shared.entries_matching("pkgd-b")
    assert entries, "the bash-key hook was not deployed"
    retiring_user = retiring == "user"
    other_before = shared.scope_state(user=not retiring_user)

    result = shared.world.apm(
        *(("uninstall", "-g") if retiring_user else ("uninstall",)),
        str(pkgd),
        cwd=shared.home,
        expect=None,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries_matching("pkgd-b") == entries, "the other scope's entry was removed"
    assert shared.scope_state(user=not retiring_user) == other_before


def test_a_renamed_home_project_keeps_its_root_local_hook_through_a_user_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5654 thread (root-local marker recovery): the HOME project installs its root-local
    hook as _local/home, then renames its manifest without reinstalling. `uninstall -g`
    of a user dependency keeps that entry and row byte-identical, never duplicates it,
    and leaves no command pointing at a missing script."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    marker = "home-only"
    _home_root_local_hook(shared, marker)
    shared.install("project-first")
    entries, rows = shared.entries(marker), shared.owned(marker)
    assert len(entries) == 1 and [row["_apm_source"] for row in rows] == ["_local/home"]
    shared._manifest(shared.home, "house", shared.pkga)  # renamed, not reinstalled
    project_before = shared.scope_state(user=False)

    result = shared.apm("uninstall", "-g", str(shared.pkgb))

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries("pkgb") == []
    assert shared.entries(marker) == entries, "the renamed project's hook was lost"
    assert shared.owned(marker) == rows
    assert shared.scope_state(user=False) == project_before
    home = str(shared.home)
    text = shared.config.read_text(encoding="utf-8")
    text = text.replace("${CLAUDE_PROJECT_DIR}", home).replace("$HOME", home)
    scripts = re.findall(r"/[^\s\"']+\.sh", text)
    assert scripts and all(Path(script).is_file() for script in scripts), scripts


# -- audit (#5658) ---------------------------------------------------------------


def _audit(shared: SharedWorld, *, user: bool):
    """``apm audit --ci`` for one scope; user scope is audited from ``$APM_HOME``.

    ``apm audit`` has no scope flag: run from the user metadata workspace it
    audits user scope (core/scope.py ``get_workspace_deploy_root``; docs
    reference/cli/audit.md).
    """
    cwd = shared.user_dir if user else shared.home
    return shared.world.apm("audit", "--ci", "--no-policy", cwd=cwd, expect=None)


def _audit_state(shared: SharedWorld) -> tuple:
    """The bytes audit must never write: the shared config, its sidecar, both scopes' files."""
    return (
        shared.config.read_bytes(),
        shared.sidecar.read_bytes(),
        shared.scope_state(user=False),
        shared.scope_state(user=True),
    )


_REMEDY = re.compile(r"\bapm [a-z][a-z-]*(?: (?:-g|--global))?")


def _remedies(result) -> set[str]:
    """The ``apm <command>`` remediations a failed command names on its [i]/[x]/Tip lines."""
    lines = (result.stdout + result.stderr).splitlines()
    marked = [line for line in lines if "[i]" in line or "[x]" in line or "Tip:" in line]
    return {match.group(0) for line in marked for match in _REMEDY.finditer(line)}


def _assert_frozen_agrees(shared: SharedWorld, audits: dict) -> None:
    """I3: per scope, install --frozen exits 0 iff audit --ci did, naming the same remediation.

    Run after the audits (frozen may write); the other scope first, so an edited
    scope's repair cannot change what the other scope's frozen install sees.
    """
    for user in sorted(audits, key=lambda scope: audits[scope].returncode):
        args = ("install", "--frozen", "-g") if user else ("install", "--frozen")
        frozen = shared.apm(*args, expect=None)
        assert (frozen.returncode == 0) == (audits[user].returncode == 0), (
            f"{' '.join(args)} -> {frozen.returncode}, audit -> {audits[user].returncode}\n"
            + frozen.stdout
            + frozen.stderr
        )
        if audits[user].returncode:
            named = _remedies(audits[user])
            assert named, audits[user].stdout + audits[user].stderr
            assert _remedies(frozen) == named, (
                f"remediation differs: frozen {_remedies(frozen)} vs audit {named}\n"
                + frozen.stdout
                + frozen.stderr
            )


def _edit_entries(shared: SharedWorld, needle: str) -> None:
    """Hand-edit the shared config's entries that mention *needle*, as a user would."""
    config = json.loads(shared.config.read_text(encoding="utf-8"))
    for entry in config["hooks"]["PreToolUse"]:
        if needle in json.dumps(entry):
            for hook in entry["hooks"]:
                hook["command"] += " --edited"
    shared.config.write_text(json.dumps(config, indent=2), encoding="utf-8")


@pytest.mark.parametrize("order", _ORDERS)
def test_each_scopes_audit_passes_beside_the_other_scopes_entries(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """apm audit --ci at HOME and at $APM_HOME each judge only their own scope's entries."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    assert shared.entries("pkga") and shared.entries("pkgb")
    before = _audit_state(shared)

    for user in (False, True):
        result = _audit(shared, user=user)
        assert result.returncode == 0, result.stdout + result.stderr

    assert _audit_state(shared) == before
    # I3: install --frozen agrees with audit --ci in each scope.
    for user in (False, True):
        frozen = shared.apm(*(("install", "--frozen", "-g") if user else ("install", "--frozen")))
        assert frozen.returncode == 0, frozen.stdout + frozen.stderr


@pytest.mark.parametrize("edited", ["project", "user"])
@pytest.mark.parametrize("order", _ORDERS)
def test_an_edit_to_one_scopes_entry_fails_only_that_scopes_audit(
    tmp_path: Path, apm_binary_path: Path, order: str, edited: str
) -> None:
    """Editing pkga's (project) or pkgb's (user) entry is reported by that scope's audit alone."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    user = edited == "user"
    _edit_entries(shared, "pkgb.sh" if user else "pkga.sh")
    before = _audit_state(shared)

    own = _audit(shared, user=user)
    other = _audit(shared, user=not user)

    assert _audit_state(shared) == before, "audit wrote to the shared config or a scope's files"
    _assert_frozen_agrees(shared, {user: own, not user: other})

    assert own.returncode == 1, own.stdout + own.stderr
    assert "settings.json" in own.stdout + own.stderr
    assert other.returncode == 0, other.stdout + other.stderr


@pytest.mark.parametrize("user", [False, True], ids=["project-without-hooks", "user-without-hooks"])
def test_a_scope_without_hooks_passes_audit_beside_the_other_scopes_entries(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    """A scope whose replay deploys no hooks does not own the other scope's entries."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    shared.drop_from_manifest(user=user)
    shared.apm(*(("install", "-g") if user else ("prune",)))
    kept = "pkga" if user else "pkgb"
    assert shared.entries(kept) and not shared.entries("pkgb" if user else "pkga")

    result = _audit(shared, user=user)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("order", _ORDERS)
def test_an_edit_to_an_entry_both_scopes_claim_fails_both_audits(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """R141: one package in both scopes with an identical inline render is in both audits;
    both pass unedited, and an edit to it fails both (no weaker than v0.39.2)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgc = shared.world.isolated.package_root / "pkgc"
    _inline_package(pkgc, "pkgc", "echo pkgc-inline")
    shared._manifest(shared.home, "home", pkgc)
    shared._manifest(shared.user_dir, "user", pkgc)
    shared.install(order)
    rows = _rows(shared.config, "pkgc-inline", config=True)
    assert rows and all("CLAUDE_PROJECT_DIR" not in json.dumps(row) for row in rows)
    for user in (False, True):
        clean = _audit(shared, user=user)
        assert clean.returncode == 0, clean.stdout + clean.stderr

    _edit_entries(shared, "pkgc-inline")
    before = _audit_state(shared)

    audits = {user: _audit(shared, user=user) for user in (False, True)}
    for result in audits.values():
        assert result.returncode == 1, result.stdout + result.stderr
        assert "settings.json" in result.stdout + result.stderr
    assert _audit_state(shared) == before, "audit wrote to the shared config or a scope's files"
    _assert_frozen_agrees(shared, audits)


@pytest.mark.parametrize("duplicated", ["project", "user"])
def test_a_duplicated_owned_entry_fails_its_scopes_audit(
    tmp_path: Path, apm_binary_path: Path, duplicated: str
) -> None:
    """A hand-duplicated copy of one scope's own entry is reported, as in v0.39.2 (gate 6)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    user = duplicated == "user"
    needle = "pkgb.sh" if user else "pkga.sh"
    config = json.loads(shared.config.read_text(encoding="utf-8"))
    rows = config["hooks"]["PreToolUse"]
    rows.extend([dict(entry) for entry in rows if needle in json.dumps(entry)])
    shared.config.write_text(json.dumps(config, indent=2), encoding="utf-8")
    before = _audit_state(shared)

    result = _audit(shared, user=user)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "settings.json" in result.stdout + result.stderr
    assert _audit_state(shared) == before, "audit wrote to the shared config or a scope's files"
    # The other scope's duplicate is not this scope's (#5658): its audit and frozen pass.
    other = _audit(shared, user=not user)
    assert other.returncode == 0, other.stdout + other.stderr
    args = ("install", "--frozen") if user else ("install", "--frozen", "-g")
    frozen = shared.apm(*args, expect=None)
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr


@pytest.mark.parametrize("changing", ["project", "user"])
def test_audits_pass_after_one_scope_updates_a_shared_inline_hook(
    tmp_path: Path, apm_binary_path: Path, changing: str
) -> None:
    """Both scopes ship inline X; one moves to Y, the other keeps X. Each scope claims only
    the binding its own sources ship, so both untouched audits pass."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgc = shared.world.isolated.package_root / "pkgc"
    _inline_package(pkgc, "pkgc", "echo pkgc-x")
    shared._manifest(shared.home, "home", pkgc)
    shared._manifest(shared.user_dir, "user", pkgc)
    shared.install("project-first")
    changer_is_user = changing == "user"
    moved = shared.world.isolated.package_root / "packages-y" / "pkgc"
    _inline_package(moved, "pkgc", "echo pkgc-y")
    directory = shared.user_dir if changer_is_user else shared.home
    shared._manifest(directory, "user" if changer_is_user else "home", moved)
    shared.apm(*(("install", "-g") if changer_is_user else ("install",)))
    assert _runs(shared.config, "pkgc-x") and _runs(shared.config, "pkgc-y")

    for user in (False, True):
        result = _audit(shared, user=user)
        assert result.returncode == 0, result.stdout + result.stderr


def test_frozen_install_refuses_a_reordered_managed_entry_as_audit_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Swapping two of one scope's managed entries is an edit to both audit and frozen (I3)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    dump_yaml(
        {
            "name": "home",
            "version": "1.0.0",
            "targets": [_TARGET],
            "dependencies": {"apm": [str(shared.pkga), str(shared.pkgb)]},
            "executables": {"allow": {str(p): {"hooks": True} for p in (shared.pkga, shared.pkgb)}},
        },
        shared.home / "apm.yml",
    )
    shared._manifest(shared.user_dir, "user", None)
    shared.apm("install")
    config = json.loads(shared.config.read_text(encoding="utf-8"))
    rows = config["hooks"]["PreToolUse"]
    assert len(rows) == 2, rows
    rows.reverse()
    shared.config.write_text(json.dumps(config, indent=2), encoding="utf-8")
    before = _audit_state(shared)

    audit = _audit(shared, user=False)
    frozen = shared.apm("install", "--frozen", expect=None)

    assert audit.returncode == 1, audit.stdout + audit.stderr
    assert frozen.returncode == 1, frozen.stdout + frozen.stderr
    assert _audit_state(shared) == before, "a refused frozen install changed state"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
@pytest.mark.parametrize("command", ["install", "uninstall"])
@pytest.mark.parametrize("acting", ["project", "user"])
def test_a_fifo_as_the_other_scopes_lockfile_refuses_without_blocking(
    tmp_path: Path, apm_binary_path: Path, acting: str, command: str
) -> None:
    """R130 class 2: a FIFO at the other scope's apm.lock.yaml is never opened. The command
    exits 1 within 10 s, names the lockfile once with its remedy and changes nothing."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    acting_user = acting == "user"
    other_lock = (shared.home if acting_user else shared.user_dir) / "apm.lock.yaml"
    other_lock.unlink()
    os.mkfifo(other_lock)
    if command == "install":
        # Swap the acting scope's package, so the install would rewrite the shared config.
        directory = shared.user_dir if acting_user else shared.home
        swapped = shared.pkga if acting_user else shared.pkgb
        shared._manifest(directory, "user" if acting_user else "home", swapped)
    hooks_dir = shared.config.parent / "hooks"
    watched = [
        shared.config,
        shared.sidecar,
        *(p for p in sorted(hooks_dir.rglob("*")) if p.is_file()),
        *(d / n for d in (shared.home, shared.user_dir) for n in ("apm.yml", "apm.lock.yaml")),
    ]

    def state() -> dict:
        return {
            p: ("fifo",) if p == other_lock else (p.read_bytes() if p.exists() else None)
            for p in watched
        }

    before = state()
    home_before = _home_state(shared)
    package = shared.pkgb if acting_user else shared.pkga
    args = [
        command,
        *(["-g"] if acting_user else []),
        *([str(package)] if command == "uninstall" else []),
    ]

    result = subprocess.run(
        [str(apm_binary_path), *args],
        cwd=shared.home,
        env=shared.world.env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert state() == before, "a refused command changed state"
    assert _home_state(shared) == home_before, "a refused command left a change"
    assert stat.S_ISFIFO(os.lstat(other_lock).st_mode)
    assert output.count(str(other_lock)) == 1, output
    assert "nothing was changed" in output and "aside" in output, output


# Two kept targets plus the one dropped without reinstall: the first other merge target
# that carries hooks at both scopes (registry-derived; Windsurf carries none since #6694).
_RECORDED = (
    "claude",
    "gemini",
    sorted(
        name
        for name in _MERGE_HOOK_TARGETS
        if name not in {"claude", "gemini"} and KNOWN_TARGETS[name].supports_at_user_scope("hooks")
    )[0],
)


@pytest.mark.parametrize("via", ["uninstall", "install-drop"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_uninstall_retires_the_package_on_a_target_dropped_without_reinstall(
    tmp_path: Path, apm_binary_path: Path, scope: str, via: str
) -> None:
    """R149: pkga deploys to claude, gemini and a third target; the manifest then drops it
    without a reinstall. Removing pkga (uninstall, or dropping it from apm.yml and
    installing) retires its entries on EVERY config that holds them, the dropped target
    included. Uninstall keeps another package's entry there (#2250). Once installs
    converge, a rerun changes no hook config byte (I2) and pkga never comes back."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    user = scope == "user"
    directory = world.isolated.config_root if user else world.isolated.home
    packages = {name: world.isolated.package_root / name for name in ("pkga", "pkgk")}
    for name, root in packages.items():
        _inline_package(root, name, f"echo {name}-marker")

    def manifest(targets: tuple[str, ...], deps: list[str]) -> None:
        dump_yaml(
            {
                "name": scope,
                "version": "1.0.0",
                "targets": list(targets),
                "dependencies": {"apm": deps},
                "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
            },
            directory / "apm.yml",
        )

    configs = {
        name: world.isolated.home
        / KNOWN_TARGETS[name].for_scope(user_scope=user).root_dir
        / _MERGE_HOOK_TARGETS[name].config_filename
        for name in _RECORDED
    }
    for config in configs.values():
        config.parent.mkdir(parents=True, exist_ok=True)
    flag = ("-g",) if user else ()
    manifest(_RECORDED, [str(p) for p in packages.values()])
    world.apm("install", *flag, cwd=world.isolated.home)
    assert all(_runs(c, "pkga-marker") and _runs(c, "pkgk-marker") for c in configs.values())
    manifest(_RECORDED[:2], [str(p) for p in packages.values()])  # the third dropped, no reinstall

    if via == "uninstall":
        args = ("uninstall", *flag, str(packages["pkga"]))
    else:
        manifest(_RECORDED[:2], [str(packages["pkgk"])])
        args = ("install", *flag)
    result = world.apm(*args, cwd=world.isolated.home)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    left = [name for name, config in configs.items() if _runs(config, "pkga-marker")]
    assert left == [], f"pkga's entries outlived its removal on {left}\n{output}"
    if via == "uninstall":
        assert _runs(configs[_RECORDED[2]], "pkgk-marker"), (
            "the dropped target lost another package"
        )

    def hook_bytes() -> dict:
        return {
            path: path.read_bytes() if path.exists() else None
            for config in configs.values()
            for path in (config, config.parent / _APM_HOOKS_SIDECAR)
        }

    for _ in range(2):  # converge, then a rerun of the converged install (I2)
        converged = hook_bytes()
        rerun = world.apm("install", *flag, cwd=world.isolated.home)
        assert rerun.returncode == 0, rerun.stdout + rerun.stderr
        assert not any(_runs(config, "pkga-marker") for config in configs.values())
    assert hook_bytes() == converged, "a converged rerun rewrote a hook config (I2)"


def _binding_package(root: Path, event: str, matcher: str, command: str) -> None:
    write(root / "apm.yml", "name: pkgc\nversion: 1.0.0\n")
    hooks = {event: [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}]}
    write(root / ".apm" / "hooks" / "pkgc.json", json.dumps({"hooks": hooks}))


def _bindings(path: Path, text: str) -> list[tuple[str, str, str]]:
    """(event, matcher, command) of every entry in the config or sidecar at *path* naming *text*."""
    if not path.exists():
        return []
    document = json.loads(path.read_text(encoding="utf-8"))
    hooks = document.get("hooks", document)
    return sorted(
        (event, entry.get("matcher", ""), handler["command"])
        for event, entries in hooks.items()
        if isinstance(entries, list)
        for entry in entries
        for handler in entry.get("hooks", [])
        if text in handler.get("command", "")
    )


@pytest.mark.parametrize("change", ["matcher", "event"])
@pytest.mark.parametrize("changing", ["project", "user"])
def test_a_moved_binding_leaves_no_obsolete_entry(
    tmp_path: Path, apm_binary_path: Path, changing: str, change: str
) -> None:
    """#5659: both scopes ship inline X on PreToolUse/Bash; one scope moves X to another
    matcher or event without changing the command. The other scope's uninstall then
    removes the old binding and keeps the changer's, which stays recorded (I1)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkgc = shared.world.isolated.package_root / "pkgc"
    _binding_package(pkgc, "PreToolUse", "Bash", "echo pkgc-x")
    shared._manifest(shared.home, "home", pkgc)
    shared._manifest(shared.user_dir, "user", pkgc)
    shared.install("project-first")
    old = ("PreToolUse", "Bash", "echo pkgc-x")
    new = (
        ("PreToolUse", "Read", "echo pkgc-x")
        if change == "matcher"
        else ("PostToolUse", "Bash", "echo pkgc-x")
    )
    assert _bindings(shared.config, "pkgc-") == [old]

    # The changer's installed copy moves X; the other scope keeps the old binding.
    changer_is_user = changing == "user"
    moved = shared.world.isolated.package_root / "packages-moved" / "pkgc"
    _binding_package(moved, new[0], new[1], new[2])
    directory = shared.user_dir if changer_is_user else shared.home
    shared._manifest(directory, "user" if changer_is_user else "home", moved)
    shared.apm(*(("install", "-g") if changer_is_user else ("install",)))
    assert _bindings(shared.config, "pkgc-") == sorted([old, new])
    changer_before = shared.scope_state(user=changer_is_user)

    result = shared.world.apm(
        *(("uninstall",) if changer_is_user else ("uninstall", "-g")),
        str(pkgc),
        cwd=shared.home,
        expect=None,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _bindings(shared.config, "pkgc-") == [new], "the old binding outlived its scope"
    assert _bindings(shared.sidecar, "pkgc-") == [new], "the changer's ownership was lost"
    assert shared.scope_state(user=changer_is_user) == changer_before


@pytest.mark.parametrize(
    "command", ['echo "$CLAUDE_PROJECT_DIR" pkge-g', "cat .claude/settings.json # pkge-g"]
)
def test_a_user_only_hook_naming_the_project_survives_a_project_uninstall(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """S115 r4746947368: a -g-only package whose own hook text names CLAUDE_PROJECT_DIR or
    the target root is not a project rendering; a HOME-project uninstall keeps it, its
    ownership record and the user scope's manifest and lockfile."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    pkge = shared.world.isolated.package_root / "pkge"
    _binding_package(pkge, "PreToolUse", "Bash", command)
    write(pkge / "apm.yml", "name: pkge\nversion: 1.0.0\n")
    shared._manifest(shared.user_dir, "user", pkge)
    shared.install("project-first")
    entries = _bindings(shared.config, "pkge-g")
    owned = _bindings(shared.sidecar, "pkge-g")
    assert entries == [("PreToolUse", "Bash", command)] and owned == entries
    user_before = shared.scope_state(user=True)

    result = shared.world.apm("uninstall", str(shared.pkga), cwd=shared.home, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries("pkga") == []
    assert _bindings(shared.config, "pkge-g") == entries, "the -g entry was deleted"
    assert _bindings(shared.sidecar, "pkge-g") == owned, "the -g ownership record was deleted"
    assert shared.scope_state(user=True) == user_before


def _set_targets(directory: Path, targets: list[str]) -> None:
    manifest = load_yaml(directory / "apm.yml")
    manifest["targets"] = targets
    dump_yaml(manifest, directory / "apm.yml")


def test_s115_recorded_targets_keep_the_other_scopes_entries_after_a_targets_edit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """S115 r4746947390: user scope installed Claude hooks, then its apm.yml moves to
    `targets: [codex]` with no reinstall. Its lockfile still records the Claude entries,
    so a HOME-project uninstall keeps them, their ownership and the user lockfile."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    entries, owned = shared.entries("pkgb"), shared.owned("pkgb")
    assert entries and owned
    _set_targets(shared.user_dir, ["codex"])
    user_before = shared.scope_state(user=True)

    result = shared.world.apm("uninstall", str(shared.pkga), cwd=shared.home, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries("pkga") == []
    _assert_other_scope_kept(
        shared, kept="pkgb", before=user_before, entries=entries, owned=owned, user=True
    )


def _corrupt(lock: Path) -> bytes:
    lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    return lock.read_bytes()


def test_a_home_install_that_writes_no_shared_config_ignores_the_other_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R139a (a): a HOME project whose targets exclude Claude, with Claude never recorded,
    installs as in v0.39.2 while the user lockfile is corrupt: exit 0, ~/.claude untouched."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.apm("install", "-g")
    _set_targets(shared.home, ["codex"])
    corrupt = _corrupt(shared.user_dir / "apm.lock.yaml")
    config_before = shared.config.read_bytes()

    result = shared.world.apm("install", cwd=shared.home, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (shared.home / "apm.lock.yaml").exists(), "the install did not commit"
    assert shared.config.read_bytes() == config_before
    assert (shared.user_dir / "apm.lock.yaml").read_bytes() == corrupt


def test_a_home_install_dropping_a_recorded_target_refuses_on_the_other_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R139a (b): Claude is recorded in the HOME project's lock but dropped from its targets;
    cleaning it would write the shared config, so with the user lockfile corrupt the
    install refuses (class 2): exit 1, the lockfile named once with a remedy, nothing written
    anywhere under HOME (the refusal runs after resolve, so the rollback must hold)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    _set_targets(shared.home, ["codex"])
    other_lock = shared.user_dir / "apm.lock.yaml"
    _corrupt(other_lock)
    codex_root = shared.home / KNOWN_TARGETS["codex"].root_dir
    assert not codex_root.exists()  # this run's targets phase creates it, then refuses
    before = _home_state(shared)

    result = shared.world.apm("install", "--target", "codex", cwd=shared.home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _home_state(shared) == before, "the rolled-back install left a change"
    assert not codex_root.exists(), "the rollback kept the target root this run created"
    assert output.count(str(other_lock)) == 1, output
    assert "nothing was changed" in output and "aside" in output, output


def test_a_project_away_from_home_ignores_a_corrupt_user_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R139 control: a project NOT rooted at HOME shares no config with user scope, so a
    corrupt ~/.apm lockfile changes nothing: exit 0, normal deploy, corrupt bytes kept."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.apm("install", "-g")
    corrupt = _corrupt(shared.user_dir / "apm.lock.yaml")
    config_before = shared.config.read_bytes()
    project = shared.home / "work" / "proj"
    project.mkdir(parents=True)
    shared._manifest(project, "proj", shared.pkga)

    result = shared.world.apm("install", cwd=project, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    project_config = project / KNOWN_TARGETS[_TARGET].root_dir / "settings.json"
    assert "pkga.sh" in project_config.read_text(encoding="utf-8")
    assert (project / "apm.lock.yaml").exists()
    assert shared.config.read_bytes() == config_before
    assert (shared.user_dir / "apm.lock.yaml").read_bytes() == corrupt


def test_apm_lock_never_refuses_on_the_other_scopes_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R139a: `apm lock` writes no deployed file, so a corrupt user lockfile never stops a
    HOME project's lock (Claude recorded): exit 0, the project lock written, the user
    lockfile bytes and ~/.claude unchanged."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    corrupt = _corrupt(shared.user_dir / "apm.lock.yaml")
    project_lock = shared.home / "apm.lock.yaml"
    lock_before = project_lock.read_bytes()
    manifest = load_yaml(shared.home / "apm.yml")
    manifest["dependencies"]["apm"].append(str(shared.pkgb))
    manifest["executables"]["allow"][str(shared.pkgb)] = {"hooks": True}
    dump_yaml(manifest, shared.home / "apm.yml")
    claude_root = shared.config.parent
    claude_before = {
        path.relative_to(claude_root).as_posix(): path.read_bytes()
        for path in sorted(claude_root.rglob("*"))
        if path.is_file()
    }

    result = shared.world.apm("lock", cwd=shared.home, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert project_lock.read_bytes() != lock_before, "apm lock did not write the lockfile"
    assert "pkgb" in project_lock.read_text(encoding="utf-8")
    assert (shared.user_dir / "apm.lock.yaml").read_bytes() == corrupt
    claude_after = {
        path.relative_to(claude_root).as_posix(): path.read_bytes()
        for path in sorted(claude_root.rglob("*"))
        if path.is_file()
    }
    assert claude_after == claude_before


def _stop_hook_package(root: Path, command: str) -> None:
    write(root / "apm.yml", "name: pkgr\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / "pkgr.json", json.dumps({"hooks": hooks}))


def test_a_replacement_installed_for_one_target_retires_the_old_entries_elsewhere(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R158 (b): old/pkgr is replaced by new/pkgr (the same _local/pkgr marker) with
    `install --target codex`. Codex gets the new entry and Claude's old entry is retired,
    though the replacement wrote only Codex this run (#5057: a narrowed run still retires)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    old = world.isolated.package_root / "old" / "pkgr"
    new = world.isolated.package_root / "new" / "pkgr"
    _stop_hook_package(old, "echo pkgr-old")
    _stop_hook_package(new, "echo pkgr-new")

    def declare(package: Path) -> None:
        dump_yaml(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": ["claude", "codex"],
                "dependencies": {"apm": [str(package)]},
                "executables": {"allow": {str(package): {"hooks": True}}},
            },
            world.project / "apm.yml",
        )

    declare(old)
    world.apm("install")
    claude = world.project / KNOWN_TARGETS["claude"].root_dir
    claude = claude / _MERGE_HOOK_TARGETS["claude"].config_filename
    codex = world.project / KNOWN_TARGETS["codex"].root_dir
    codex = codex / _MERGE_HOOK_TARGETS["codex"].config_filename
    assert "pkgr-old" in claude.read_text(encoding="utf-8")
    assert "pkgr-old" in codex.read_text(encoding="utf-8")

    declare(new)
    result = world.apm("install", "--target", "codex", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    codex_text = codex.read_text(encoding="utf-8")
    assert "pkgr-new" in codex_text and "pkgr-old" not in codex_text, codex_text
    claude_text = claude.read_text(encoding="utf-8") if claude.exists() else ""
    assert "pkgr-old" not in claude_text, "the old Claude entry outlived its package"
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8").replace("\\", "/")
    assert "old/pkgr" not in lock and "new/pkgr" in lock, lock


@pytest.mark.parametrize("touched", ["unrelated", "related", "dropped"])
def test_uninstall_judges_the_other_lock_only_for_configs_it_cleans(
    tmp_path: Path, apm_binary_path: Path, touched: str
) -> None:
    """The shared-lockfile refusal reads only the targets this uninstall cleans: with the
    user lockfile corrupt, a HOME project whose package touches only an unshared target
    uninstalls (rc 0, the shared config unchanged); one that touches the shared config
    refuses once, naming the config and the lockfile, and changes nothing. A shared
    config whose target the project dropped without a reinstall still holds the
    package's entries, so uninstall cleans it (R149) and refuses up front too."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.apm("install", "-g")  # pkgb writes the shared ~/.claude/settings.json
    if touched == "unrelated":
        _set_targets(shared.home, ["windsurf"])  # its user config lives elsewhere
        (shared.home / KNOWN_TARGETS["windsurf"].root_dir).mkdir(exist_ok=True)
    shared.apm("install")
    if touched == "dropped":
        _set_targets(shared.home, ["windsurf"])  # claude dropped, no reinstall
        (shared.home / KNOWN_TARGETS["windsurf"].root_dir).mkdir(exist_ok=True)
    other_lock = shared.user_dir / "apm.lock.yaml"
    corrupt = _corrupt(other_lock)
    config_before = shared.config.read_bytes()
    before = _home_state(shared)

    result = shared.world.apm("uninstall", str(shared.pkga), cwd=shared.home, expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    stopped = "Stopped: another install scope shares"
    if touched == "unrelated":
        assert result.returncode == 0, output
        assert output.count(stopped) == 0, output
        declared = (load_yaml(shared.home / "apm.yml") or {}).get("dependencies") or {}
        assert str(shared.pkga) not in (declared.get("apm") or []), declared
        assert shared.config.read_bytes() == config_before
        assert other_lock.read_bytes() == corrupt
    else:
        assert result.returncode == 1, output
        assert output.count(stopped) == 1, output
        assert output.count(str(shared.config)) == 1, output
        assert output.count(str(other_lock)) == 1, output
        assert _home_state(shared) == before, "a refused uninstall left a change"


def _home_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def test_apm_lock_never_refuses_on_an_unreadable_shared_scope_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5622 review (#5654 rule): `apm lock` never rewrites a shared hook config, so an
    unreadable user lock does not stop it: rc 0, only the project lockfile changes, no
    refusal. `apm install` on the same world still refuses (the negative)."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install("project-first")
    user_lock = shared.user_dir / "apm.lock.yaml"
    user_lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    project_lock = shared.home / "apm.lock.yaml"
    project_lock.unlink()
    before = _home_bytes(shared.home)

    locked = shared.world.apm("lock", cwd=shared.home, expect=None)

    output = " ".join((locked.stdout + locked.stderr).split())
    after = _home_bytes(shared.home)
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    assert locked.returncode == 0, output
    assert "Stopped:" not in output and "another install scope shares" not in output, output
    assert changed == {"apm.lock.yaml"}, sorted(changed)

    installed = shared.world.apm("install", cwd=shared.home, expect=None)

    assert installed.returncode == 1, installed.stdout + installed.stderr
    assert _home_bytes(shared.home) == after, "a refused install changed state"


@pytest.mark.parametrize("edited", ["project", "user"])
@pytest.mark.parametrize("order", _ORDERS)
def test_frozen_install_refuses_an_edited_managed_hook_entry(
    tmp_path: Path, apm_binary_path: Path, order: str, edited: str
) -> None:
    """#5688: install --frozen never silently rewrites an edited hook entry; it refuses
    before any change, names the config once with a remedy, and agrees with audit --ci."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared.install(order)
    user = edited == "user"
    _edit_entries(shared, "pkgb.sh" if user else "pkga.sh")
    before = _audit_state(shared)

    args = ("install", "--frozen", "-g") if user else ("install", "--frozen")
    result = shared.apm(*args, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert output.count(".claude/settings.json") == 1, output
    assert ("apm install -g" if user else "apm install") in output, output
    assert "Traceback" not in output, output
    assert _audit_state(shared) == before, "a refused frozen install changed state"
    audit = _audit(shared, user=user)
    assert audit.returncode == 1, audit.stdout + audit.stderr
    assert _remedies(result) == _remedies(audit), output + audit.stdout + audit.stderr

    # R151: the edited entry is still APM's in audit's inventory, never untracked.
    inventory = audit.stdout + audit.stderr
    assert "Discovered/untracked: .claude/settings.json" not in inventory, inventory
    assert "Discovered/apm-owned-entry: .claude/settings.json" in inventory, inventory

    # R191: one entry-level remedy (the file holds other entries): never a file move,
    # never export-patch, the same in audit.
    for text in (output, audit.stdout + audit.stderr):
        assert text.count("Remove or restore the entry") == 1, text
        assert "aside" not in text and "export-patch" not in text, text

    # Step 9: do what it says (remove the edited entry, reinstall); both then agree.
    config = json.loads(shared.config.read_text(encoding="utf-8"))
    rows = config["hooks"]["PreToolUse"]
    rows[:] = [entry for entry in rows if "--edited" not in json.dumps(entry)]
    shared.config.write_text(json.dumps(config, indent=2), encoding="utf-8")
    shared.apm(*(("install", "-g") if user else ("install",)))
    frozen = shared.apm(*args, expect=None)
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    healed = _audit(shared, user=user)
    assert healed.returncode == 0, healed.stdout + healed.stderr
    assert shared.entries("pkgb" if user else "pkga"), "the reinstall did not restore the entry"


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "user-edited"])
def test_the_user_rendering_stays_when_its_script_is_missing(
    tmp_path: Path, apm_binary_path: Path, edited: bool
) -> None:
    """R159d (AUD widening edge): pkga in both scopes; the user rendering's script is gone
    from HOME (and the user may have edited the entry). A HOME project uninstall removes
    only the project rendering; the user rendering is never demoted and retired."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared._manifest(shared.user_dir, "user", shared.pkga)
    shared._manifest(shared.home, "home", shared.pkga)
    shared.install("project-first")
    (user_entry,) = _user_form(shared.entries("pkga"))
    for script in shared.home.joinpath(".claude").rglob("pkga.sh"):
        script.unlink()
    if edited:
        doc = json.loads(shared.config.read_text(encoding="utf-8"))
        for entry in doc["hooks"]["PreToolUse"]:
            if entry == user_entry:
                entry["hooks"][0]["command"] += " --mine"
        shared.config.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    (kept,) = _user_form(shared.entries("pkga"))
    user_before = shared.scope_state(user=True)

    result = shared.apm("uninstall", str(shared.pkga))

    assert result.returncode == 0, result.stdout + result.stderr
    assert _user_form(shared.entries("pkga")) == [kept], "the user rendering was retired"
    assert _project_form(shared.entries("pkga")) == [], "the project rendering stayed"
    assert shared.scope_state(user=True) == user_before


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_classification_sees_the_shared_script_before_any_unlink(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """R159d order: a script both scopes record is never unlinked by one scope's retirement,
    so it is still deployed when that retirement classifies the shared config; the other
    scope's rendering stays, runs its script, and its claim stays recorded."""
    shared = SharedWorld(tmp_path, apm_binary_path)
    shared._manifest(shared.user_dir, "user", shared.pkga)
    shared._manifest(shared.home, "home", shared.pkga)
    shared.install("project-first")
    retiring_user = retiring == "user"
    entries = shared.entries("pkga")
    other = _project_form(entries) if retiring_user else _user_form(entries)
    scripts = sorted(p for p in shared.home.joinpath(".claude").rglob("pkga.sh") if p.is_file())
    assert scripts and len(other) == 1

    result = _retire(shared, user=retiring_user, phase="uninstall", package=shared.pkga)

    assert result.returncode == 0, result.stdout + result.stderr
    assert shared.entries("pkga") == other, "the other scope's rendering was not the one kept"
    assert all(p.is_file() for p in scripts), "a script the other scope records was unlinked"
    other_lock = shared.scope_state(user=not retiring_user)["apm.lock.yaml"] or b""
    assert b"pkga.sh" in other_lock, "the other scope's script claim was dropped"


@pytest.mark.parametrize("retiring", ["project", "user"])
def test_an_edited_entry_is_refused_when_the_other_scope_deploys_elsewhere(
    tmp_path: Path, apm_binary_path: Path, retiring: str
) -> None:
    """R143a negative control (#5717 review): a HOME project whose -g scope has a lockfile but
    deploys no codex hooks does NOT share ~/.codex/hooks.json, so an edited pkga entry there is
    refused before any change (rc 1, named once), never kept as if the other scope used the file."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    pkga, pkgb = (world.isolated.package_root / name for name in ("pkga", "pkgb"))
    _inline_package(pkga, "pkga", "echo pkga-marker")
    _inline_package(pkgb, "pkgb", "echo pkgb-marker")
    user = retiring == "user"  # the retiring scope deploys codex; the other scope claude
    for directory, name, target, package in (
        (user_dir if user else home, "user" if user else "home", "codex", pkga),
        (home if user else user_dir, "home" if user else "user", "claude", pkgb),
    ):
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": [target],
                "dependencies": {"apm": [str(package)]},
                "executables": {"allow": {str(package): {"hooks": True}}},
            },
            directory / "apm.yml",
        )
    config = home / KNOWN_TARGETS["codex"].root_dir / _MERGE_HOOK_TARGETS["codex"].config_filename
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", cwd=home)
    world.apm("install", "-g", cwd=home)
    assert (user_dir / "apm.lock.yaml").exists() and (home / "apm.lock.yaml").exists()
    assert _runs(config, "pkga-marker") and not _runs(config, "pkgb-marker")
    config.write_text(
        config.read_text(encoding="utf-8").replace("echo pkga-marker", "echo pkga-marker --mine"),
        encoding="utf-8",
    )
    before = tree_digest(home)

    args = ("uninstall", "-g", str(pkga)) if user else ("uninstall", str(pkga))
    result = world.apm(*args, cwd=home, expect=None)

    flat = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, flat
    assert flat.count("APM cannot prove it wrote it") == 1, flat
    assert flat.count("Uninstall refused before any change.") == 1, flat
    assert tree_digest(home) == before, "uninstall changed state before refusing"


@pytest.mark.parametrize("other_lock", ["absent", "empty"])
@pytest.mark.parametrize("retiring", ["project", "user"])
def test_an_edited_entry_is_refused_when_the_other_scope_has_no_lockfile(
    tmp_path: Path, apm_binary_path: Path, retiring: str, other_lock: str
) -> None:
    """R143a (N2, AUD bar): an other scope with NO lockfile, or an EMPTY one (a HOME project
    whose last dependency was removed), deploys nothing into ~/.codex/hooks.json, so the
    retiring scope's edited pkga entry is refused before any change (rc 1, named once),
    never kept as if that scope used the file; at project scope and at -g."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    pkga = world.isolated.package_root / "pkga"
    _inline_package(pkga, "pkga", "echo pkga-marker")
    user = retiring == "user"
    own_dir, other_dir = (user_dir, home) if user else (home, user_dir)
    dump_yaml(
        {
            "name": retiring,
            "version": "1.0.0",
            "targets": ["codex"],
            "dependencies": {"apm": [str(pkga)]},
            "executables": {"allow": {str(pkga): {"hooks": True}}},
        },
        own_dir / "apm.yml",
    )
    config = home / KNOWN_TARGETS["codex"].root_dir / _MERGE_HOOK_TARGETS["codex"].config_filename
    config.parent.mkdir(parents=True, exist_ok=True)
    flags = ("-g",) if user else ()
    world.apm("install", *flags, cwd=home)
    other_lock_path = other_dir / "apm.lock.yaml"
    if other_lock == "empty":
        other_dir.mkdir(parents=True, exist_ok=True)
        other_lock_path.write_text("lockfile_version: '1'\ndependencies: []\n", encoding="utf-8")
    else:
        assert not other_lock_path.exists()
    assert _runs(config, "pkga-marker")
    config.write_text(
        config.read_text(encoding="utf-8").replace("echo pkga-marker", "echo pkga-marker --mine"),
        encoding="utf-8",
    )
    before = tree_digest(home)

    result = world.apm("uninstall", *flags, str(pkga), cwd=home, expect=None)

    flat = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, flat
    assert flat.count("APM cannot prove it wrote it") == 1, flat
    assert flat.count("Uninstall refused before any change.") == 1, flat
    assert tree_digest(home) == before, "uninstall changed state before refusing"


@pytest.mark.parametrize(
    ("op", "retiring"),
    [("uninstall", "project"), ("install-drop", "project"), ("uninstall", "user")],
    ids=["uninstall", "install-drop", "user-uninstall"],
)
def test_an_edited_entry_in_a_shared_config_names_an_entry_level_remedy(
    tmp_path: Path, apm_binary_path: Path, op: str, retiring: str
) -> None:
    """R143a: ~/.codex/hooks.json is shared by the HOME project and -g. The project's pkga
    entry was edited, so the project's uninstall keeps it and names it ONCE with an
    entry-level remedy (remove or restore that entry), never 'move aside or delete' the
    file -- which would take the other scope's entries with it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    packages = {name: world.isolated.package_root / name for name in ("pkga", "pkgb")}
    for name, root in packages.items():
        _inline_package(root, name, f"echo {name}-marker")
    user = retiring == "user"  # the retiring scope owns pkga; the other scope pkgb
    scopes = ((user_dir, "user", "pkga"), (home, "home", "pkgb")) if user else None
    for directory, name, package in scopes or ((home, "home", "pkga"), (user_dir, "user", "pkgb")):
        dep = str(packages[package])
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": ["codex"],
                "dependencies": {"apm": [dep]},
                "executables": {"allow": {dep: {"hooks": True}}},
            },
            directory / "apm.yml",
        )
    config = home / KNOWN_TARGETS["codex"].root_dir / _MERGE_HOOK_TARGETS["codex"].config_filename
    config.parent.mkdir(parents=True, exist_ok=True)
    world.apm("install", cwd=home)
    world.apm("install", "-g", cwd=home)
    assert _runs(config, "pkga-marker") and _runs(config, "pkgb-marker")
    config.write_text(
        config.read_text(encoding="utf-8").replace("echo pkga-marker", "echo pkga-marker --mine"),
        encoding="utf-8",
    )
    config_before = config.read_bytes()

    if op == "uninstall":
        flag = ("-g",) if user else ()
        result = world.apm("uninstall", *flag, str(packages["pkga"]), cwd=home, expect=None)
    else:
        dump_yaml(
            {"name": "home", "version": "1.0.0", "targets": ["codex"], "dependencies": {"apm": []}},
            home / "apm.yml",
        )
        home_before = tree_digest(home)
        preview = world.apm("install", "--dry-run", cwd=home, expect=None)
        flat = " ".join((preview.stdout + preview.stderr).split())
        assert preview.returncode == 0, flat
        predicted = [
            s
            for s in re.split(r"(?=\[[!ix+*>]\])", flat)
            if s.startswith("[!] Would keep .codex/hooks.json")
        ]
        assert len(predicted) == 1, flat  # the dry-run form, once (R143a)
        assert config.read_bytes() == config_before, "a dry run changed the shared config"
        assert tree_digest(home) == home_before, "a dry run wrote under the shared HOME"
        result = world.apm("install", cwd=home, expect=None)

    text = result.stdout + result.stderr
    assert result.returncode == 0, text
    assert config.read_bytes() == config_before, "the shared config's bytes changed"
    assert _runs(config, "pkgb-marker"), "the other scope's entry was removed"
    flat = " ".join(text.split())  # a long line may wrap
    segments = re.split(r"(?=\[[!ix+*>]\])", flat)
    named = [s for s in segments if s.startswith("[!]") and ".codex/hooks.json" in s]
    assert len(named) == 1, text
    # The owner's entry-level step (R143a), whatever the entry's marker spelling.
    # A printable sentinel: the owner sanitizes control characters (printable_ascii_text).
    head, tail = shared_entry_next_step("@ENTRY@", ".codex/hooks.json").split("@ENTRY@")
    assert head in named[0] and " ".join(tail.split()) in named[0], named[0]
    assert KEPT_FILE_NEXT_STEP not in named[0], named[0]
    if op == "install-drop":
        # One owner (shared_edited_entry_lines): the dry run's line is the real line, verb aside.
        def body(segment: str, verb: str) -> str:
            rest = segment.split(verb, 1)[1]
            return rest[: rest.index(" ".join(tail.split())) + len(" ".join(tail.split()))]

        assert body(predicted[0], "Would keep ") == body(named[0], "Kept "), (predicted, named)


def _bare(record: dict) -> dict:
    return {key: value for key, value in record.items() if key != "_apm_source"}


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
    user_entry = None
    if ownership == "legacy-inline":
        # A config from before the sidecar: every APM entry carries its marker inline,
        # beside the user's own unmarked entry. That inline record is proof (R188).
        records = json.loads(shared.sidecar.read_text(encoding="utf-8"))
        config = json.loads(shared.config.read_text(encoding="utf-8"))
        for event, rows in config["hooks"].items():
            for row in rows:
                owner = [r["_apm_source"] for r in records.get(event, []) if _bare(r) == row]
                row.update({"_apm_source": owner[0]} if owner else {})
        assert all("_apm_source" in r for rows in config["hooks"].values() for r in rows), config
        user_entry = {"matcher": "Read", "hooks": [{"type": "command", "command": "echo mine"}]}
        config["hooks"]["PreToolUse"].append(user_entry)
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
    if user_entry is not None:
        config = json.loads(shared.config.read_text(encoding="utf-8"))
        assert config["hooks"]["PreToolUse"].count(user_entry) == 1, config
    assert shared.scope_state(user=False) == project_before  # I5

    restored = shared.apm("install")  # the [i] line's hint

    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert shared.entries(marker) == [entry], shared.entries(marker)


def test_upgrade_never_retires_a_user_edited_copy_of_a_home_root_local_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R188 negative (AUD): the v0.39.2 `-g` copy of the HOME project's root-local hook is
    recorded by BOTH scopes' rows, but the user edited it. Only an entry an exact record
    proves is retired, so the upgraded `-g` keeps the edited entry byte-identical (and its
    script), whatever the proven retire predicate says about its script path."""
    from apm_cli.utils.yaml_io import load_yaml

    shared = SharedWorld(tmp_path, apm_binary_path)
    marker = "home-only"
    _home_root_local_hook(shared, marker)
    shared.install("project-first")
    script = next(shared.home.joinpath(".claude").rglob(f"{marker}.sh"))
    for path in (shared.config, shared.sidecar):  # the v0.39.2 -g form, in both files
        path.write_text(
            path.read_text(encoding="utf-8").replace("${CLAUDE_PROJECT_DIR}", "$HOME"),
            encoding="utf-8",
        )
    config = json.loads(shared.config.read_text(encoding="utf-8"))
    for row in config["hooks"]["PreToolUse"]:
        for handler in row.get("hooks", []):
            if f"{marker}.sh" in handler["command"]:
                handler["command"] += " strict"  # the user's edit: no record matches it
    shared.config.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    (edited,) = shared.entries(marker)
    user_lock = shared.user_dir / "apm.lock.yaml"
    data = load_yaml(user_lock)
    project_rows = load_yaml(shared.home / "apm.lock.yaml")["local_deployed_files"]
    data["local_deployed_files"] = sorted({*data.get("local_deployed_files", []), *project_rows})
    dump_yaml(data, user_lock)

    upgraded = shared.apm("install", "-g")

    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert edited in shared.entries(marker), "a user-edited entry was retired"
    assert sum(" strict" in json.dumps(e) for e in shared.entries(marker)) == 1
    assert script.is_file(), "the script a kept entry runs was deleted"


def _rows_naming(lock_path: Path, needle: str) -> list[str]:
    """The lockfile's lines naming *needle*; none when the lockfile is gone."""
    if not lock_path.exists():
        return []
    return [line for line in lock_path.read_text(encoding="utf-8").splitlines() if needle in line]


@pytest.mark.parametrize("retiring", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_a_kept_shared_entry_hands_its_script_over_on_full_uninstall(
    tmp_path: Path, apm_binary_path: Path, target: str, retiring: str
) -> None:
    """R143a hand-over (QL R-143a-claim, revised): both scopes deploy into one shared config
    and the retiring scope's entry was edited. A full uninstall keeps that entry and names it
    once (rc 0); the script it runs stays byte-identical but is handed to the user, so the
    retiring lock records none of the package's rows. The next install of that scope leaves
    the entry and the script alone (I2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    user = retiring == "user"
    mine, theirs = (user_dir, home) if user else (home, user_dir)
    packages = {}
    for directory, name, package in ((mine, "mine", "alpha"), (theirs, "theirs", "beta")):
        packages[package] = world.isolated.package_root / package
        _hook_package(packages[package], package)
        dump_yaml(
            {
                "name": name,
                "version": "1.0.0",
                "targets": [target],
                "dependencies": {"apm": [str(packages[package])]},
                "executables": {"allow": {str(packages[package]): {"hooks": True}}},
            },
            directory / "apm.yml",
        )
    config = home / KNOWN_TARGETS[target].root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    config.parent.mkdir(parents=True, exist_ok=True)
    flag = ("-g",) if user else ()
    world.apm("install", cwd=home)
    world.apm("install", "-g", cwd=home)
    assert _runs(config, "alpha.sh") and _runs(config, "beta.sh")
    lock = mine / "apm.lock.yaml"
    scripts = [
        line.strip().lstrip("- ").strip("'\"")
        for line in _rows_naming(lock, "alpha.sh")
        if line.strip().startswith("- ")
    ]
    assert scripts, _rows_naming(lock, "alpha.sh")
    script_bytes = {rel: (home / rel).read_bytes() for rel in scripts}
    doc = json.loads(config.read_text(encoding="utf-8"))
    for entries in doc["hooks"].values():
        for entry in entries:
            for hook in entry.get("hooks", [entry]):
                if "alpha.sh" in hook.get("command", ""):
                    hook["command"] += " --mine"  # a user tuning the hook keeps its script
    config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    result = world.apm("uninstall", *flag, str(packages["alpha"]), cwd=home, expect=None)

    flat = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, flat
    shown = f"{KNOWN_TARGETS[target].root_dir}/{_MERGE_HOOK_TARGETS[target].config_filename}"
    segments = re.split(r"(?=\[[!ix+*>]\])", flat)
    named = [s for s in segments if s.startswith("[!]") and shown in s]
    assert len(named) == 1, flat
    assert "Cannot remove" not in flat and "Uninstall stopped" not in flat, flat
    assert json.loads(config.read_text(encoding="utf-8")) == doc, "the edited entry changed"
    assert {rel: (home / rel).read_bytes() for rel in scripts} == script_bytes
    assert _rows_naming(lock, "alpha") == [], "the retiring lock still names the package"

    settled = config.read_bytes()
    again = world.apm("install", *flag, cwd=home, expect=None)

    assert again.returncode == 0, again.stdout + again.stderr
    assert config.read_bytes() == settled, "the next install touched the handed-over entry"
    assert {rel: (home / rel).read_bytes() for rel in scripts} == script_bytes
