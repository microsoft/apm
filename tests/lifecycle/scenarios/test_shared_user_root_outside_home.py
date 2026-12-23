"""Two harnesses sharing one user root outside HOME are refused before any write (#7543).

PROMISE: P-INV-I7 -- ``apm install -g`` refuses, writing nothing, when the Claude and
Copilot user roots (``CLAUDE_CONFIG_DIR``, ``COPILOT_HOME``) resolve to one folder
outside ``$HOME``: v1.0.0 never installed there. ``install -g --frozen`` and
``apm audit --ci`` give the same refusal (I3), and the printed way out converges.
A single root outside HOME, and a folder the two share inside HOME, install as before.
CELL: OP=install,audit SCOPE=user SRC=local PRIM=hook+skill+agent
ROOT={shared outside HOME, one outside HOME, shared inside HOME}
OWNER: integration/user_root_paths.py refuse_shared_root_outside_home
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle import driver, law_c
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="POSIX user roots"),
    pytest.mark.promise("P-INV-I7", "P-INV-I3", "P-INV-I9"),
]

_HOOK = (
    '{"hooks": {"PreToolUse": [{"matcher": "Bash", '
    '"hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}]}}\n'
)
_REFUSAL = "a folder outside your home folder; two harnesses cannot share one user root there"


def _said(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _package(world: World) -> Path:
    """A hook, a skill and an agent, so each harness root would receive files."""
    root = world.root / "p-hooked"
    (root / ".apm/hooks/scripts").mkdir(parents=True)
    (root / ".apm/hooks/pre.json").write_text(_HOOK, encoding="ascii")
    (root / ".apm/hooks/scripts/p.sh").write_text("#!/bin/bash\nexit 0\n", "ascii")
    skill = root / ".apm/skills/p-hooked/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: p-hooked\ndescription: Hooked.\n---\n\nUse.\n", "ascii")
    agent = root / ".apm/agents/p-hooked.agent.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("---\ndescription: Hooked agent.\n---\n\nAct.\n", "ascii")
    (root / "apm.yml").write_text("name: p-hooked\nversion: 1.0.0\n", encoding="ascii")
    return root


def _declare(world: World, package: Path) -> None:
    (world.apm_home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        f"dependencies:\n  apm:\n    - {package}\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )


def _durable(roots: dict[str, Path]) -> dict[tuple[str, str], str]:
    """Every file under *roots* and its fingerprint, the per-process lock files excepted."""
    return {
        (root_id, entry.relative_path): entry.fingerprint
        for root_id, snapshot in law_c.capture(roots).items()
        for entry in snapshot.entries
        if Path(entry.relative_path).name not in law_c.PER_PROCESS_NAMES
    }


def _point(world: World, claude: Path, copilot: Path) -> None:
    for path in (claude, copilot):
        path.mkdir(parents=True, exist_ok=True)
    world.env["CLAUDE_CONFIG_DIR"] = str(claude)
    world.env["COPILOT_HOME"] = str(copilot)


def _relocated(world: World) -> tuple[Path, Path, dict[str, Path]]:
    """Installed with both roots in HOME, then both pointed at one folder outside it.

    Returns the package, the shared folder and every root a refusal must leave as it
    is: the project (user-scope commands run there), HOME, APM_HOME and the folder.
    """
    use_policy(world, "allow")
    package = _package(world)
    _declare(world, package)
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    shared = world.root / "outside" / "shared"
    _point(world, shared, shared)
    roots = {
        "project": world.project,
        "home": world.home,
        "apm_home": world.apm_home,
        "shared": shared,
    }
    return package, shared, roots


def _refused(refused, shared: Path) -> str:
    text = _said(refused)
    assert refused.returncode == 1, text
    assert text.count(_REFUSAL) == 1, text  # I9: one line; I3: the same answer
    assert f"both point at {shared.resolve()}" in text, text
    assert "Point CLAUDE_CONFIG_DIR and COPILOT_HOME at different folders" in text, text
    return text


def test_claude_and_copilot_sharing_a_root_outside_home_are_refused(
    lifecycle_world: World,
) -> None:
    """install, --frozen, update and audit refuse with one line and write nothing; the
    printed way out (keep both roots inside the home folder) converges."""
    world = lifecycle_world
    _package_dir, shared, roots = _relocated(world)
    before = _durable(roots)

    for argv, scope in (
        (("install",), "user"),
        (("install", "--frozen"), "user"),
        (("update", "--yes"), "user"),
        (("audit", "--ci"), "apm-home"),
    ):
        text = _refused(driver.run(world, argv, scope=scope), shared)
        assert _durable(roots) == before, text  # I7: nothing written

    # The printed way out (keep both roots inside the home folder), then the same command.
    del world.env["CLAUDE_CONFIG_DIR"], world.env["COPILOT_HOME"]
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _durable(roots) == before, _said(again)  # I2: back where it was, no bytes moved
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert (frozen.returncode, audited.returncode) == (0, 0), _said(frozen) + _said(audited)


def test_uninstall_under_a_shared_root_outside_home_is_refused_then_converges(
    lifecycle_world: World,
) -> None:
    """uninstall -g gets the same refusal and writes nothing; after the printed step
    (the roots back inside HOME) the same uninstall succeeds."""
    world = lifecycle_world
    package, shared, roots = _relocated(world)
    before = _durable(roots)

    text = _refused(driver.run(world, ("uninstall", str(package)), scope="user"), shared)
    assert _durable(roots) == before, text  # I7: nothing written

    del world.env["CLAUDE_CONFIG_DIR"], world.env["COPILOT_HOME"]
    removed = driver.run(world, ("uninstall", str(package)), scope="user")
    assert removed.returncode == 0, _said(removed)
    assert str(package) not in (world.apm_home / "apm.yml").read_text(encoding="utf-8")


def test_another_pair_sharing_a_root_outside_home_installs_as_before(
    lifecycle_world: World,
) -> None:
    """Only the pair v1.0.0 refused is refused: Claude and Codex on one folder outside
    HOME install as main does."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    (world.apm_home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n"
        f"dependencies:\n  apm:\n    - {package}\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )
    shared = world.root / "outside" / "shared"
    shared.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["CODEX_HOME"] = str(shared)
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert _REFUSAL not in _said(installed), _said(installed)


@pytest.mark.parametrize("layout", ["one-outside", "shared-inside"])
def test_one_root_outside_home_or_a_root_shared_inside_installs_as_before(
    lifecycle_world: World, layout: str
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    _declare(world, _package(world))
    if layout == "one-outside":
        _point(world, world.root / "outside" / "claude", world.home / ".copilot")
    else:
        shared = world.home / ".shared"
        _point(world, shared, shared)
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert _REFUSAL not in _said(installed), _said(installed)


# --- the refusal's write set and its selection (#7620 review) ----------------------------


def _plugin_folder(world: World) -> Path:
    """A Claude plugin folder (native route): its install registers a marketplace."""
    root = world.root / "p-plugin"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/plugin.json").write_text('{"name": "p-plugin"}\n', "ascii")
    skill = root / "skills/p-plugin/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: p-plugin\ndescription: Plugin.\n---\n\nUse.\n", "ascii")
    return root


def _fresh_shared(world: World, package: Path) -> tuple[Path, dict[str, Path]]:
    """A user manifest declaring Claude and Copilot, both roots one folder outside HOME,
    nothing installed yet; every root a refusal must leave byte-equal."""
    use_policy(world, "allow")
    _declare(world, package)
    driver.seed_world_homes(world)  # the developer's harness homes, before the snapshot
    shared = world.root / "outside" / "shared"
    _point(world, shared, shared)
    roots = {
        "project": world.project,
        "home": world.home,
        "apm_home": world.apm_home,
        "shared": shared,
    }
    return shared, roots


@pytest.mark.parametrize("dependency", ["package", "plugin-folder"])
def test_a_refused_install_writes_nothing_in_any_root(
    lifecycle_world: World, dependency: str
) -> None:
    """I7: the refusal comes before every write, the native route's marketplace
    reconcile (Claude's known_marketplaces.json, APM's receipts) included: project,
    HOME, APM_HOME and the shared folder stay byte-equal."""
    world = lifecycle_world
    package = _package(world) if dependency == "package" else _plugin_folder(world)
    shared, roots = _fresh_shared(world, package)
    before = _durable(roots)

    text = _refused(driver.run(world, ("install",), scope="user"), shared)

    assert _durable(roots) == before, text
    assert not list(shared.rglob("known_marketplaces.json")), text


def test_no_pre_install_script_runs_before_the_refusal(lifecycle_world: World) -> None:
    """A user-scope pre-install script (the user tier needs no trust) never runs for an
    install the shared root refuses: the refusal is decided before any lifecycle script.
    Control: the same script runs once the roots are back inside HOME."""
    world = lifecycle_world
    package = _package(world)
    shared, roots = _fresh_shared(world, package)
    marker = world.root / "pre-install.ran"
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="ascii")
        + "lifecycle:\n  pre-install:\n"
        + f'    - {{type: command, bash: "echo ran > {marker.as_posix()}"}}\n',
        encoding="ascii",
    )
    before = _durable(roots)

    text = _refused(driver.run(world, ("install",), scope="user"), shared)

    assert not marker.exists(), text
    assert _durable(roots) == before, text

    # Positive control: same world and script, roots not shared -> the script runs.
    del world.env["CLAUDE_CONFIG_DIR"], world.env["COPILOT_HOME"]
    installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert marker.read_text(encoding="ascii").strip() == "ran", _said(installed)


def test_an_mcp_install_is_refused_before_any_write(lifecycle_world: World) -> None:
    """``install -g --mcp`` resolves the same user targets: refused, nothing written,
    no server entry in either harness's config."""
    world = lifecycle_world
    shared, roots = _fresh_shared(world, _package(world))
    before = _durable(roots)

    argv = ("install", "--mcp", "p-srv", "--", "node", "srv.js")
    text = _refused(driver.run(world, argv, scope="user"), shared)

    assert _durable(roots) == before, text
    assert "p-srv" not in (world.apm_home / "apm.yml").read_text(encoding="ascii"), text


def test_a_run_selecting_only_claude_installs_into_a_shared_root_outside_home(
    lifecycle_world: World,
) -> None:
    """Only harnesses the command selects are compared: ``install -g --target claude``
    under a manifest declaring Claude and Copilot on one folder outside HOME installs
    Claude's files there, as main does, and never names the shared-root refusal."""
    world = lifecycle_world
    shared, _roots = _fresh_shared(world, _package(world))

    installed = driver.run(world, ("install", "--target", "claude"), scope="user")

    text = _said(installed)
    assert installed.returncode == 0, text
    assert _REFUSAL not in text, text
    assert (shared / "skills" / "p-hooked" / "SKILL.md").is_file(), text


def _untargeted(world: World, package: Path) -> None:
    """A user manifest naming no targets: the selection comes from elsewhere."""
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ndependencies:\n  apm:\n    - {package}\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )


def test_audit_judges_the_targets_the_lockfile_records(lifecycle_world: World) -> None:
    """With no targets in the user manifest, audit selects the targets the lockfile
    records (its canonical read-only selection), not every harness found: after
    ``install -g --target claude`` into the shared folder outside HOME, ``audit --ci``
    is not refused."""
    world = lifecycle_world
    package = _package(world)
    shared, _roots = _fresh_shared(world, package)
    _untargeted(world, package)
    installed = driver.run(world, ("install", "--target", "claude"), scope="user")
    assert installed.returncode == 0, _said(installed)

    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    text = _said(audited)
    assert _REFUSAL not in text, text
    assert (shared / "skills" / "p-hooked" / "SKILL.md").is_file(), text


def test_a_json_audit_refusal_is_one_json_error_document(lifecycle_world: World) -> None:
    """``audit --ci -f json`` keeps its output contract when refused: one JSON error
    document on stdout, the line on stderr, exit 1, nothing written."""
    import json

    world = lifecycle_world
    _package_dir, shared, roots = _relocated(world)
    before = _durable(roots)

    audited = driver.run(world, ("audit", "--ci", "-f", "json"), scope="apm-home")

    assert audited.returncode == 1, _said(audited)
    document = json.loads(audited.stdout)
    assert document["ok"] is False and document["errors"], audited.stdout
    assert _REFUSAL not in audited.stdout, audited.stdout  # the detail stays on stderr
    assert audited.stderr.count(_REFUSAL) == 1, audited.stderr
    assert f"both point at {shared.resolve()}" in audited.stderr, audited.stderr
    assert _durable(roots) == before, _said(audited)


def test_an_mcp_install_excluding_copilot_configures_only_claude(lifecycle_world: World) -> None:
    """``--exclude`` is applied (the canonical runtime exclusion) before the shared-root
    check: an MCP install selecting Claude and Copilot but excluding Copilot writes only
    Claude's server entry and is not refused."""
    world = lifecycle_world
    _shared, _roots = _fresh_shared(world, _package(world))

    argv = ("install", "--target", "claude,copilot", "--exclude", "copilot")
    argv += ("--mcp", "p-srv", "--", "node", "srv.js")
    installed = driver.run(world, argv, scope="user")

    text = _said(installed)
    assert _REFUSAL not in text, text
    assert installed.returncode == 0, text
    assert "p-srv" in (world.apm_home / "apm.yml").read_text(encoding="ascii"), text


@pytest.mark.parametrize(
    ("saved", "folder_exists", "refused"),
    [("claude", True, False), ("claude,copilot", False, True)],
    ids=["saved-claude", "saved-claude-copilot"],
)
def test_the_saved_target_default_decides_the_selection(
    lifecycle_world: World, saved: str, folder_exists: bool, refused: bool
) -> None:
    """With no targets in the user manifest, the saved ``apm config target`` default is
    the selection (the canonical effective-target decision): a saved ``claude`` installs
    into the shared folder outside HOME; a saved ``claude,copilot`` is refused even
    before that folder exists, writing nothing."""
    world = lifecycle_world
    package = _package(world)
    shared, roots = _fresh_shared(world, package)
    _untargeted(world, package)
    configured = driver.run(world, ("config", "set", "target", saved))
    assert configured.returncode == 0, _said(configured)
    if not folder_exists:
        shared.rmdir()
        roots.pop("shared")
    before = _durable(roots)

    installed = driver.run(world, ("install",), scope="user")

    if refused:
        text = _refused(installed, shared)
        assert _durable(roots) == before, text
        assert not shared.exists(), text
    else:
        text = _said(installed)
        assert installed.returncode == 0 and _REFUSAL not in text, text
        assert (shared / "skills" / "p-hooked" / "SKILL.md").is_file(), text


def test_each_scopes_audit_names_only_its_own_recorded_targets(lifecycle_world: World) -> None:
    """Control for the recorded-target fix (QL 12:06): a project install for Copilot and
    a user install for Claude, neither manifest naming targets; the user audit judges
    only Claude and the project audit only Copilot."""
    world = lifecycle_world
    use_policy(world, "allow")
    package = _package(world)
    _untargeted(world, package)
    (world.project / "apm.yml").write_text(
        f"name: proj\nversion: 1.0.0\ndependencies:\n  apm:\n    - {package}\n"
        f"executables:\n  allow:\n    {package}: {{hooks: true}}\n",
        encoding="ascii",
    )
    project = driver.run(world, ("install", "--target", "copilot"))
    user = driver.run(world, ("install", "--target", "claude"), scope="user")
    assert (project.returncode, user.returncode) == (0, 0), _said(project) + _said(user)

    user_audit = _said(driver.run(world, ("audit", "--ci", "-v"), scope="apm-home"))
    project_audit = _said(driver.run(world, ("audit", "--ci", "-v")))
    assert ".claude/" in user_audit and ".github/" not in user_audit, user_audit
    assert ".github/" in project_audit and ".claude/" not in project_audit, project_audit


def _harness_binaries(world: World) -> None:
    """``claude`` and ``copilot`` on PATH, which MCP's runtime discovery selects."""
    bin_dir = world.root / "harness-bin"
    bin_dir.mkdir(exist_ok=True)
    for name in ("claude", "copilot"):
        (bin_dir / name).write_text("#!/bin/sh\necho 1.0.0\n", encoding="ascii")
        (bin_dir / name).chmod(0o755)
    world.env["PATH"] = f"{bin_dir}{os.pathsep}{world.env.get('PATH', '')}"


@pytest.mark.parametrize(
    ("exclude", "refused"), [(None, True), ("claude", False)], ids=["both", "exclude-claude"]
)
def test_an_untargeted_mcp_install_judges_mcps_runtime_discovery(
    lifecycle_world: World, exclude: str | None, refused: bool
) -> None:
    """With no declared or saved targets, ``install -g --mcp`` is judged on MCP's own
    runtime discovery (binaries included), before any write: Claude and Copilot
    discovered for one folder outside HOME is refused even before that folder exists;
    excluding Claude leaves Copilot alone and installs."""
    world = lifecycle_world
    package = _package(world)
    shared, roots = _fresh_shared(world, package)
    _untargeted(world, package)
    _harness_binaries(world)
    if refused:
        shared.rmdir()
        roots.pop("shared")
    before = _durable(roots)

    argv = ("install", *(("--exclude", exclude) if exclude else ()))
    argv += ("--mcp", "p-srv", "--", "node", "srv.js")
    installed = driver.run(world, argv, scope="user")

    if refused:
        text = _refused(installed, shared)
        assert _durable(roots) == before, text
    else:
        text = _said(installed)
        assert installed.returncode == 0 and _REFUSAL not in text, text


def test_uninstall_after_a_claude_only_install_is_not_refused(lifecycle_world: World) -> None:
    """Uninstall judges what the lockfile records: after ``install -g --target claude``
    into the shared folder outside HOME (no manifest targets), uninstalling the package
    is not refused and removes Claude's files."""
    world = lifecycle_world
    package = _package(world)
    shared, _roots = _fresh_shared(world, package)
    _untargeted(world, package)
    installed = driver.run(world, ("install", "--target", "claude"), scope="user")
    assert installed.returncode == 0, _said(installed)

    removed = driver.run(world, ("uninstall", str(package)), scope="user")

    text = _said(removed)
    assert removed.returncode == 0 and _REFUSAL not in text, text
    assert not (shared / "skills" / "p-hooked").exists(), text


def test_uninstall_judges_recorded_targets_not_the_saved_default(lifecycle_world: World) -> None:
    """Both harnesses recorded, a saved ``claude`` default and no manifest targets: the
    uninstall would clean both, so it is refused and writes nothing."""
    world = lifecycle_world
    package, shared, roots = _relocated(world)
    _untargeted(world, package)
    configured = driver.run(world, ("config", "set", "target", "claude"))
    assert configured.returncode == 0, _said(configured)
    before = _durable(roots)

    text = _refused(driver.run(world, ("uninstall", str(package)), scope="user"), shared)

    assert _durable(roots) == before, text


def test_uninstall_after_a_claude_only_install_under_both_declared_is_not_refused(
    lifecycle_world: World,
) -> None:
    """A manifest declaring both harnesses, installed only for Claude into the shared
    folder outside HOME: cleanup touches only what is recorded, so uninstall proceeds."""
    world = lifecycle_world
    package = _package(world)
    shared, _roots = _fresh_shared(world, package)
    installed = driver.run(world, ("install", "--target", "claude"), scope="user")
    assert installed.returncode == 0, _said(installed)

    removed = driver.run(world, ("uninstall", str(package)), scope="user")

    said = _said(removed)
    assert removed.returncode == 0 and _REFUSAL not in said, said
    assert not (shared / "skills" / "p-hooked").exists(), said
