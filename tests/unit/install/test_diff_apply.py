"""Diff-apply install engine (lane C S2): decisions that must take the full pipeline."""

from __future__ import annotations

import ast
import hashlib
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install import diff_apply
from apm_cli.install.diff_apply import Decline

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-frozen-install-mutation-eligibility"),
]

_ENGINE_MODULES = ("diff_apply.py", "fast_entry.py")
_REMOVALS = {"unlink", "rmtree", "remove", "rmdir", "removedirs", "rename", "replace_tree"}


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _targets() -> list:
    from apm_cli.integration.targets import KNOWN_TARGETS

    return [KNOWN_TARGETS["copilot"]]


def _lock(**deps: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(
        manifest_targets=["copilot"],
        dependencies={
            key: SimpleNamespace(
                repo_url=key,
                host="github.com",
                resolved_commit="a" * 40,
                content_hash="sha256:" + "b" * 64,
                deployed_file_hashes=files,
            )
            for key, files in deps.items()
        },
    )


def test_apply_path_never_deletes_outside_its_own_staging() -> None:
    """APPLY only writes; removal stays with the cleanup owner (VP ruling)."""
    root = Path(diff_apply.__file__).parent
    for name in _ENGINE_MODULES:
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for func in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
            calls = {
                c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "")
                for c in ast.walk(func)
                if isinstance(c, ast.Call)
            }
            removals = calls & _REMOVALS
            if func.name == "_discard_staging":
                assert removals == {"rmtree"}
            elif func.name == "_undo_created":
                # Only a file this apply created, while it is still that object.
                assert removals <= {"unlink"}
            elif func.name == "_write":
                # Windows only: a rename there fails on an existing file (never replaces).
                assert removals == {"rename"}
            else:
                assert not removals, f"{name}:{func.name} removes {removals}"


def test_only_the_memoized_read_ever_swaps_the_process_umask(tmp_path: Path) -> None:
    """os.umask is process-wide: every reader goes through deploy_store.process_umask."""
    from apm_cli.cache.deploy_store import plain_file_mode

    src = Path(diff_apply.__file__).parents[1]
    callers = set()
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = {}
        for func in ast.walk(tree):
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(func):
                    owner.setdefault(id(node), func.name)
        for call in (c for c in ast.walk(tree) if isinstance(c, ast.Call)):
            if getattr(call.func, "attr", getattr(call.func, "id", "")) == "umask":
                where = owner.get(id(call), "<module>")
                callers.add(f"{path.relative_to(src).as_posix()}::{where}")
    assert callers == {"cache/deploy_store.py::process_umask"}

    # And a fast apply's write gets exactly the plain mode the memo reports.
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    target = tmp_path / "out" / "a.md"
    diff_apply._write(target, b"x\n", scratch)
    assert target.read_bytes() == b"x\n"
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == plain_file_mode()


@pytest.mark.parametrize("rel", ["../x", "/abs", "a\\b", "a//b", "a/./b", ""])
def test_unsafe_deployed_paths_decline(tmp_path: Path, rel: str) -> None:
    with pytest.raises(Decline, match="unsafe path"):
        diff_apply._within(tmp_path, rel)


def test_symlinked_parent_of_a_deployed_path_declines(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(Decline, match="symlink"):
        diff_apply._within(tmp_path, "link/file.md")


def test_receipted_output_the_lock_no_longer_claims_declines(tmp_path: Path) -> None:
    lock = _lock(**{"o/p": {".github/prompts/a.prompt.md": _digest(b"a")}})
    orphan = (tmp_path / ".github/prompts/gone.prompt.md").as_posix()
    with pytest.raises(Decline, match="orphaned"):
        diff_apply._refuse_orphans(tmp_path, lock, {orphan: _digest(b"x")})


_REL = ".github/prompts/a.prompt.md"


@pytest.mark.parametrize(
    "rel",
    [
        ".git/hooks/pre-commit",
        ".github/.GIT/config",
        ".github/.git./config",
        ".github/.git /config",
        ".github/GIT~1/config",
        ".github/workflows/ci.yml",
        ".github/Actions/setup/action.yml",
        ".github/workflows./ci.yml",
        ".github/workflows /ci.yml",
        ".vscode/settings.json",
        "notes.md",
    ],
)
def test_a_lock_path_outside_the_target_roots_declines_before_any_write(
    tmp_path: Path, rel: str
) -> None:
    """The fast run writes only where the full pipeline would: active target roots, no .git."""
    lock = _lock(**{"o/p": {rel: _digest(b"x")}})
    records = {"o/p": {"files": {rel: [_digest(b"x")[7:], hashlib.sha256(b"x").hexdigest()]}}}
    deploy = SimpleNamespace(get=lambda hexd, raw_sha256=None: b"x")
    with pytest.raises(Decline, match=r"unsafe path|outside the target roots"):
        diff_apply._plan_files(tmp_path, lock, records, deploy, _untrusted, targets=_targets())
    assert not any(tmp_path.iterdir())


def test_a_lock_path_under_a_target_root_is_planned(tmp_path: Path) -> None:
    """Control for the cell above: the same row under .github/ is written."""
    lock = _lock(**{"o/p": {_REL: _digest(b"x")}})
    records = {"o/p": {"files": {_REL: [_digest(b"x")[7:], hashlib.sha256(b"x").hexdigest()]}}}
    deploy = SimpleNamespace(get=lambda hexd, raw_sha256=None: b"x")
    plan = diff_apply._plan_files(tmp_path, lock, records, deploy, _untrusted, targets=_targets())
    assert [(path, data) for path, data, _d, _o in plan] == [(tmp_path / _REL, b"x")]
    assert not any(tmp_path.iterdir()), "planning writes nothing"


def test_a_dependency_without_a_locked_content_hash_declines(tmp_path: Path) -> None:
    """Without a content hash a package copy cannot be proven: the full run decides."""
    lock = _lock(**{"o/p": {_REL: _digest(b"x")}})
    lock.dependencies["o/p"].content_hash = None
    with pytest.raises(Decline, match="no locked content hash"):
        diff_apply._plan_packages(tmp_path, lock)
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_a_non_directory_at_a_package_path_declines(tmp_path: Path, kind: str) -> None:
    """APPLY never replaces what sits at a package path: only a package copy is kept."""
    from apm_cli.models.dependency.reference import DependencyReference

    lock = _lock(**{"o/p": {_REL: _digest(b"x")}})
    lock.dependencies["o/p"].to_dependency_ref = lambda: DependencyReference.parse("o/p")
    occupant = tmp_path / "apm_modules" / "o" / "p"
    occupant.parent.mkdir(parents=True)
    if kind == "file":
        occupant.write_text("user\n", encoding="utf-8")
    else:
        (occupant.parent / "real").mkdir()
        occupant.symlink_to(occupant.parent / "real")
    with pytest.raises(Decline, match="non-directory at a package path"):
        diff_apply._plan_packages(tmp_path, lock)
    assert occupant.is_symlink() or occupant.read_text(encoding="utf-8") == "user\n"


def _untrusted(path: Path) -> None:
    return None


def test_a_present_file_needs_the_ledger_s_trusted_receipt(tmp_path: Path) -> None:
    """Identical bytes receipted under another owner or claim are not APM's file here."""
    lock = _lock(**{"o/p": {_REL: _digest(b"locked\n")}})
    target = tmp_path / _REL
    target.parent.mkdir(parents=True)
    target.write_bytes(b"locked\n")
    asked: list[Path] = []

    def stale(path: Path) -> None:
        # The raw receipt exists, but its owner/claim binding is stale.
        asked.append(path)

    with pytest.raises(Decline, match="without a receipt"):
        diff_apply._plan_files(tmp_path, lock, {}, None, stale, targets=_targets())
    assert asked == [target]
    trusted = diff_apply._plan_files(
        tmp_path, lock, {}, None, lambda path: _digest(b"locked\n"), targets=_targets()
    )
    assert trusted == []
    assert target.read_bytes() == b"locked\n"


_SHA_B, _SHA_C = "b" * 40, "c" * 40


def _edge_project(tmp_path: Path, child_ref: str):
    from apm_cli.deps.lockfile import LockFile

    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 1.0.0\ndependencies:\n  apm:\n    - o/p#v1.0.0\n",
        encoding="utf-8",
    )
    parent = tmp_path / "apm_modules" / "o" / "p"
    parent.mkdir(parents=True)
    (parent / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\ndependencies:\n  apm:\n    - o/q#{child_ref}\n",
        encoding="utf-8",
    )
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\n"
        "generated_at: '2025-01-01T00:00:00Z'\n"
        "dependencies:\n"
        f"- repo_url: o/p\n  host: github.com\n  resolved_ref: v1.0.0\n"
        f"  resolved_commit: {'a' * 40}\n  content_hash: sha256:{'d' * 64}\n"
        f"- repo_url: o/q\n  host: github.com\n  resolved_ref: main\n"
        f"  resolved_commit: {_SHA_C}\n  content_hash: sha256:{'e' * 64}\n  depth: 2\n"
        "  resolved_by: o/p\n",
        encoding="utf-8",
    )
    return LockFile.read(tmp_path / "apm.lock.yaml")


def test_a_parent_pin_the_lock_does_not_satisfy_declines(tmp_path: Path) -> None:
    """A verified parent pinning its child to B refuses a child locked at C (frozen resolver)."""
    lock = _edge_project(tmp_path, _SHA_B)
    before = (tmp_path / "apm.lock.yaml").read_bytes()
    with pytest.raises(Decline, match="immutable requirement"):
        diff_apply._refuse_unproven_edges(tmp_path, lock, [])
    assert (tmp_path / "apm.lock.yaml").read_bytes() == before


def test_a_parent_pin_the_lock_satisfies_is_admitted(tmp_path: Path) -> None:
    """Control: the same edge pinned to the locked commit passes."""
    lock = _edge_project(tmp_path, _SHA_C)
    before = (tmp_path / "apm.lock.yaml").read_bytes()
    diff_apply._refuse_unproven_edges(tmp_path, lock, [])
    assert (tmp_path / "apm.lock.yaml").read_bytes() == before


@pytest.mark.parametrize(
    "env",
    [
        {"PROXY_REGISTRY_URL": "https://proxy.example/artifactory/api/vcs"},
        {
            "PROXY_REGISTRY_URL": "https://proxy.example/artifactory/api/vcs",
            "PROXY_REGISTRY_ONLY": "1",
        },
    ],
    ids=["proxy", "proxy-only"],
)
def test_a_configured_registry_proxy_takes_the_full_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, env: dict[str, str]
) -> None:
    """Source routing (and the proxy-only lockfile refusal) is the full pipeline's decision."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("APM_INSTALL_FAST_PATH", "trace")
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    disposition = SimpleNamespace(replay=False, withhold_lockfile_writes=False)

    applied = diff_apply.try_apply({}, ["install"], tmp_path, frozen_disposition=disposition)

    assert applied is False
    assert "full run (registry proxy configured)" in capsys.readouterr().err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["apm.yml"]


def test_a_lockfile_the_cli_gate_refuses_takes_the_full_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A lockfile declaring apm_version twice is refused by the command's own gate."""
    from apm_cli.deps.lockfile import installed_apm_version

    for name in ("PROXY_REGISTRY_URL", "PROXY_REGISTRY_ONLY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APM_INSTALL_FAST_PATH", "trace")
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    version = installed_apm_version()
    lock = (
        f"lockfile_version: '1'\napm_version: '0.0.1'\napm_version: '{version}'\n"
        "generated_at: '2025-01-01T00:00:00Z'\ndependencies: []\n"
    )
    (tmp_path / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    disposition = SimpleNamespace(replay=False, withhold_lockfile_writes=False)

    applied = diff_apply.try_apply({}, ["install"], tmp_path, frozen_disposition=disposition)

    assert applied is False
    assert "full run (lockfile generator)" in capsys.readouterr().err
    assert (tmp_path / "apm.lock.yaml").read_text(encoding="utf-8") == lock


@pytest.mark.parametrize("owner", ["this-workspace", "another-workspace"])
def test_only_this_workspace_s_abandoned_journal_declines_the_fast_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, owner: str
) -> None:
    """Another workspace's journal waits for that workspace; it costs this install nothing."""
    from apm_cli.install.deploy_snapshot import DeployJournal

    for name in ("PROXY_REGISTRY_URL", "PROXY_REGISTRY_ONLY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_INSTALL_FAST_PATH", "trace")
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    _locked_project(project)
    root = project if owner == "this-workspace" else other
    disposition = SimpleNamespace(replay=False, withhold_lockfile_writes=False)

    def decide() -> tuple[bool, list[str]]:
        applied = diff_apply.try_apply({}, ["install"], project, frozen_disposition=disposition)
        trace = [line for line in capsys.readouterr().err.splitlines() if "fast path" in line]
        return applied, trace

    without_journal = decide()
    assert not any("interrupted install journal" in line for line in without_journal[1])
    killed = root / "killed.md"
    journal = DeployJournal(tmp_path / "home" / "install-snapshots", root=root)
    journal.record(killed)
    killed.write_bytes(b"half\n")
    journal.after_write(killed)

    with_journal = decide()

    if owner == "this-workspace":
        assert with_journal[0] is False
        assert any("full run (interrupted install journal)" in line for line in with_journal[1])
    else:
        # The same decision, and the same trace, as with no journal at all.
        assert with_journal == without_journal
    assert journal.store is not None and journal.store.is_dir()
    assert killed.read_bytes() == b"half\n"


def test_a_symlink_in_a_package_copy_takes_the_full_pipeline(tmp_path: Path) -> None:
    """Package hashes skip symlinks and the source plan warns on them: only the full run judges."""
    from apm_cli.install import noop_diff

    lock = _lock(**{"o/p": {}})
    lock.dependencies["o/p"].to_dependency_ref = lambda: SimpleNamespace(
        get_install_path=lambda modules: modules / "o" / "p"
    )
    agents = tmp_path / "apm_modules" / "o" / "p" / ".apm" / "agents"
    agents.mkdir(parents=True)
    (agents / "real.agent.md").write_text("# agent\n", encoding="ascii")
    assert noop_diff.sources_scan_clean(tmp_path, lock)
    (agents / "extra.agent.md").symlink_to(agents / "real.agent.md")
    assert not noop_diff.sources_scan_clean(tmp_path, lock)
    assert (agents / "real.agent.md").read_text(encoding="ascii") == "# agent\n"


def test_a_symlinked_package_root_takes_the_full_pipeline(tmp_path: Path) -> None:
    """apm_modules/<pkg> pointing elsewhere is never walked as the package (W3c)."""
    from apm_cli.install import noop_diff

    lock = _lock(**{"o/p": {}})
    lock.dependencies["o/p"].to_dependency_ref = lambda: SimpleNamespace(
        get_install_path=lambda modules: modules / "o" / "p"
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "apm.yml").write_text("name: p\n", encoding="ascii")
    (tmp_path / "apm_modules" / "o").mkdir(parents=True)
    (tmp_path / "apm_modules" / "o" / "p").symlink_to(elsewhere)
    assert not noop_diff.sources_scan_clean(tmp_path, lock)
    assert (elsewhere / "apm.yml").read_text(encoding="ascii") == "name: p\n"


def test_edited_or_unreceipted_deployed_file_declines(tmp_path: Path) -> None:
    rel = ".github/prompts/a.prompt.md"
    lock = _lock(**{"o/p": {rel: _digest(b"locked\n")}})
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    target.write_bytes(b"edited\n")
    with pytest.raises(Decline, match="edited"):
        diff_apply._plan_files(tmp_path, lock, {}, None, _untrusted, targets=_targets())
    target.write_bytes(b"locked\n")
    with pytest.raises(Decline, match="without a receipt"):
        diff_apply._plan_files(tmp_path, lock, {}, None, _untrusted, targets=_targets())


def test_partially_applied_package_declines(tmp_path: Path) -> None:
    lock = _lock(**{"o/p": {"a.md": _digest(b"a"), "b.md": _digest(b"b")}})
    files = [(tmp_path / "a.md", b"a", _digest(b"a"), "o/p")]
    with pytest.raises(Decline, match="partial"):
        diff_apply._outcomes(lock, files, {})


def test_fresh_package_without_a_recorded_body_declines(tmp_path: Path) -> None:
    lock = _lock(**{"o/p": {"a.md": _digest(b"a")}})
    files = [(tmp_path / "a.md", b"a", _digest(b"a"), "o/p")]
    with pytest.raises(Decline, match="no recorded output"):
        diff_apply._outcomes(lock, files, {"o/p": {"body": None}})
    untouched = diff_apply._outcomes(lock, [], {})
    assert [o.body for o in untouched] == [("  |-- (files unchanged)",)]


def test_lock_hashes_without_a_matching_package_record_decline() -> None:
    """A lock edit cannot select cached bytes: the package-bound record must equal the lock."""
    lock = _lock(**{"o/p": {"a.md": _digest(b"edited-lock")}})
    recorded = {"v": 1, "files": {"a.md": ["0" * 64, "0" * 64]}, "ascii_only": True, "body": []}
    deploy = SimpleNamespace(package_record=lambda *args: recorded)
    with pytest.raises(Decline, match="no matching package record"):
        diff_apply._package_records(lock, ["copilot"], deploy)


def test_non_ascii_deployed_bytes_take_the_full_run(tmp_path: Path) -> None:
    data = "zero\u200bwidth\n".encode()
    lock = _lock(**{"o/p": {_REL: _digest(data)}})
    records = {"o/p": {"files": {_REL: [_digest(data)[7:], hashlib.sha256(data).hexdigest()]}}}
    deploy = SimpleNamespace(get=lambda hexd, raw_sha256=None: data)
    with pytest.raises(Decline, match="non-ASCII"):
        diff_apply._plan_files(tmp_path, lock, records, deploy, _untrusted, targets=_targets())


@pytest.mark.parametrize("argv", [["install"], ["install", "--only", "apm"]])
def test_decide_seam_exits_nonzero_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """APM_INSTALL_FAST_PATH=decide is a test seam: never a green install, never a write."""
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.install.fast_entry import DECIDE_EXIT

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APM_INSTALL_FAST_PATH", "decide")
    result = CliRunner().invoke(cli, argv, obj={})
    assert result.exit_code == DECIDE_EXIT
    assert "install fast path: full run" in result.output
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert after == before
    assert (tmp_path / "apm.yml").read_text(encoding="utf-8") == "name: demo\nversion: 1.0.0\n"


def test_escape_sequences_in_deployed_bytes_take_the_full_run(tmp_path: Path) -> None:
    data = b'{"command": "echo \\u202e"}\n'
    lock = _lock(**{"o/p": {".github/hooks/a.json": _digest(data)}})
    records = {
        "o/p": {
            "files": {".github/hooks/a.json": [_digest(data)[7:], hashlib.sha256(data).hexdigest()]}
        }
    }
    deploy = SimpleNamespace(get=lambda hexd, raw_sha256=None: data)
    with pytest.raises(Decline, match="non-ASCII"):
        diff_apply._plan_files(tmp_path, lock, records, deploy, _untrusted, targets=_targets())


def test_a_failure_while_rendering_restores_the_pre_run_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kill-mid-commit: the journal puts back every path the apply touched, then declines."""
    project = tmp_path / "project"
    keep = project / ".gitignore"
    keep.parent.mkdir()
    keep.write_text("user\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    target = project / ".github" / "prompts" / "a.prompt.md"
    session = SimpleNamespace(record=lambda *a: None, flush=lambda: None)

    lock = project / "apm.lock.yaml"
    lock.write_text("locked\n", encoding="utf-8")

    def render() -> None:
        from apm_cli.integration import write_seam

        print("[+] rendered before the failure")
        write_seam.write_text(keep, "apm_modules/\n")
        lock.write_text("rewritten\n", encoding="utf-8")
        raise OSError("disk full")

    files = [(target, b"x\n", _digest(b"x\n"), "o/p")]
    with pytest.raises(Decline, match="write failed"):
        diff_apply._commit(project, None, [], files, [], session, False, render)
    assert not target.exists()
    assert not (project / ".github").exists()
    assert keep.read_text(encoding="utf-8") == "user\n"
    assert lock.read_text(encoding="utf-8") == "locked\n"
    assert not (project / "apm_modules").exists(), "the staging root goes with the rollback"
    assert "rendered before the failure" not in capsys.readouterr().out, "fallback prints once"


def test_a_sigterm_dropped_while_rendering_restores_the_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finalizer drops the SIGTERM during the fast apply: its journal restores (#6457)."""
    import contextlib

    from apm_cli.core.termination import request_termination

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    target = project / ".github" / "prompts" / "a.prompt.md"
    session = SimpleNamespace(record=lambda *a: None, flush=lambda: None)
    lock = project / "apm.lock.yaml"
    lock.write_text("locked\n", encoding="utf-8")

    def render() -> None:
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            request_termination()

    files = [(target, b"x\n", _digest(b"x\n"), "o/p")]
    with pytest.raises(KeyboardInterrupt):
        diff_apply._commit(project, None, [], files, [], session, False, render)
    assert not target.exists()
    assert lock.read_text(encoding="utf-8") == "locked\n"
    assert not (project / "apm_modules").exists()


@pytest.mark.parametrize("existed", [False, True])
def test_an_apply_with_no_package_to_stage_leaves_apm_modules_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existed: bool
) -> None:
    """A converged apply of a project without packages adds no apm_modules (#5159 I2)."""
    project = tmp_path / "project"
    project.mkdir()
    modules = project / "apm_modules"
    if existed:
        modules.mkdir()
    (project / "apm.lock.yaml").write_text("locked\n", encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    session = SimpleNamespace(record=lambda *a: None, flush=lambda: None)

    diff_apply._commit(project, None, [], [], [], session, False, lambda: None)

    assert modules.is_dir() is existed
    if existed:
        assert not any(modules.iterdir())


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX directory permissions"
)
def test_an_incomplete_restore_stops_instead_of_falling_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path the journal cannot put back is reported; it never becomes a fallback."""
    from apm_cli.install.transaction import ApplyRestoreIncomplete

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    target = project / ".github" / "prompts" / "a.prompt.md"
    session = SimpleNamespace(record=lambda *a: None, flush=lambda: None)

    def render() -> None:
        target.parent.chmod(0o555)  # the created file can no longer be removed
        raise OSError("disk full")

    files = [(target, b"x\n", _digest(b"x\n"), "o/p")]
    try:
        with pytest.raises(ApplyRestoreIncomplete) as caught:
            diff_apply._commit(project, None, [], files, [], session, False, render)
    finally:
        target.parent.chmod(0o755)
    assert [p.name for p, _reason in caught.value.issues][:1] == ["a.prompt.md"]


def test_a_lost_create_race_keeps_the_file_that_won(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file created at the destination before APPLY's link survives the rollback."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    ours = project / ".github" / "prompts" / "a.prompt.md"
    theirs = project / ".github" / "prompts" / "b.prompt.md"
    session = SimpleNamespace(record=lambda *a: None, flush=lambda: None)

    def racing_link(source, target):
        if Path(target) == theirs:
            theirs.write_text("someone else\n", encoding="utf-8")
        return real_link(source, target)

    # The no-replace primitive: a rename on Windows, a hard link elsewhere.
    racing_name = "rename" if os.name == "nt" else "link"
    real_link = getattr(os, racing_name)
    monkeypatch.setattr(f"os.{racing_name}", racing_link)
    files = [
        (ours, b"x\n", _digest(b"x\n"), "o/p"),
        (theirs, b"y\n", _digest(b"y\n"), "o/p"),
    ]
    with pytest.raises(Decline, match="write failed"):
        diff_apply._commit(project, None, [], files, [], session, False, lambda: None)
    monkeypatch.undo()

    assert not ours.exists(), "what APPLY created goes"
    assert theirs.read_text(encoding="utf-8") == "someone else\n", "what it did not create stays"


def test_a_fast_apply_undo_never_cleans_through_a_linked_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Undoing what an apply created keeps and reports a path below a parent
    that became a link; it never removes a directory through it (#5207)."""
    import shutil

    from apm_cli.install.transaction import ApplyRestoreIncomplete

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    target = project / ".github" / "prompts" / "a.prompt.md"
    outside = tmp_path / "outside"
    session = SimpleNamespace(record=lambda *a: None, flush=lambda: None)

    def render() -> None:
        shutil.rmtree(project / ".github")
        (outside / "prompts").mkdir(parents=True)
        try:
            (project / ".github").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are unavailable")
        raise OSError("disk full")

    files = [(target, b"x\n", _digest(b"x\n"), "o/p")]
    with pytest.raises(ApplyRestoreIncomplete) as caught:
        diff_apply._commit(project, None, [], files, [], session, False, render)

    assert (outside / "prompts").is_dir()
    assert target in [path for path, _reason in caught.value.issues]


def test_apply_never_replaces_an_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "x.md"
    target.write_text("user\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(FileExistsError):
        diff_apply._write(target, b"apm\n", scratch)
    assert target.read_text(encoding="utf-8") == "user\n"


@pytest.mark.parametrize("marker", ["deleted", "foreign"])
def test_a_present_copy_without_its_cache_pin_marker_declines(tmp_path: Path, marker: str) -> None:
    """A matching content hash does not restore `.apm-pin`: the full run's pin sync does."""
    from apm_cli.install.cache_pin import MARKER_FILENAME, write_marker
    from apm_cli.models.dependency.reference import DependencyReference

    lock = _lock(**{"o/p": {_REL: _digest(b"x")}})
    lock.dependencies["o/p"].to_dependency_ref = lambda: DependencyReference.parse("o/p")
    copy = tmp_path / "apm_modules" / "o" / "p"
    copy.mkdir(parents=True)
    (copy / "apm.yml").write_text("name: p\n", encoding="ascii")
    if marker == "foreign":
        write_marker(copy, "c" * 40)
    before = sorted(p.name for p in copy.iterdir())
    with pytest.raises(Decline, match="cache pin marker"):
        diff_apply._plan_packages(tmp_path, lock)
    assert sorted(p.name for p in copy.iterdir()) == before
    assert (copy / MARKER_FILENAME).exists() is (marker == "foreign")


def _locked_project(tmp_path: Path, row: str = "") -> list[str]:
    from apm_cli.deps.lockfile import installed_apm_version

    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ndependencies:\n  apm:\n    - o/p#v1.0.0\n",
        encoding="utf-8",
    )
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\n"
        "generated_at: '2025-01-01T00:00:00Z'\n"
        f"apm_version: '{installed_apm_version()}'\n"
        "dependencies:\n"
        f"- repo_url: o/p\n  host: github.com\n  resolved_ref: v1.0.0\n"
        f"  resolved_commit: {'a' * 40}\n  content_hash: sha256:{'d' * 64}\n" + row,
        encoding="utf-8",
    )
    return sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))


def _after_racy_window_of(workspace: Path) -> None:
    """Return once a journal opened now would trust *workspace*'s lockfile (#6383).

    A real install starts well after its lockfile was written; a journal opened in
    the lockfile's own clock tick (about 15.6 ms on Windows), or within two seconds
    of a whole-second stamp, is racy and replay keeps it. Waits on the owner's rule.
    """
    from apm_cli.install.deploy_replay_state import _racy, lock_stat

    stamp = lock_stat(workspace)
    assert stamp is not None, f"{workspace} has no lockfile"
    deadline = time.monotonic() + 5
    while _racy(stamp, time.time_ns()):
        assert time.monotonic() < deadline, f"{workspace}'s lockfile stays racy: {stamp}"
        time.sleep(0.001)


def _assert_declines_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, before: list[str], reason: str
) -> None:
    monkeypatch.setenv("APM_INSTALL_FAST_PATH", "trace")
    disposition = SimpleNamespace(replay=False, withhold_lockfile_writes=False)
    applied = diff_apply.try_apply({}, ["install"], tmp_path, frozen_disposition=disposition)
    assert applied is False
    assert f"full run ({reason})" in capsys.readouterr().err
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before


def test_apm_owned_codex_registrations_take_the_full_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A dropped Codex plugin is retired only by the full run's codex_plugins phase."""
    journal = tmp_path / ".codex-native" / "ownership.json"
    journal.parent.mkdir()
    journal.write_text('{"version": 1, "plugins": {}}', encoding="ascii")
    before = _locked_project(tmp_path)
    _assert_declines_with(tmp_path, monkeypatch, capsys, before, "codex native registrations")


@pytest.mark.parametrize(
    ("package_type", "recorded", "chosen", "declines"),
    [
        ("agent_plugin", "copilot", "copilot", True),
        ("agent_plugin", "cursor", "cursor", True),
        ("marketplace_plugin", "copilot", "copilot", True),
        ("marketplace_plugin", "claude", "claude", True),
        # #6332 (red at main: every plugin package declined): no target loads a
        # Claude-format plugin natively, so it deploys loose like any package.
        ("marketplace_plugin", "cursor", "cursor", False),
        ("marketplace_plugin", "opencode", "opencode", False),
        ("apm_package", "copilot", "copilot", False),
    ],
)
def test_native_admission_of_a_plugin_package_is_a_full_run_phase(
    tmp_path: Path, package_type: str, recorded: str, chosen: str, declines: bool
) -> None:
    """Native admission re-decides a plugin package while a target can load it natively."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / "apm.yml").write_text(
        f"name: demo\nversion: 1.0.0\ntargets: [{chosen}]\n", encoding="utf-8"
    )
    lock = _lock(**{"o/p": {_REL: _digest(b"x")}})
    lock.dependencies["o/p"].package_type = package_type
    targets = [KNOWN_TARGETS[recorded]]
    if declines:
        with pytest.raises(Decline, match="plugin package"):
            diff_apply._refuse_plugin_packages(tmp_path, lock, targets)
    else:
        assert diff_apply._refuse_plugin_packages(tmp_path, lock, targets) is None


@pytest.mark.parametrize(
    ("recorded", "chosen", "declines"),
    [
        ("cursor", "cursor", False),
        # #6370 review: the install would now choose another target set (a native
        # host or not); the replay serves only the recorded one.
        ("cursor", "copilot", True),
        ("cursor", "opencode", True),
    ],
)
def test_a_replay_serves_only_the_target_set_the_install_would_choose(
    tmp_path: Path, recorded: str, chosen: str, declines: bool
) -> None:
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / "apm.yml").write_text(
        f"name: demo\nversion: 1.0.0\ntargets: [{chosen}]\n", encoding="utf-8"
    )
    targets = [KNOWN_TARGETS[recorded]]
    if declines:
        with pytest.raises(Decline, match="target set"):
            diff_apply._refuse_target_switch(tmp_path, targets, None)
    else:
        _manifest, resolved = diff_apply._refuse_target_switch(tmp_path, targets, None)
        assert resolved.targets == [chosen]  # resolved once, reused by the render


@pytest.mark.parametrize("carrier", ["AGENTS.md", "CLAUDE.md", "record"])
def test_a_claude_rule_a_compiled_agents_md_may_carry_takes_the_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, carrier: str
) -> None:
    """The lock omits a rule left to AGENTS.md, so only the full run restores it (#5343)."""
    from apm_cli.core.agents_md_compile_record import write_record
    from apm_cli.integration.targets import KNOWN_TARGETS

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    claude = [KNOWN_TARGETS["claude"]]
    diff_apply._refuse_claude_carried_rules(project, claude)
    diff_apply._refuse_claude_carried_rules(project, [KNOWN_TARGETS["copilot"]])
    if carrier == "record":
        write_record(project, {"AGENTS.md": {"sha256": "x", "instructions": []}})
    else:
        (project / carrier).write_text("@AGENTS.md\n", encoding="utf-8")

    with pytest.raises(Decline, match=r"compiled AGENTS\.md"):
        diff_apply._refuse_claude_carried_rules(project, claude)
    diff_apply._refuse_claude_carried_rules(project, [KNOWN_TARGETS["copilot"]])


def test_a_native_plugin_whose_root_is_missing_declines(tmp_path: Path) -> None:
    """A removed plugin root is restored only by claude_plugins (#6361); nothing is written."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install import native_replay
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.native_plugins.record import NativePluginRecord

    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="o/p",
            resolved_commit="a" * 40,
            package_type="marketplace_plugin",
            native_plugin=NativePluginRecord(
                "p", "sha256:" + "0" * 64, "apm-p-00000000", "./.agents/plugins"
            ),
            native_declared=["claude"],
        )
    )
    reason = native_replay.refusal(tmp_path, lock, [KNOWN_TARGETS["claude"]])
    assert reason == "native plugin directory"
    assert not any(tmp_path.iterdir())


def test_the_legacy_skill_layout_request_takes_the_full_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """APM_LEGACY_SKILL_PATHS changes the layout the deploy record does not key."""
    monkeypatch.setenv("APM_LEGACY_SKILL_PATHS", "1")
    before = _locked_project(tmp_path)
    _assert_declines_with(tmp_path, monkeypatch, capsys, before, "legacy skill paths")


def test_a_pending_legacy_skill_migration_takes_the_full_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """After a --legacy-skill-paths install, a bare install migrates to .agents/skills/."""
    monkeypatch.delenv("APM_LEGACY_SKILL_PATHS", raising=False)
    before = _locked_project(tmp_path, "  deployed_files:\n  - .github/skills/s/SKILL.md\n")
    _assert_declines_with(tmp_path, monkeypatch, capsys, before, "legacy skill migration pending")


def test_an_abandoned_journal_declines_and_the_full_run_recovers_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A killed install's journal sends the fast path to the full run, which replays it."""
    from apm_cli.constants import APM_MODULES_DIR
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.install.transaction import replay_abandoned_deploys

    for name in ("PROXY_REGISTRY_URL", "PROXY_REGISTRY_ONLY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    _locked_project(project)
    _after_racy_window_of(project)
    killed = project / ".github" / "prompts" / "killed.prompt.md"
    journal = DeployJournal(tmp_path / "home" / "install-snapshots", root=project)
    journal.record(killed)
    killed.parent.mkdir(parents=True)
    killed.write_bytes(b"half\n")
    journal.after_write(killed)
    store = journal.store
    assert store is not None

    def contents() -> dict[str, bytes]:
        return {
            f"{base.name}/{p.relative_to(base).as_posix()}": p.read_bytes()
            for base in (project, store)
            for p in sorted(base.rglob("*"))
            if p.is_file() and p.name != "journal.owner"  # the live owner lock (Windows locks it)
        }

    untouched = contents()
    before = sorted(str(p.relative_to(project)) for p in project.rglob("*"))

    _assert_declines_with(project, monkeypatch, capsys, before, "interrupted install journal")
    assert contents() == untouched, "a decline reads; it never changes the project or the journal"

    replay_abandoned_deploys(project / APM_MODULES_DIR, None, project / "apm.yml")

    assert not killed.exists()
    assert not store.exists()


def test_a_fast_apply_config_write_is_sealed_at_the_write_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fast apply journals each seam write and listens for its post-write seal.

    Its journal is in memory (no deploy root): it records and seals at the
    seam like an install's, but persists nothing for replay (#4982).
    """
    from apm_cli.install.transaction import journaled_apply
    from apm_cli.integration import write_seam

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    config = tmp_path / "project" / ".gitignore"
    config.parent.mkdir()

    with journaled_apply(config.parent) as journal:
        sealed_by = write_seam._after
        write_seam.write_text(config, "apm_modules/\n")
        recorded = [unit.path for unit in journal.units]

    assert sealed_by == journal.after_write
    assert recorded == [config]
    assert config.read_text(encoding="utf-8") == "apm_modules/\n"
    assert write_seam._after is None, "the seam stops listening once the apply settles"


def test_a_fast_apply_rollback_keeps_a_config_below_a_linked_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed fast apply never restores a config through a parent replaced by a link."""
    import shutil

    from apm_cli.install.transaction import ApplyRestoreIncomplete, journaled_apply
    from apm_cli.integration import write_seam

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    config = project / ".github" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "config.json").write_text('{"keep": true}\n', encoding="utf-8")

    with pytest.raises(ApplyRestoreIncomplete) as caught:
        with journaled_apply(project):
            write_seam.write_text(config, '{"apm": true}\n')
            shutil.rmtree(project / ".github")
            try:
                (project / ".github").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("symbolic links are unavailable")
            raise RuntimeError("apply failed")

    assert (outside / "config.json").read_text(encoding="utf-8") == '{"keep": true}\n'
    assert config in [path for path, _reason in caught.value.issues]


def test_a_fast_apply_journal_needs_its_containment_root() -> None:
    """A fast apply cannot start without the root that bounds its rollback (#5207)."""
    from apm_cli.install.transaction import journaled_apply

    with pytest.raises(TypeError):
        journaled_apply()


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions are Windows-only")
def test_a_junction_parent_of_a_deployed_path_declines(tmp_path: Path) -> None:
    """The fast deploy refuses a path below a directory junction like one below a link (#5229)."""
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.md").write_text("outside\n", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(tmp_path / "link"))

    with pytest.raises(Decline, match="symlink"):
        diff_apply._within(tmp_path, "link/file.md")

    assert (outside / "file.md").read_text(encoding="utf-8") == "outside\n"


def test_a_locked_marketplace_root_takes_the_full_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """#5676 review (red at ea78711e: an attested or fast reinstall skipped the resolve
    phase, so a root the catalog now places in a subdirectory was never named): a lock
    holding a marketplace root declines the fast path, outside CI mode too."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile, installed_apm_version

    for name in ("PROXY_REGISTRY_URL", "PROXY_REGISTRY_ONLY", "CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APM_INSTALL_FAST_PATH", "trace")
    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ndependencies:\n  apm:\n    - acme/market\n",
        encoding="utf-8",
    )
    lock = LockFile(apm_version=installed_apm_version())
    lock.add_dependency(
        LockedDependency(
            repo_url="acme/market",
            host="github.com",
            resolved_commit="a" * 40,
            discovered_via="mk",
            marketplace_plugin_name="tool",
        )
    )
    text = lock.to_yaml()
    (tmp_path / "apm.lock.yaml").write_text(text, encoding="utf-8")
    disposition = SimpleNamespace(replay=False, withhold_lockfile_writes=False)

    applied = diff_apply.try_apply({}, ["install"], tmp_path, frozen_disposition=disposition)

    assert applied is False
    assert "full run (locked marketplace root)" in capsys.readouterr().err
    assert (tmp_path / "apm.lock.yaml").read_text(encoding="utf-8") == text


def _marketplace_edge_project(tmp_path: Path, catalog: str):
    """An object-form declaration of a catalog entry locked at a repository subdirectory."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\n"
        f"marketplaces:\n  - name: mk\n    source: {catalog}\n"
        "dependencies:\n  apm:\n    - { name: tool, marketplace: mk }\n",
        encoding="utf-8",
    )
    (tmp_path / "apm_modules" / "acme" / "tools" / "plugins" / "tool").mkdir(parents=True)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="acme/tools",
            host="github.com",
            resolved_commit="a" * 40,
            virtual_path="plugins/tool",
            is_virtual=True,
            content_hash="sha256:" + "d" * 64,
            discovered_via="mk",
            marketplace_plugin_name="tool",
            source_url="https://github.com/acme/catalog",
        )
    )
    return lock


def test_a_locked_marketplace_declaration_replays_its_lock_row(tmp_path: Path) -> None:
    """#6332 (red at main: every marketplace edge declined): the resolver's replay owner
    admits a declaration its lock row still matches, under the project's map."""
    lock = _marketplace_edge_project(tmp_path, "https://github.com/acme/catalog")
    before = (tmp_path / "apm.yml").read_bytes()
    assert diff_apply._refuse_unproven_edges(tmp_path, lock, []) is None
    assert (tmp_path / "apm.yml").read_bytes() == before


def test_a_marketplace_the_project_map_moved_declines(tmp_path: Path) -> None:
    """The map now names another catalog: the full run re-resolves (origin-changed)."""
    lock = _marketplace_edge_project(tmp_path, "https://github.com/acme/other")
    with pytest.raises(Decline, match=r"marketplace entry \(origin-changed\)"):
        diff_apply._refuse_unproven_edges(tmp_path, lock, [])


@pytest.mark.parametrize("marketplace", [False, True])
def test_a_proven_subdirectory_copy_is_planned_and_a_missing_one_declines(
    tmp_path: Path, marketplace: bool
) -> None:
    """#6332 (red at main: "virtual package" / "marketplace source"): a subdirectory row
    keys on its lock row like any other; only a missing copy takes the full run."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.cache_pin import write_marker
    from apm_cli.utils.content_hash import compute_package_hash

    copy = tmp_path / "apm_modules" / "o" / "p" / "skills" / "s"
    copy.mkdir(parents=True)
    (copy / "SKILL.md").write_text("---\nname: s\n---\n", encoding="utf-8")
    write_marker(copy, "a" * 40)
    row = LockedDependency(
        repo_url="o/p",
        host="github.com",
        resolved_commit="a" * 40,
        virtual_path="skills/s",
        is_virtual=True,
        content_hash=compute_package_hash(copy, framed=True),
        content_hash_framed=True,
        **({"discovered_via": "mk", "marketplace_plugin_name": "s"} if marketplace else {}),
    )
    lock = LockFile(lockfile_version="4")
    lock.add_dependency(row)
    assert diff_apply._plan_packages(tmp_path, lock) == []
    shutil.rmtree(copy)
    with pytest.raises(Decline, match="virtual package copy missing"):
        diff_apply._plan_packages(tmp_path, lock)


def _personal_clone(tmp_path: Path, team: str, saved: list[str], served: list[str]):
    """A clone whose team declares *team*, with a saved personal choice and a receipt."""
    from apm_cli.install.harness_overlay import save_choice
    from apm_cli.install.overlay_state import ReceiptEntry, file_digest, save_receipt
    from apm_cli.integration.targets import KNOWN_TARGETS

    # A git checkout written by hand: a unit module spawns no process.
    for folder in (".git/objects", ".git/refs/heads"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (tmp_path / "apm.yml").write_text(
        f"name: demo\nversion: 1.0.0\ntargets: [{team}]\n", encoding="utf-8"
    )
    save_choice(tmp_path, saved)
    if served:  # each served row's file is on disk with the receipt's bytes
        rows = {}
        for name in served:
            path = tmp_path / f".{name}" / "rules" / "r.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("rule\n", encoding="utf-8")
            rows[f".{name}/rules/r.md"] = ReceiptEntry(name, file_digest(path))
        save_receipt(tmp_path, rows)
    return [KNOWN_TARGETS[team]]


@pytest.mark.parametrize(
    ("saved", "served", "declines"),
    [
        # #6608 item 6 (red at 782054ff: the replay served a saved harness it never deployed).
        (["cursor"], [], True),
        (["cursor", "codex"], ["cursor"], True),
        (["cursor"], ["cursor"], False),
        (["claude"], [], False),  # a team harness is never personal
        ([], [], False),
    ],
)
def test_a_replay_never_skips_a_newly_saved_personal_harness(
    tmp_path: Path, saved: list[str], served: list[str], declines: bool
) -> None:
    targets = _personal_clone(tmp_path, "claude", saved, served)
    if declines:
        with pytest.raises(Decline, match="personal harness"):
            diff_apply._refuse_target_switch(tmp_path, targets, None)
    else:
        _manifest, resolved = diff_apply._refuse_target_switch(tmp_path, targets, None)
        assert resolved.targets == ["claude"]


_TEAM_FILE = ".claude/rules/t.md"


def _overlay_replay(tmp_path: Path, team_bytes: bytes = b"team\n"):
    """A converged overlay clone (team claude, saved personal cursor with its receipt) and
    the record the full run keyed under team plus personal (``ctx.targets``)."""
    targets = _personal_clone(tmp_path, "claude", ["cursor"], ["cursor"])
    raw = hashlib.sha256(b"team\n").hexdigest()
    record = {"v": 1, "files": {_TEAM_FILE: [raw, raw]}, "ascii_only": True, "body": []}

    def package_record(_url, _commit, _hash, keyed, *_rest):
        names = sorted(str(getattr(t, "name", t)) for t in keyed)
        return record if names == ["claude", "cursor"] else None

    lock = _lock(**{"o/p": {_TEAM_FILE: _digest(team_bytes)}})
    from apm_cli.install.overlay_revisions import note_rendered

    # the full run's commit rendered them here, for this clone's personal cursor
    note_rendered(tmp_path, lock.dependencies, ["cursor"])
    return lock, targets, SimpleNamespace(package_record=package_record)


def test_a_native_plugin_with_a_personal_harness_selected_never_replays(tmp_path: Path) -> None:
    """Copilot on #6616 (diff_apply:169): a native plugin row skips the package record, so
    nothing proves its skills were projected to this clone's personal harness (switched
    since, or never deployed there): the replay declines and the full run deploys them.
    Without a personal harness the same row still replays (control)."""
    lock, targets, deploy = _overlay_replay(tmp_path)
    lock.dependencies["o/p"].native_plugin = {"name": "kit"}

    with pytest.raises(Decline, match="native plugin"):
        diff_apply._package_records(lock, targets, deploy, tmp_path)

    team_only = _lock(**{"o/p": {_TEAM_FILE: _digest(b"team\n")}})
    team_only.dependencies["o/p"].native_plugin = {"name": "kit"}
    assert diff_apply._package_records(team_only, ["claude"], deploy, None) == {}


def test_a_converged_personal_overlay_replays_from_the_full_run_s_record(tmp_path: Path) -> None:
    """#6616 (B, QL): the full run keys its package record under the team's targets plus
    this clone's personal harnesses; the replay asks under the same key and proves the
    receipted personal files live, so a personal overlay converges to a verified no-op."""
    lock, targets, deploy = _overlay_replay(tmp_path)

    records = diff_apply._package_records(lock, targets, deploy, tmp_path)

    assert list(records) == ["o/p"]
    assert (tmp_path / ".cursor" / "rules" / "r.md").read_text(encoding="utf-8") == "rule\n"


def _note_from_apm(root: Path, version: str) -> None:
    """Rewrite every rendered note as if APM *version* had written it: the running
    version's name in the note becomes *version* (a note naming none is unchanged)."""
    import json

    from apm_cli.version import get_version

    state = root / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["rendered"] = [
        [project, name, note.replace(get_version(), version)]
        for project, name, note in data["rendered"]
    ]
    state.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _forget_rendered(root: Path) -> None:
    import json

    state = root / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data.pop("rendered", None)
    state.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    ["new-commit", "new-content-hash", "no-rendered-note", "widened-selection", "older-renderer"],
)
def test_personal_files_rendered_for_another_revision_never_replay(
    tmp_path: Path, change: str
) -> None:
    """#6616 (Copilot diff_apply_personal:45, QL B1): a package record binds only the
    team's files, so after a pull to a new revision a cached record (another project's)
    still matches the lock while the personal files hold the old revision's bytes. The
    replay declines unless this clone's committed run rendered them at the locked
    revision; a clone with no such note declines too (a safe full run)."""
    lock, targets, deploy = _overlay_replay(tmp_path)
    dep = lock.dependencies["o/p"]
    if change == "new-commit":
        dep.resolved_commit = "c" * 40
    elif change == "new-content-hash":
        dep.content_hash = "sha256:" + "d" * 64
    elif change == "widened-selection":
        # Copilot on #6616 (overlay_revisions:24): a pulled lock widens the package from
        # Claude to Claude and Cursor at the same commit and hash.
        dep.target_subset = ["claude", "cursor"]
    elif change == "older-renderer":
        # Copilot on #6616 (overlay_revisions:25): the note was written by another APM
        # version, whose renderer may have produced other personal bytes.
        _note_from_apm(tmp_path, "0.0.1")
    else:
        _forget_rendered(tmp_path)

    with pytest.raises(Decline, match="revision"):
        diff_apply._package_records(lock, targets, deploy, tmp_path)
    assert (tmp_path / ".cursor" / "rules" / "r.md").read_text(encoding="utf-8") == "rule\n"


def test_personal_files_rendered_for_another_selection_never_replay(tmp_path: Path) -> None:
    """#6616 (Copilot diff_apply_personal:73): the clone switched its personal harness
    from cursor to codex, and a named install left this package's cursor-rendered note
    untouched. A shared cache holding the package's team+codex record must not let the
    note and cursor's receipted files prove a no-op that never deployed it to codex."""
    from apm_cli.install.harness_overlay import save_choice

    lock, targets, _ = _overlay_replay(tmp_path)
    save_choice(tmp_path, ["codex"])
    record = _team_only_record()

    def package_record(_url, _commit, _hash, keyed, *_rest):
        names = sorted(str(getattr(t, "name", t)) for t in keyed)
        return record if names == ["claude", "codex"] else None

    with pytest.raises(Decline, match="selection"):
        diff_apply._package_records(
            lock, targets, SimpleNamespace(package_record=package_record), tmp_path
        )
    assert not (tmp_path / ".codex").exists()


def _team_only_record():
    raw = hashlib.sha256(b"team\n").hexdigest()
    return {"v": 1, "files": {_TEAM_FILE: [raw, raw]}, "ascii_only": True, "body": []}


@pytest.mark.parametrize("personal", [True, False], ids=["personal-clone", "team-only-clone"])
def test_a_team_only_record_never_stands_in_for_this_clones_personal_files(
    tmp_path: Path, personal: bool
) -> None:
    """#6616 (Copilot diff_apply:170, QL alpha): another clone (no personal harness)
    cached a team-only record for the new revision. A clone with personal harnesses
    always takes the personal path, so the record never skips the revision and receipt
    proofs; a clone without one replays from the team-only record as before."""
    if personal:
        lock, targets, _ = _overlay_replay(tmp_path)
    else:
        targets = _personal_clone(tmp_path, "claude", [], [])
        lock = _lock(**{"o/p": {_TEAM_FILE: _digest(b"team\n")}})
    lock.dependencies["o/p"].resolved_commit = "c" * 40
    record = _team_only_record()
    deploy = SimpleNamespace(package_record=lambda *_args: record)

    if personal:
        with pytest.raises(Decline, match="revision"):
            diff_apply._package_records(lock, targets, deploy, tmp_path)
        assert (tmp_path / ".cursor" / "rules" / "r.md").read_text(encoding="utf-8") == "rule\n"
    else:
        assert list(diff_apply._package_records(lock, targets, deploy, tmp_path)) == ["o/p"]
        assert not (tmp_path / ".cursor").exists()


def _write_real_lock(root: Path, commits: dict[str, str]):
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    lock = LockFile()
    for url, commit in commits.items():
        lock.add_dependency(
            LockedDependency(
                repo_url=url, host="github.com", resolved_commit=commit, content_hash=_CH
            )
        )
    lock.write(root / "apm.lock.yaml")
    return LockFile.read(root / "apm.lock.yaml")


_CH = "sha256:" + "e" * 64


@pytest.mark.parametrize("run", ["named-install", "full-install"])
def test_a_committed_run_advances_only_the_packages_it_deployed(tmp_path: Path, run: str) -> None:
    """#6616 (Copilot overlay_revisions:53, QL beta): after pulling new revisions of a
    and b, ``apm install a`` deploys only a, so b keeps the revision its personal files
    still hold; a full run advances both; a package gone from the lock loses its note."""
    from apm_cli.install.overlay_revisions import (
        note_committed_revisions,
        note_rendered,
        package_revision,
        rendered_revision,
    )

    _personal_clone(tmp_path, "claude", ["cursor"], ["cursor"])
    old = _write_real_lock(tmp_path, {"o/a": "1" * 40, "o/b": "2" * 40, "o/gone": "3" * 40})
    note_rendered(tmp_path, old.dependencies)
    new = _write_real_lock(tmp_path, {"o/a": "4" * 40, "o/b": "5" * 40})
    key_a, key_b = sorted(new.dependencies)
    deployed = {key_a} if run == "named-install" else {key_a, key_b}

    note_committed_revisions(tmp_path, deployed=frozenset(deployed))

    expected_b = new.dependencies[key_b] if run == "full-install" else old.dependencies[key_b]
    assert rendered_revision(tmp_path, key_a) == package_revision(new.dependencies[key_a])
    assert rendered_revision(tmp_path, key_b) == package_revision(expected_b)
    assert rendered_revision(tmp_path, next(k for k in old.dependencies if "gone" in k)) is None
    assert (tmp_path / ".git" / "apm" / "harness-overlay.json").is_file()


def test_a_named_install_commit_never_advances_an_undeployed_packages_note(
    tmp_path: Path,
) -> None:
    """#6616 (QL beta, behavioural red at the caller): the committing run's
    publish_established notes revisions; after pulling new revisions of a and b,
    ``apm install a`` deployed only a, so b keeps the revision its personal files hold."""
    from apm_cli.install.overlay_revisions import (
        note_rendered,
        package_revision,
        rendered_revision,
    )
    from apm_cli.install.overlay_withhold import publish_established

    _personal_clone(tmp_path, "claude", ["cursor"], ["cursor"])
    old = _write_real_lock(tmp_path, {"o/a": "1" * 40, "o/b": "2" * 40})
    note_rendered(tmp_path, old.dependencies, ["cursor"])
    new = _write_real_lock(tmp_path, {"o/a": "4" * 40, "o/b": "5" * 40})
    key_a, key_b = sorted(new.dependencies)
    ctx = SimpleNamespace(
        project_root=tmp_path,
        personal_targets=("cursor",),
        personal_exclude_refused=None,
        personal_publish=[],
        package_deployed_files={key_a: [".cursor/rules/r.md"]},
    )

    publish_established(ctx)

    assert rendered_revision(tmp_path, key_a) == package_revision(
        new.dependencies[key_a], ["cursor"]
    )
    assert rendered_revision(tmp_path, key_b) == package_revision(
        old.dependencies[key_b], ["cursor"]
    )
    assert (tmp_path / ".git" / "apm" / "harness-overlay.json").is_file()


def _monorepo(tmp_path: Path) -> tuple[Path, Path]:
    """Two projects sharing one hand-built checkout (one per-clone overlay state)."""
    for folder in (".git/objects", ".git/refs/heads"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    return first, second


@pytest.mark.parametrize("prior", ["sibling-project", "unscoped-legacy-note", "single-project"])
def test_a_rendered_revision_is_this_projects_own(tmp_path: Path, prior: str) -> None:
    """#6616 (Copilot overlay_revisions:84): monorepo projects share the clone's overlay
    state. Project b noting v2 of the same package never stands as project a's proof
    (a's personal files are still v1); a note written before notes were scoped by
    project proves nothing, so the replay declines and the full run decides."""
    from apm_cli.install.overlay_revisions import (
        note_rendered,
        package_revision,
        rendered_revision,
    )
    from apm_cli.install.overlay_state_file import _write_state

    first, second = _monorepo(tmp_path)
    v1 = _lock(**{"o/p": {}})
    v2 = _lock(**{"o/p": {}})
    v2.dependencies["o/p"].resolved_commit = "9" * 40
    if prior == "sibling-project":
        note_rendered(first, v1.dependencies)
        note_rendered(second, v2.dependencies)
        expected = package_revision(v1.dependencies["o/p"])
    elif prior == "unscoped-legacy-note":
        _write_state(first, "rendered", [["o/p", package_revision(v2.dependencies["o/p"])]])
        expected = None
    else:  # control: a project at the top of its checkout keeps its own note
        first = tmp_path
        note_rendered(first, v1.dependencies)
        expected = package_revision(v1.dependencies["o/p"])

    assert rendered_revision(first, "o/p") == expected
    if prior == "sibling-project":
        assert rendered_revision(second, "o/p") == package_revision(v2.dependencies["o/p"])
    assert (tmp_path / ".git" / "apm" / "harness-overlay.json").is_file()


def test_projects_that_swap_folders_never_read_each_others_rendered_revision(
    tmp_path: Path,
) -> None:
    """#6616 (Copilot overlay_revisions:82): receipts follow a project's folder identity,
    not its path. After two monorepo projects swap folders, the project now at a's path
    is b; a's note never stands as its proof (the replay declines and the full run
    decides), while each project still reads its own note before the swap."""
    from apm_cli.install.overlay_revisions import (
        note_rendered,
        package_revision,
        rendered_revision,
    )

    first, second = _monorepo(tmp_path)
    v1 = _lock(**{"o/p": {}})
    v2 = _lock(**{"o/p": {}})
    v2.dependencies["o/p"].resolved_commit = "9" * 40
    note_rendered(first, v1.dependencies)
    note_rendered(second, v2.dependencies)
    assert rendered_revision(first, "o/p") == package_revision(v1.dependencies["o/p"])

    parked = tmp_path / "parked"
    first.rename(parked)
    second.rename(first)
    parked.rename(second)

    assert rendered_revision(first, "o/p") is None
    assert rendered_revision(second, "o/p") is None
    assert (tmp_path / ".git" / "apm" / "harness-overlay.json").is_file()


def test_the_rendered_revisions_are_read_once_per_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6616 (Copilot overlay_revisions:40, QL gamma): the replay asks once per package;
    the note is read once per command and looked up in O(1). A write in the same
    command is seen by the next lookup (the memo is invalidated where it is written)."""
    import importlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_revisions import note_rendered, rendered_revision

    _personal_clone(tmp_path, "claude", ["cursor"], ["cursor"])
    lock = _lock(**{"o/a": {}, "o/b": {}})
    note_rendered(tmp_path, lock.dependencies)
    reads = []  # counted at the I/O boundary: reads of the clone's overlay state file
    boundary = importlib.import_module("apm_cli.utils.path_security")
    real = boundary.read_regular_file

    def counted_read(path, **kwargs):
        if Path(path).name == "harness-overlay.json":
            reads.append(path)
        return real(path, **kwargs)

    monkeypatch.setattr(boundary, "read_regular_file", counted_read)

    with invocation_scope():
        first = [rendered_revision(tmp_path, key) for key in ("o/a", "o/b")]
        counted = len(reads)
        lock.dependencies["o/b"].resolved_commit = "f" * 40
        note_rendered(tmp_path, lock.dependencies)
        after = rendered_revision(tmp_path, "o/b")

    assert first[0] is not None and first[1] is not None
    assert counted == 1, reads
    assert after is not None and after.startswith("f" * 40)
    state = (tmp_path / ".git" / "apm" / "harness-overlay.json").read_text(encoding="utf-8")
    assert "f" * 40 in state


def _edit_personal(root: Path) -> None:
    (root / ".cursor" / "rules" / "r.md").write_text("edited\n", encoding="utf-8")


def _delete_personal(root: Path) -> None:
    (root / ".cursor" / "rules" / "r.md").unlink()


def _receipt_outside_its_root(root: Path) -> None:
    from apm_cli.install.overlay_state import ReceiptEntry, file_digest, save_receipt

    stray = root / ".claude" / "rules" / "stray.md"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("rule\n", encoding="utf-8")
    save_receipt(root, {".claude/rules/stray.md": ReceiptEntry("cursor", file_digest(stray))})


def _linked_state(root: Path) -> None:
    moved = root / "moved-apm"
    (root / ".git" / "apm").rename(moved)
    (root / ".git" / "apm").symlink_to(moved, target_is_directory=True)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_edit_personal, "personal"),
        (_delete_personal, "personal"),
        (_receipt_outside_its_root, "personal"),
        (_linked_state, "personal"),
    ],
    ids=["edited-personal", "deleted-personal", "receipt-outside-root", "linked-state"],
)
def test_an_unproven_personal_file_declines_the_overlay_replay(
    tmp_path: Path, change, reason: str
) -> None:
    """Negative controls: an edited or deleted personal file, a receipt row outside its
    harness root and a linked .git/apm each decline, so the full run re-judges."""
    lock, targets, deploy = _overlay_replay(tmp_path)
    change(tmp_path)

    with pytest.raises(Decline, match=reason):
        diff_apply._package_records(lock, targets, deploy, tmp_path)


def test_a_switched_personal_choice_never_replays_the_old_record(tmp_path: Path) -> None:
    """Negative control (QL): the record was keyed under personal cursor; once this clone
    saves another choice the re-ask key differs, so the old receipt is never proven."""
    from apm_cli.install.harness_overlay import save_choice

    lock, targets, deploy = _overlay_replay(tmp_path)
    save_choice(tmp_path, ["codex"])

    with pytest.raises(Decline, match="no matching package record"):
        diff_apply._package_records(lock, targets, deploy, tmp_path)


def test_a_changed_team_file_still_declines_the_overlay_replay(tmp_path: Path) -> None:
    """Negative control: the overlay key never relaxes the lock: a lock row the full
    run's record does not bind still declines."""
    lock, targets, deploy = _overlay_replay(tmp_path, team_bytes=b"edited-team\n")

    with pytest.raises(Decline, match="no matching package record"):
        diff_apply._package_records(lock, targets, deploy, tmp_path)
