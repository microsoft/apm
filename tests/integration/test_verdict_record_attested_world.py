"""Attested record over the real CLI entrypoint (component: the engine under test,
not a packaged binary): a converged install lets the next unchanged one skip the proof.

PROMISE: P-INV-I2 -- repeating a converged install changes no bytes and prints
the same no-op, whichever engine answers (W3d attested-record ruling A8).

The real CLI over the tree-10 offline world: install #1 attests the state it
committed; install #2 matches that attestation (no planning, no staging) and
prints exactly what the full proof prints for the same state; a deployed file
edited after install #1 makes install #2 prove its verdict itself.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import apm_cli
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
from tests.utils.apm_launcher import apm_command, guarded_env

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I2"),
]

_NO_HIT = ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILD_ID", "GITLAB_CI", "BUILDKITE")
_TRACE = "[i] verdict record: "


# The console script itself (pyproject: apm = apm_cli.entrypoint:main), #6295: the
# record wraps the CLI there; ``python -m apm_cli.cli`` would bypass it.
_ENTRY = apm_command(instrumented=True)


@pytest.fixture
def world_install(request):
    """``install(*args)`` in a fresh tree-10 project; returns (code, stdout, stderr)."""
    work = Path(tempfile.mkdtemp(prefix="apm-attest-"))
    try:
        recipe = getattr(request, "param", "tree-10")
        tree = build_tree(TREE_RECIPES[recipe], work / "tree")
        with serve_offline(tree, work / "world") as world:
            project = work / "project"
            shutil.copytree(tree.project, project)
            env = {k: v for k, v in world.env.items() if k not in _NO_HIT}
            env["APM_INSTALL_FAST_PATH"] = "verdict"

            def install(
                *args: str,
                pythonpath: str = "",
                fast: str = "verdict",
                extra: dict | None = None,
                nested: bool = False,
            ) -> tuple[int, str, str]:
                run_env = dict(env, APM_INSTALL_FAST_PATH=fast, **(extra or {}))
                if pythonpath:
                    run_env["PYTHONPATH"] = os.pathsep.join(
                        filter(None, (pythonpath, env.get("PYTHONPATH")))
                    )
                # nested: apm run from a bash script, which moves SHLVL and _ (#6339).
                # `; exit` keeps bash from exec-ing apm and undoing its SHLVL bump.
                shell = ("bash", "-c", '"$@"; exit', "bash") if nested else ()
                done = subprocess.run(
                    [*shell, *_ENTRY, "install", *args],
                    cwd=project,
                    env=guarded_env(run_env),
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                return done.returncode, done.stdout, done.stderr

            yield install, project, world
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _traces(stderr: str) -> list[str]:
    return [line[len(_TRACE) :] for line in stderr.splitlines() if line.startswith(_TRACE)]


def _normalized(stdout: str) -> str:
    return re.sub(r"\d+\.\d+s", "<t>s", stdout)


def _records(world) -> list[Path]:
    return sorted((Path(world.apm_home) / "verdicts").rglob("*.json"))


def test_the_install_after_a_converged_install_matches_its_attestation(world_install) -> None:
    install, _project, world = world_install
    first = install()
    _assert_attested(first)

    second = install()
    _assert_attested_hit(second)

    # The same state, proved by the engine itself: the attested hit printed the same.
    for record in _records(world):
        record.unlink()
    proved = install()
    _assert_same_no_op(second, proved)


def test_a_deployed_file_edited_after_the_attested_install_is_proved(world_install) -> None:
    install, project, _world = world_install
    _assert_attested(install())
    deployed = project / _a_deployed_file(project)
    deployed.write_text(deployed.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")

    second = install()

    _assert_not_attested_hit(second)


@pytest.mark.parametrize("world_install", ["tree-10-claude"], indirect=True)
def test_a_valid_attestation_never_skips_the_claude_carried_rules_refusal(world_install) -> None:
    """#5394: with claude targeted and a root AGENTS.md that may carry its rules, the
    fast path declines; an attestation install #1 wrote must not take precedence."""
    install, project, _world = world_install
    (project / "AGENTS.md").write_text("# Project notes\n", encoding="utf-8")
    _assert_attested(install())

    second = install()

    _assert_full_pipeline_ran(second)


@pytest.mark.parametrize("world_install", ["tree-10-claude"], indirect=True)
def test_a_root_agents_md_after_a_replay_record_misses_and_the_full_run_decides(
    world_install,
) -> None:
    """#5434: the replayed no-op was recorded with no carrier; a root AGENTS.md that
    appears later can decide Claude rules, so the next install is not a replay and
    prints what the full pipeline prints for that state."""
    install, project, _world = world_install
    _assert_attested(install())
    _assert_attested_hit(install())
    (project / "AGENTS.md").write_text("# Project notes\n", encoding="utf-8")
    before = _tree_bytes(project)

    after, full = install(), install(fast="0")

    assert after[0] == 0, after[1] + after[2]
    assert "hit" not in _traces(after[2]), after[2]
    assert "attested hit" not in _traces(after[2]), after[2]
    assert full[0] == 0 and not _traces(full[2]), full[1] + full[2]
    assert _normalized(after[1]) == _normalized(full[1])
    assert _tree_bytes(project) == before


_ALLOW_POLICY = "name: {name}\nversion: '1.0'\nenforcement: block\n"
_DENY_ALL = "dependencies:\n  deny: ['**']\n"


def _policy_chain(root: Path) -> dict[str, Path]:
    """A selected leaf extending a local parent that extends a local grandparent."""
    chain = {name: root / f"{name}-policy.yml" for name in ("leaf", "parent", "grandparent")}
    for name, parent in (("leaf", "parent"), ("parent", "grandparent"), ("grandparent", None)):
        extends = f"extends: {chain[parent]}\n" if parent else ""
        chain[name].write_text(_ALLOW_POLICY.format(name=name) + extends, encoding="utf-8")
    return chain


@pytest.mark.parametrize(
    "change",
    ["none", "edit", "delete", "edit-parent", "delete-parent", "edit-grandparent"],
)
def test_a_selected_policy_chain_is_a_live_input_of_the_record(world_install, change) -> None:
    """#5547: the bytes of a local APM_POLICY_SOURCE file and of every local
    ``extends:`` ancestor key the record, not only the selected path. An edited
    policy at any level misses and the new policy blocks; a deleted one misses and
    fails closed; an unchanged chain still answers from the record."""
    install, project, _world = world_install
    chain = _policy_chain(project.parent)
    selected = {"APM_POLICY_SOURCE": str(chain["leaf"])}
    for _ in range(2):  # the full run, then the run that records its output
        done = install(extra=selected)
        assert done[0] == 0, done[1] + done[2]
    warm = install(extra=selected)
    assert any(t.endswith("hit") for t in _traces(warm[2])), warm[2]
    action, _, level = change.partition("-")
    target = chain[level or "leaf"]
    if action == "edit":
        target.write_text(target.read_text(encoding="utf-8") + _DENY_ALL, encoding="utf-8")
    elif action == "delete":
        target.unlink()
    before = _tree_bytes(project)
    lock = (project / "apm.lock.yaml").read_bytes()

    code, stdout, stderr = install(extra=selected)

    hits = [t for t in _traces(stderr) if t.endswith("hit")]
    if change == "none":
        assert code == 0 and hits, stdout + stderr
        return
    assert code == 1, stdout + stderr
    assert hits == [], stderr
    assert "up to date" not in stdout, stdout
    if action == "edit":
        assert "denied by pattern" in stdout + stderr, stdout + stderr
    assert (project / "apm.lock.yaml").read_bytes() == lock
    assert _tree_bytes(project) == before


@pytest.mark.parametrize("form", ["home-parent", "escaped-key"])
def test_a_parent_in_any_form_the_loader_reads_is_keyed(world_install, form) -> None:
    """#5547: a ``~/`` parent and an ``extends`` key spelled with a YAML escape are
    ancestors the loader follows, so editing that parent misses and blocks."""
    if form == "home-parent" and os.name == "nt":
        pytest.skip("~ expands through USERPROFILE on Windows")
    install, project, world = world_install
    home = Path(world.env["HOME"])
    parent = (home if form == "home-parent" else project.parent) / "parent-policy.yml"
    parent.write_text(_ALLOW_POLICY.format(name="parent"), encoding="utf-8")
    ref = "~/parent-policy.yml" if form == "home-parent" else str(parent)
    key = '"ext\\u0065nds"' if form == "escaped-key" else "extends"
    leaf = project.parent / "leaf-policy.yml"
    leaf.write_text(_ALLOW_POLICY.format(name="leaf") + f"{key}: {ref}\n", encoding="utf-8")
    selected = {"APM_POLICY_SOURCE": str(leaf)}
    for _ in range(2):  # the full run, then the run that records its output
        done = install(extra=selected)
        assert done[0] == 0, done[1] + done[2]
    warm = install(extra=selected)
    assert any(t.endswith("hit") for t in _traces(warm[2])), warm[2]
    parent.write_text(parent.read_text(encoding="utf-8") + _DENY_ALL, encoding="utf-8")
    lock = (project / "apm.lock.yaml").read_bytes()

    code, stdout, stderr = install(extra=selected)

    assert code == 1, stdout + stderr
    assert not [t for t in _traces(stderr) if t.endswith("hit")], stderr
    assert "denied by pattern" in stdout + stderr, stdout + stderr
    assert (project / "apm.lock.yaml").read_bytes() == lock


def test_a_selected_policy_cycle_fails_every_install(world_install) -> None:
    """#5547 control: a local ``extends:`` cycle bounds the record's walk and the
    loader refuses it on every install; a failure is never replayed."""
    install, project, _world = world_install
    chain = _policy_chain(project.parent)
    grandparent = chain["grandparent"]
    grandparent.write_text(
        grandparent.read_text(encoding="utf-8") + f"extends: {chain['leaf']}\n", encoding="utf-8"
    )
    selected = {"APM_POLICY_SOURCE": str(chain["leaf"])}
    lock_path = project / "apm.lock.yaml"
    lock = lock_path.read_bytes() if lock_path.exists() else None

    runs = [install(extra=selected) for _ in range(3)]

    for code, stdout, stderr in runs:
        assert code == 1, stdout + stderr
        assert "Cycle detected" in stdout + stderr, stdout + stderr
        assert not [t for t in _traces(stderr) if t.endswith("hit")], stderr
    assert (lock_path.read_bytes() if lock_path.exists() else None) == lock


# #6475: a policy reached through a remote one. COST: the record hashes each local
# policy file the loader opened (it already reads them); no policy, no extra read.
_ORG = "replay-policy"


def _serve_policy_repo(world, root: Path, repo: str, document: str) -> None:
    """Serve *document* as ``apm-policy.yml`` of repository ``_ORG/<repo>``."""
    from tests.fixtures.perf.generator import commit_bare

    tree = root / f"{repo}-src"
    tree.mkdir()
    (tree / "apm-policy.yml").write_text(document, encoding="utf-8")
    bare = root / f"{repo}.git"
    commit_bare(bare, tree, tag=None)
    world.services.serve(f"{_ORG}/{repo}", bare)


def _discovered(world, project: Path, document: str) -> None:
    """Serve *document* as the org policy the project's git remote discovers first."""
    _serve_policy_repo(world, project.parent, ".github-private", document)
    env = guarded_env(dict(world.env))
    git = ("git", "-C", str(project))
    subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=env, check=True)
    remote = f"https://github.com/{_ORG}/consumer.git"
    subprocess.run((*git, "remote", "add", "origin", remote), env=env, check=True)


def _local_chain(root: Path, depth: int) -> list[Path]:
    """*depth* local allow policies, each extending the next."""
    files = [root / f"local-{level}-policy.yml" for level in range(depth)]
    for level, path in enumerate(files):
        extends = f"extends: {files[level + 1]}\n" if level + 1 < depth else ""
        path.write_text(_ALLOW_POLICY.format(name=f"local-{level}") + extends, encoding="utf-8")
    return files


def _warm(install, extra: dict | None = None) -> None:
    for _ in range(2):  # the full run, then the run that records its output
        done = install(extra=extra)
        assert done[0] == 0, done[1] + done[2]
    warm = install(extra=extra)
    assert any(t.endswith("hit") for t in _traces(warm[2])), warm[2]


@pytest.mark.parametrize(
    ("shape", "change"),
    [
        ("discovered", "none"),
        ("discovered", "edit"),
        ("discovered-deep", "edit"),
        ("selected", "edit"),
        ("discovered", "delete"),
    ],
)
def test_a_local_policy_behind_a_remote_one_is_a_live_input(world_install, shape, change) -> None:
    """#6475: every policy file the loader opened keys the record, also a local file
    reached through a remote policy. An edit re-checks and the new rule applies; a
    deletion re-checks and names the missing parent; an unedited chain replays."""
    install, project, world = world_install
    chain = _local_chain(project.parent, 2 if shape == "discovered-deep" else 1)
    extra = None
    if shape == "selected":
        # APM_POLICY_SOURCE leaf -> remote repository parent -> local absolute grandparent.
        remote = _ALLOW_POLICY.format(name="remote") + f"extends: {chain[0]}\n"
        _serve_policy_repo(world, project.parent, "base", remote)
        leaf = project.parent / "leaf-policy.yml"
        leaf.write_text(_ALLOW_POLICY.format(name="leaf") + f"extends: {_ORG}/base\n", "utf-8")
        extra = {"APM_POLICY_SOURCE": str(leaf)}
    else:
        _discovered(world, project, _ALLOW_POLICY.format(name="org") + f"extends: {chain[0]}\n")
    _warm(install, extra)
    target = chain[-1]
    if change == "edit":
        target.write_text(target.read_text(encoding="utf-8") + _DENY_ALL, encoding="utf-8")
    elif change == "delete":
        target.unlink()
    lock = (project / "apm.lock.yaml").read_bytes()

    code, stdout, stderr = install(extra=extra)

    hits = [t for t in _traces(stderr) if t.endswith("hit")]
    if change == "none":
        assert code == 0 and hits, stdout + stderr
        return
    assert hits == [], stderr
    assert "up to date" not in stdout, stdout
    assert code == 1, stdout + stderr
    if change == "edit":
        assert "denied by pattern" in stdout + stderr, stdout + stderr
    else:
        assert target.name in stdout + stderr, stdout + stderr
    assert (project / "apm.lock.yaml").read_bytes() == lock


def test_no_policy_in_use_keys_no_policy_file(world_install) -> None:
    """#6475 control: without a policy the record keys no policy file and replays."""
    install, project, world = world_install
    _warm(install)
    record = json.loads(_records(world)[0].read_text(encoding="utf-8"))
    keyed = [tag for tag, _ in record["tags"] if tag.startswith("policy")]
    assert keyed == [], keyed
    assert record.get("policy_files", []) == [], record.get("policy_files")
    assert (project / "apm.lock.yaml").is_file()


def _assert_full_pipeline_ran(result: tuple[int, str, str]) -> None:
    """The record matched ("attested hit" is the check, not the outcome), yet the fast
    path declined: the full pipeline re-attested and no attested commit recorded output."""
    code, stdout, stderr = result
    assert code == 0, stdout + stderr
    assert "attested" in _traces(stderr), stderr
    assert "recorded" not in _traces(stderr), stderr


def test_every_fast_answer_prints_what_the_full_pipeline_prints(world_install) -> None:
    """#4770 differential: the attested hit and the output replay print what the full
    pipeline (every fast path off) prints for the same state, and no answer moves a byte."""
    install, project, _world = world_install
    _assert_attested(install())
    before = _tree_bytes(project)

    attested, replayed, full = install(), install(), install(fast="0")

    _assert_attested_hit(attested)
    assert "hit" in _traces(replayed[2]), replayed[2]
    assert full[0] == 0 and not _traces(full[2]), full[1] + full[2]
    assert _normalized(attested[1]) == _normalized(replayed[1]) == _normalized(full[1])
    assert _tree_bytes(project) == before


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX bash")
@pytest.mark.parametrize(
    "moved",
    [{}, {"MY_TOOL_FLAG": "2"}],
    ids=["only-shell-bookkeeping", "control-a-copied-variable"],
)
def test_a_repeat_install_from_a_nested_shell_replays(world_install, moved) -> None:
    """#6339: the same install through `bash -c` only moves shell bookkeeping
    (SHLVL, _), so it replays the record the direct run wrote. Control: a
    non-bookkeeping variable the run copied that also moves still misses."""
    install, project, _world = world_install
    # What a login shell exports; bash sets PWD to the same cwd, so only SHLVL and _ move.
    login = {"SHLVL": "1", "_": "/usr/local/bin/apm", "PWD": str(project), "MY_TOOL_FLAG": "1"}
    _assert_attested(install(extra=login))
    _assert_attested_hit(install(extra=login))
    before = _tree_bytes(project)
    assert "apm.lock.yaml" in before and _a_deployed_file(project) in before

    nested = install(extra={**login, **moved}, nested=True)

    assert nested[0] == 0, nested[1] + nested[2]
    traces = _traces(nested[2])
    if moved:
        assert "hit" not in traces, nested[2]
        missed = [t for t in traces if t.startswith("miss (inputs changed: ")]
        assert missed and "env:MY_TOOL_FLAG" in missed[0], nested[2]
    else:
        assert traces[0] == "hit", nested[2]
    assert "up to date" in nested[1], nested[1]
    assert _tree_bytes(project) == before  # deployed files and the lock, byte for byte


def test_a_frozen_install_that_retains_an_orphan_never_attests(world_install) -> None:
    """Copilot #5383: --frozen keeps a dependency apm.yml dropped and says so; that state
    is never attested, so the next frozen install re-judges it and says so again."""
    install, project, _world = world_install
    _assert_attested(install())
    dropped = _drop_a_dependency(project)

    retained, again = install("--frozen"), install("--frozen")

    assert retained[0] == again[0] == 0, retained[1] + retained[2]
    assert "attested" not in _traces(retained[2]), retained[2]
    assert "attested hit" not in _traces(again[2]), again[2]
    _assert_names(dropped, retained[1], again[1])


def _drop_a_dependency(project: Path) -> str:
    import yaml

    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    dropped = manifest["dependencies"]["apm"].pop()  # the last: no MCP server to restore
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return str(dropped).rsplit("/", 1)[-1].split("#", 1)[0]


def _assert_names(name: str, *outputs: str) -> None:
    for output in outputs:
        assert name in output, output


def test_the_first_frozen_install_after_an_install_is_an_attested_hit(world_install) -> None:
    """#4770 (CI's path): a plain install's attestation serves the first --frozen; the
    frozen hit records nothing (W3d AF5), so the next --frozen is served again."""
    install, _project, _world = world_install
    _assert_attested(install())

    first, second = install("--frozen"), install("--frozen")

    for run in (first, second):
        _assert_attested_hit(run)
        assert "recorded" not in _traces(run[2]), run[2]


@pytest.mark.parametrize(
    "scenario",
    ["converged", "manifest drift", "lock-only edge", "local dependency", "only apm"],
)
def test_a_frozen_install_answers_as_the_full_frozen_pipeline(world_install, scenario) -> None:
    """W3d AF4: whatever the fast path decides, --frozen prints, exits and leaves the
    lock exactly as the full frozen pipeline (every fast path off) does."""
    install, project, _world = world_install
    if scenario == "local dependency":
        _add_local_dependency(project)
        first = install()
        assert first[0] == 0 and "attested" not in _traces(first[2]), first[2]  # unprovable
    elif scenario == "only apm":
        first = install("--only", "apm")  # argv-exact: never served, never attested
        assert first[0] == 0 and not _traces(first[2]), first[2]
    else:
        _assert_attested(install())
    if scenario == "manifest drift":
        _declare(project, "perf-org/not-locked#v1.0.0")
    elif scenario == "lock-only edge":
        _drop_a_dependency(project)
    lock = project / "apm.lock.yaml"
    before = (lock.read_bytes(), lock.stat().st_mtime_ns)

    fast, full = install("--frozen"), install("--frozen", fast="0")

    _assert_same_frozen_answer(fast, full)
    if scenario == "converged":  # the hit itself answered, its declared MCP gate live
        _assert_attested_hit(fast)
        assert "MCP 'pkg-000-mcp'" in fast[1], fast[1]
    else:
        assert "attested hit" not in _traces(fast[2]), fast[2]
    assert (lock.read_bytes(), lock.stat().st_mtime_ns) == before, "--frozen rewrote the lock"


@pytest.mark.parametrize(("args", "shown"), [((), 0), (("--frozen",), 1)])
def test_a_full_run_prints_the_direct_mcp_trust_notice_as_main_does(
    world_install, args, shown
) -> None:
    """W3d #5493 N1': only the frozen preflight's own tape defers the once-per-command
    trust notice. A silent pre-pass (a permissive logger) still marks it shown, so a full
    run prints it as main does: never on a plain no-op, once on --frozen."""
    install, _project, _world = world_install
    _assert_attested(install())

    code, stdout, stderr = install(*args, fast="0")

    assert code == 0, stdout + stderr
    assert stdout.count("Trusting direct dependency MCP 'pkg-000-mcp'") == shown, stdout


def test_the_speculative_frozen_preflight_never_migrates_personal_consent(
    world_install,
) -> None:
    """Copilot #5423: the fast path's frozen preflight (verdict_attest.refuse_frozen_drift)
    reads a legacy approvals.yml and never migrates it; the full install owns that write."""
    install, project, world = world_install
    _assert_attested(install())
    home = Path(world.apm_home)
    legacy = home / "approvals.yml"
    legacy.write_text("perf-org/pkg-000: {hooks: true}\n", encoding="utf-8")
    config = home / "config.json"
    before = (legacy.read_bytes(), config.read_bytes() if config.exists() else None)
    code = "from pathlib import Path; from apm_cli.install import verdict_attest as v; "
    code += "v.refuse_frozen_drift(Path.cwd())"

    done = subprocess.run(
        [sys.executable, "-c", code], cwd=project, env=world_env(world), capture_output=True
    )

    assert done.returncode == 0, done.stderr
    _assert_consent_untouched(legacy, config, before)


def world_env(world) -> dict:
    env = {k: v for k, v in world.env.items() if k not in _NO_HIT}
    env["PYTHONPATH"] = str(Path(apm_cli.__file__).resolve().parents[1])
    return env


def _assert_consent_untouched(legacy: Path, config: Path, before) -> None:
    after = (
        legacy.read_bytes() if legacy.exists() else None,
        config.read_bytes() if config.exists() else None,
    )
    assert after == before, "a speculative frozen preflight migrated personal consent"


def test_the_frozen_preflight_decides_before_any_fast_decision(world_install) -> None:
    """Copilot #5423: an MCP server apm.yml declares but the lock does not record is a
    frozen refusal the preflight owner makes before any fast decision (decide mode
    stops before the render, so no later phase could catch it)."""
    import yaml

    install, project, _world = world_install
    _assert_attested(install())
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    server = {"name": "root-mcp", "registry": False, "transport": "stdio", "command": "true"}
    manifest["dependencies"]["mcp"] = [server]
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    before = (project / "apm.lock.yaml").read_bytes()

    code, _stdout, stderr = install("--frozen", fast="decide")

    assert "install fast path: full run (frozen preflight)" in stderr, stderr
    assert code != 0 and (project / "apm.lock.yaml").read_bytes() == before


def _add_local_dependency(project: Path) -> None:
    package = project / "local-pkg"
    (package / ".apm" / "instructions").mkdir(parents=True)
    (package / "apm.yml").write_text("name: local-pkg\nversion: 1.0.0\n", encoding="utf-8")
    (package / ".apm" / "instructions" / "local.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nLocal rule.\n", encoding="utf-8"
    )
    _declare(project, "./local-pkg")


def _declare(project: Path, entry: str) -> None:
    import yaml

    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"].append(entry)
    (project / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")


def _assert_same_frozen_answer(fast, full) -> None:
    assert fast[0] == full[0], fast[1] + fast[2] + "\n---\n" + full[1] + full[2]
    assert _normalized(fast[1]) == _normalized(full[1])
    assert _untraced(fast[2]) == _untraced(full[2])


def _untraced(stderr: str) -> str:
    kept = (
        line
        for line in stderr.splitlines()
        if not line.startswith((_TRACE, "[i] install fast path:"))
    )
    return _normalized("\n".join(kept))


def _tree_bytes(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _a_deployed_file(project: Path) -> str:
    import yaml

    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    rels = sorted(
        rel
        for dep in lock.get("dependencies") or []
        for rel in dep.get("deployed_file_hashes") or {}
    )
    assert rels, "the tree-10 lock records deployed files"
    return rels[0]


def _assert_attested(result: tuple[int, str, str]) -> None:
    code, stdout, stderr = result
    assert code == 0, stdout + stderr
    assert "attested" in _traces(stderr), stderr


def _assert_attested_hit(result: tuple[int, str, str]) -> None:
    code, stdout, stderr = result
    assert code == 0, stdout + stderr
    assert "attested hit" in _traces(stderr), stderr
    assert "up to date" in stdout, stdout


def _assert_not_attested_hit(result: tuple[int, str, str]) -> None:
    code, stdout, stderr = result
    assert code == 0, stdout + stderr
    assert "attested hit" not in _traces(stderr), stderr


def _assert_same_no_op(attested, proved) -> None:
    assert proved[0] == attested[0] == 0
    assert "attested hit" not in _traces(proved[2]), proved[2]
    assert _normalized(attested[1]) == _normalized(proved[1])


# Armed by a sentinel file next to it, so run 1 and run 2 share one PYTHONPATH (keyed).
_BROKEN_RELEASE = """
import os

if os.path.exists(os.path.join(os.path.dirname(__file__), "armed")):
    import apm_cli.install.fast_output as _held

    def _broken(self):
        raise OSError(32, "injected broken pipe while releasing held output")

    _held.HeldOutput.release = _broken
"""


def test_an_attested_hit_whose_output_fails_never_runs_the_full_pipeline(
    world_install, tmp_path
) -> None:
    """Copilot #5383: printing a committed attested no-op fails (a broken pipe): the
    command exits non-zero and the full pipeline never starts on top of it."""
    install, _project, _world = world_install
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_BROKEN_RELEASE, encoding="utf-8")
    _assert_attested(install(pythonpath=str(hook)))
    (hook / "armed").write_text("", encoding="ascii")

    code, stdout, stderr = install(pythonpath=str(hook))

    assert code != 0, stdout + stderr
    assert "attested hit" in _traces(stderr), stderr
    assert "Installing dependencies" not in stdout, stdout + stderr


_SKIPPED = "Hook group skipped for Copilot only"


def _copilot_hook_files(project: Path) -> dict[str, bytes]:
    hooks = project / ".github" / "hooks"
    return {path.name: path.read_bytes() for path in sorted(hooks.glob("*.json"))}


def _skipped_sources(stdout: str) -> list[str]:
    """The hook source each skip warning names; it deploys to ``<package>-<source>``."""
    lines = [" ".join(line.split()) for line in stdout.splitlines() if _SKIPPED in line]
    assert all("matcher 'Notebook.*'" in line for line in lines), lines
    return [re.search(r"\((\S+\.json)\)", line).group(1) for line in lines]


@pytest.mark.parametrize("world_install", ["tree-10-matcher"], indirect=True)
def test_a_copilot_skipped_matcher_warns_on_rewrite_then_settles(world_install) -> None:
    """#6061: a hook group Copilot cannot hold is named when its file is (re)written;
    a no-op install does not repeat it and settles, and the next one is a fast-path hit."""
    install, project, world = world_install

    first = install()
    assert first[0] == 0, first[1] + first[2]
    written = _copilot_hook_files(project)
    sources = _skipped_sources(first[1])
    assert written and len(sources) == len(set(sources)) == len(written), first[1]
    for name in written:
        assert sum(name.endswith(f"-{source}") for source in sources) == 1, (name, sources)

    second = install()
    assert second[0] == 0, second[1] + second[2]
    assert _copilot_hook_files(project) == written
    # Only the live "Parked MCP server" notice may print; it never unsettles a run.
    assert not _skipped_sources(second[1]), second[1]
    # Install 1 warned, so it did not attest; this no-op settles and records itself.
    assert {"attested", "recorded"} & set(_traces(second[2])), second[2]
    assert not any(t.startswith("no attestation") for t in _traces(second[2])), second[2]
    assert _records(world), "the settled no-op wrote its verdict record"

    third = install()
    assert third[0] == 0, third[1] + third[2]
    assert {"attested hit", "hit"} & set(_traces(third[2])), third[2]
    assert not _skipped_sources(third[1]), third[1]

    # A deleted hook file is rewritten: named again, and the record does not answer.
    victim = project / ".github" / "hooks" / sorted(written)[0]
    victim.unlink()
    fourth = install()
    _assert_not_attested_hit(fourth)
    assert victim.read_bytes() == written[victim.name]
    (source,) = _skipped_sources(fourth[1])
    assert victim.name.endswith(f"-{source}"), (victim.name, source)
