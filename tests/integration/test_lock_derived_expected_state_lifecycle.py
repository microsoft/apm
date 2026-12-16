"""Installed-CLI contracts: install derives expected state from the lock.

Machine-local facts never decide what an install expects; apm.yml,
apm.lock.yaml and the locked sources do:

* A stale ``apm_modules`` copy left by an older lock (#3884): the resolver
  must not read its outdated ``apm.yml`` and widen a locked skill subset.
* A fresh clone without deployment receipts whose ``apm.yml`` ref was bumped
  (the Renovate flow, #3883) adopts committed skill output that is
  byte-identical to what the currently locked version renders, then installs
  the new version. A hand-edited committed file still fails closed.
* Claude plugin ``${CLAUDE_PLUGIN_ROOT}`` MCP/LSP state recorded portably
  (#3825): a teammate's clone at another path replays ``apm install
  --frozen`` and ``apm audit --ci`` without rewriting committed files. A
  conflict on such an entry suggests the path APM writes, not an apm.yml
  environment reference (#3927).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._lockfile_chain_kit import output, skill
from tests.integration._path_corner_world_kit import (
    CornerWorld,
    remote_url,
    tree_bytes,
    write,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
]


def _url(name: str) -> str:
    return f"https://github.com/test/{name}.git"


def _consumer(root: Path, parent_ref: str) -> Path:
    root.mkdir(parents=True)
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": [{"git": _url("parent"), "ref": parent_ref}]},
        },
        root / "apm.yml",
    )
    return root


def test_stale_module_copy_keeps_locked_skill_subset_on_first_frozen_install(
    tmp_path, apm_binary_path
) -> None:
    """#3884: a copy from the previous lock is refreshed before resolution reads it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())

    source = isolated.package_root / "bundle"
    source.mkdir(parents=True)
    dump_yaml({"name": "bundle", "version": "1.0.0"}, source / "apm.yml")
    write(source / "skills/alpha/SKILL.md", skill("alpha", "Alpha."))
    write(source / "skills/beta/SKILL.md", skill("beta", "Beta."))
    bundle = factory.create("bundle", source_tree=source)
    factory.tag(bundle, "v1", factory.commit(bundle, message="bundle"))

    source = isolated.package_root / "parent"
    write(source / ".apm/instructions/parent.instructions.md", "---\napplyTo: '**'\n---\nP.\n")
    manifest = {
        "name": "parent",
        "version": "1.0.0",
        "dependencies": {"apm": [{"git": _url("bundle"), "ref": "v1"}]},
    }
    dump_yaml(manifest, source / "apm.yml")
    parent = factory.create("parent", source_tree=source)
    factory.tag(parent, "v1", factory.commit(parent, message="all skills"))
    manifest["version"] = "1.1.0"
    manifest["dependencies"]["apm"][0]["skills"] = ["alpha"]
    dump_yaml(manifest, parent.worktree / "apm.yml")
    factory.tag(parent, "v2", factory.commit(parent, message="alpha only"))

    env = factory.url_rewrite_subprocess_env_many(
        ((bundle, _url("bundle")), (parent, _url("parent")))
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    install = ("install", "--no-policy", "--parallel-downloads", "0")

    project = _consumer(isolated.work_root / "consumer", "v1")
    first = runner.run(install, cwd=project, env=env)
    assert first.returncode == 0, output(first)
    stale_copy = project / "apm_modules/test/parent/apm.yml"
    assert "skills" not in stale_copy.read_text(encoding="utf-8")

    # A teammate bumps the parent and commits the new lock; this checkout
    # pulls apm.yml + apm.lock.yaml but keeps its previous apm_modules copy.
    upstream = _consumer(isolated.work_root / "upstream", "v2")
    bumped = runner.run(install, cwd=upstream, env=env)
    assert bumped.returncode == 0, output(bumped)
    lock = (upstream / "apm.lock.yaml").read_bytes()
    locked = {dep["repo_url"]: dep for dep in load_yaml(upstream / "apm.lock.yaml")["dependencies"]}
    assert locked["test/bundle"]["skill_subset"] == ["alpha"]
    for name in ("apm.yml", "apm.lock.yaml"):
        (project / name).write_bytes((upstream / name).read_bytes())

    # #3964: audit derives expected state from the lock, as install does, and
    # never reads (or repairs) the stale copy. The pull dropped beta from the
    # lock while this machine's receipt still lists it, so audit reports it
    # orphaned, read-only (#3188); nothing else fails.
    audit = runner.run(("audit", "--ci", "--no-policy"), cwd=project, env=env)
    assert audit.returncode == 1, output(audit)
    assert "orphaned: .agents/skills/beta/SKILL.md" in output(audit)
    assert "1 of " in output(audit) and "check(s) failed" in output(audit)
    assert (project / ".agents/skills/beta/SKILL.md").is_file()
    assert "skills" not in stale_copy.read_text(encoding="utf-8")

    # #3188 (I3, R-RC-PARITY-BOTH-WAYS): --frozen refuses on the leftover audit
    # reports, through the same predicate and remedy. It refuses after the
    # selection check (the stale copy is read as locked, #3884) and writes nothing.
    def target_bytes() -> dict[str, bytes]:
        return {
            path.relative_to(project).as_posix(): path.read_bytes()
            for path in sorted(project.rglob("*"))
            if path.is_file() and "apm_modules" not in path.relative_to(project).parts
        }

    deployed_before = target_bytes()
    frozen = runner.run((*install, "--frozen"), cwd=project, env=env)
    assert frozen.returncode == 1, output(frozen)
    assert "orphaned: .agents/skills/beta/SKILL.md" in output(frozen)
    remedy = "Run 'apm install' to re-sync deployed files with the lockfile."
    assert remedy in " ".join(output(frozen).split()), output(frozen)
    assert "selections differ" not in output(frozen)
    assert target_bytes() == deployed_before
    assert (project / "apm.lock.yaml").read_bytes() == lock
    assert "skills" not in stale_copy.read_text(encoding="utf-8")

    # The printed remedy converges; both gates then agree on rc0.
    remedied = runner.run(install, cwd=project, env=env)
    assert remedied.returncode == 0, output(remedied)
    assert not (project / ".agents/skills/beta/SKILL.md").exists()
    assert (project / ".agents/skills/alpha/SKILL.md").is_file()
    assert load_yaml(stale_copy)["dependencies"]["apm"][0]["skills"] == ["alpha"]
    frozen = runner.run((*install, "--frozen"), cwd=project, env=env)
    assert frozen.returncode == 0, output(frozen)
    audit = runner.run(("audit", "--ci", "--no-policy"), cwd=project, env=env)
    assert audit.returncode == 0, output(audit)


_ROOTS = (".agents/skills", ".claude/skills")
_REFUSAL = "no trustworthy local deployment baseline"
_REMOTE = "https://github.com/test/skills-source.git"


@dataclass(frozen=True)
class _BumpedClone:
    env: dict[str, str]
    runner: ApmLifecycleRunner
    clone: Path
    v2_sha: str


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=cwd, env=env, capture_output=True, text=True, check=True, timeout=60
    ).stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


def _alpha(body: str, sibling: str = "x.md") -> str:
    # The sibling link names the deployed copy (#5733); the docs link is rewritten.
    return (
        f"---\nname: alpha\ndescription: Alpha\n---\n{body} [tools](../beta/references/{sibling})"
        " and [docs](../../docs/tools.md).\n"
    )


_GUIDE = "See [tools](../../beta/references/x.md).\n"
# The guide as APM releases before #5733 rendered it under .claude/skills/alpha.
_PRE_FIX_GUIDE = (
    "See [tools](../../../../apm_modules/test/skills-source/skills/beta/references/x.md).\n"
)


def _bumped_clone(tmp_path: Path, apm_binary_path: Path, *, rename: bool = False) -> _BumpedClone:
    """Commit v1 output, clone it fresh, evict receipts, and bump apm.yml to v2.

    With *rename*, v2 renames the linked sibling file and updates the link.
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    source = isolated.package_root / "skills-source"
    _write(source / "skills/alpha/SKILL.md", _alpha("Use"))
    _write(source / "skills/beta/SKILL.md", "---\nname: beta\ndescription: Beta\n---\nBeta.\n")
    _write(source / "skills/beta/references/x.md", "Tools.\n")
    _write(source / "skills/alpha/references/guide.md", _GUIDE)
    _write(source / "docs/tools.md", "Docs.\n")
    repository = repositories.create("skills-source", source_tree=source)
    v1 = repositories.commit(repository, message="v1")
    repositories.tag(repository, "v1", v1)
    _write(
        repository.worktree / "skills/alpha/SKILL.md",
        _alpha("Now use", "y.md" if rename else "x.md"),
    )
    if rename:
        references = repository.worktree / "skills/beta/references"
        (references / "x.md").rename(references / "y.md")
        _write(
            repository.worktree / "skills/alpha/references/guide.md", _GUIDE.replace("x.md", "y.md")
        )
    v2 = repositories.commit(repository, message="v2")
    repositories.tag(repository, "v2", v2)
    env = repositories.url_rewrite_subprocess_env(repository, _REMOTE)

    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "targets": ["claude", "copilot"],
            "dependencies": {"apm": [{"git": _REMOTE, "ref": "v1"}]},
        },
        project / "apm.yml",
    )
    _write(project / ".gitignore", "apm_modules/\n")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    first = runner.run(("install", "--no-policy"), cwd=project, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    rendered = (project / ".claude/skills/alpha/SKILL.md").read_text(encoding="ascii")
    assert "](../../docs/tools.md)" not in rendered, "fixture must exercise link rendering"
    assert "[tools](../beta/references/x.md)" in rendered
    _git(project, env, "init", "--initial-branch=main")
    _git(project, env, "-c", "user.email=t@example.com", "-c", "user.name=T", "add", "--all")
    _git(project, env, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-qm", "v1")

    clone = isolated.work_root / "fresh-clone"
    _git(isolated.work_root, env, "clone", "--quiet", str(project), str(clone))
    for receipts in (isolated.home / ".apm").glob("deployment-receipts*"):
        shutil.rmtree(receipts)
    shutil.rmtree(isolated.cache_root, ignore_errors=True)
    isolated.cache_root.mkdir(parents=True)
    manifest = clone / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("ref: v1", "ref: v2"), encoding="utf-8"
    )
    return _BumpedClone(env, runner, clone, v2.sha)


def test_ref_bump_on_fresh_clone_adopts_locked_output_and_fails_closed_on_edits(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Committed v1 output is adopted and replaced by v2; an edited copy is kept."""
    bumped = _bumped_clone(tmp_path, apm_binary_path)
    clone = bumped.clone
    edited_clone = clone.with_name("edited-clone")
    shutil.copytree(clone, edited_clone)

    result = bumped.runner.run(("install", "--no-policy"), cwd=clone, env=bumped.env)
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert _REFUSAL not in output
    assert bumped.v2_sha in (clone / "apm.lock.yaml").read_text(encoding="utf-8")
    for root in _ROOTS:
        alpha = (clone / root / "alpha/SKILL.md").read_text(encoding="ascii")
        assert "Now use [tools](../beta/references/x.md)" in alpha
        assert "](../../docs/tools.md)" not in alpha
    changed = {line[3:] for line in _git(clone, bumped.env, "status", "--porcelain").splitlines()}
    # A locked clone with no block and no opt-in is never marked unasked (#6621).
    assert ".gitattributes" not in changed
    assert changed == {
        "apm.yml",
        "apm.lock.yaml",
        *(f"{r}/alpha/SKILL.md" for r in _ROOTS),
    }

    edited = edited_clone / ".claude/skills/alpha/SKILL.md"
    edited.write_text("Local edits.\n", encoding="ascii")
    lock_before = (edited_clone / "apm.lock.yaml").read_bytes()
    refused = bumped.runner.run(("install", "--no-policy"), cwd=edited_clone, env=bumped.env)
    refusal = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, refusal
    assert _REFUSAL in refusal
    assert edited.read_text(encoding="ascii") == "Local edits.\n"
    assert (edited_clone / "apm.lock.yaml").read_bytes() == lock_before


def test_ref_bump_renaming_a_linked_sibling_on_fresh_clone_adopts_locked_output(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """v2 renames the sibling file v1 linked: committed v1 output is still adopted.

    The earlier version is rendered with its own deployed-sibling map, so the
    committed link to the sibling file v2 no longer ships is reproduced.
    """
    bumped = _bumped_clone(tmp_path, apm_binary_path, rename=True)
    clone = bumped.clone
    result = bumped.runner.run(("install", "--no-policy"), cwd=clone, env=bumped.env)
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert _REFUSAL not in output
    for root in _ROOTS:
        alpha = (clone / root / "alpha/SKILL.md").read_text(encoding="ascii")
        assert "Now use [tools](../beta/references/y.md)" in alpha
        assert (clone / root / "beta/references/y.md").is_file()
        assert not (clone / root / "beta/references/x.md").exists()


@pytest.mark.parametrize("mode", ["mixed-form", "unclaimed", "unpinned"])
def test_ref_bump_on_fresh_clone_refuses_untrusted_committed_skill_output(
    tmp_path: Path, apm_binary_path: Path, mode: str
) -> None:
    """Without one exact locked rendering of a claimed tree, a fresh clone refuses and keeps it.

    mixed-form: one member in the pre-fix apm_modules link form, one in the
    deployed form; unclaimed: no lockfile claims the tree; unpinned: the lock
    has no immutable commit, so no locked source is rendered.
    """
    bumped = _bumped_clone(tmp_path, apm_binary_path)
    clone = bumped.clone
    lock = clone / "apm.lock.yaml"
    guide = clone / ".claude/skills/alpha/references/guide.md"
    if mode == "mixed-form":
        lock.write_text(
            lock.read_text(encoding="utf-8").replace(
                hashlib.sha256(guide.read_bytes()).hexdigest(),
                hashlib.sha256(_PRE_FIX_GUIDE.encode("ascii")).hexdigest(),
            ),
            encoding="utf-8",
        )
        guide.write_text(_PRE_FIX_GUIDE, encoding="ascii")
    elif mode == "unclaimed":
        lock.unlink()
    else:
        lock.write_text(
            "".join(
                line
                for line in lock.read_text(encoding="utf-8").splitlines(keepends=True)
                if not line.lstrip().startswith("resolved_commit:")
            ),
            encoding="utf-8",
        )
    alpha = clone / ".claude/skills/alpha/SKILL.md"
    kept = {path: path.read_bytes() for path in (alpha, guide)}
    lock_before = lock.read_bytes() if lock.exists() else None

    result = bumped.runner.run(("install", "--no-policy"), cwd=clone, env=bumped.env)
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    refusal = "conflicts with unmanaged file" if mode == "unclaimed" else _REFUSAL
    assert refusal in output, output
    # I7: the refused install keeps the committed tree and the lockfile.
    assert {path: path.read_bytes() for path in kept} == kept
    assert (lock.read_bytes() if lock.exists() else None) == lock_before


_ROOT = "${CLAUDE_PLUGIN_ROOT}"
_COMMITTED = (".git", "apm_modules")


def _claude_plugin(root: Path, name: str) -> Path:
    """A plugin with a root-only plugin.json: at project scope it keeps the split
    route whose portable MCP and LSP state this proves; a Claude-format plugin
    deploys intact instead (#3921)."""
    write(
        root / "plugin.json",
        json.dumps({"name": name, "version": "1.0.0", "description": "plugin root fixture"}),
    )
    write(
        root / ".mcp.json",
        json.dumps(
            {
                "mcpServers": {
                    f"{name}-db": {
                        "command": "node",
                        "args": [f"{_ROOT}/scripts/server.js"],
                        "env": {"DATA": f"{_ROOT}/data"},
                    }
                }
            }
        ),
    )
    write(
        root / ".lsp.json",
        json.dumps(
            {
                "lspServers": {
                    f"{name}-ls": {
                        "command": f"{_ROOT}/scripts/server.js",
                        "args": ["--stdio"],
                        "extensionToLanguage": {f".{name}": name},
                    }
                }
            }
        ),
    )
    write(root / "scripts/server.js", "// inert fixture\n")
    return root


def test_plugin_root_mcp_and_lsp_replay_frozen_in_a_moved_clone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = CornerWorld.create(tmp_path, apm_binary_path)
    world.publish("synth", _claude_plugin(world.isolated.package_root / "synth", "synth"))
    _claude_plugin(world.isolated.work_root / "local-synth", "loco")
    project = world.project(
        "first clone",
        targets=("claude",),
        deps=(remote_url("synth"), {"path": "../local-synth"}),
    )
    (project / ".claude").mkdir()
    world.apm(project, "install", "--no-policy")

    lock = world.lock(project)
    assert lock["mcp_configs"]["synth-db"]["args"] == [f"{_ROOT}/scripts/server.js"]
    assert lock["mcp_configs"]["loco-db"]["env"] == {"DATA": f"{_ROOT}/data"}
    assert lock["lsp_configs"]["synth-ls"]["command"] == f"{_ROOT}/scripts/server.js"
    servers = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["synth-db"]["args"] == [
        "${CLAUDE_PROJECT_DIR:-.}/apm_modules/acme/synth/scripts/server.js"
    ]
    assert servers["loco-db"]["env"] == {
        "DATA": "${CLAUDE_PROJECT_DIR:-.}/apm_modules/_local/local-synth/data"
    }
    lsp_plugin = project / ".claude/skills/apm-lsp/.claude-plugin/plugin.json"
    lsp = json.loads(lsp_plugin.read_text(encoding="utf-8"))["lspServers"]
    assert lsp["synth-ls"]["command"] == (
        "${CLAUDE_PROJECT_DIR}/apm_modules/acme/synth/scripts/server.js"
    )
    committed = tree_bytes(project, exclude=_COMMITTED)
    assert str(project) not in "".join(
        text.decode("utf-8", "replace") for text in committed.values()
    )

    moved = world.isolated.work_root / "teammate clone"
    shutil.copytree(project, moved, symlinks=True)
    shutil.rmtree(moved / "apm_modules")

    world.apm(moved, "install", "--frozen", "--no-policy")
    world.apm(moved, "audit", "--ci", "--no-policy")
    assert tree_bytes(moved, exclude=_COMMITTED) == committed

    world.apm(moved, "install", "--no-policy")
    assert tree_bytes(moved, exclude=_COMMITTED) == committed


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_plugin_root_conflict_hint_restores_the_value_apm_writes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    # #3927: APM's own ${CLAUDE_PROJECT_DIR:-.} path is not an apm.yml env reference.
    world = CornerWorld.create(tmp_path, apm_binary_path)
    world.env = {**world.env, "COLUMNS": "400"}
    _claude_plugin(world.isolated.work_root / "local-synth", "loco")
    project = world.project("hint", targets=(target,), deps=({"path": "../local-synth"},))
    (project / ".claude").mkdir()
    world.apm(project, "install", "--no-policy")

    written = "${CLAUDE_PROJECT_DIR:-.}/apm_modules/_local/local-synth/scripts/server.js"
    native = project / ".mcp.json"
    assert _servers(project, ".mcp.json")["loco-db"]["args"] == [written]
    native.write_text(
        native.read_text(encoding="utf-8").replace(written, "/somewhere/else/server.js"),
        encoding="utf-8",
    )
    edited = native.read_bytes()

    text = output(world.apm(project, "install", "--no-policy", expect=1))
    assert f"MCP server 'loco-db' conflicts with the existing {target} connection" in text
    assert f"(args[0]: {written})" in text
    assert "environment references" not in text
    assert "${CLAUDE_PROJECT_DIR}" not in text
    assert "rotate" not in text
    assert native.read_bytes() == edited


_NATIVE_REFERENCES = {
    ".mcp.json": ("claude", "${CLAUDE_PROJECT_DIR:-.}"),
    ".cursor/mcp.json": ("cursor", "${workspaceFolder}"),
}


def _expand(value: object, root: str) -> object:
    if isinstance(value, str):
        return value.replace(_ROOT, root)
    if isinstance(value, dict):
        return {key: _expand(item, root) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand(item, root) for item in value]
    return value


def _rewrite_as_pre_3825_release(project: Path, *, fingerprints: bool) -> None:
    """Rewrite MCP state as releases before #3825 wrote it: the root expanded."""
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.ownership import mcp_native_hash

    relative = "apm_modules/acme/synth"
    root = str((project / relative).resolve())
    hashes: dict[str, str] = {}
    for path, (runtime, reference) in _NATIVE_REFERENCES.items():
        native = project / path
        text = native.read_text(encoding="utf-8").replace(
            f"{reference}/{relative}", json.dumps(root)[1:-1]
        )
        native.write_text(text, encoding="utf-8")
        entry = json.loads(text)["mcpServers"]["synth-db"]
        client = ClientFactory.create_client(runtime, project_root=project)
        hashes[runtime] = mcp_native_hash(client.managed_server_config(entry))
    lock = load_yaml(project / "apm.lock.yaml")
    lock["mcp_configs"]["synth-db"] = _expand(lock["mcp_configs"]["synth-db"], root)
    for record in lock["deployments"]:
        if record.get("kind") == "uri" and record.get("target") == "mcp":
            record["content_hash"] = hashes.get(record["runtime"]) if fingerprints else None
    dump_yaml(lock, project / "apm.lock.yaml")


def _pre_3825_project(tmp_path: Path, apm_binary_path: Path, *, fingerprints: bool):
    world = CornerWorld.create(tmp_path, apm_binary_path)
    world.publish("synth", _claude_plugin(world.isolated.package_root / "synth", "synth"))
    project = world.project("legacy", targets=("claude", "cursor"), deps=(remote_url("synth"),))
    (project / ".claude").mkdir()
    (project / ".cursor").mkdir()
    world.apm(project, "install", "--no-policy")
    _rewrite_as_pre_3825_release(project, fingerprints=fingerprints)
    shutil.rmtree(project / "apm_modules")
    return world, project


def _servers(project: Path, path: str) -> dict:
    return json.loads((project / path).read_text(encoding="utf-8"))["mcpServers"]


def _native_roots(project: Path) -> dict[str, set[str]]:
    """Absolute roots each native MCP file points ``.../apm_modules/...`` paths at."""
    roots: dict[str, set[str]] = {}
    for path in _NATIVE_REFERENCES:
        native = project / path
        text = native.read_text(encoding="utf-8") if native.is_file() else "{}"
        found: set[str] = set()

        def walk(value: object, found: set[str] = found) -> None:
            if isinstance(value, str) and "/apm_modules/" in value:
                prefix = value[: value.index("/apm_modules/")]
                if prefix.startswith("/") or (len(prefix) > 1 and prefix[1] == ":"):
                    found.add(prefix)
            elif isinstance(value, dict):
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(json.loads(text))
        roots[path] = found
    return roots


@pytest.mark.parametrize("clone", ["same path", "moved clone"])
def test_frozen_replay_of_a_pre_3825_lock_keeps_native_state_removable(
    tmp_path: Path, apm_binary_path: Path, clone: str
) -> None:
    world, project = _pre_3825_project(tmp_path, apm_binary_path, fingerprints=True)
    if clone == "moved clone":
        moved = world.isolated.work_root / "teammate clone"
        shutil.copytree(project, moved, symlinks=True)
        project = moved
    # An uncommitted harness config (here Cursor's) is rebuilt by the replay:
    # lock text must never choose the absolute path it runs.
    (project / ".cursor/mcp.json").unlink()
    (project / ".cursor/mcp.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
    before_roots = _native_roots(project)
    recorded = {path: (project / path).read_bytes() for path in (".mcp.json", "apm.lock.yaml")}

    world.apm(project, "install", "--frozen", "--no-policy")
    world.apm(project, "audit", "--ci", "--no-policy")
    after_roots = _native_roots(project)
    for path, roots in after_roots.items():
        assert roots <= before_roots[path], (path, roots - before_roots[path])
    assert {path: (project / path).read_bytes() for path in recorded} == recorded
    assert _servers(project, ".cursor/mcp.json")["synth-db"]["args"] == [
        "${workspaceFolder}/apm_modules/acme/synth/scripts/server.js"
    ]

    world.apm(project, "uninstall", remote_url("synth"))
    for path in _NATIVE_REFERENCES:
        # A shared file emptied of APM's last entry is deleted (#4852).
        assert not (project / path).exists() or "synth-db" not in _servers(project, path)


def test_install_migrates_an_unfingerprinted_pre_3825_entry_per_target(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, project = _pre_3825_project(tmp_path, apm_binary_path, fingerprints=False)

    world.apm(project, "install", "--no-policy")

    script = "apm_modules/acme/synth/scripts/server.js"
    assert world.lock(project)["mcp_configs"]["synth-db"]["args"] == [f"{_ROOT}/scripts/server.js"]
    for path, (_runtime, reference) in _NATIVE_REFERENCES.items():
        assert _servers(project, path)["synth-db"]["args"] == [f"{reference}/{script}"]
    world.apm(project, "install", "--frozen", "--no-policy")
    world.apm(project, "uninstall", remote_url("synth"))
    for path in _NATIVE_REFERENCES:
        # A shared file emptied of APM's last entry is deleted (#4852).
        assert not (project / path).exists() or "synth-db" not in _servers(project, path)
