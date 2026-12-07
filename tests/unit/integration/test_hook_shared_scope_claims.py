"""The other scope's lock claims are read once per command and indexed (#5622 perf).

PROMISE: P-LAW-ownership.preserve_unowned -- cleanup never removes a file the
other scope sharing HOME still records, whether it is an exact file claim or
lies below a directory claim; an unreadable other lock keeps every file.
Cost: one lockfile read per command (not per package) and O(path depth) per
stale path (not O(claims)).
"""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration import hook_shared_scope
from apm_cli.utils.console import EMITTED

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_LOCK = """\
version: 1
dependencies:
  - repo_url: acme/shared
    host: github.com
    resolved_commit: abc123
    depth: 1
    deployed_files:
      - .claude/hooks/shared/scripts/run.sh
      - .claude/skills/shared/
"""


@pytest.fixture
def shared_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    (apm_home / "apm.lock.yaml").write_text(_LOCK, encoding="utf-8")
    return home


_MANAGED = {
    ".claude/hooks/shared/scripts/run.sh",  # exact file claim: kept
    ".claude/skills/shared/SKILL.md",  # below a directory claim: kept
    ".claude/skills/shared-other/SKILL.md",  # a sibling, not below the claim: dropped
    ".claude/hooks/mine/scripts/run.sh",  # unclaimed: dropped
}


def test_claims_cover_exact_files_and_directory_descendants_only(shared_home: Path) -> None:
    left = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert left == {
        ".claude/skills/shared-other/SKILL.md",
        ".claude/hooks/mine/scripts/run.sh",
    }


def test_many_packages_read_the_other_lock_once(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Counted at the lockfile I/O seam; the claim index itself runs unpatched.
    reads = _counting_reads(monkeypatch)
    with invocation_scope():
        for _ in range(25):
            hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert len(reads) == 1, reads


def _shared_config_paths() -> dict[str, set[str]]:
    """Per merged-hook target both scopes deploy to at HOME, a deep claimed and a deep free path."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS

    deep = "/".join(f"d{depth}" for depth in range(8))
    paths = {}
    for name in sorted(_MERGE_HOOK_TARGETS):
        user = KNOWN_TARGETS[name].for_scope(user_scope=True)
        if user is not None and user.root_dir == KNOWN_TARGETS[name].root_dir:
            root = str(user.root_dir).rstrip("/")
            paths[name] = {f"{root}/hooks/p/{deep}/run.sh"}
    paths["claude"].add(f".claude/skills/shared/{deep}/SKILL.md")  # below a dir claim
    return paths


@pytest.mark.parametrize("memo", [True, False], ids=["one-command", "no-memo-control"])
def test_n_shared_configs_with_deep_paths_read_the_other_lock_once(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch, memo: bool
) -> None:
    """QL (cleanup.py:1591 perf): one command cleaning N >= 3 shared hook configs, each
    path 10+ levels deep, reads the other scope's lockfile ONCE (the I/O seam count, not
    timing) and still keeps the deep path below the directory claim. Control: the same
    calls with no command memo read it N times, so the count is the memo's doing."""
    from apm_cli.deps.lockfile_read_memo import clear_lockfile_read_memo

    configs = _shared_config_paths()
    assert len(configs) >= 3, configs
    reads = _counting_reads(monkeypatch)
    scope = invocation_scope() if memo else contextlib.nullcontext()
    left = []
    with scope:
        for paths in configs.values():
            clear_lockfile_read_memo()  # isolate the command memo from the run's read memo
            left.append(
                hook_shared_scope.drop_other_scope_files(paths, shared_home, user_scope=False)
            )

    assert len(reads) == (1 if memo else len(configs)), reads
    kept = {p for paths in configs.values() for p in paths} - set().union(*left)
    assert kept == {p for p in configs["claude"] if p.startswith(".claude/skills/shared/")}


def test_a_retiring_directory_holding_a_claimed_file_is_kept(shared_home: Path) -> None:
    """#5678 review (R184e): the other scope claims only a FILE inside a directory this
    scope retires; the directory stays out of cleanup, so its deferred directory pass
    never removes the claimed file with it. A directory holding no claim is cleaned."""
    retiring = {
        ".claude/hooks/shared/",  # holds the claimed scripts/run.sh
        ".claude/hooks/shared/scripts/",  # its parent directory
        ".claude/hooks/",  # an ancestor of the claim
        ".claude/hooks/mine/",  # holds no claim
    }

    with invocation_scope():
        left = hook_shared_scope.drop_other_scope_files(retiring, shared_home, user_scope=False)

    assert left == {".claude/hooks/mine/"}


@pytest.mark.parametrize(
    ("claimed", "retiring"),
    [
        (".claude/skills/shared/SKILL.md", ".claude/skills/shared"),
        (".claude/skills/shared", ".claude/skills/shared/SKILL.md"),
    ],
    ids=["slashless-retiring-dir", "slashless-claimed-dir"],
)
def test_a_slashless_directory_spelling_still_meets_the_other_scopes_claim(
    shared_home: Path, claimed: str, retiring: str
) -> None:
    """#5622 review: a skill directory recorded without its trailing slash, on either
    side, still meets the other scope's claim, so the deferred directory pass never
    removes the claimed member with it; an unrelated sibling is still cleaned."""
    lock = shared_home / ".apm" / "apm.lock.yaml"
    lock.write_text(_LOCK.replace("      - .claude/skills/shared/\n", f"      - {claimed}\n"))
    sibling = ".claude/skills/mine"

    with invocation_scope():
        left = hook_shared_scope.drop_other_scope_files(
            {retiring, sibling}, shared_home, user_scope=False
        )

    assert left == {sibling}


def _counting_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Count lockfile opens at the reader's I/O boundary (the non-blocking opener)."""
    from apm_cli.utils.path_security import open_regular_file

    reads: list[Path] = []

    def spy(path, *args, **kwargs):
        reads.append(Path(path))
        return open_regular_file(path, *args, **kwargs)

    monkeypatch.setattr("apm_cli.deps.lockfile_regular.open_regular_file", spy)
    return reads


def test_a_linked_apm_home_shares_one_cached_index(
    shared_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memo is keyed by the resolved lock path: a link to APM_HOME never aliases."""
    link = tmp_path / "apm-home-link"
    link.symlink_to(shared_home / ".apm", target_is_directory=True)
    reads = _counting_reads(monkeypatch)
    with invocation_scope():
        first = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)
        monkeypatch.setenv("APM_HOME", str(link))
        second = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert first == second
    assert len(reads) == 1, reads


def test_a_lock_rewritten_mid_command_is_read_again(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rewrite of the other scope's lock during the command invalidates the cached index."""
    reads = _counting_reads(monkeypatch)
    with invocation_scope():
        before = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)
        (shared_home / ".apm" / "apm.lock.yaml").write_text(
            _LOCK + "      - .claude/hooks/mine/scripts/run.sh\n", encoding="utf-8"
        )
        after = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert ".claude/hooks/mine/scripts/run.sh" in before
    assert ".claude/hooks/mine/scripts/run.sh" not in after
    assert len(reads) == 2, reads


def test_an_unreadable_other_lock_keeps_every_package_file(shared_home: Path) -> None:
    """Fail closed for every package of the run, not only the first (cached verdict)."""
    (shared_home / ".apm" / "apm.lock.yaml").write_text("version: [broken\n", encoding="utf-8")
    packages = [{f".claude/hooks/p{i}/scripts/run.sh", f".claude/skills/p{i}/"} for i in range(3)]

    with invocation_scope():
        left = [
            hook_shared_scope.drop_other_scope_files(files, shared_home, user_scope=False)
            for files in packages
        ]

    assert left == [set(), set(), set()]


def _broken_other_lock(home: Path, *, user_scope: bool) -> None:
    """The other scope's lock: user scope's in APM_HOME, or the HOME project's."""
    lock = home / "apm.lock.yaml" if user_scope else home / ".apm" / "apm.lock.yaml"
    lock.write_text("version: [broken\n", encoding="utf-8")


def _inverted_scope_paths(user_scope: bool) -> dict[str, list[str]]:
    """Per target, sample files below every root the OTHER scope deploys to (owner table)."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    paths: dict[str, list[str]] = {}
    for name, profile in sorted(KNOWN_TARGETS.items()):
        other = profile.for_scope(user_scope=not user_scope)
        root = getattr(other, "root_dir", None)
        if not root or Path(str(root)).is_absolute():
            continue
        root = str(root).rstrip("/")
        paths[name] = [f"{root}/hooks/p/scripts/run.sh", f"{root}/settings.json", f"{root}/x/"]
    return paths


def _wrongly_cleaned(left: set[str], user_scope: bool) -> list[str]:
    """Every other-scope path a cleanup result would delete (the completeness oracle)."""
    return sorted(
        path
        for paths in _inverted_scope_paths(user_scope).values()
        for path in paths
        if path in left
    )


_NEVER_DEPLOYED = "zz-no-target-root/file.txt"


@pytest.mark.parametrize("user_scope", [False, True], ids=["home-project", "user"])
def test_an_unreadable_other_lock_keeps_every_path_the_other_scope_can_deploy(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch, user_scope: bool
) -> None:
    """Completeness (QL): for EVERY KNOWN_TARGETS entry, any file below a root the other
    scope deploys to is kept while its lock is unreadable; only a path below no target
    root is cleaned."""
    from apm_cli.integration.targets import USER_ROOT_ENV_VARS

    for variable in USER_ROOT_ENV_VARS.values():
        monkeypatch.delenv(variable, raising=False)
    _broken_other_lock(shared_home, user_scope=user_scope)
    candidates = {p for paths in _inverted_scope_paths(user_scope).values() for p in paths}
    assert len(_inverted_scope_paths(user_scope)) >= 10, "the owner table lost its targets"

    with invocation_scope():
        left = hook_shared_scope.drop_other_scope_files(
            candidates | {_NEVER_DEPLOYED}, shared_home, user_scope=user_scope
        )

    assert _wrongly_cleaned(left, user_scope) == []
    assert left == {_NEVER_DEPLOYED}


@pytest.mark.parametrize(
    ("target", "mutant", "lost"),
    [
        ("claude", ".claude-mutant", ".claude/hooks/p/scripts/run.sh"),
        ("codex", ".codex-moved", ".codex/hooks/p/scripts/run.sh"),
    ],
    ids=["shared-root-dropped", "default-user-root-dropped"],
)
def test_a_mutated_owner_table_turns_the_keep_oracles_red(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch, target: str, mutant: str, lost: str
) -> None:
    """Negative control (QL, PGM): mutate the owner table the real keep reads, so the
    other scope's root for *target* is no longer .claude/ (or the default ~/.codex is
    dropped after CODEX_HOME moved); the same cleanup now deletes a file that scope may
    use, which the unmutated table kept."""
    import dataclasses

    from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_ENV_VARS

    for variable in USER_ROOT_ENV_VARS.values():
        monkeypatch.delenv(variable, raising=False)
    if target in USER_ROOT_ENV_VARS:
        monkeypatch.setenv(USER_ROOT_ENV_VARS[target], str(shared_home / mutant))
    _broken_other_lock(shared_home, user_scope=False)
    # The oracle's paths come from the unmutated table, plus the default root at risk.
    candidates = {p for paths in _inverted_scope_paths(False).values() for p in paths} | {lost}
    with invocation_scope():
        cleaned_before = hook_shared_scope.drop_other_scope_files(
            candidates, shared_home, user_scope=False
        )
    profile = KNOWN_TARGETS[target]
    monkeypatch.setitem(
        KNOWN_TARGETS, target, dataclasses.replace(profile, root_dir=mutant, user_root_dir=mutant)
    )

    with invocation_scope():
        cleaned_after = hook_shared_scope.drop_other_scope_files(
            candidates, shared_home, user_scope=False
        )

    assert sorted(cleaned_before & candidates) == []
    assert lost in cleaned_after & candidates


def test_a_moved_user_root_still_keeps_files_below_its_default(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD (a): after CODEX_HOME moves, files the user scope deployed below the default
    ~/.codex are still kept while its lock is unreadable."""
    from apm_cli.integration.targets import USER_ROOT_ENV_VARS

    monkeypatch.setenv(USER_ROOT_ENV_VARS["codex"], str(shared_home / ".codex-moved"))
    _broken_other_lock(shared_home, user_scope=False)
    old = ".codex/hooks/p/scripts/run.sh"
    new = ".codex-moved/hooks/p/scripts/run.sh"

    with invocation_scope():
        left = hook_shared_scope.drop_other_scope_files({old, new}, shared_home, user_scope=False)

    assert left == set()


def test_every_packages_kept_files_are_named_once_with_one_repair_step(
    shared_home: Path,
) -> None:
    """#5622 review (I7/I9): packages are cleaned one by one; a second package's kept
    files are named too (no silent keep), every file exactly once, the repair step once."""
    _broken_other_lock(shared_home, user_scope=False)
    first = ".claude/hooks/a/scripts/run.sh"
    second = ".claude/hooks/b/scripts/run.sh"

    emitted_from = len(EMITTED)
    with invocation_scope():
        for package_files in ({first}, {first, second}, {second}):
            hook_shared_scope.drop_other_scope_files(package_files, shared_home, user_scope=False)

    lines = [" ".join(line.split()) for line in EMITTED[emitted_from:]]
    assert [sum(path in line for line in lines) for path in (first, second)] == [1, 1], lines
    assert sum("apm install -g" in line for line in lines) == 1, lines


def test_an_unreadable_other_lock_names_its_kept_files_once(shared_home: Path) -> None:
    """Fail closed only where the other scope deploys (I7): a project-only root is cleaned,
    a shared root is kept and named in ONE kept line per command, with the repair step."""
    _broken_other_lock(shared_home, user_scope=False)
    shared_file = ".claude/hooks/p/scripts/run.sh"  # user scope deploys below .claude/
    project_only = ".github/hooks/p.json"  # user-scope Copilot deploys below .copilot/

    emitted_from = len(EMITTED)
    with invocation_scope():
        for _ in range(3):
            left = hook_shared_scope.drop_other_scope_files(
                {shared_file, project_only}, shared_home, user_scope=False
            )

    assert left == {project_only}
    printed = " ".join("\n".join(EMITTED[emitted_from:]).split())
    assert printed.count("Kept 1 deployed file(s) the other install scope may still use") == 1
    assert shared_file in printed and "apm install -g" in printed


@pytest.mark.parametrize("user_scope", [False, True], ids=["home-project", "user"])
def test_the_cleanup_predicate_claims_exactly_what_the_namer_keeps(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch, user_scope: bool
) -> None:
    """B2b-3 (#5678 x #5674): with the other lock unreadable, ``other_scope_claim`` (the
    deferred-directory pass's predicate) claims exactly the paths ``drop_other_scope_files``
    keeps and names: every path below the other scope's roots, the default ~/.codex
    included after CODEX_HOME moved, and nothing below a root that scope never deploys
    to (.github/ at the HOME project; a path below no target root)."""
    from apm_cli.integration.targets import USER_ROOT_ENV_VARS

    for variable in USER_ROOT_ENV_VARS.values():
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv(USER_ROOT_ENV_VARS["codex"], str(shared_home / ".codex-moved"))
    _broken_other_lock(shared_home, user_scope=user_scope)
    moved_default = ".codex/hooks/p/scripts/run.sh"
    project_only = ".github/hooks/p.json"
    candidates = {p for paths in _inverted_scope_paths(user_scope).values() for p in paths}
    candidates |= {_NEVER_DEPLOYED} | ({moved_default, project_only} if not user_scope else set())

    with invocation_scope():
        claimed = hook_shared_scope.other_scope_claim(shared_home, user_scope=user_scope)
        held = {path for path in candidates if claimed(path)}
        kept = candidates - hook_shared_scope.drop_other_scope_files(
            candidates, shared_home, user_scope=user_scope
        )

    assert held == kept
    assert _wrongly_cleaned(candidates - held, user_scope) == []
    assert _NEVER_DEPLOYED not in held
    if not user_scope:
        assert moved_default in held
        assert project_only not in held
