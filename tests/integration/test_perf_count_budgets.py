"""Performance promise engine, layer 1: count budgets (P-PERF-count-budgets).

Counts, not time: git spawns by verb, HTTP requests and connects, files and
bytes hashed, files written, realpath/stat/lstat calls and lockfile reads are
the same on every runner, so this is a required check. The world is the
seeded ``tree-10`` fixture behind the offline mirror (rtt 0):

- install-cold: an empty download cache and a fresh checkout;
- install-noop: the same project again, everything installed;
- install-warm: a fresh checkout with the cache the cold install filled;
- outdated: that installed project asks which dependencies have newer refs;
- update: ``update -y`` on that project, with nothing newer to take;
- install-cold-auth / install-warm-auth: cold and warm again for an authenticated
  user (a token, auth tried first: the token-first git path private hosts take).

A second world, one local package of 50 skills, budgets the per-skill path cost:

- install-50-skills: ``install`` into a project that targets Claude;
- install-g-50-skills: ``install -g`` into the user scope (``~/.claude``).

Their ``fs.stat_calls`` and ``fs.lstat_calls`` rows hold v0.39.2's count, so a
release may not spend more than 5% over it (QL R198).

A third world is the #5838 shape: 14 new local Claude-style plugins (39 skills,
166 non-ASCII Markdown files) installed with ``install -g --target opencode``
on top of 9 installed (install-g-14-plugins), then all 23 passed again
(install-g-23-plugins-repass).

Each journey's counters must stay within ``tests/perf/count_budgets.json``.
Over budget, or a counter with no row, fails with the diff; a counter well under
its budget prints a "tighten" note. Set ``APM_PERF_COUNT_BUDGETS_MEASURE=1`` to
print the measured counters instead (to write or re-measure the rows).

The engine runs through the ``apm_engine_command`` fixture (the Python CLI) so the
counting ``sitecustomize`` loads; a frozen binary would not load it.
"""

from __future__ import annotations

import ast
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
from tests.fixtures.perf.count_budgets import (
    CLAUDE_JOURNEYS,
    COMPILE_JOURNEYS,
    FLOOR_TABLE_PATH,
    IMPORT_MODULES,
    JOURNAL_JOURNEYS,
    LINKING_SKILL_JOURNEYS,
    LIST_JOURNEYS,
    LOOSE_PLUGIN_JOURNEYS,
    NATIVE_JOURNEYS,
    NESTED_JOURNEYS,
    OVERLAY_JOURNEYS,
    PLUGIN_JOURNEYS,
    SKILL_JOURNEYS,
    TREE_JOURNEYS,
    compare,
    flatten,
    floor_table_problems,
    install_phase_buckets,
    load_budgets,
)
from tests.fixtures.perf.counters import run_counted as _run_counted
from tests.fixtures.perf.counters import spawn_counter_module
from tests.fixtures.perf.generator import TreeFixture, consumer_manifest, package_spec, write_lf
from tests.fixtures.perf.plugins import NEW_SKILLS, build_plugin_world
from tests.fixtures.perf.recipes import TreeRecipe
from tests.fixtures.perf.restore import restore_in_place

# Rule (e): every count row runs its child in a pinned env (old: the host env, so the
# verdict key's env inputs made hashed_bytes follow PATH and the checkout path).
run_counted = functools.partial(_run_counted, pin=True)
_PINNED_CLOCK = {"APM_PERF_PIN_CLOCK": "1"}  # one timestamp width (spawn_counter docstring)


def _measures_the_installed_build() -> bool:
    """Whether this environment's apm is the installed build users run (#6346).

    The entrypoint's verdict build identity reads a wheel's RECORD, but walks and
    hashes every file of an editable install (verdict_core.compute_build_identity),
    a cost no user pays. Lifecycle Smoke installs --no-editable and measures here.
    """
    import apm_cli
    from apm_cli.install.verdict_core import installed_record

    package = os.path.dirname(os.path.realpath(apm_cli.__file__))
    return getattr(sys, "frozen", False) or installed_record(package) is not None


pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.xdist_group("perf-count-budgets"),
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(sys.platform != "linux", reason="budgets are measured on Linux"),
]


# Lifecycle Smoke sets this: there an editable apm is a broken setup, not a skip.
_REQUIRED_ENV = "APM_REQUIRE_COUNT_BUDGETS"


@pytest.fixture(autouse=True)
def _installed_build_only() -> None:
    if _measures_the_installed_build():
        return
    reason = "count budgets measure the installed wheel (#6346); this apm is an editable install"
    if os.environ.get(_REQUIRED_ENV) == "1":
        pytest.fail(f"{_REQUIRED_ENV}=1 but {reason}: install with uv sync --no-editable")
    pytest.skip(f"{reason}; Lifecycle Smoke runs them --no-editable")


_TREE = "tree-10"
# Link-free: on macOS /tmp is a link to /private/tmp, which defeats resolve_path's
# per-command proofs and doubles lstat (identical "/tmp" on Linux, where rows run).
_FIXED_ROOT = os.path.realpath("/tmp")
# A fixed placeholder token the offline mirror accepts; auth is tried first.
# The auth journeys also count the masking of the resolved token in output (#6768).
_AUTH = {
    "GITHUB_APM_PAT": "ghp_" + "0" * 36,
    "APM_GITHUB_AUTH_FIRST": "1",
    "APM_PERF_COUNT_MASKS": "1",
}
_MEASURE = os.environ.get("APM_PERF_COUNT_BUDGETS_MEASURE") == "1"


class TightenNote(UserWarning):
    """A counter is under its budget by more than the slack."""


class DuplicateFillNote(UserWarning):
    """Install workers computed one cache key more than once (a diagnostic, never a waiver)."""


class ImportNote(UserWarning):
    """The modules one apm process imported, reported on every journey (#7116)."""


class SelfRecordNote(UserWarning):
    """apm's own dist-info RECORD bytes the build identity hashed: reported on every
    row, passing or not, since they no longer count toward fs.hashed_bytes (#7011)."""


# Each journey's in-process ref listings that ran git instead, by reason: not a
# budget row, named in an over-budget message so a +1 ls-remote says why.
_FALLBACKS: dict[str, dict[str, int]] = {}
_FILLS: dict[str, dict[str, int]] = {}
_PHASES: dict[str, dict[str, dict[str, int]]] = {}


@pytest.fixture(scope="module")
def journey_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """Run every journey once, in order; each journey's result, lockfile and counters."""
    # realpath lstat()s every path component, so the counts depend on how deep the world
    # sits. pytest's basetemp depth differs between jobs (xdist adds popen-gwN/), so the
    # world lives at a fixed depth instead: /tmp/apm-perf-<random>.
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_journeys(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    tree = build_tree(TREE_RECIPES[_TREE], work / "tree")
    runs: dict[str, tuple] = {}
    with serve_offline(tree, work / "world") as world:
        project = work / "project"

        def checkout() -> None:
            if project.exists():
                shutil.rmtree(project)
            shutil.copytree(tree.project, project)

        def run(journey: str, *args: str, env: dict[str, str] | None = None) -> None:
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, *args],
                cwd=project,
                # An inherited APM_GITHUB_AUTH_FIRST=1 would move the anonymous
                # journeys onto the token-first path; only _AUTH turns it on.
                env={**world.env, "APM_GITHUB_AUTH_FIRST": "0", **(env or {})},
                log=work / f"{journey}.jsonl",
            )
            locked = (project / "apm.lock.yaml").is_file()
            runs[journey] = (result, locked, flatten(counts, world.traffic().as_dict()))
            _FALLBACKS[journey] = counts.get("fallbacks", {})
            _FILLS[journey] = counts.get("fills", {})

        world.clear_cache()
        checkout()
        run("install-cold", "install")
        run("install-noop", "install")
        run("install-noop-replay", "install")
        checkout()
        run("install-warm", "install")
        run("outdated", "outdated")
        run("update", "update", "-y")
        world.clear_cache()
        checkout()
        run("install-cold-auth", "install", env=_AUTH)
        checkout()
        run("install-warm-auth", "install", env=_AUTH)
    return runs


_SKILLS = 50


@pytest.fixture(scope="module")
def skill_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """Install one local package of 50 skills at project scope, then at user scope."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_skill_journeys(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _skills_package(root: Path) -> Path:
    (root / "apm.yml").parent.mkdir(parents=True)
    (root / "apm.yml").write_text("name: skills50\nversion: 1.0.0\n", encoding="utf-8")
    for i in range(_SKILLS):
        skill = root / ".apm" / "skills" / f"s{i:02d}"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: s{i:02d}\ndescription: skill {i}\n---\nBody {i}.\n", encoding="utf-8"
        )
    return root


@pytest.fixture(scope="module")
def claude_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """A converged claude project re-installing one local package, without and with a hook."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_claude_journeys(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_claude_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    runs: dict[str, tuple] = {}
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        for journey, hooked in (
            ("install-local-claude-hookfree", False),
            ("install-local-claude-hooked", True),
        ):
            # Named apart from the project: a package spelled like the project is its own (#5602).
            package = _skills_package(isolated.package_root / f"{journey}-package")
            if hooked:
                hook = package / ".apm" / "hooks" / "post-write.json"
                hook.parent.mkdir(parents=True)
                command = {"type": "command", "command": "echo post-write"}
                document = {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [command]}]}}
                hook.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
            project = isolated.work_root / journey
            (project / ".claude").mkdir(parents=True)
            manifest = {
                "name": f"{journey}-project",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [str(package)]},
            }
            dump_yaml(manifest, project / "apm.yml")
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
            first, _ = run_counted(
                [*apm, "install"], cwd=project, env=env, log=work / "setup.jsonl"
            )
            assert first.returncode == 0, first.stdout[-2000:] + first.stderr[-2000:]
            sidecar = (project / ".claude" / "apm-hooks.json").is_file()
            assert sidecar is hooked, f"{journey}: apm-hooks.json present={sidecar}"
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, "install"], cwd=project, env=env, log=work / f"{journey}.jsonl"
            )
            locked = (project / "apm.lock.yaml").is_file()
            runs[journey] = (result, locked, flatten(counts, world.traffic().as_dict()))
            if hooked:
                runs.update(_run_dropped_journeys(work, apm, world, env, project))
    return runs


@pytest.fixture(scope="module")
def journal_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """A converged claude project adding one local package: both journals' success path."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_journal_journeys(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_journal_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    """``apm install <package>`` on a converged project, journal writes counted (#6383).

    The success path of an add writes the deploy journal and the manifest record;
    the commit marks follow the lockfile, so it pays no marker before it.
    """
    runs: dict[str, tuple] = {}
    first_journey, add_journey = JOURNAL_JOURNEYS
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        installed = _skills_package(isolated.package_root / f"{first_journey}-package")
        added = _skills_package(isolated.package_root / f"{add_journey}-package")
        project = isolated.work_root / "journaled"
        (project / ".claude").mkdir(parents=True)
        manifest = {
            "name": "journaled-project",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(installed)]},
        }
        dump_yaml(manifest, project / "apm.yml")
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        for journey, args in ((first_journey, ()), (add_journey, (str(added),))):
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, "install", *args],
                cwd=project,
                env=env,
                log=work / f"{journey}.jsonl",
                journal=True,
            )
            declared = all(a in (project / "apm.yml").read_text(encoding="utf-8") for a in args)
            locked = (project / "apm.lock.yaml").is_file() and declared
            observed = flatten(counts, world.traffic().as_dict())
            runs[journey] = (result, locked, observed, counts["written"])
        # Then a no-op install of the converged project: what it writes, path by path.
        before = _project_tree(project)
        result, counts = run_counted(
            [*apm, "install"], cwd=project, env=env, log=work / "noop.jsonl", journal=True
        )
        runs["noop"] = (result, counts["written"], project, before, _project_tree(project))
    return runs


def _project_tree(project: Path) -> dict[str, tuple[bytes, int]]:
    """Every file of *project* with its bytes and modification time (ns)."""
    return {
        path.relative_to(project).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _run_dropped_journeys(work: Path, apm: list[str], world, env: dict, project: Path) -> dict:
    """A pull drops the last hook package: its merged entry waits for the full install
    (#6263). Counted with the fast path on (it must decline first, cheaply) and off."""
    runs: dict[str, tuple] = {}
    snapshot = work / "dropped-snapshot"
    shutil.copytree(project, snapshot, symlinks=True)
    # Both runs start from the same receipts: the first one's sweep retires them.
    home = world.apm_home
    receipts = {
        path.name: work / f"dropped-{path.name}" for path in home.glob("deployment-receipts*")
    }
    for name, saved in receipts.items():
        shutil.copytree(home / name, saved, symlinks=True)
    for journey, fast in (
        ("install-local-claude-dropped", None),
        ("install-local-claude-dropped-full", "0"),
    ):
        restore_in_place(snapshot, project)  # Keep the original receipt binding.
        for name, saved in receipts.items():
            shutil.rmtree(home / name, ignore_errors=True)
            shutil.copytree(saved, home / name, symlinks=True)
        manifest = load_yaml(project / "apm.yml")
        manifest["dependencies"]["apm"] = []
        dump_yaml(manifest, project / "apm.yml")
        lock = load_yaml(project / "apm.lock.yaml")
        lock["dependencies"] = []
        lock["deployments"] = []
        dump_yaml(lock, project / "apm.lock.yaml")
        world.reset_traffic()
        # With the fast path on, files_written runs +2 over the off pass: fast_entry's
        # lifecycle-lock state writes before any decline, the same floor main pays.
        run_env = env if fast is None else {**env, "APM_INSTALL_FAST_PATH": fast}
        result, counts = run_counted(
            [*apm, "install"], cwd=project, env=run_env, log=work / f"{journey}.jsonl"
        )
        settings = project / ".claude" / "settings.json"
        held = settings.is_file() and "post-write" in settings.read_text(encoding="utf-8")
        # Check cleanup separately: #3188 can also sweep after a receipt rebind.
        swept = not any((project / ".claude" / "skills").glob("*/SKILL.md"))
        retired = result.returncode == 0 and not held and swept
        runs[journey] = (result, retired, flatten(counts, world.traffic().as_dict()))
    return runs


def _run_skill_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    # An offline world serving nothing: its recording proxy counts any HTTP the
    # local-package installs make, so the http rows are measured, not assumed.
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        package = _skills_package(isolated.package_root / "skills50")
        manifest = {
            "name": "skills50-user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        }
        project = isolated.work_root / "project"
        (project / ".claude").mkdir(parents=True)
        dump_yaml(manifest, project / "apm.yml")
        (isolated.home / ".claude").mkdir(parents=True, exist_ok=True)
        dump_yaml(manifest, isolated.config_root / "apm.yml")
        runs: dict[str, tuple] = {}
        for journey, args, cwd, root in (
            ("install-50-skills", ("install",), project, project),
            ("install-g-50-skills", ("install", "-g"), isolated.home, isolated.config_root),
        ):
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, *args],
                cwd=cwd,
                env={**world.env, "APM_GITHUB_AUTH_FIRST": "0"},
                log=work / f"{journey}.jsonl",
            )
            deployed = len(list((cwd / ".claude" / "skills").glob("*/SKILL.md")))
            locked = (root / "apm.lock.yaml").is_file() and deployed == _SKILLS
            runs[journey] = (result, locked, flatten(counts, world.traffic().as_dict()))
            runs["un" + journey] = _uninstall_skills(
                world, work, apm, args[1:], package, cwd, cwd / ".claude" / "skills", "un" + journey
            )
    runs["install-g-50-skills-linked"], runs["uninstall-g-50-skills-linked"] = (
        _run_linked_skill_journey(work, apm)
    )
    runs.update(_run_linking_skill_journeys(work, apm))
    return runs


def _run_linking_skill_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    """install -g, audit --ci and install -g --frozen of 50 skills that each link to one
    shared document outside their folder (#7410: link text costs per path, not per link);
    then a frozen install where Claude and Copilot share one root (CLAUDE_CONFIG_DIR ==
    COPILOT_HOME) inside HOME, whose lock keys resolve through the same memo. A shared
    root outside HOME is refused since #7620 (#7543)."""
    runs = _linking_journeys(
        work,
        apm,
        "world-linking",
        (
            ("install-g-50-linking-skills", ("install", "-g"), False),
            ("audit-g-50-linking-skills", ("audit", "--ci"), True),
            ("install-g-50-linking-skills-frozen", ("install", "-g", "--frozen"), False),
        ),
    )
    runs.update(
        _linking_journeys(
            work,
            apm,
            "world-linking-shared",
            (
                ("install-g-50-linking-skills-shared-root-setup", ("install", "-g"), False),
                (
                    "install-g-50-linking-skills-shared-root-frozen",
                    ("install", "-g", "--frozen"),
                    False,
                ),
            ),
            shared=True,
        )
    )
    return runs


def _linking_journeys(
    work: Path, apm: list[str], name: str, steps: tuple, *, shared: bool = False
) -> dict[str, tuple]:
    with serve_offline((), work / name) as world:
        isolated = world.isolated
        package = _skills_package(isolated.package_root / "skills50")
        for skill in (package / ".apm" / "skills").iterdir():
            text = (skill / "SKILL.md").read_text(encoding="utf-8")
            (skill / "SKILL.md").write_text(
                text + "Read [the guide](../../../docs/guide.md) first.\n", encoding="utf-8"
            )
        (package / "docs").mkdir()
        (package / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
        dump_yaml(
            {
                "name": "skills50-user",
                "version": "1.0.0",
                "targets": ["claude", "copilot"] if shared else ["claude"],
                "dependencies": {"apm": [str(package)]},
            },
            isolated.config_root / "apm.yml",
        )
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        root = isolated.home / ".claude"
        if shared:
            root = isolated.home / "shared-harness"
            env.update(CLAUDE_CONFIG_DIR=str(root), COPILOT_HOME=str(root))
            (root / "skills").mkdir(parents=True)
        else:
            root.mkdir(parents=True, exist_ok=True)  # the world the plain rows were measured in
        runs: dict[str, tuple] = {}
        for journey, args, from_config in steps:
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, *args],
                cwd=isolated.config_root if from_config else isolated.home,
                env=env,
                log=work / f"{journey}.jsonl",
            )
            linked = [
                path
                for path in (root / "skills").glob("*/SKILL.md")
                if "](../../../" in path.read_text(encoding="utf-8")
            ]
            done = result.returncode == 0 and len(linked) == _SKILLS
            runs[journey] = (result, done, flatten(counts, world.traffic().as_dict()))
        return runs


def _uninstall_skills(
    world,
    work: Path,
    apm: list[str],
    scope: tuple[str, ...],
    package: Path,
    cwd: Path,
    skills: Path,
    journey: str,
) -> tuple:
    """Uninstall the 50-skill package just installed; every skill must be gone (R-198u)."""
    world.reset_traffic()
    result, counts = run_counted(
        [*apm, "uninstall", *scope, str(package)],
        cwd=cwd,
        env={**world.env, "APM_GITHUB_AUTH_FIRST": "0"},
        log=work / f"{journey}.jsonl",
    )
    removed = result.returncode == 0 and not list(skills.glob("*/SKILL.md"))
    return (result, removed, flatten(counts, world.traffic().as_dict()))


def _run_linked_skill_journey(work: Path, apm: list[str]) -> tuple[tuple, tuple]:
    """install -g, then uninstall -g, with ~/.claude a link the user owns to ~/dotfiles/claude (#5598)."""
    with serve_offline((), work / "world-linked") as world:
        isolated = world.isolated
        package = _skills_package(isolated.package_root / "skills50")
        dotfiles = isolated.home / "dotfiles" / "claude"
        dotfiles.mkdir(parents=True)
        (isolated.home / ".claude").symlink_to(dotfiles, target_is_directory=True)
        dump_yaml(
            {
                "name": "skills50-user",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [str(package)]},
            },
            isolated.config_root / "apm.yml",
        )
        world.reset_traffic()
        result, counts = run_counted(
            [*apm, "install", "-g"],
            cwd=isolated.home,
            env={**world.env, "APM_GITHUB_AUTH_FIRST": "0"},
            log=work / "install-g-50-skills-linked.jsonl",
        )
        deployed = len(list((dotfiles / "skills").glob("*/SKILL.md")))
        locked = (isolated.config_root / "apm.lock.yaml").is_file() and deployed == _SKILLS
        installed = (result, locked, flatten(counts, world.traffic().as_dict()))
        uninstalled = _uninstall_skills(
            world,
            work,
            apm,
            ("-g",),
            package,
            isolated.home,
            dotfiles / "skills",
            "uninstall-g-50-skills-linked",
        )
        return installed, uninstalled


@pytest.fixture(scope="module")
def plugin_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """The #5838 world: 14 new local plugins on 9 installed, then all 23 again."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_plugin_journeys(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _newest_change_ns(root: Path) -> int:
    """The latest mtime or ctime of any entry under *root* (never following a link)."""
    newest = 0
    for folder, dirs, files in os.walk(root):
        for name in (*dirs, *files):
            info = os.lstat(os.path.join(folder, name))
            newest = max(newest, info.st_mtime_ns, info.st_ctime_ns)
    return newest


def _wait_until_settled(root: Path) -> None:
    """Start the re-pass only once every input it reads is past the racy grain.

    A no-op re-pass records its verdict, and the read set keys a file the run
    opened by its stat tuple unless it changed within ``RACY_GRAIN_NS`` before
    the record is issued; then it also hashes the file (the git-index rule,
    install/read_set.py). Back to back, how much of the previous journey is
    still racy depends on the runner's speed, so apm.lock.yaml was read 25 or 26
    times. A real re-pass comes later: the world waits out the grain (polled
    against the owner's constants), so the count is the settled one.
    """
    from apm_cli.install.read_set import RACY_GRAIN_NS, TICK_LAG_NS

    newest = _newest_change_ns(root)
    deadline = time.time_ns() + 10 * (RACY_GRAIN_NS + TICK_LAG_NS)
    while time.time_ns() - newest <= RACY_GRAIN_NS + TICK_LAG_NS:
        now = time.time_ns()
        if now > deadline:
            pytest.fail(
                f"inputs under {root} never settled: newest change {newest} ns, now {now} ns "
                "(clock skew or a future timestamp)"
            )
        time.sleep(TICK_LAG_NS / 1e9)


def _run_plugin_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        install = [*apm, "install", "-g", "--target", "opencode"]
        pre, _ = run_counted(
            [*install, *map(str, plugins.pre)],
            cwd=isolated.home,
            env=env,
            log=work / "pre.jsonl",
            fs=False,
        )
        assert pre.returncode == 0, pre.stdout[-3000:] + pre.stderr[-3000:]
        # #5831: user-scope OpenCode skills deploy to the shared ~/.agents/skills.
        skills = isolated.home / ".agents" / "skills"
        runs: dict[str, tuple] = {}
        for journey, paths in (
            ("install-g-14-plugins", plugins.new),
            ("install-g-23-plugins-repass", (*plugins.pre, *plugins.new)),
        ):
            if journey == "install-g-23-plugins-repass":
                _wait_until_settled(work / "world")
            world.reset_traffic()
            result, counts = run_counted(
                [*install, *map(str, paths)],
                cwd=isolated.home,
                env=env,
                log=work / f"{journey}.jsonl",
                calls=True,
                phases=True,
            )
            _PHASES[journey] = counts.get("phases", {})
            deployed = len(list(skills.glob("*/SKILL.md")))
            locked = (isolated.config_root / "apm.lock.yaml").is_file() and deployed == (
                NEW_SKILLS + 27
            )
            runs[journey] = (result, locked, flatten(counts, world.traffic().as_dict()))
    return runs


@pytest.fixture(scope="module")
def list_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """``apm list`` over 50 skills deployed for claude and copilot (50 copy pairs)."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_list_journeys(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_list_journeys(work: Path, apm: list[str]) -> dict[str, tuple]:
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        package = _skills_package(isolated.package_root / "skills50")
        project = isolated.work_root / "project"
        project.mkdir(parents=True)
        dump_yaml(
            {
                "name": "skills50-list",
                "version": "1.0.0",
                "targets": ["claude", "copilot"],
                "dependencies": {"apm": [str(package)]},
            },
            project / "apm.yml",
        )
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        installed, _ = run_counted(
            [*apm, "install"], cwd=project, env=env, log=work / "install.jsonl", fs=False
        )
        assert installed.returncode == 0, installed.stdout[-3000:] + installed.stderr[-3000:]
        world.reset_traffic()
        result, counts = run_counted(
            [*apm, "list"], cwd=project, env=env, log=work / "list-50-skills-2-targets.jsonl"
        )
        copies = 2 * _SKILLS
        listed = f"[+] {copies} copies from APM packages checked: {copies} locked," in result.stdout
        runs = {
            "list-50-skills-2-targets": (result, listed, flatten(counts, world.traffic().as_dict()))
        }
        # A reader with the journal directory present but only retained copies in it
        # (#6383): the interrupted-install gate pays one scandir and reads nothing else.
        retained = world.apm_home / "install-snapshots" / "retained-perf"
        retained.mkdir(parents=True)
        (retained / "RETAINED").write_text("kept\n", encoding="ascii")
        world.reset_traffic()
        result, counts = run_counted(
            [*apm, "list"], cwd=project, env=env, log=work / "list-retained-journal.jsonl"
        )
        listed = f"[+] {copies} copies from APM packages checked: {copies} locked," in result.stdout
        runs["list-50-skills-retained-journal"] = (
            result,
            listed,
            flatten(counts, world.traffic().as_dict()),
        )
        return runs


_NOOP_REPLAY = "install fast path: no-op (desired state already deployed)"
# The setup install attests its state, so a user's next install is this no-op (#6578).
_NOOP_ATTESTED = "install fast path: no-op (attested record)"
# A counted run can hit (#6578), so a later repeat is served by the run's own record.
_NOOP_VERIFIED = "install fast path: no-op (verified-state record)"


@pytest.fixture(scope="module")
def loose_plugin_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """A converged project with one Claude-format plugin on opencode, installed again."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_plugin_noop_journey(
            work,
            list(apm_engine_command),
            "install-noop-loose-plugin",
            ("opencode",),
            fast_path=_NOOP_ATTESTED,
            replay_journey="install-noop-loose-plugin-replay",
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def native_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """The same plugin on claude + copilot, a native plugin, installed again (#6361).

    Two rows (#6824, QL): the first repeat after the setup install proves the
    no-op and writes the verified-state record (``-record-write``, paid once per
    change); the install after it is the steady state a user's every later no-op
    pays, a record hit (``install-noop-native-plugin``). Both count into one log
    path, so the hit sees the writer's environment. The record hashes timestamps,
    so the clock is pinned to one width; a second world counts both again and the
    determinism cell compares them.
    """
    journey, writer = NATIVE_JOURNEYS
    hit = "install fast path: no-op (verified-state record)"
    runs: dict[str, tuple] = {}
    works = [Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT)) for _ in range(2)]
    try:
        for index, work in enumerate(works):
            counted = _run_plugin_noop_journey(
                work,
                list(apm_engine_command),
                journey,
                ("claude", "copilot"),
                pin_clock=True,
                overlays=({}, {}),
                shared_log=True,
            )
            again = "" if index == 0 else "@again"
            runs[f"{writer}{again}"] = counted[journey]
            result, _replayed, observed = counted[f"{journey}+1"]
            runs[f"{journey}{again}"] = (result, hit in result.stderr, observed)
        yield runs
    finally:
        for work in works:
            shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def nested_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """A converged project whose package holds its own subfolder package, installed again."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_plugin_noop_journey(
            work,
            list(apm_engine_command),
            NESTED_JOURNEYS[0],
            # A loose target: both packages deploy files, so the lock proves the no-op.
            ("opencode",),
            fast_path=_NOOP_ATTESTED,
            tree=_nested_package_tree,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _nested_package_tree(root: Path, targets: tuple[str, ...]) -> TreeFixture:
    """The plugin world's ``kit`` as an APM package declaring its plugins/sub folder."""
    tree = _claude_plugin_tree(root, targets)
    kit = tree.packages["kit"]
    shutil.move(kit / ".claude-plugin", kit / "plugins" / "sub" / ".claude-plugin")
    shutil.move(kit / "skills", kit / "plugins" / "sub" / "skills")
    (kit / ".apm" / "skills" / "kit-own").mkdir(parents=True)
    write_lf(
        kit / ".apm" / "skills" / "kit-own" / "SKILL.md",
        "---\nname: kit-own\ndescription: kit-own\n---\nKit.\n",
    )
    dump_yaml(
        {"name": "kit", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/sub"}]}},
        kit / "apm.yml",
    )
    return tree


@pytest.mark.parametrize("journey", NESTED_JOURNEYS)
def test_nested_journey_stays_within_its_count_budget(journey: str, nested_runs) -> None:
    """#7330: nesting is judged from the lock rows in memory; the no-op reads nothing more."""
    result, replayed, observed = nested_runs[journey]
    assert replayed, result.stderr[-3000:]
    _assert_within_budget(journey, result, replayed, observed)


def _claude_plugin_tree(root: Path, targets: tuple[str, ...]) -> TreeFixture:
    """One Claude-format git plugin ``kit`` and a consumer of it on *targets*."""
    recipe = TreeRecipe(name="plugin-1", packages=1, owner="perf-plugin", targets=targets)
    kit = root / "packages" / "kit"
    (kit / ".claude-plugin").mkdir(parents=True)
    write_lf(kit / ".claude-plugin" / "plugin.json", '{"name": "kit", "version": "1.0.0"}\n')
    (kit / "skills" / "alpha").mkdir(parents=True)
    write_lf(
        kit / "skills" / "alpha" / "SKILL.md",
        "---\nname: alpha\ndescription: alpha\n---\nAlpha.\n",
    )
    project = root / "project"
    project.mkdir(parents=True)
    manifest = consumer_manifest("plugin-1-consumer", [package_spec(recipe, "kit")], targets)
    write_lf(project / "apm.yml", manifest)
    return TreeFixture(
        recipe=recipe,
        root=root,
        project=project,
        packages={"kit": kit},
        edges={"kit": ()},
        roots=("kit",),
    )


def _run_plugin_noop_journey(
    work: Path,
    apm: list[str],
    journey: str,
    targets: tuple[str, ...],
    pin_clock: bool = False,
    overlays: tuple[dict[str, str], ...] = ({},),
    shared_log: bool = False,
    *,
    fast_path: str = _NOOP_REPLAY,
    replay_journey: str | None = None,
    tree: Callable[[Path, tuple[str, ...]], TreeFixture] | None = None,
) -> dict[str, tuple]:
    """Converge the plugin project, then count a repeat install that takes *fast_path*.

    *pin_clock* gives every timestamp a verdict record hashes one width: the clock
    in whole seconds, and the update check (its expiry) fresh at a whole second.
    Each env overlay counts one more replay of the same converged project, keyed
    ``journey`` then ``journey+1`` and on: one root, so one root identity (its
    ``st_dev:st_ino`` text is a verdict input of the width its digits have).
    *replay_journey* then counts the engine replay on a path users hit: the user adds
    a note of their own under a target root, so no record proves the run any more.
    *shared_log* counts every overlay into one log path: the counters hand it to
    the child in APM_PERF_SPAWN_LOG, which a git child's environment copy keys,
    so a per-run path makes each replay's environment differ (#6824).
    """
    tree = (tree or _claude_plugin_tree)(work / "plugin", targets)
    with serve_offline(tree, work / "world") as world:
        project = tree.project
        if "claude" in targets:
            # Claude registers a project marketplace only for a checkout it trusts.
            trusted = {"projects": {str(project.resolve()): {"hasTrustDialogAccepted": True}}}
            (world.isolated.home / ".claude.json").write_text(json.dumps(trusted), "utf-8")
        # trace only writes the fast path's one decision line to stderr.
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0", "APM_INSTALL_FAST_PATH": "trace"}
        if pin_clock:
            env.update(_PINNED_CLOCK)
            _seed_update_check(world.isolated.home)
        first, _ = run_counted(
            [*apm, "install"], cwd=project, env=env, log=work / "setup.jsonl", fs=False
        )
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        lock = (project / "apm.lock.yaml").read_text(encoding="utf-8")
        nested = "virtual_path: plugins/sub" in lock
        assert nested or "package_type: marketplace_plugin" in lock, lock
        runs: dict[str, tuple] = {}
        identity = _root_identity(project)
        for index, overlay in enumerate(overlays):
            name = f"{journey}+{index}" if index else journey
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, "install"],
                cwd=project,
                env={**env, **overlay},
                log=work / f"{journey if shared_log else name}.jsonl",
            )
            replayed = fast_path in result.stderr
            runs[name] = (result, replayed, flatten(counts, world.traffic().as_dict()))
            assert _root_identity(project) == identity  # like with like: one root
        if replay_journey is not None:
            note = project / ".agents" / "notes.md"
            note.parent.mkdir(exist_ok=True)
            note.write_text("My own notes.\n", encoding="utf-8")
            world.reset_traffic()
            result, counts = run_counted(
                [*apm, "install"], cwd=project, env=env, log=work / f"{replay_journey}.jsonl"
            )
            traffic = world.traffic().as_dict()
            runs[replay_journey] = (result, _NOOP_REPLAY in result.stderr, flatten(counts, traffic))
        return runs


def _root_identity(root: Path) -> tuple[int, int]:
    info = os.stat(root)
    return info.st_dev, info.st_ino


@pytest.fixture(scope="module")
def overlay_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """tree-10 with team copilot and this clone's saved personal cursor, installed again."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_overlay_journey(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_overlay_journey(work: Path, apm: list[str]) -> dict[str, tuple]:
    """Converge a personal overlay, then count a repeat install that must replay (#6616)."""
    from apm_cli.install.harness_overlay import save_choice

    tree = build_tree(TREE_RECIPES[_TREE], work / "tree")
    with serve_offline(tree, work / "world") as world:
        project = tree.project
        # A git checkout written by hand (no spawn): the saved choice lives in .git/apm.
        for folder in (".git/objects", ".git/refs/heads"):
            (project / folder).mkdir(parents=True, exist_ok=True)
        (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        save_choice(project, ["cursor"])
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0", "APM_INSTALL_FAST_PATH": "trace"}
        first, _ = run_counted(
            [*apm, "install"], cwd=project, env=env, log=work / "setup.jsonl", fs=False
        )
        assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
        assert (project / ".cursor").is_dir(), first.stdout[-3000:]
        journey = OVERLAY_JOURNEYS[0]
        world.reset_traffic()
        result, counts = run_counted(
            [*apm, "install"], cwd=project, env=env, log=work / f"{journey}.jsonl"
        )
        replayed = "install fast path: no-op" in result.stderr
        return {journey: (result, replayed, flatten(counts, world.traffic().as_dict()))}


@pytest.fixture(scope="module")
def compile_runs(apm_engine_command) -> Iterator[dict[str, tuple]]:
    """A codex git checkout with a gitignored public/ of generated HTML, compiled."""
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        yield _run_compile_journey(work, list(apm_engine_command))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_compile_journey(work: Path, apm: list[str]) -> dict[str, tuple]:
    """``apm compile`` reads the ignored, untracked paths in ONE git call (#7446)."""
    journey = COMPILE_JOURNEYS[0]

    def _write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_lf(path, text)

    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        package = _skills_package(isolated.package_root / f"{journey}-package")
        project = isolated.work_root / journey
        rules = project / ".apm" / "instructions"
        rules.mkdir(parents=True)
        for name, applies in (("general", "**"), ("python", "**/*.py"), ("html", "**/*.html")):
            _write(
                rules / f"{name}.instructions.md",
                f"---\ndescription: {name}\napplyTo: '{applies}'\n---\n\nRule {name}.\n",
            )
        _write(project / "src" / "app.py", "x = 1\n")
        _write(project / ".gitignore", "public/\n")
        for i in range(50):
            _write(project / "public" / f"p{i:02d}" / "index.html", "<html></html>\n")
        manifest = {
            "name": f"{journey}-project",
            "version": "1.0.0",
            "targets": ["codex"],
            "dependencies": {"apm": [str(package)]},
        }
        dump_yaml(manifest, project / "apm.yml")
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        subprocess.run(["git", "init", "-q", str(project)], env=env, check=True)
        first, _ = run_counted(
            [*apm, "install"], cwd=project, env=env, log=work / "setup.jsonl", fs=False
        )
        assert first.returncode == 0, first.stdout[-2000:] + first.stderr[-2000:]
        # A team checkout: what install deployed is committed, public/ stays ignored.
        identity = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"}
        identity |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        for argv in (("add", "-A"), ("commit", "-q", "-m", "team")):
            subprocess.run(["git", *argv], cwd=project, env={**env, **identity}, check=True)
        world.reset_traffic()
        result, counts = run_counted(
            [*apm, "compile"], cwd=project, env=env, log=work / f"{journey}.jsonl"
        )
        placed = (project / "AGENTS.md").is_file() and not (
            project / "public" / "AGENTS.md"
        ).exists()
        return {journey: (result, placed, flatten(counts, world.traffic().as_dict()))}


@pytest.mark.parametrize("journey", COMPILE_JOURNEYS)
def test_compile_journey_stays_within_its_count_budget(journey: str, compile_runs) -> None:
    """#7446: compile asks git for ignored paths once, whatever public/ holds."""
    _assert_within_budget(journey, *compile_runs[journey])


@pytest.mark.parametrize("journey", OVERLAY_JOURNEYS)
def test_overlay_journey_stays_within_its_count_budget(journey: str, overlay_runs) -> None:
    """#6616 (B): a converged personal overlay's repeat install replays within its budget."""
    _assert_within_budget(journey, *overlay_runs[journey])


@pytest.mark.parametrize("journey", NATIVE_JOURNEYS)
def test_native_journey_stays_within_its_count_budget(journey: str, native_runs) -> None:
    """#6361: a repeat install of a native plugin project replays within its budget."""
    _assert_within_budget(journey, *native_runs[journey])


def test_the_native_count_row_is_deterministic_under_the_pinned_clock(native_runs) -> None:
    """#6824 (QL, the #6849 lesson): two fresh worlds count the same record-writing
    repeat and the same hit; any counter that differs names an input the pinned
    clock leaves loose."""
    drift = {}
    for journey in NATIVE_JOURNEYS:
        assert native_runs[journey][0].returncode == 0, native_runs[journey][0].stderr
        first, again = native_runs[journey][2], native_runs[f"{journey}@again"][2]
        drift |= {
            f"{journey} {k}": (v, again.get(k)) for k, v in first.items() if again.get(k) != v
        }

    assert drift == {}, drift


@pytest.fixture(scope="module")
def native_next_install(apm_engine_command) -> tuple[dict, tuple]:
    """The native journey's counted writer and the install after it (#6824).

    Both runs count into one log path, so the next install sees the same
    environment; its verdict diagnostics name any miss (APM_INSTALL_FAST_PATH is
    never keyed).
    """
    journey = NATIVE_JOURNEYS[0]
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        runs = _run_plugin_noop_journey(
            work,
            list(apm_engine_command),
            journey,
            ("claude", "copilot"),
            overlays=({}, {"APM_INSTALL_FAST_PATH": "verdict"}),
            shared_log=True,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return runs[journey][2], runs[f"{journey}+1"]


def test_the_native_journey_s_next_install_is_a_verified_state_record_hit(
    native_next_install: tuple[dict, tuple],
) -> None:
    """#6824 (QL): native rows now record, so the counted repeat of
    install-noop-native-plugin is the proving no-op that writes the record (as the
    loose-plugin row's has been since #6346). The install after it is a hit within
    the old files_written budget (8) and never hashes more than the writer."""
    writer, (result, _replayed, observed) = native_next_install

    assert result.returncode == 0, result.stderr[-3000:]
    assert "[i] verdict record: hit" in result.stderr, result.stderr
    assert observed["fs.files_written"] <= 8, observed
    assert observed["fs.hash_objects"] <= writer["fs.hash_objects"], (observed, writer)


def test_the_native_journey_s_next_install_hit_is_within_the_old_hash_budget(
    native_next_install: tuple[dict, tuple],
) -> None:
    """#6824 (QL, rule A+B): the hit after the native writer hashes within the old
    native no-op budget (32 hash objects). The follow-up removes this mark."""
    _writer, (result, _replayed, observed) = native_next_install

    assert "[i] verdict record: hit" in result.stderr, result.stderr
    assert observed["fs.hash_objects"] <= 32, observed


@pytest.mark.parametrize("journey", LOOSE_PLUGIN_JOURNEYS)
def test_loose_plugin_journey_stays_within_its_count_budget(
    journey: str, loose_plugin_runs
) -> None:
    """#6332: a repeat install of a plugin no target loads natively replays within budget."""
    _assert_within_budget(journey, *loose_plugin_runs[journey])


def test_the_loose_plugin_row_hashes_the_same_bytes_on_any_host_env(
    apm_engine_command,
) -> None:
    """Rule (e): a long host PATH and a long checkout path leave hashed_bytes unchanged.

    The verdict key hashes the env the run reads; the row's pinned env keeps those
    inputs one length on every host. Both compared repeats count the same converged
    project (one root, so one root-identity width), after one warm-up repeat (the
    first repeat after the setup install is its attested no-op and hashes a fixed
    extra once; a counted run can hit since #6578, so the compared repeats are
    verified-state record hits). The clock is pinned to whole seconds, so a verdict
    record's timestamps have one ``repr()`` width too: the bytes are equal.
    """
    journey = LOOSE_PLUGIN_JOURNEYS[0]
    pad = "x" * 300
    padded = {"PATH": os.pathsep.join((f"/{pad}", os.environ.get("PATH", "")))}
    padded |= {name: f"/{pad}/{name.lower()}" for name in ("PWD", "VIRTUAL_ENV", "PYTHONPATH")}
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=_FIXED_ROOT))
    try:
        runs = _run_plugin_noop_journey(
            work,
            list(apm_engine_command),
            journey,
            ("opencode",),
            pin_clock=True,
            overlays=({}, {}, padded),
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    hashed = []
    paths = {journey: _NOOP_ATTESTED, f"{journey}+1": _NOOP_VERIFIED}  # warm-up, plain
    paths[f"{journey}+2"] = _NOOP_VERIFIED  # padded
    for name, path in paths.items():
        result, _, observed = runs[name]
        assert result.returncode == 0 and path in result.stderr, result.stderr[-3000:]
        hashed.append(observed["fs.hashed_bytes"])
    assert hashed[2] == hashed[1], hashed


def _seed_update_check(home: Path) -> None:
    """A fresh update check stamped at a whole second: the run neither checks nor
    touches it, so the record's expiry (its mtime plus a day) has one width."""
    stamp = home / ".cache" / "apm" / "last_version_check"
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.touch()
    now = spawn_counter_module().whole_seconds(time.time)()
    os.utime(stamp, (now, now))


@pytest.mark.parametrize("journey", LIST_JOURNEYS)
def test_list_journey_stays_within_its_count_budget(journey: str, list_runs) -> None:
    """v25: apm list compares 50 copy pairs by content within its read budget (#5916)."""
    _assert_within_budget(journey, *list_runs[journey])


@pytest.mark.parametrize("journey", JOURNAL_JOURNEYS)
def test_journal_journey_stays_within_its_count_budget(journey: str, journal_runs) -> None:
    _assert_within_budget(journey, *journal_runs[journey])


def test_a_noop_install_writes_no_file_inside_the_project(journal_runs) -> None:
    """QL (#6467): an install that changes nothing writes no project file; the deploy
    journal's owner lock lives in APM home, never in the project tree. A local package
    always takes the full run, which stages its resolution under ``apm_modules`` and
    removes it; nothing else in the project changes, bytes or modification times."""
    result, written, project, before, after = journal_runs["noop"]
    assert result.returncode == 0, result.stderr[-3000:]
    root = project.resolve()
    inside = [
        (root / path).resolve().relative_to(root)
        for path in written
        if not path.isdigit() and (root / path).resolve().is_relative_to(root)
    ]
    journal = [p for p in inside if p.name.endswith(".owner") or p.name.startswith("journal.")]
    assert journal == [], journal
    stray = [
        p
        for p in inside
        if p.parts[:2] not in (("apm_modules", ".apm-resolution-staging"), _LOCAL_COPIES)
    ]
    assert stray == [], stray
    assert not (project / "apm_modules" / ".apm-resolution-staging").exists()
    changed = set(after.items()) ^ set(before.items())
    assert sorted(c for c in changed if not c[0].startswith("apm_modules/_local/")) == []


# The local package copies under apm_modules/_local: a no-op install leaves them
# untouched since #6704 (it recopied them, same bytes and new inodes, before).
_LOCAL_COPIES = ("apm_modules", "_local")


def test_a_noop_install_never_recopies_a_local_package(journal_runs) -> None:
    """The one write the no-op cell above leaves to this cell: the local package copies
    under ``apm_modules/_local`` are neither rewritten nor touched by a no-op install."""
    result, written, project, before, after = journal_runs["noop"]
    assert result.returncode == 0, result.stderr[-3000:]
    root = project.resolve()
    recopied = [
        (root / path).resolve().relative_to(root)
        for path in written
        if not path.isdigit()
        and (root / path).resolve().is_relative_to(root / "apm_modules" / "_local")
    ]
    assert recopied == [], recopied[:5]
    changed = set(after.items()) ^ set(before.items())
    assert sorted(c[0] for c in changed if c[0].startswith("apm_modules/_local/")) == []


@pytest.mark.parametrize("journey", CLAUDE_JOURNEYS)
def test_claude_journey_stays_within_its_count_budget(journey: str, claude_runs) -> None:
    """#6263: a converged claude re-install of a local package, without and with hooks."""
    _assert_within_budget(journey, *claude_runs[journey])


@pytest.mark.parametrize("journey", PLUGIN_JOURNEYS)
def test_plugin_journey_stays_within_its_count_budget(journey: str, plugin_runs) -> None:
    """#5838: local multi-plugin install -g stays within its count budget."""
    _assert_within_budget(journey, *plugin_runs[journey])


def test_each_install_phase_is_at_its_floor_or_names_a_faster_design(plugin_runs) -> None:
    """#5838 done-when: each install phase of the 14-plugin journey is at its floor, or
    its row names why not, the faster design and its cost; counts measured per phase."""
    table = json.loads(FLOOR_TABLE_PATH.read_text(encoding="utf-8"))
    journey = table["journey"]
    assert plugin_runs[journey][1], f"{journey} did not converge"
    observed = _PHASES[journey]
    assert observed, f"{journey} recorded no per-phase counts"
    problems = floor_table_problems(table, observed, install_phase_buckets())
    measured = {
        row["phase"]: {
            counter: sum(observed.get(bucket, {}).get(counter, 0) for bucket in row["buckets"])
            for counter in row["counters"]
        }
        for row in table["rows"]
    }
    assert not problems, (
        "install floor table:\n"
        + "\n".join(problems)
        + "\nmeasured per phase: "
        + json.dumps(measured, sort_keys=True)
    )


@pytest.mark.parametrize("journey", SKILL_JOURNEYS + LINKING_SKILL_JOURNEYS)
def test_skill_journey_stays_within_its_count_budget(journey: str, skill_runs) -> None:
    """QL R198/R-198u: 50 skills cost no more stat/lstat than v0.39.2 plus 5%, to install
    and uninstall; 50 linking skills cost per distinct path, not per link (#7410)."""
    _assert_within_budget(journey, *skill_runs[journey])


def test_every_budget_journey_runs_the_shipped_apm_command(apm_engine_command) -> None:
    """Budgets measure what users run: the ``apm`` console script, never an interpreter
    running ``python -m apm_cli.cli``, which skips the entrypoint's verdict and local
    re-pass records and so hides their cost (#6346)."""
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    fixtures = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.endswith("_runs")
    ]
    launches = [
        (fixture.name, ast.unparse(call.args[1]))
        for fixture in fixtures
        for call in ast.walk(fixture)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id.startswith("_run_")
        and len(call.args) > 1
    ]

    assert {name for name, _ in launches} == {fixture.name for fixture in fixtures}
    assert all(argv == "list(apm_engine_command)" for _, argv in launches), launches
    assert len(apm_engine_command) == 1, f"budget journeys launch {apm_engine_command}"
    assert Path(apm_engine_command[0]).name in {"apm", "apm.exe"}, apm_engine_command


@pytest.mark.parametrize("journey", TREE_JOURNEYS)
def test_journey_stays_within_its_count_budget(journey: str, journey_runs) -> None:
    _assert_within_budget(journey, *journey_runs[journey])


def _assert_within_budget(
    journey: str, result, locked: bool, observed: dict[str, int], written: list[str] = ()
) -> None:
    output = f"{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
    assert result.returncode == 0, f"{journey} exited {result.returncode}:\n{output}"
    assert locked, f"{journey} left no apm.lock.yaml (or deployed too few skills):\n{output}"
    # Every journey talks to git and deploys from the lockfile it wrote.
    assert observed.get("fs.lockfile_reads", 0) > 0, observed
    self_record = f"{journey} self_record_bytes: {getattr(observed, 'self_record_bytes', 0)}"
    if _MEASURE:
        pytest.fail(
            "MEASURED " + json.dumps({journey: observed}, sort_keys=True) + "\n" + self_record
        )
    over, tighten = compare(
        journey,
        observed,
        load_budgets().get(journey, {}),
        readers=getattr(observed, "readers", ()),
    )
    warnings.warn(self_record, SelfRecordNote, stacklevel=1)  # visible on green runs
    imports = f"{journey} {IMPORT_MODULES}: {observed.get(IMPORT_MODULES, 0)}"
    warnings.warn(imports, ImportNote, stacklevel=1)  # reported on every journey (#7116)
    for note in tighten:
        warnings.warn(note, TightenNote, stacklevel=1)
    fills = _FILLS.get(journey) or {}
    if fills.get("refills"):
        # A waiter recomputed after an unshared fill (an error or a rejected result).
        warnings.warn(f"{journey} duplicate fills: {fills}", DuplicateFillNote, stacklevel=1)
    fallbacks = _FALLBACKS.get(journey)
    if over and fallbacks:
        over.append(f"{journey} in-process ref listings that ran git instead: {fallbacks}")
    if any(line.split(" ", 2)[1].startswith("fs.files_written") for line in over if " " in line):
        over = [*over, "files written:", *sorted(written)]
    assert not over, "count budget exceeded:\n" + "\n".join([*over, self_record])


def test_the_hash_counters_see_hashlib_new_and_file_digest(tmp_path: Path) -> None:
    """hashlib.new (git object ids) and hashlib.file_digest (drift records) are counted."""
    data = tmp_path / "data.bin"
    data.write_bytes(b"x" * 1000)
    script = (
        "import hashlib, sys\n"
        "hashlib.new('sha1', b'abc', usedforsecurity=False).hexdigest()\n"
        "with open(sys.argv[1], 'rb') as handle:\n"
        "    hashlib.file_digest(handle, 'sha256').hexdigest()\n"
    )
    result, counts = run_counted(
        [sys.executable, "-c", script, str(data)],
        cwd=tmp_path,
        env=dict(os.environ),
        log=tmp_path / "counts.jsonl",
    )
    assert result.returncode == 0, result.stderr
    assert counts["fs"]["hash_objects"] == 2, counts["fs"]
    assert counts["fs"]["hashed_bytes"] == 3 + 1000, counts["fs"]


def test_the_fs_counters_skip_the_interpreters_bytecode_writes(tmp_path: Path) -> None:
    """A cold import writes __pycache__ bytecode; the counters see the same files as warm."""
    package = tmp_path / "fresh"
    package.mkdir()
    (package / "probe_module_5838.py").write_text("VALUE = 1\n", encoding="utf-8")
    script = (
        "import os, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import probe_module_5838\n"
        "with open(os.path.join(sys.argv[1], 'out.txt'), 'w', encoding='utf-8') as handle:\n"
        "    handle.write('x')\n"
        "list(os.scandir(sys.argv[1]))\n"
    )
    env = {key: value for key, value in os.environ.items() if key != "PYTHONDONTWRITEBYTECODE"}
    runs = []
    for name in ("cold", "warm"):
        result, counts = run_counted(
            [sys.executable, "-c", script, str(package)],
            cwd=tmp_path,
            env=env,
            log=tmp_path / f"{name}.jsonl",
        )
        assert result.returncode == 0, result.stderr
        runs.append(counts["fs"])
        if name == "cold":
            assert list((package / "__pycache__").glob("probe_module_5838.*.pyc"))

    assert runs[0] == runs[1], runs
    assert runs[0]["scandir_calls"] >= 1, runs


def test_the_lockfile_read_counter_names_the_apm_cli_code_that_read_it(tmp_path: Path) -> None:
    """Each apm.lock.yaml read is attributed to the first apm_cli frame past the read
    plumbing (here ``install/read_set.py``), so an over-budget red names its reader."""
    lock = tmp_path / "apm.lock.yaml"
    lock.write_text("lockfile_version: '1'\n", encoding="utf-8")
    script = (
        "import sys\n"
        "plumbing, probe = {}, {}\n"
        "exec(compile('def wrapper(p):\\n    with open(p, \"rb\") as h:\\n        return h.read()\\n',"
        " '/x/apm_cli/install/read_set.py', 'exec'), plumbing)\n"
        "probe['wrapper'] = plumbing['wrapper']\n"
        "exec(compile('def read_twice(p):\\n    wrapper(p)\\n    wrapper(p)\\n',"
        " '/x/apm_cli/install/probe_lock_reader.py', 'exec'), probe)\n"
        "probe['read_twice'](sys.argv[1])\n"
    )
    result, counts = run_counted(
        [sys.executable, "-c", script, str(lock)],
        cwd=tmp_path,
        env=dict(os.environ),
        log=tmp_path / "c.jsonl",
    )
    assert result.returncode == 0, result.stderr
    assert counts["fs"]["lockfile_reads"] == 2, counts["fs"]
    callers = {k: v for k, v in counts["fs"].items() if k.startswith("lockfile_read_by.")}
    assert callers == {"lockfile_read_by.install/probe_lock_reader.py:read_twice": 2}, callers


def test_the_fs_counters_still_count_program_writes_into_bytecode_paths(tmp_path: Path) -> None:
    """The filter keys on the import system as caller, not on the path written."""
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "writes_on_import_5838.py").write_text(
        "import sys\n"
        "with open(sys.argv[2], 'w', encoding='utf-8') as handle:\n"
        "    handle.write('import-time')\n",
        encoding="utf-8",
    )
    cache = tmp_path / "skill" / "__pycache__"
    cache.mkdir(parents=True)
    script = (
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import writes_on_import_5838\n"
        "with open(sys.argv[3], 'wb') as handle:\n"
        "    handle.write(b'not bytecode')\n"
    )
    argv = [str(package), str(tmp_path / "import-time.txt"), str(cache / "run.cpython-312.pyc")]
    env = {key: value for key, value in os.environ.items() if key != "PYTHONDONTWRITEBYTECODE"}
    counted = []
    for name in ("bare", "with-program-writes"):
        command = (
            [sys.executable, "-c", "pass"]
            if name == "bare"
            else [sys.executable, "-c", script, *argv]
        )
        result, counts = run_counted(command, cwd=tmp_path, env=env, log=tmp_path / f"{name}.jsonl")
        assert result.returncode == 0, result.stderr
        counted.append(counts["fs"].get("files_written", 0))

    # The import-time write and the write into a __pycache__ path both count.
    assert counted[1] - counted[0] == 2, counted


def test_cold_install_fetches_while_noop_fetches_nothing(journey_runs) -> None:
    """The counters see the work: a cold install fetches over HTTP, a no-op does not.

    A cold install fetches in process (#5330): no ``git clone`` spawn, the work
    shows as HTTP requests; a no-op spawns no clone and sends no request.
    """
    (cold_run, _, cold), (noop_run, _, noop) = (
        journey_runs["install-cold"],
        journey_runs["install-noop"],
    )
    assert (cold_run.returncode, noop_run.returncode) == (0, 0), (cold_run.stderr, noop_run.stderr)
    # Engagement oracle: if the in-process fetch stops engaging, clones come back.
    assert cold.get("git.clone", 0) == 0 and cold["http.requests"] > 0, cold
    assert noop.get("git.clone", 0) == 0 and noop["http.requests"] == 0, noop


def test_authenticated_cold_install_fetches_in_process(journey_runs) -> None:
    """A token takes the in-process fetch too (#5353): no clone spawn, the work is HTTP.

    ``inprocess_fetch._gate`` admits a managed credential for the exact origin,
    so an authenticated cold install fetches every package without ``git clone``.
    """
    cold_run, _, cold = journey_runs["install-cold-auth"]
    assert cold_run.returncode == 0, cold_run.stderr
    assert cold.get("git.clone", 0) == 0 and cold["http.requests"] > 0, cold


def test_outdated_and_auth_journeys_took_the_path_they_budget(journey_runs) -> None:
    """Each journey measured the path it names, not a degraded one with lower counts.

    ``outdated`` reports a failed comparison as an ``unknown`` row and still exits 0,
    and a lost token-first selection runs the auth journeys anonymously; both only
    lower counts, which the budgets report as tighten notes, not failures.
    """
    outdated_run, _, _ = journey_runs["outdated"]
    assert "All dependencies are up-to-date" in outdated_run.stdout, outdated_run.stdout
    for journey in ("install-cold-auth", "install-warm-auth"):
        _, _, observed = journey_runs[journey]
        # Token first: one ref probe per tree package before any fetch, listed
        # in process (#5353), so it shows as requests, not ls-remote spawns.
        assert observed.get("git.ls-remote", 0) == 0, (journey, observed)
        assert observed["http.requests"] >= 10, (journey, observed)
