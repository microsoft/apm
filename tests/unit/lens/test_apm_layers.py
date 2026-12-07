"""lens.apm_layers: APM items from lock + ledger, checked offline against disk."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.lens.apm_layers import ScopeContext, read_layer
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.version import get_version

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-deployment-provenance-state")]

PKG = "acme/tools"
SKILL = ".agents/skills/demo"
AGENT = ".github/agents/rev.agent.md"


def _row(target: str, value: str, digest: str | None, owner: str = PKG) -> str:
    content = digest or "null"
    return (
        f"- kind: project-relative\n  target: {target}\n  value: {value}\n"
        f"  runtime: null\n  scope: project\n  owners: [{owner}]\n"
        f"  active_owner: {owner}\n  content_hash: {content}\n"
    )


def _write(root: Path, rel: str, text: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return compute_file_hash(path)


def _lock(root: Path, rows: list[str]) -> None:
    head = (
        f"lockfile_version: '4'\napm_version: {get_version()}\ndependencies:\n"
        f"- repo_url: {PKG}\n  resolved_commit: 9f8e7d6c5b4a39281706f5e4d3c2b1a098765432\n"
        "  resolved_ref: v2.1.0\n  version: 2.1.0\n  depth: 1\ndeployments:\n"
    )
    (root / "apm.lock.yaml").write_text(head + "".join(rows), encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    skill_md = _write(root, f"{SKILL}/SKILL.md", "skill\n")
    asset = _write(root, f"{SKILL}/assets/guide.md", "guide\n")
    agent = _write(root, AGENT, "agent\n")
    _lock(
        root,
        [
            _row("copilot", SKILL, None),
            _row("copilot", f"{SKILL}/SKILL.md", skill_md),
            _row("codex", f"{SKILL}/SKILL.md", skill_md),
            _row("copilot", f"{SKILL}/assets", None),
            _row("copilot", f"{SKILL}/assets/guide.md", asset),
            _row("copilot", AGENT, agent),
        ],
    )
    return root


def _layer(root: Path):
    return read_layer(ScopeContext(scope="project", deploy_root=root, lock_dir=root))


def _by_name(layer) -> dict[str, object]:
    return {(item.kind, item.name): item for item in layer.items}


def test_recorded_items_are_listed_once_with_locked_source(project: Path) -> None:
    layer = _layer(project)
    items = _by_name(layer)

    assert set(items) == {("skill", "demo"), ("agent", "rev")}
    skill = items[("skill", "demo")]
    assert skill.state == "ok"
    assert [location.path for location in skill.locations] == [str(project / SKILL)]
    # One physical folder recorded for two targets is one location.
    assert skill.locations[0].targets == ("codex", "copilot")
    assert skill.locations[0].evidence.content_check == "walk"
    assert skill.source.layer == "apm-project"
    assert skill.source.package == PKG
    assert skill.source.locked == {
        "ref": "v2.1.0",
        "commit": "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432",
        "version": "2.1.0",
    }
    assert layer.lock == "read"


def test_edit_makes_the_item_modified(project: Path) -> None:
    (project / f"{SKILL}/assets/guide.md").write_text("edited\n", encoding="utf-8")

    assert _by_name(_layer(project))[("skill", "demo")].state == "modified"


def test_deleted_member_makes_folder_modified_and_deleted_file_missing(project: Path) -> None:
    (project / f"{SKILL}/SKILL.md").unlink()
    (project / AGENT).unlink()

    items = _by_name(_layer(project))
    assert items[("skill", "demo")].state == "modified"
    agent = items[("agent", "rev")]
    assert agent.state == "missing"
    assert agent.locations[0].evidence.present == "no"


def test_absent_folder_is_missing(project: Path) -> None:
    for path in sorted((project / SKILL).rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    (project / SKILL).rmdir()

    assert _by_name(_layer(project))[("skill", "demo")].state == "missing"


@pytest.mark.parametrize("extra", ["notes.md", "assets/more.md", "assets/deep/x.md"])
def test_extra_file_at_any_depth_makes_folder_modified(project: Path, extra: str) -> None:
    _write(project, f"{SKILL}/{extra}", "planted\n")

    skill = _by_name(_layer(project))[("skill", "demo")]
    assert skill.state == "modified"
    assert skill.locations[0].evidence.reason == "files not in the install record"


def test_truncated_walk_is_unverifiable_never_ok(project: Path) -> None:
    ctx = ScopeContext(scope="project", deploy_root=project, lock_dir=project)

    skill = _by_name(read_layer(ctx, max_walk_entries=1))[("skill", "demo")]
    assert skill.state == "unverifiable"


def test_projections_of_one_item_collapse_into_one_row(project: Path) -> None:
    digest = _write(project, ".claude/skills/demo/SKILL.md", "skill\n")
    lock = project / "apm.lock.yaml"
    lock.write_text(
        lock.read_text(encoding="utf-8")
        + _row("claude", ".claude/skills/demo", None)
        + _row("claude", ".claude/skills/demo/SKILL.md", digest),
        encoding="utf-8",
    )

    skill = _by_name(_layer(project))[("skill", "demo")]
    assert [location.path for location in skill.locations] == [
        str(project / ".agents/skills/demo"),
        str(project / ".claude/skills/demo"),
    ]


def test_out_of_root_record_is_unverifiable_without_touching_it(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = project / "apm.lock.yaml"
    lock.write_text(
        lock.read_text(encoding="utf-8") + _row("copilot", "../secret.md", None),
        encoding="utf-8",
    )
    outside = str(project.parent / "secret.md")
    touched: list[str] = []
    real_lexists = os.path.lexists

    def spy(path):
        touched.append(os.fspath(path))
        return real_lexists(path)

    monkeypatch.setattr(os.path, "lexists", spy)

    layer = _layer(project)
    (cell,) = [cell for cell in layer.coverage if cell.source == "../secret.md"]
    assert (cell.harness, cell.status) == ("copilot", "unreadable")
    assert cell.reason == f"recorded path outside or not confined to {project}"
    assert set(_by_name(layer)) == {("skill", "demo"), ("agent", "rev")}
    assert outside not in touched


def test_unreadable_lock_reports_coverage_and_lists_nothing(tmp_path: Path) -> None:
    (tmp_path / "apm.lock.yaml").write_text("lockfile_version: [\n", encoding="utf-8")

    layer = _layer(tmp_path)
    assert layer.lock == "unreadable"
    assert layer.items == ()
    assert layer.coverage[0].status == "unreadable"


def test_no_lock_is_absent(tmp_path: Path) -> None:
    layer = _layer(tmp_path)
    assert (layer.lock, layer.items, layer.coverage[0].status) == ("absent", (), "absent")


def test_each_unique_physical_file_is_hashed_once(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.deps import file_provenance

    calls: list[Path] = []
    real = file_provenance.compute_file_hash

    def counting(path: Path) -> str:
        calls.append(path)
        return real(path)

    monkeypatch.setattr(file_provenance, "compute_file_hash", counting)
    lock = project / "apm.lock.yaml"
    digest = compute_file_hash(project / AGENT)
    lock.write_text(
        lock.read_text(encoding="utf-8") + _row("codex", AGENT, digest, owner="."),
        encoding="utf-8",
    )
    _layer(project)

    # SKILL.md is recorded for two targets and the agent for two owners; each is hashed once.
    assert sorted(calls) == sorted(
        [project / f"{SKILL}/SKILL.md", project / f"{SKILL}/assets/guide.md", project / AGENT]
    )


def test_mcp_rows_become_claims_not_file_items(project: Path) -> None:
    lock = project / "apm.lock.yaml"
    lock.write_text(
        lock.read_text(encoding="utf-8")
        + "- kind: uri\n  target: mcp\n  value: github\n  runtime: claude\n  scope: project\n"
        + f"  owners: [{PKG}]\n  active_owner: {PKG}\n  content_hash: sha256:{'b' * 64}\n",
        encoding="utf-8",
    )

    layer = _layer(project)

    assert [(claim.name, claim.runtime, claim.source.package) for claim in layer.mcp] == [
        ("github", "claude", PKG)
    ]
    assert set(_by_name(layer)) == {("skill", "demo"), ("agent", "rev")}


def test_user_scope_items_name_the_user_manifest(project: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    user_lock = (project / "apm.lock.yaml").read_text(encoding="utf-8")
    (apm_home / "apm.lock.yaml").write_text(
        user_lock.replace("scope: project", "scope: user"), encoding="utf-8"
    )

    layer = read_layer(ScopeContext(scope="user", deploy_root=home, lock_dir=apm_home))

    skill = _by_name(layer)[("skill", "demo")]
    assert (skill.source.layer, skill.source.declared_in) == ("apm-user", "~/.apm/apm.yml")
    assert _by_name(_layer(project))[("skill", "demo")].source.declared_in == "apm.yml"


def test_instruction_deployments_with_different_suffixes_are_one_item() -> None:
    from apm_cli.lens.apm_layers import _classify_path, _layout

    layout = _layout(False)
    names = {
        _classify_path(parts, layout[target][0])[:2]
        for target, parts in [
            ("copilot", (".github", "instructions", "python-style.instructions.md")),
            ("grok-build", (".grok", "rules", "python-style.instructions.md")),
            ("cursor", (".cursor", "rules", "python-style.mdc")),
        ]
    }

    assert names == {("instruction", "python-style")}


def test_every_emitted_kind_is_a_contract_kind(project: Path) -> None:
    from apm_cli.lens.model import KINDS

    lock = project / "apm.lock.yaml"
    lock.write_text(
        lock.read_text(encoding="utf-8") + _row("copilot", "NOTES.md", None),
        encoding="utf-8",
    )

    layer = _layer(project)

    assert {item.kind for item in layer.items} <= set(KINDS)
    (cell,) = [cell for cell in layer.coverage if cell.source == "NOTES.md"]
    assert (cell.status, cell.reason) == (
        "unsupported",
        "recorded path matches no copilot primitive layout",
    )


def test_user_rows_under_a_root_variable_keep_their_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    claude_root = home / "custom-claude"
    digest = _write(home, "custom-claude/skills/demo/SKILL.md", "skill\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_root))
    apm_home = home / ".apm"
    apm_home.mkdir()
    _lock(
        apm_home,
        [
            _row("claude", "custom-claude/skills/demo", None).replace("project\n", "user\n"),
            _row("claude", "custom-claude/skills/demo/SKILL.md", digest).replace(
                "project\n", "user\n"
            ),
        ],
    )

    layer = read_layer(ScopeContext(scope="user", deploy_root=home, lock_dir=apm_home))

    skill = _by_name(layer)[("skill", "demo")]
    assert skill.state == "ok"
    assert [location.path for location in skill.locations] == [str(claude_root / "skills" / "demo")]


def test_user_rows_under_a_root_variable_outside_home_keep_their_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    claude_root = tmp_path / "elsewhere" / "claude"
    digest = _write(claude_root, "skills/demo/SKILL.md", "skill\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_root))
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("APM_HOME", str(apm_home))
    monkeypatch.setenv("HOME", str(home))
    rows = [
        _row("claude", "skills/demo", None),
        _row("claude", "skills/demo/SKILL.md", digest),
        _row("claude", "skills/../../escape.md", None),
    ]
    _lock(
        apm_home,
        [
            row.replace("project-relative", "target-relative").replace("project\n", "user\n")
            for row in rows
        ],
    )

    layer = read_layer(ScopeContext(scope="user", deploy_root=home, lock_dir=apm_home))

    skill = _by_name(layer)[("skill", "demo")]
    assert skill.state == "ok"
    assert skill.locations[0].path.endswith(os.path.join("claude", "skills", "demo"))
    assert [cell.status for cell in layer.coverage if "escape" in cell.source] == ["unreadable"]


@pytest.mark.parametrize("value", ["skills/x/../demo/SKILL.md", "skills\\x\\..\\demo\\SKILL.md"])
def test_a_dotdot_value_is_refused_even_when_it_normalizes_inside_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    home = tmp_path / "home"
    claude_root = tmp_path / "elsewhere" / "claude"
    digest = _write(claude_root, "skills/demo/SKILL.md", "skill\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_root))
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("APM_HOME", str(apm_home))
    monkeypatch.setenv("HOME", str(home))
    row = _row("claude", "VALUE", digest).replace("project-relative", "target-relative")
    _lock(apm_home, [row.replace("project\n", "user\n").replace("VALUE", f"'{value}'")])
    touched: list[str] = []
    real_lexists = os.path.lexists

    def spy(path):
        touched.append(os.fspath(path))
        return real_lexists(path)

    monkeypatch.setattr(os.path, "lexists", spy)

    layer = read_layer(ScopeContext(scope="user", deploy_root=home, lock_dir=apm_home))

    assert layer.items == ()
    (cell,) = [cell for cell in layer.coverage if cell.status != "read"]
    assert cell.status == "unreadable"
    assert cell.reason.startswith("recorded path outside or not confined to ")
    assert not any(".." in path for path in touched)


def test_a_folder_recorded_without_member_files_is_unverifiable_not_modified(
    tmp_path: Path,
) -> None:
    root = tmp_path / "proj"
    _write(root, f"{SKILL}/SKILL.md", "skill\n")
    _lock(root, [_row("claude", SKILL, None)])

    skill = _by_name(_layer(root))[("skill", "demo")]

    assert skill.state == "unverifiable"
    assert skill.locations[0].evidence.reason == "no recorded member files to compare"


@pytest.mark.parametrize(
    ("planted", "expected"),
    [
        ("tools/__pycache__/run.cpython-312.pyc", "ok"),
        ("tools/__pycache__/run.cpython-312.opt-1.pyo", "ok"),
        ("tools/run.pyc", "modified"),
        ("tools/__pycache__/gone.cpython-312.pyc", "modified"),
        ("tools/__pycache__/run.cpython-312.txt", "modified"),
        ("tools/deep/__pycache__/run.cpython-312.pyc", "modified"),
    ],
)
def test_bytecode_caches_beside_a_recorded_source_are_not_edits(
    tmp_path: Path, planted: str, expected: str
) -> None:
    root = tmp_path / "proj"
    skill_md = _write(root, f"{SKILL}/SKILL.md", "skill\n")
    source = _write(root, f"{SKILL}/tools/run.py", "print(1)\n")
    _lock(
        root,
        [
            _row("copilot", SKILL, None),
            _row("copilot", f"{SKILL}/SKILL.md", skill_md),
            _row("copilot", f"{SKILL}/tools/run.py", source),
        ],
    )
    _write(root, f"{SKILL}/{planted}", "bytecode\n")

    assert _by_name(_layer(root))[("skill", "demo")].state == expected
