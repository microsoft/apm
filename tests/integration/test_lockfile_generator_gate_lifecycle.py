"""Installed-CLI proof that lockfile compatibility follows the format (#2334, #5549).

Since 0.37 an older APM refused a lockfile a newer APM wrote (#2334), because an
older APM dropped fields it did not know. 0.39.2 keeps those fields instead, so
the writer's ``apm_version`` only warns: one ``[!]`` line on stderr, the same
exit code and stdout as a same-version lockfile. What an APM cannot read (an
unsupported ``lockfile_version``, a duplicated format key, an unknown
deployment ``kind`` or enum value) is still refused before any byte changes.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from tests.integration._lockfile_compat_kit import (
    DEP_FIELD,
    DEPLOY_FIELD,
    GUIDE,
    TOP_FIELD,
    UNREADABLE,
    VENDOR_FIELD,
    CompatProject,
    assert_newer_warning_once,
    assert_no_move_aside,
    assert_no_newer_warning,
    changed,
    collapsed,
    dep_row,
    deploy_rows,
    durable_project_files,
    evidence,
    normalized,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-COMPAT-format-decides",
        "P-COMPAT-newer-writer-warns-once",
        "P-COMPAT-no-auto-download",
        "P-COMPAT-noop-never-restamps",
        "P-COMPAT-rewrite-stamps-running-version",
        "P-COMPAT-stale-derived-fields-dropped",
        "P-COMPAT-unknown-fields-preserved",
        "P-COMPAT-unreadable-refused-unchanged",
        "P-COMPAT-vendor-keys-always-kept",
    ),
]

# Every command that writes, replays or certifies the lockfile, then the readers.
_COMMANDS = (
    ("install",),
    ("install", "--frozen"),
    ("install", "--dry-run"),
    ("update", "--yes"),
    ("uninstall", "../other"),
    ("prune",),
    ("lock",),
    ("deps", "update"),
    ("audit",),
    ("audit", "--ci"),
    ("pack",),
    ("deps", "list"),
    ("outdated",),
)
# Lead ruling 5549-toplevel-unknowns: a top-level unknown key (not ``x-*``)
# describes the dependency graph, so it goes when a row is added, removed or
# moved (fingerprint change); ``x-*`` vendor keys always stay (req-lk-014).


def _project_files(project: CompatProject) -> dict[str, bytes]:
    return durable_project_files(project.tree())


def _lock_without_stamp(project: CompatProject) -> str:
    if not project.lock.exists():
        return "<absent>"
    return re.sub(r"(?m)^apm_version: .*$", "", project.lock.read_text("utf-8"))


@pytest.mark.parametrize("args", _COMMANDS, ids=lambda args: "-".join(args))
def test_older_cli_warns_once_and_runs_every_lockfile_command(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    """A newer writer changes nothing but one stderr line: same exit, stdout and state."""
    control = CompatProject(tmp_path / "control", apm_binary_path)
    aged = CompatProject(tmp_path / "aged", apm_binary_path)
    for project in (control, aged):
        project.seed()
        # Content drift means a mutating command really rewrites the lockfile.
        project.edit_package("pkg")
    running = aged.stamped()
    newer = aged.newer()
    aged.stamp(newer)

    expected = control.run(*args)
    result = aged.run(*args)

    assert result.returncode == expected.returncode, evidence(result) + evidence(expected)
    roots = (control.isolated.root, aged.isolated.root)
    assert normalized(result.stdout, roots) == normalized(expected.stdout, roots)
    assert_newer_warning_once(result, newer, running)
    assert_no_newer_warning(expected)
    assert _project_files(aged) == _project_files(control), args
    if aged.lock.exists() and aged.stamped() != newer:
        # A rewrite records the running APM (CEO ruling D2).
        assert aged.stamped() == running
        assert _lock_without_stamp(aged) == _lock_without_stamp(control)


@pytest.mark.parametrize(
    ("label", "stamp"),
    [
        ("equal", lambda current, _release: current),
        ("build-metadata", lambda current, _release: f"{current}+build.7"),
        # a0 is the lowest prerelease of the running release, never newer.
        ("own-prerelease", lambda _current, release: "{}.{}.{}a0".format(*release)),
        ("older", lambda _current, _release: "0.1.0"),
        ("unknown", lambda _current, _release: "unknown"),
    ],
)
def test_equal_or_older_generators_continue(
    tmp_path: Path, apm_binary_path: Path, label: str, stamp
) -> None:
    """Equal, older, build-suffixed and prerelease generators keep working, silently."""
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",))
    project.seed()
    current = project.stamped()
    release = tuple(int(part) for part in re.match(r"(\d+)\.(\d+)\.(\d+)", current).groups())
    project.stamp(stamp(current, release))
    project.edit_package("pkg", f"# {label}\n")

    result = project.run("install")
    assert result.returncode == 0, evidence(result)
    assert_no_newer_warning(result)
    assert project.stamped() == current
    deployed = project.root / ".github" / "instructions" / "pkg.instructions.md"
    assert deployed.read_text("utf-8").endswith(f"# {label}\n")


@pytest.mark.parametrize(
    ("label", "edit", "refused"),
    [
        ("duplicate-apm-version", UNREADABLE["duplicate-apm-version"], "apm_version"),
        (
            "duplicate-lockfile-version",
            UNREADABLE["duplicate-lockfile-version"],
            "lockfile_version",
        ),
        ("invalid", lambda text: re.sub(r"(?m)^apm_version: .*$", "apm_version: 1.0", text), None),
        ("null", lambda text: re.sub(r"(?m)^apm_version: .*$", "apm_version: null", text), None),
    ],
)
def test_duplicate_format_keys_fail_closed_and_unverifiable_stamps_run(
    tmp_path: Path, apm_binary_path: Path, label: str, edit, refused: str | None
) -> None:
    """A duplicated format key is unsafe; a malformed stamp no longer decides anything."""
    project = CompatProject(tmp_path, apm_binary_path)
    project.seed()
    project.edit_lock(edit)
    before = project.tree()

    result = project.run("install")
    if refused is None:
        assert result.returncode == 0, evidence(result)
        assert "Refusing" not in collapsed(result.stdout + result.stderr), label
        return
    assert result.returncode == 1, evidence(result)
    assert refused in collapsed(result.stdout + result.stderr), evidence(result)
    assert_no_move_aside(result)
    assert project.tree() == before, label


def test_flow_style_and_legacy_lockfiles_follow_the_format(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Flow-style YAML and a legacy ``apm.lock`` warn on a newer writer, refuse format 5."""
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",))
    project.seed()
    running = project.stamped()
    newer = project.newer()
    for name in ("apm.lock.yaml", "apm.lock"):
        lock = project.root / name
        project.lock.unlink(missing_ok=True)
        lock.write_text(
            f'{{"lockfile_version": "5", "apm_version": "{newer}", "dependencies": []}}\n',
            encoding="utf-8",
        )
        before = project.tree()
        for args in (("install",), ("pack", "--json")):
            result = project.run(*args)
            assert result.returncode == 1, evidence(result)
            assert "Unsupported lockfile version '5'" in collapsed(result.stdout + result.stderr)
            assert_no_move_aside(result)
            assert project.tree() == before, (name, args)
            if args[0] == "pack":
                assert json.loads(result.stdout)["ok"] is False

        lock.write_text(
            f'{{"lockfile_version": "1", "apm_version": "{newer}", "dependencies": []}}\n',
            encoding="utf-8",
        )
        result = project.run("install")
        assert result.returncode == 0, evidence(result)
        assert_newer_warning_once(result, newer, running)
        assert project.lock.exists(), name
        project.lock.unlink()
        lock.unlink(missing_ok=True)


def test_bundle_from_newer_apm_installs_with_a_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A bundle a newer APM packed installs (#3963); its unknown keys stay in the bundle."""
    from tests.integration._dependency_graph_world import NO_POLICY, World

    world = World.create(tmp_path, apm_binary_path)
    world.publish("tool")
    world.manifest(["test/tool"])
    world.apm("install", NO_POLICY)
    current = re.search(r"(?m)^apm_version: (.*)$", world.lock_bytes().decode()).group(1)
    major = int(current.split(".", 1)[0])
    newer = f"{major + 1}.0.0"
    world.apm("pack")
    bundle = next(iter(sorted((world.project / "build").iterdir())))
    embedded = bundle / "apm.lock.yaml"
    embedded.write_text(
        re.sub(r"(?m)^apm_version: .*$", f"apm_version: {newer}", embedded.read_text("utf-8"))
        + f"{TOP_FIELD}: bundle-only\n",
        encoding="utf-8",
    )
    world.project = world.isolated.work_root / "consumer"
    world.project.mkdir()
    world.manifest([])

    result = world.apm("install", str(bundle), NO_POLICY)
    output = collapsed(result.stdout + result.stderr)
    assert f"written by APM {newer}, newer than this APM {current}" in output, output
    assert "Refusing" not in output
    assert (world.project / "apm.lock.yaml").exists()
    # Promise 3: only the destination's own previous fields are carried.
    assert TOP_FIELD not in world.lock()


def test_dependency_failure_is_not_a_version_refusal(tmp_path: Path, apm_binary_path: Path) -> None:
    """A real dependency failure on a current lockfile never reads as a version refusal."""
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",))
    project.seed()
    (project.work / "pkg" / ".apm" / "instructions" / "pkg.instructions.md").unlink()
    (project.work / "pkg" / "apm.yml").unlink()

    result = project.run("install")
    assert result.returncode != 0, evidence(result)
    assert "written by APM" not in collapsed(result.stdout + result.stderr)
    assert "Refusing to run" not in collapsed(result.stdout + result.stderr)


def _user_project(tmp_path: Path, apm_binary_path: Path) -> CompatProject:
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",))
    project.seed()
    (project.isolated.config_root / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ndependencies:\n  apm:\n"
        f"    - path: {(project.work / 'pkg').as_posix()}\n",
        encoding="utf-8",
    )
    result = project.run("install", "-g")
    assert result.returncode == 0, evidence(result)
    return project


def test_user_scope_lockfile_follows_the_format(tmp_path: Path, apm_binary_path: Path) -> None:
    """``-g`` runs on a newer writer's user lockfile and keeps its unknown fields."""
    project = _user_project(tmp_path, apm_binary_path)
    user_lock = project.isolated.config_root / "apm.lock.yaml"
    running = project.stamped(user_lock)
    newer = project.newer()
    project.inject_unknown_fields(user_lock)
    project.stamp(newer, user_lock)
    unchanged = user_lock.read_bytes()

    for args in (("install", "-g"), ("update", "-g", "--yes")):
        result = project.run(*args)
        assert result.returncode == 0, evidence(result)
        assert_newer_warning_once(result, newer, running)
        assert user_lock.read_bytes() == unchanged, args

    # A moved row drops its own fields and the graph-derived top-level key.
    project.edit_package("pkg")
    result = project.run("install", "-g")
    assert result.returncode == 0, evidence(result)
    assert_newer_warning_once(result, newer, running)
    data = project.data(user_lock)
    assert project.stamped(user_lock) == running
    assert data[VENDOR_FIELD] == "vendor"
    assert TOP_FIELD not in data
    assert DEP_FIELD not in dep_row(data, "pkg")

    readable = user_lock.read_text("utf-8")
    for case, edit in sorted(UNREADABLE.items()):
        user_lock.write_text(edit(readable), encoding="utf-8")
        before = project.tree()
        for args in (("install", "-g"), ("update", "-g", "--yes"), ("uninstall", "-g", "pkg")):
            result = project.run(*args)
            assert result.returncode == 1, (case, evidence(result))
            assert_no_move_aside(result)
            assert not changed(before, project.tree()), (case, args)


# (prepare, args, graph changes, row of ``other`` moved)
_WRITERS = {
    "install-new-dependency": (lambda p: p.declare("third"), ("install",), True, False),
    "install-moved-dependency": (lambda p: p.edit_package("other"), ("install",), True, True),
    "update": (lambda p: p.edit_package("other"), ("update", "--yes"), True, True),
    "deps-update": (lambda p: p.edit_package("other"), ("deps", "update"), True, True),
    "uninstall": (None, ("uninstall", "../other"), True, None),
    "prune": (lambda p: p.undeclare("other"), ("prune",), True, None),
    "compile": (None, ("compile",), False, False),
    "mcp": (None, ("install", "--mcp", "foo", "--", "echo", "hi"), False, False),
}


_FINGERPRINT = ("resolved_commit", "resolved_hash", "version", "content_hash", "source_digest")


def _row_fingerprints(data: dict) -> dict[str, tuple]:
    """Each dependency row's content fingerprint, keyed by package name (#5549 rule)."""
    return {
        str(row.get("name") or row.get("repo_url")): tuple(row.get(key) for key in _FINGERPRINT)
        for row in data.get("dependencies") or []
    }


@pytest.mark.parametrize("stamp", ["newer", "equal"])
@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_unknown_fields_survive_every_writer(
    tmp_path: Path, apm_binary_path: Path, writer: str, stamp: str
) -> None:
    """T1/T2: fields this APM does not know survive; a moved row drops only its own.

    The expectation follows the rule, not the resolver: a writer that leaves
    every row's fingerprint unchanged keeps the graph-derived top-level key,
    one that adds, removes or moves a row drops it. ``_WRITERS`` names what
    each writer must at least do (add or remove a row); whether an edited
    local package is re-resolved is the writer's own behaviour.
    """
    prepare, args, graph_changes, other_moved = _WRITERS[writer]
    project = CompatProject(tmp_path, apm_binary_path)
    project.seed()
    running = project.stamped()
    newer = project.newer()
    project.inject_unknown_fields()
    if stamp == "newer":
        project.stamp(newer)
    if prepare is not None:
        prepare(project)
    before = _row_fingerprints(project.data())

    result = project.run(*args)
    assert result.returncode == 0, evidence(result)
    if stamp == "newer":
        assert_newer_warning_once(result, newer, running)
    else:
        assert_no_newer_warning(result)
    data = project.data()
    after = _row_fingerprints(data)
    if project.stamped() != (newer if stamp == "newer" else running):
        assert project.stamped() == running
    assert data[VENDOR_FIELD] == "vendor"
    if not graph_changes:
        assert after == before, writer
    if other_moved is None:
        assert "other" not in after, writer
    elif other_moved and writer != "update":
        # 'apm update' on 0.39.x does not re-resolve an edited local package.
        assert after["other"] != before["other"], writer
    if after == before:
        assert data[TOP_FIELD] == {"kept": True}, writer
    else:
        assert TOP_FIELD not in data, writer
    assert after["pkg"] == before["pkg"], writer
    assert dep_row(data, "pkg")[DEP_FIELD] == "dep:pkg"
    for row in deploy_rows(data, "../pkg"):
        assert row[DEPLOY_FIELD] == f"deploy:{row['value']}"
    if "other" in after:
        if after["other"] != before["other"]:
            assert DEP_FIELD not in dep_row(data, "other"), writer
            for row in deploy_rows(data, "../other"):
                assert DEPLOY_FIELD not in row, writer
        else:
            assert dep_row(data, "other")[DEP_FIELD] == "dep:other", writer


def test_moved_git_dependency_drops_only_its_own_unknown_fields(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T2: the row whose resolved commit moved loses its fields; the other keeps them."""
    from tests.integration._dependency_graph_world import World

    world = World.create(tmp_path, apm_binary_path)
    world.publish("alpha")
    beta = world.publish("beta")
    world.env.pop("CI", None)
    world.manifest(["test/alpha", "test/beta"])
    world.apm("install")
    data = world.lock()
    for row in data["dependencies"]:
        row[DEP_FIELD] = f"dep:{row['repo_url']}"
    for row in data["deployments"]:
        row[DEPLOY_FIELD] = "kept"
    data[TOP_FIELD] = "graph-derived"
    data[VENDOR_FIELD] = "vendor"
    from apm_cli.utils.yaml_io import dump_yaml

    dump_yaml(data, world.project / "apm.lock.yaml")
    before = {row["repo_url"]: row["resolved_commit"] for row in data["dependencies"]}
    (beta / ".apm" / "instructions" / "beta.instructions.md").write_text(GUIDE, "utf-8")
    world.republish("beta")
    env = dict(world.env)
    env.pop("CI", None)

    result = world.runner.run(("update", "--yes"), cwd=world.project, env=env)
    assert result.returncode == 0, evidence(result)
    rows = {row["repo_url"]: row for row in world.lock()["dependencies"]}
    moved = [url for url, row in rows.items() if row["resolved_commit"] != before[url]]
    assert moved == ["test/beta"], rows
    # Lead ruling 5549-toplevel-unknowns: a commit bump drops graph-derived keys.
    assert TOP_FIELD not in world.lock()
    assert world.lock()[VENDOR_FIELD] == "vendor"
    assert DEP_FIELD not in rows["test/beta"]
    assert rows["test/alpha"][DEP_FIELD] == "dep:test/alpha"
    for row in world.lock()["deployments"]:
        owner = row["active_owner"]
        assert (DEPLOY_FIELD in row) == ("alpha" in owner), row


# Mutating commands only: ``--dry-run`` previews without parsing every row.
# Every mutating entry point (#5549 security fold 2). The project uses git
# dependencies because ``apm pack`` refuses local paths.
_FORMAT_WRITERS = (
    ("install",),
    ("install", "--frozen"),
    ("update", "--yes"),
    ("uninstall", "test/other"),
    ("prune",),
    ("lock",),
    ("deps", "update"),
    ("compile",),
    ("install", "--mcp", "foo", "--", "echo", "hi"),
    ("pack",),
)


@pytest.mark.parametrize("case", sorted(UNREADABLE))
def test_unreadable_lockfile_refuses_every_writer_unchanged(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """T3: what this APM cannot read is refused before any byte changes."""
    project = CompatProject(tmp_path, apm_binary_path, git=True)
    project.seed()
    side_doors = (("unpack", project.bundle("apm")), ("install", project.bundle("plugin")))
    project.edit_lock(UNREADABLE[case])
    before = project.tree()

    for args in (*_FORMAT_WRITERS, *side_doors):
        result = project.run(*args)
        assert result.returncode == 1, evidence(result)
        assert_no_move_aside(result)
        assert not changed(before, project.tree()), (case, args)
        if case == "unsupported-version":
            output = collapsed(result.stdout + result.stderr)
            assert "Unsupported lockfile version '5'" in output, evidence(result)
            assert "apm self-update" in output, evidence(result)


_PRE_COMPILE = (
    "lifecycle:\n"
    "  pre-compile:\n"
    "    - type: command\n"
    '      bash: "echo fired >> pre-compile.fired"\n'
)


@pytest.mark.skipif(os.name == "nt", reason="bash lifecycle command")
@pytest.mark.parametrize("case", ["unsupported-version", "unknown-kind", "unknown-exec-status"])
def test_compile_refuses_before_its_pre_compile_scripts_run(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """Security fold 2: no side effect, not even a trusted script, before the refusal."""
    project = CompatProject(tmp_path, apm_binary_path)
    project.extra_manifest = _PRE_COMPILE
    project.write_manifest()
    project.seed()
    trusted = project.run("lifecycle", "trust")
    assert trusted.returncode == 0, evidence(trusted)
    marker = project.root / "pre-compile.fired"
    control = project.run("compile")
    assert control.returncode == 0, evidence(control)
    assert marker.is_file(), evidence(control)
    marker.unlink()
    project.edit_lock(UNREADABLE[case])
    before = project.tree()

    result = project.run("compile")
    assert result.returncode == 1, evidence(result)
    assert not marker.exists(), evidence(result)
    assert not changed(before, project.tree())


@pytest.mark.parametrize("stamp", ["0.39.1", "newer"])
def test_noop_run_leaves_the_lockfile_byte_identical(
    tmp_path: Path, apm_binary_path: Path, stamp: str
) -> None:
    """T6 (promise 7): a run that changes nothing never restamps or rewrites."""
    project = CompatProject(tmp_path, apm_binary_path)
    project.seed()
    project.stamp(project.newer() if stamp == "newer" else stamp)
    before = project.lock.read_bytes()
    files = _project_files(project)

    for args in (
        ("install",),
        ("install", "--frozen"),
        ("update", "--yes"),
        ("deps", "update"),
        ("lock",),
        ("prune",),
        ("audit",),
    ):
        result = project.run(*args)
        assert result.returncode == 0, evidence(result)
        assert project.lock.read_bytes() == before, args
        assert _project_files(project) == files, args


def _drop_dependency(project: CompatProject) -> None:
    project.undeclare("other")


@pytest.mark.parametrize(
    ("label", "prepare", "args"),
    [
        ("uninstall", None, ("uninstall", "../other")),
        ("prune", _drop_dependency, ("prune",)),
        ("install-mcp", None, ("install", "--mcp", "foo", "--", "echo", "hi")),
    ],
)
def test_every_lockfile_writer_stamps_the_running_cli(
    tmp_path: Path, apm_binary_path: Path, label: str, prepare, args: tuple[str, ...]
) -> None:
    """A writer that changes an older APM's lockfile records this APM (ruling D2)."""
    project = CompatProject(tmp_path, apm_binary_path)
    project.seed()
    current = project.stamped()
    project.stamp("0.1.0")
    before = project.lock.read_bytes()
    if prepare is not None:
        prepare(project)

    result = project.run(*args)
    assert result.returncode == 0, evidence(result)
    assert project.lock.read_bytes() != before, label
    assert project.stamped() == current, label


def test_fresh_bundle_install_stamps_the_running_cli(tmp_path: Path, apm_binary_path: Path) -> None:
    """``apm install <bundle>`` creates a lockfile that records the APM that wrote it."""
    from tests.integration._dependency_graph_world import NO_POLICY, World

    world = World.create(tmp_path, apm_binary_path)
    world.publish("tool")
    world.manifest(["test/tool"])
    world.apm("install", NO_POLICY)
    current = re.search(r"(?m)^apm_version: (.*)$", world.lock_bytes().decode()).group(1)
    world.apm("pack")
    bundle = next(iter(sorted((world.project / "build").iterdir())))
    world.project = world.isolated.work_root / "consumer"
    world.project.mkdir()
    world.manifest([])

    world.apm("install", str(bundle), NO_POLICY)
    stamp = re.search(r"(?m)^apm_version: (.*)$", world.lock_bytes().decode())
    assert stamp is not None and stamp.group(1) == current


def test_display_reader_warns_once_on_a_newer_lockfile_without_dependencies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Security fold 7: an empty newer lockfile still gets its one ``[!]`` line."""
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",))
    project.seed()
    running = project.stamped()
    newer = project.newer()
    project.undeclare("pkg")
    project.lock.write_text(
        f"lockfile_version: '4'\napm_version: {newer}\ndependencies: []\n", encoding="utf-8"
    )
    before = project.lock.read_bytes()

    result = project.run("deps", "list")
    assert result.returncode == 0, evidence(result)
    assert_newer_warning_once(result, newer, running)
    assert project.lock.read_bytes() == before


def _apm_release_artifacts(project: CompatProject) -> set[str]:
    """Files outside the project tree that look like an APM install or download."""
    root = project.isolated.root
    found = set()
    for path in root.rglob("*"):
        if not path.is_file() or project.work in path.parents:
            continue
        rel = path.relative_to(root)
        name = path.name.lower()
        if (
            "bin" in rel.parts
            or name in {"apm", "apm.exe"}
            or name.startswith(("apm-cli", "apm_cli-"))
            or name.endswith((".whl", ".tar.gz", ".zip"))
        ):
            found.add(rel.as_posix())
    return found


def test_newer_writer_never_downloads_or_switches_apm(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Promise 8: a newer writer only advises an upgrade; APM never fetches or swaps itself."""
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",))
    project.seed()
    running = project.stamped()
    newer = project.newer()
    version = project.run("--version")
    assert version.returncode == 0, evidence(version)
    binary = apm_binary_path.read_bytes()
    artifacts = _apm_release_artifacts(project)
    project.stamp(newer)
    project.edit_package("pkg")

    # Readers first: the install rewrite records the running APM (D2).
    for args in (("audit",), ("deps", "list"), ("install",)):
        result = project.run(*args)
        assert result.returncode == 0, evidence(result)
        assert_newer_warning_once(result, newer, running)
        assert "apm self-update" in collapsed(result.stderr), evidence(result)

    assert project.stamped() == running
    assert _apm_release_artifacts(project) == artifacts
    assert apm_binary_path.read_bytes() == binary
    again = project.run("--version")
    assert again.returncode == 0, evidence(again)
    assert again.stdout == version.stdout
