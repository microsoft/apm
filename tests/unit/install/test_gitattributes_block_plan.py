"""Owner contract: the managed ``.gitattributes`` block planner (#3207, laws GA1-GA15)."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.helpers.gitattributes import (
    GeneratedMarkingRefused,
    deployed_paths,
    plan,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_PATH = Path(".gitattributes")


def _lock(
    *deployed: str, local: tuple[str, ...] = (), hashed: tuple[str, ...] = ()
) -> SimpleNamespace:
    dependency = SimpleNamespace(
        deployed_files=list(deployed), deployed_file_hashes=dict.fromkeys(hashed, "sha256:x")
    )
    return SimpleNamespace(
        local_deployed_files=list(local),
        local_deployed_file_hashes={},
        dependencies={"acme/kit": dependency},
    )


def test_deployed_paths_lists_files_never_directories_or_user_surfaces() -> None:
    lock = _lock(
        ".claude/skills/a",
        ".claude/skills/a-b.md",
        ".claude/skills/a/SKILL.md",
        ".claude/skills/b/",
        ".claude/settings.json",
        "../outside.md",
        local=(".github/instructions/x.md", ".claude/skills/a/SKILL.md"),
    )
    assert deployed_paths(lock) == [
        ".claude/skills/a-b.md",
        ".claude/skills/a/SKILL.md",
        ".github/instructions/x.md",
    ]
    assert deployed_paths(None) == []


def test_a_directory_only_claim_stands_for_its_real_files(tmp_path: Path) -> None:
    """#6489: expansion stays inside the project and never follows a symlink."""
    skill = tmp_path / ".claude" / "skills" / "a"
    (skill / "refs").mkdir(parents=True)
    (skill / "SKILL.md").write_text("s", encoding="utf-8")
    (skill / "refs" / "r.md").write_text("r", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    (outside / "deep").mkdir(parents=True)
    (outside / "x.md").write_text("x", encoding="utf-8")
    (skill / "link.md").symlink_to(outside / "x.md")
    (skill / "linked").symlink_to(outside / "deep", target_is_directory=True)
    (tmp_path / ".claude" / "skills" / "b").mkdir()
    (tmp_path / ".claude" / "skills" / "c").symlink_to(outside, target_is_directory=True)
    (tmp_path / ".claude" / "rules").mkdir()
    (tmp_path / ".claude" / "rules" / "hashed.md").mkdir()
    (tmp_path / ".claude" / "rules" / "hashed.md" / "in.md").write_text("i", encoding="utf-8")
    lock = _lock(
        ".claude/skills/a",
        ".claude/skills/b/",
        ".claude/skills/c",
        ".claude/rules/hashed.md",
        hashed=(".claude/rules/hashed.md",),
    )

    assert deployed_paths(lock, tmp_path) == [
        ".claude/rules/hashed.md",
        ".claude/skills/a/SKILL.md",
        ".claude/skills/a/refs/r.md",
        ".claude/skills/c",
    ]


def _count_io(monkeypatch: pytest.MonkeyPatch, junctions: frozenset[str] = frozenset()):
    """Count lstat and scandir at the os boundary; report *junctions* as Windows junctions."""
    calls: dict[str, list[str]] = {"lstat": [], "scandir": []}
    real_lstat, real_scandir = os.lstat, os.scandir

    def lstat(path, *args, **kwargs):
        calls["lstat"].append(os.fspath(path))
        if os.fspath(path) in junctions:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_file_attributes=0x400,  # FILE_ATTRIBUTE_REPARSE_POINT
                st_reparse_tag=0xA0000003,  # IO_REPARSE_TAG_MOUNT_POINT, a name surrogate
            )
        return real_lstat(path, *args, **kwargs)

    def scandir(path=".", *args, **kwargs):
        calls["scandir"].append(os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "scandir", scandir)
    return calls


def test_unhashed_file_claims_cost_one_lstat_each_and_no_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489 cost: a legacy lock with unhashed FILE claims never walks a tree."""
    for rel in ("x.md", ".claude/rules/y.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("f", encoding="utf-8")
    lock = _lock("x.md", ".claude/rules/y.md")
    from apm_cli.install.helpers.gitattributes import merged_surfaces

    merged_surfaces(tmp_path)  # resolved once per project, not per claim
    calls = _count_io(monkeypatch)

    assert deployed_paths(lock, tmp_path) == [".claude/rules/y.md", "x.md"]

    root = os.fspath(tmp_path)
    # Resolving the project root itself walks only its ancestors.
    claimed = [path for path in calls["lstat"] if path.startswith(root + os.sep)]
    assert sorted(claimed) == sorted(
        os.path.join(root, *rel.split("/")) for rel in ("x.md", ".claude/rules/y.md")
    )
    assert calls["scandir"] == []


def test_a_directory_claim_never_walks_through_a_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489: a junction is a link (utils.path_security.is_link_stat), never walked."""
    for rel in ("a/SKILL.md", "a/j/inner.md", "jc/f.md", "viaj/d/f.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("f", encoding="utf-8")
    root = os.fspath(tmp_path)
    junctions = frozenset(os.path.join(root, *rel.split("/")) for rel in ("a/j", "jc", "viaj"))
    calls = _count_io(monkeypatch, junctions)

    assert deployed_paths(_lock("a", "jc", "viaj/d"), tmp_path) == ["a/SKILL.md", "jc", "viaj/d"]
    assert calls["scandir"] == [os.path.join(root, "a")]


def test_a_nested_directory_claim_never_hides_its_ancestor_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489: only a FILE claim below a directory claim stands for that directory's files."""
    for rel in ("skill/SKILL.md", "skill/refs/ref.md", "kit/a.md", "kit/user.md", "kit/sub/x.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("f", encoding="utf-8")
    lock = _lock("skill", "skill/refs", "kit", "kit/a.md", "kit/sub/", hashed=("kit/a.md",))
    from apm_cli.install.helpers.gitattributes import merged_surfaces

    merged_surfaces(tmp_path)
    calls = _count_io(monkeypatch)

    assert deployed_paths(lock, tmp_path) == [
        "kit/a.md",
        "kit/sub/x.md",
        "skill/SKILL.md",
        "skill/refs/ref.md",
    ]
    # A nested claim reuses its ancestor's walk: no folder is listed twice, and a
    # directory whose hashed file claims list it is never walked.
    root = os.fspath(tmp_path)
    assert sorted(calls["scandir"]) == sorted(
        os.path.join(root, *rel.split("/")) for rel in ("kit/sub", "skill", "skill/refs")
    )


def test_a_directory_listed_by_hashed_file_claims_is_never_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489 cost: a skill lock records its directory AND its hashed files; nothing is walked."""
    for rel in ("skill/SKILL.md", "skill/cache/big/blob.bin"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("f", encoding="utf-8")
    lock = _lock("skill", "skill/SKILL.md", hashed=("skill/SKILL.md",))
    from apm_cli.install.helpers.gitattributes import merged_surfaces

    merged_surfaces(tmp_path)
    calls = _count_io(monkeypatch)

    assert deployed_paths(lock, tmp_path) == ["skill/SKILL.md"]
    assert calls["scandir"] == []


def _files(root: Path, *rels: str) -> None:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("f", encoding="utf-8")


def test_a_project_root_claim_marks_and_walks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489: "." or "./" would mark every file, .gitattributes and .git included."""
    _files(tmp_path, ".gitattributes", ".git/config", ".claude/rules/x.md")
    calls = _count_io(monkeypatch)

    assert deployed_paths(_lock(".", "./", ".\\"), tmp_path) == []
    assert calls["scandir"] == []


def test_git_internals_are_never_claimed(tmp_path: Path) -> None:
    """#6489: a .git claim in any case marks nothing (case-insensitive filesystems)."""
    _files(tmp_path, ".git/config", ".git/hooks/pre-commit")

    assert deployed_paths(_lock(".git", ".GIT/config", ".git/hooks/"), tmp_path) == []


def test_a_nested_git_component_is_refused_with_one_named_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489: .git at any depth never becomes a walk root nor a marked file."""
    from apm_cli.utils.console import EMITTED

    _files(tmp_path, "sub/.git/config", "sub/.git/hooks/pre-commit", "sub/SKILL.md")
    claims = ("sub/.git", "sub/.GIT/hooks/", "sub/.git/config")
    start = len(EMITTED)
    calls = _count_io(monkeypatch)

    assert deployed_paths(_lock(*claims), tmp_path) == []
    assert deployed_paths(_lock(*claims), tmp_path) == []
    assert calls["scandir"] == []
    warned = [m for m in EMITTED[start:] if "lockfile entry" in m]
    # One warning per refused entry, naming it, even across repeated syncs.
    assert sorted(warned) == sorted(
        f"Not marking generated files for the lockfile entry '{claim}': "
        "it names the project root or git internals"
        for claim in claims
    ), warned

    # Escapes are refused the same way: one named warning each, nothing walked.
    start = len(EMITTED)
    escapes = ("E:/elsewhere", "sub/../../elsewhere")
    assert deployed_paths(_lock(*escapes), tmp_path) == []
    assert deployed_paths(_lock(*escapes), tmp_path) == []
    assert calls["scandir"] == []
    assert sorted(m for m in EMITTED[start:] if "lockfile entry" in m) == sorted(
        f"Not marking generated files for the lockfile entry '{claim}': "
        "it points outside the project"
        for claim in escapes
    )


@pytest.mark.parametrize(
    "claim", [".git.", ".GIT", ".git ", "GIT~1", "sub/.git./config", "sub/git~2", "sub/.Git  /x"]
)
def test_every_spelling_a_host_opens_as_git_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    """#6489: Windows opens '.git.', '.git ' and 8.3 'GIT~1' as .git (security.gate owner)."""
    if os.name != "nt":
        _files(tmp_path, claim + "/inner.md")
    calls = _count_io(monkeypatch)

    assert deployed_paths(_lock(claim), tmp_path) == []
    assert calls["scandir"] == []


def test_a_walk_never_enters_a_git_alias(tmp_path: Path) -> None:
    """#6489: inside a claimed directory, '.git.' and 'GIT~1' are skipped like .git."""
    if os.name == "nt":
        pytest.skip("these spellings cannot be created as distinct entries on Windows")
    _files(tmp_path, "a/SKILL.md", "a/.git./config", "a/GIT~1/HEAD", "a/sub/.GIT /x")

    assert deployed_paths(_lock("a"), tmp_path) == ["a/SKILL.md"]


def test_a_nested_gitattributes_is_never_marked(tmp_path: Path) -> None:
    """#6489: no .gitattributes at any depth or case is marked, nor a nested .git."""
    _files(tmp_path, "a/SKILL.md", "a/.gitattributes", "a/sub/.GITATTRIBUTES", "a/sub/.git/x")

    assert deployed_paths(_lock("a", ".gitattributes"), tmp_path) == ["a/SKILL.md"]


def test_a_dot_slash_claim_equals_the_plain_claim(tmp_path: Path) -> None:
    """#6489: normalized before the merged-surface filter, so ./ cannot smuggle one in."""
    _files(tmp_path, ".claude/rules/x.md", ".claude/settings.json")

    plain = deployed_paths(_lock(".claude"), tmp_path)
    assert plain == [".claude/rules/x.md"]
    assert deployed_paths(_lock("./.claude"), tmp_path) == plain
    assert deployed_paths(_lock("./.claude/./rules/x.md"), tmp_path) == plain


@pytest.mark.parametrize(
    "claims",
    [(".",), ("./",), ("", "./apm.yml", "apm.lock.yaml", "./.gitattributes"), (".", "a")],
    ids=["dot", "dot-slash", "own-files", "dot-and-dir"],
)
def test_the_block_never_names_the_projects_own_files(
    tmp_path: Path, claims: tuple[str, ...]
) -> None:
    """#6489 (INT): .gitattributes, apm.yml and apm.lock.yaml are never marked."""
    _files(tmp_path, ".gitattributes", "apm.yml", "apm.lock.yaml", "a/SKILL.md", "a/apm.yml")

    outcome = plan(
        "", key="/", prefix="", paths=deployed_paths(_lock(*claims), tmp_path), path=_PATH
    )

    text = "" if outcome is None or outcome.text is None else outcome.text
    named = {line.split(" ")[0] for line in text.splitlines() if not line.startswith("#")}
    assert not named & {"/.gitattributes", "/apm.yml", "/apm.lock.yaml"}, text
    assert named == ({"/a/SKILL.md", "/a/apm.yml"} if "a" in claims else set()), text


def test_mcp_and_lsp_merge_targets_are_never_marked_but_generated_files_are(
    tmp_path: Path,
) -> None:
    """#6489: user-merged MCP and LSP configs stay in review; generated neighbours do not."""
    merged = (
        ".codex/config.toml",
        ".agents/mcp_config.json",
        ".kiro/settings/mcp.json",
        ".github/lsp.json",
    )
    generated = (
        ".agents/skills/s/SKILL.md",
        ".codex/agents/a.md",
        ".github/instructions/i.md",
        ".kiro/steering/s.md",
    )
    _files(tmp_path, *merged, *generated)

    marked = deployed_paths(_lock(".codex/", ".agents/", ".kiro/", ".github/"), tmp_path)

    assert marked == sorted(generated)
    assert not set(marked) & set(merged)


def _registered_runtimes() -> list[str]:
    from apm_cli.factory import ClientFactory

    return sorted(ClientFactory.supported_clients())


@pytest.mark.parametrize("runtime", _registered_runtimes())
def test_lexical_merge_targets_equal_the_resolved_ones(tmp_path: Path, runtime: str) -> None:
    """#6489 P1: naming adapter paths lexically keeps exactly the resolved in-project set."""
    from apm_cli.factory import ClientFactory
    from apm_cli.install.helpers.gitattributes import merged_surfaces

    root = Path(os.path.realpath(tmp_path))
    adapter = ClientFactory.create_client(runtime, project_root=root, user_scope=False)
    named = os.path.expanduser(adapter.peek_config_path())
    resolved = Path(os.path.realpath(named))
    lexical = Path(os.path.normpath(os.path.join(root, named)))

    assert lexical.is_relative_to(root) == resolved.is_relative_to(root)
    if resolved.is_relative_to(root):
        assert resolved.relative_to(root).as_posix() in merged_surfaces(root)


def test_naming_merge_targets_adds_no_filesystem_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489 P1: paths are normalized against the resolved root, never resolved again.

    The only calls left are the adapters' own when they name a user-scope file
    outside the project; the merged-surface owner adds none of its own.
    """
    from apm_cli.factory import ClientFactory
    from apm_cli.install.helpers import gitattributes

    root = Path(os.path.realpath(tmp_path))
    counts: dict[str, int] = {}
    real = {"lstat": os.lstat, "stat": os.stat, "realpath": os.path.realpath}

    def counting(name):
        def call(*args, **kwargs):
            counts[name] = counts.get(name, 0) + 1
            return real[name](*args, **kwargs)

        return call

    def naming_cost(compute) -> int:
        counts.clear()
        monkeypatch.setattr(os, "lstat", counting("lstat"))
        monkeypatch.setattr(os, "stat", counting("stat"))
        monkeypatch.setattr(os.path, "realpath", counting("realpath"))
        try:
            compute()
        finally:
            monkeypatch.setattr(os, "lstat", real["lstat"])
            monkeypatch.setattr(os, "stat", real["stat"])
            monkeypatch.setattr(os.path, "realpath", real["realpath"])
        return sum(counts.values())

    def adapters_alone() -> None:
        for runtime in ClientFactory.supported_clients():
            ClientFactory.create_client(
                runtime, project_root=root, user_scope=False
            ).peek_config_path()

    ClientFactory.project_config_paths(root, legacy=False)  # warm config caches
    gitattributes._merge_owner_scan.cache_clear()
    own = naming_cost(lambda: gitattributes.merged_surfaces(root))
    baseline = naming_cost(adapters_alone)

    assert own == baseline, (own, baseline)
    deeper = root / "a" / "b" / "c"
    deeper.mkdir(parents=True)
    gitattributes._merge_owner_scan.cache_clear()
    assert naming_cost(lambda: gitattributes.merged_surfaces(deeper)) == own


def test_every_registered_merge_owner_is_covered(tmp_path: Path) -> None:
    """#6489 guard: a new MCP, LSP, hook or plugin-settings owner cannot fall out."""
    from apm_cli.factory import ClientFactory
    from apm_cli.install.helpers.gitattributes import merged_surfaces
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.lsp_integrator import _LSP_TARGET_SPECS
    from apm_cli.integration.targets import KNOWN_TARGETS

    root = Path(os.path.realpath(tmp_path))
    covered = merged_surfaces(root)
    expected: set[str] = set()
    for runtime in ClientFactory.supported_clients():
        adapter = ClientFactory.create_client(runtime, project_root=root, user_scope=False)
        legacy = getattr(adapter, "get_legacy_config_path", None)
        for named in (adapter.peek_config_path(), legacy() if callable(legacy) else None):
            path = Path(os.path.realpath(os.path.expanduser(str(named or "/"))))
            if path.is_relative_to(root):
                expected.add(path.relative_to(root).as_posix())
    expected |= {"/".join(spec.project_relative_path) for spec in _LSP_TARGET_SPECS.values()}
    expected |= {
        f"{KNOWN_TARGETS[name].root_dir}/{config.config_filename}"
        for name, config in _MERGE_HOOK_TARGETS.items()
    }
    expected |= {
        t.native_plugin_settings for t in KNOWN_TARGETS.values() if t.native_plugin_settings
    }

    assert {".mcp.json", ".vscode/mcp.json", ".codex/config.toml"} <= expected
    assert expected <= covered, sorted(expected - covered)
    assert list(root.iterdir()) == []  # naming the files never creates one


def test_another_spelling_of_a_merge_target_is_never_marked(tmp_path: Path) -> None:
    """#6489: on a case-insensitive volume .claude/Settings.json IS the merged settings file."""
    (tmp_path / "probe").touch()
    insensitive = (tmp_path / "PROBE").exists()
    _files(tmp_path, ".claude/Settings.json", ".claude/rules/r.md")

    marked = deployed_paths(_lock(".claude/"), tmp_path)

    # A case-sensitive volume holds two files; only there is Settings.json APM's own.
    assert ".claude/rules/r.md" in marked
    assert (".claude/Settings.json" in marked) is not insensitive


def test_an_adapter_that_cannot_name_its_config_marks_nothing_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6489: an invalid MCP_REGISTRY_URL must not drop .vscode/mcp.json from the exclusions."""
    from apm_cli.install.helpers.gitattributes import marking_drift, sync_generated_marking

    monkeypatch.setenv("MCP_REGISTRY_URL", "not a url")
    (tmp_path / ".git").mkdir()
    _files(tmp_path, ".vscode/mcp.json", ".vscode/settings.json")
    lock = _LOCK.replace(".claude/skills/a", ".vscode")
    (tmp_path / "apm.lock.yaml").write_text(lock, encoding="utf-8")

    # Opted in (#6621): a locked project without the line is never evaluated.
    opted_in = b"# apm: generated-marking on\n*.md text\n"
    (tmp_path / ".gitattributes").write_bytes(opted_in)

    assert deployed_paths(_lock(".vscode/"), tmp_path) == []
    sync_generated_marking(tmp_path)

    # Fail closed: nothing is marked and the file keeps its bytes; audit says why.
    assert (tmp_path / ".gitattributes").read_bytes() == opted_in
    drift = marking_drift(tmp_path) or ""
    assert drift.startswith(".gitattributes not fully evaluated: the MCP config of "), drift
    assert "vscode" in drift and drift.endswith(" could not be named"), drift


def test_merge_targets_from_the_hook_registry_are_never_marked(tmp_path: Path) -> None:
    """#6489: .cursor/hooks.json and .gemini/settings.json are user files APM merges into."""
    _files(tmp_path, ".cursor/hooks.json", ".cursor/rules/r.mdc", ".gemini/settings.json")

    assert deployed_paths(_lock(".cursor/", ".gemini/"), tmp_path) == [".cursor/rules/r.mdc"]


@pytest.mark.parametrize(
    "claim",
    ["..\\outside", "\\private", "C:\\private", "D:/outside", "./D:/outside", "a/D:/outside"],
)
def test_anchored_or_escaping_claims_mark_and_walk_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    """#6489: a drive, root or ".." component may leave the project on some OS."""
    if os.name != "nt":
        # On POSIX these spellings are ordinary relative directories: make them
        # real, so a walk would find files. Windows cannot create them; there
        # the refusal must hold before any filesystem access.
        _files(tmp_path, "C:/private/x.md", "D:/outside/x.md", "a/D:/outside/x.md")
    calls = _count_io(monkeypatch)

    assert deployed_paths(_lock(claim), tmp_path) == []
    assert calls["scandir"] == []


_LOCK = """lockfile_version: '4'
dependencies:
- repo_url: _local/alpha
  name: alpha
  version: 0.1.0
  source: local
  local_path: ../alpha
  deployed_files:
  - .claude/rules/x.md
  - .claude/skills/a
  deployed_file_hashes:
    .claude/rules/x.md: sha256:00
deployments:
- kind: project-relative
  target: claude
  value: .claude/rules/x.md
  scope: project
  owners: [../alpha]
  active_owner: ../alpha
  content_hash: sha256:00
- kind: project-relative
  target: claude
  value: .claude/skills/a
  scope: project
  owners: [../alpha]
  active_owner: ../alpha
  content_hash: null
"""


@pytest.mark.parametrize("failing", ["scandir", "child-lstat"])
def test_an_unlisted_claimed_directory_keeps_its_lines_and_audit_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """#6489: a read error is not an empty directory; its marking survives.

    ``child-lstat``: the directory lists, but an entry in it cannot be inspected
    (POSIX mode 0400), which must not read as an empty directory either.
    """
    from apm_cli.install.helpers.gitattributes import marking_drift, sync_generated_marking

    # One claim name per case: a warning is printed once per claim per process.
    skill = f".claude/skills/{failing}"
    (tmp_path / ".git").mkdir()  # the repository root, found by its .git entry
    _files(tmp_path, ".claude/rules/x.md", f"{skill}/SKILL.md", f"{skill}/r/r.md")
    lock = _LOCK.replace(".claude/skills/a", skill)
    (tmp_path / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    sync_generated_marking(tmp_path)
    block = (tmp_path / ".gitattributes").read_bytes()
    assert f"/{skill}/r/r.md linguist-generated".encode() in block

    unreadable = os.path.join(os.fspath(tmp_path.resolve()), *skill.split("/"))
    child = os.path.join(unreadable, "SKILL.md")
    real_scandir, real_lstat = os.scandir, os.lstat

    def scandir(path=".", *args, **kwargs):
        if failing == "scandir" and os.fspath(path) == unreadable:
            raise PermissionError(13, "Permission denied", unreadable)
        return real_scandir(path, *args, **kwargs)

    def lstat(path, *args, **kwargs):
        if failing == "child-lstat" and os.fspath(path) == child:
            raise PermissionError(13, "Permission denied", child)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "lstat", lstat)
    from apm_cli.utils.console import EMITTED

    start = len(EMITTED)
    sync_generated_marking(tmp_path)
    sync_generated_marking(tmp_path)

    assert (tmp_path / ".gitattributes").read_bytes() == block
    assert [m for m in EMITTED[start:] if "could not be listed" in m] == [
        f"Kept the generated marking under '{skill}': the directory could not be"
        " listed. Fix its read permissions, then run the command again."
    ]
    drift = marking_drift(tmp_path)
    assert drift == f".gitattributes not fully evaluated: could not list '{skill}'"


@pytest.mark.parametrize(
    "user",
    ["", "*.md text", "*.md text\n", "\ufeff* text\r\n/x -linguist-generated", "a\r\nb\n"],
)
def test_block_round_trip_keeps_every_user_byte(user: str) -> None:
    added = plan(user, key="/p", prefix="/p", paths=["b.md", "a.md"], path=_PATH)
    assert added is not None and added.created_block
    text = added.text or ""
    nl = "\r\n" if user.count("\r\n") > user.count("\n") - user.count("\r\n") else "\n"
    assert f"/p/a.md linguist-generated{nl}/p/b.md linguist-generated{nl}" in text
    again = plan(text, key="/p", prefix="/p", paths=["a.md", "b.md"], path=_PATH)
    assert again is not None and again.text == text and not again.created_block
    removed = plan(text, key="/p", prefix="/p", paths=[], path=_PATH)
    assert removed is not None and removed.text == (user or None)


def test_unrepresentable_paths_are_reported_even_with_nothing_to_mark() -> None:
    outcome = plan("*.md text\n", key="/", prefix="", paths=["sp ace.md"], path=_PATH)
    assert outcome is not None and outcome.text == "*.md text\n"
    assert outcome.skipped == ["sp ace.md"]


@pytest.mark.parametrize(
    "damaged",
    [
        "# BEGIN apm generated files: /\n/a linguist-generated\n",
        "# END apm generated files: /\n",
        "# BEGIN apm generated files: /\n# BEGIN apm generated files: /x\n",
        "# BEGIN apm generated files\n",
        "a\n<<<<<<< HEAD\nb\n=======\nc\n>>>>>>> x\n",
        "# apm: generated-marking of\n",
        "# APM: generated-marking off\n",
        "# apm: generated-marking off\n# apm: generated-marking off\n",
        "# BEGIN apm generated files: /\n# apm: generated-marking off\n"
        "# END apm generated files: /\n",
        "# apm: generated-marking on\n# apm: generated-marking off\n",
        "# apm: generated-marking on\n# apm: generated-marking on\n",
        "# apm: generated-marking ON\n",
        "# BEGIN apm generated files: /\n# apm: generated-marking on\n"
        "# END apm generated files: /\n",
    ],
)
def test_damaged_files_refuse(damaged: str) -> None:
    with pytest.raises(GeneratedMarkingRefused, match=r"\.gitattributes"):
        plan(damaged, key="/", prefix="", paths=["a.md"], path=_PATH)


def test_an_existing_project_is_never_given_a_block_unasked() -> None:
    """0.42 blocker: an upgraded locked project keeps its file byte-identical."""
    withheld = plan("*.md text\n", key="/", prefix="", paths=["a.md"], path=_PATH, create=False)
    assert withheld is not None and withheld.withheld and withheld.text == "*.md text\n"
    # Withheld whatever it would mark: an unlisted or empty set never reaches the warnings.
    nothing = plan("", key="/", prefix="", paths=[], path=_PATH, create=False)
    assert nothing is not None and nothing.withheld and nothing.text == ""
    # Negative controls: a new project and the opt-in line both get the block, and
    # an existing block is kept fresh even when creation is not allowed.
    created = plan("", key="/", prefix="", paths=["a.md"], path=_PATH, create=True)
    assert created is not None and created.created_block
    opted_in = "# apm: generated-marking on\n"
    added = plan(opted_in, key="/", prefix="", paths=["a.md"], path=_PATH, create=False)
    assert added is not None and added.created_block and (added.text or "").endswith(opted_in)
    assert added.opted_in and not created.opted_in  # the hint replaces the line, never adds 'off'
    block = created.text or ""
    fresh = plan(block, key="/", prefix="", paths=["a.md", "b.md"], path=_PATH, create=False)
    assert fresh is not None and "/b.md linguist-generated" in (fresh.text or "")


def test_opt_out_marker_leaves_the_file_alone() -> None:
    text = "# BEGIN apm generated files: /\n/old linguist-generated\n# END apm generated files: /\n"
    assert (
        plan(text + "# apm: generated-marking off\n", key="/", prefix="", paths=["a"], path=_PATH)
        is None
    )


def test_unrepresentable_paths_are_skipped_never_widened() -> None:
    outcome = plan("", key="/", prefix="", paths=["d/x[1]*?.md", "d/sp ace.md"], path=_PATH)
    assert outcome is not None and outcome.skipped == ["d/sp ace.md"]
    assert outcome.text == (
        "# BEGIN apm generated files: /\n"
        "/d/x\\[1]\\*\\?.md linguist-generated\n"
        "# END apm generated files: /\n"
    )
