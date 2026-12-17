"""A local multi-plugin ``apm install -g`` copies each skill file once (#5838).

The plugin's files go from its source folder to the deploy root in one copy:
normalization maps them in memory and never stages a scratch ``.apm/`` tree, never
hardlinks and never writes into the source folder. Observed at the I/O boundary
(every ``open`` audit event opened for writing, whichever opener raised it) through
a preload that only records, and on the tree: no ``.apm/skills`` is left under
``apm_modules`` (a clone that raises no open event still leaves a tree).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted
from tests.fixtures.perf.plugins import build_plugin_world
from tests.utils.apm_launcher import preloaded_env

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_TRACE = """
import os as _os, sys as _sys
_LOG = {log!r}
_WRITE = _os.O_WRONLY | _os.O_RDWR | _os.O_CREAT | _os.O_APPEND | _os.O_TRUNC
_log = open(_LOG, "a", encoding="utf-8", buffering=1)


def _hook(event, args):
    # Every opener reaches the 'open' audit event: builtins and io.open,
    # Path.write_bytes, os.open (the reflink path) and shutil's copies.
    if event != "open" or not args or not isinstance(args[0], (str, bytes, _os.PathLike)):
        return
    path, mode, flags = (list(args) + [None, None])[:3]
    writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
        isinstance(flags, int) and flags & _WRITE
    )
    if writes:
        _log.write("W " + _os.fsdecode(path) + "\\n")


_sys.addaudithook(_hook)
"""


def _tree(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_a_local_plugin_install_copies_each_skill_file_once(apm_engine_command) -> None:
    # Link-free root (macOS /tmp is a link), on every host's default temp dir.
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-")))
    log = work / "writes.log"
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        install = [*apm_engine_command, "install", "-g", "--target", "opencode"]
        pre, _ = run_counted(
            [*install, *map(str, plugins.pre)], cwd=isolated.home, env=env, log=work / "p.jsonl"
        )
        assert pre.returncode == 0, pre.stdout[-2000:] + pre.stderr[-2000:]
        sources = {path: _tree(path) for path in plugins.new}
        skills = isolated.home / ".agents" / "skills"
        before = set(_tree(skills))
        log.write_text("", encoding="utf-8")
        traced = preloaded_env(env, _TRACE.format(log=str(log)), work / "trace")

        result = subprocess.run(
            [*install, *map(str, plugins.new)],
            cwd=isolated.home,
            env=traced,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        writes = [line.split(" ", 1)[1] for line in log.read_text("utf-8").splitlines()]
        below = [Path(w.split("apm_modules", 1)[1]).parts for w in writes if "apm_modules" in w]
        # The skill receipt is the in-memory mapping's one record per plugin; nothing
        # else is written below any .apm/ (main: 152 skill files into .apm/skills).
        receipt = (".apm", ".plugin-skill-sources.json")
        receipts = [p for p in below if p[-2:] == receipt]
        staged = sorted("/".join(p) for p in below if ".apm" in p[:-1] and p[-2:] != receipt)
        assert staged == [], f"{len(staged)} scratch .apm writes, e.g. {staged[:3]}"
        assert len(receipts) == len(plugins.new), receipts  # the probe is live
        modules = isolated.config_root / "apm_modules"
        mirrors = sorted(str(p) for p in modules.rglob(".apm/skills"))
        assert mirrors == [], f"a .apm/skills tree is left under apm_modules: {mirrors[:3]}"
        deployed = {k: v for k, v in _tree(skills).items() if k not in before}
        for source, tree in sources.items():
            assert _tree(source) == tree, f"source {source.name} changed (bytes or mtime)"
            for rel, (data, _mtime) in tree.items():
                if rel.startswith("skills/"):
                    assert deployed.get(rel[len("skills/") :], (None,))[0] == data, rel


@pytest.mark.parametrize(
    ("codepoint", "blocked", "summary"),
    [
        pytest.param(0x202E, True, "1 critical security finding(s)", id="critical-bidi"),
        pytest.param(0x200B, False, "1 file(s) contain hidden characters", id="warning-zero-width"),
        pytest.param(0x00E9, False, None, id="plain-non-ascii"),
    ],
)
def test_a_crafted_skill_scans_the_same_without_a_scratch_copy(
    apm_engine_command, codepoint: int, blocked: bool, summary: str | None
) -> None:
    """#5838: with no .apm/skills copy the scan reads the source once; findings are as on main.

    main (ae70dd5a) gives the same exit code, the same single named file and the same
    summary line for each of these three skills (QL ruling, #6828).
    """
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-scan-")))
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = isolated.package_root / "crafted"
        skill = plugin / "skills" / "crafted-skill" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        (plugin / ".claude-plugin").mkdir()
        (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "crafted"}\n', "utf-8")
        skill.write_text(
            f"---\nname: crafted-skill\ndescription: crafted\n---\n# s\nline {chr(codepoint)} two\n",
            encoding="utf-8",
        )
        source = _tree(plugin)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}

        result = subprocess.run(
            [*apm_engine_command, "install", "-g", "--target", "opencode", str(plugin)],
            cwd=isolated.home,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        out = result.stdout + result.stderr
        deployed = isolated.home / ".agents" / "skills" / "crafted-skill" / "SKILL.md"
        assert _tree(plugin) == source, "the source changed (bytes or mtime)"
        assert ".apm/skills" not in out, out[-2000:]
        if blocked:
            assert result.returncode == 1, out[-2000:]
            assert not deployed.exists()
            assert out.count("|-- skills/crafted-skill/SKILL.md") == 1, out[-2000:]
        else:
            assert result.returncode == 0, out[-2000:]
            assert deployed.read_bytes() == skill.read_bytes()
        if summary is None:
            assert "hidden character" not in out, out[-2000:]
        else:
            assert out.count(summary) == 1, out[-2000:]


def test_a_root_skill_plugin_still_deploys_its_nested_skill(apm_engine_command) -> None:
    """Copilot :325: a local plugin with a root SKILL.md and skills/child deploys the root
    skill and the standalone child, as on main, though no .apm/skills copy is made."""
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-root-")))
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = isolated.package_root / "plug"
        (plugin / ".claude-plugin").mkdir(parents=True)
        (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "plug"}\n', "utf-8")
        (plugin / "SKILL.md").write_text(
            "---\nname: plug\ndescription: root\n---\n# root\n", "utf-8"
        )
        child = plugin / "skills" / "child" / "SKILL.md"
        child.parent.mkdir(parents=True)
        child.write_text("---\nname: child\ndescription: child\n---\n# child\n", "utf-8")
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}

        result = subprocess.run(
            [*apm_engine_command, "install", "-g", "--target", "opencode", str(plugin)],
            cwd=isolated.home,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        skills = isolated.home / ".agents" / "skills"
        assert (skills / "plug" / "SKILL.md").read_bytes() == (plugin / "SKILL.md").read_bytes()
        assert (skills / "child" / "SKILL.md").read_bytes() == child.read_bytes()
        modules = isolated.config_root / "apm_modules"
        assert sorted(str(p) for p in modules.rglob(".apm/skills")) == []


def _root_skill_plugin(root: Path) -> Path:
    plugin = root / "plug"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / "SKILL.md").write_text("---\nname: plug\ndescription: root\n---\n# root\n", "utf-8")
    return plugin


def _install_g(apm_engine_command, isolated, env, plugin: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*apm_engine_command, "install", "-g", "--target", "opencode", str(plugin)],
        cwd=isolated.home,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("layout", ["declared-under-apm", "edited-legacy-mirror"])
def test_a_root_skill_plugin_deploys_each_child_from_its_receipt_source(
    apm_engine_command, layout: str
) -> None:
    """Copilot :325 and skill_preflight:68: a declared child outside skills/ is in the
    deploy plan, and an edited legacy .apm/skills mirror is never what deploys: the
    deployed child is the receipt's source, the bytes the disclosure scan reads."""
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-child-")))
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = _root_skill_plugin(isolated.package_root)
        body = "---\nname: child\ndescription: child\n---\n# child\n"
        if layout == "declared-under-apm":
            child = plugin / ".apm" / "authored" / "child" / "SKILL.md"
            manifest = '{"name": "plug", "skills": ["./.apm/authored/child"]}\n'
        else:
            child = plugin / "skills" / "child" / "SKILL.md"
            manifest = '{"name": "plug"}\n'
            mirror = plugin / ".apm" / "skills" / "child" / "SKILL.md"
            mirror.parent.mkdir(parents=True)
            mirror.write_text(body + "edited in the mirror\n", "utf-8")
        (plugin / ".claude-plugin" / "plugin.json").write_text(manifest, "utf-8")
        child.parent.mkdir(parents=True)
        child.write_text(body, "utf-8")
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}

        result = _install_g(apm_engine_command, isolated, env, plugin)

        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        deployed = isolated.home / ".agents" / "skills" / "child" / "SKILL.md"
        assert deployed.read_bytes() == child.read_bytes()


def test_a_root_declared_native_skill_deploys_no_generated_file(apm_engine_command) -> None:
    """Copilot deployable_source_plan:595: skills: ["./"] with a root SKILL.md maps the
    root itself in the receipt; it is the native skill, never a child, so neither the
    generated apm.yml nor the receipt is planned or deployed."""
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-rootdecl-")))
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = _root_skill_plugin(isolated.package_root)
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "plug", "skills": ["./"]}\n', "utf-8"
        )
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}

        result = _install_g(apm_engine_command, isolated, env, plugin)

        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        skills = isolated.home / ".agents" / "skills"
        assert (skills / "plug" / "SKILL.md").read_bytes() == (plugin / "SKILL.md").read_bytes()
        deployed = sorted(p.relative_to(skills).as_posix() for p in skills.rglob("*"))
        assert not [p for p in deployed if p.endswith(("apm.yml", ".plugin-skill-sources.json"))], (
            deployed
        )
        assert not [p for p in deployed if "/.apm" in p or p.startswith(".apm")], deployed


def test_update_plan_indexes_the_receipt_children_of_a_root_skill_plugin(
    apm_engine_command,
) -> None:
    """Copilot :325 (FX-XZ): the update plan indexes receipt children as deployment
    does: an edited skills/child of a root-SKILL.md plugin is never -child, and a
    child added next to it is +fresh."""
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-update-")))
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = _root_skill_plugin(isolated.package_root)
        (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "plug"}\n', "utf-8")
        child = plugin / "skills" / "child" / "SKILL.md"
        child.parent.mkdir(parents=True)
        child.write_text("---\nname: child\ndescription: child\n---\n# child\n", "utf-8")
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        assert _install_g(apm_engine_command, isolated, env, plugin).returncode == 0
        child.write_text("---\nname: child\ndescription: child\n---\n# child v2\n", "utf-8")
        fresh = plugin / "skills" / "fresh" / "SKILL.md"
        fresh.parent.mkdir(parents=True)
        fresh.write_text("---\nname: fresh\ndescription: fresh\n---\n# fresh\n", "utf-8")

        preview = subprocess.run(
            [*apm_engine_command, "update", "-g", "--dry-run", "--target", "opencode"],
            cwd=isolated.home,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        assert preview.returncode == 0, preview.stdout[-2000:] + preview.stderr[-2000:]
        lines = [line.strip() for line in preview.stdout.splitlines()]
        assert "skills: +fresh" in lines, preview.stdout[-2000:]
        assert not [line for line in lines if "-child" in line], preview.stdout[-2000:]


def test_a_root_declared_skill_link_written_against_the_mirror_resolves(
    apm_engine_command,
) -> None:
    """#6828 FaR1a: with a root SKILL.md and skills: ["./"], an agent's link to
    ../skills/plug/guide.md (written against the .apm/skills mirror the one-copy layout
    no longer writes) lands on the root guide.md: the mirror-alias lookup reads the full
    receipt, root entry included, and the deployed link resolves."""
    import re

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="apm-5838-rootlink-")))
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        plugin = _root_skill_plugin(isolated.package_root)
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "plug", "skills": ["./"]}\n', "utf-8"
        )
        (plugin / "guide.md").write_text("# guide\n", "utf-8")
        (plugin / "agents").mkdir()
        (plugin / "agents" / "reviewer.md").write_text(
            "---\nname: reviewer\ndescription: r\n---\nRead [guide](../skills/plug/guide.md).\n",
            "utf-8",
        )
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}

        result = _install_g(apm_engine_command, isolated, env, plugin)

        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        # The deployed agent primitive; the root skill's verbatim copy of agents/ under
        # .agents/skills/plug is skill content, not a rendered agent.
        skills = isolated.home / ".agents" / "skills"
        modules = isolated.config_root / "apm_modules"
        agents = [
            p
            for p in isolated.home.rglob("reviewer*.md")
            if not any(p.is_relative_to(r) for r in (modules, plugin, skills))
        ]
        assert agents, sorted(str(p) for p in isolated.home.rglob("reviewer*"))
        for agent in agents:
            text = agent.read_text("utf-8")
            (target,) = re.findall(r"\[guide\]\(([^)]+)\)", text)
            resolved = (agent.parent / target).resolve()
            assert resolved.is_file(), (agent, target, text)
            assert resolved.read_bytes() == b"# guide\n", (agent, target)
