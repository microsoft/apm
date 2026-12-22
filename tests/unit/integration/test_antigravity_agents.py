"""Antigravity custom agent deployment (#2990): .agents/agents/<name>.md.

Antigravity CLI 1.6.2 loads custom agents from ``.agents/agents/`` and
``~/.gemini/config/agents/`` (https://antigravity.google/docs/subagents). APM
renders ``name``, ``description``, ``tools`` and ``model`` and skips an agent
whose tools, model or restrictions Antigravity cannot keep.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml

from apm_cli.integration.agent_integrator import AgentIntegrator
from apm_cli.integration.antigravity_agent_rules import ANTIGRAVITY_AGENT_TOOLS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import (
    APMPackage,
    GitReferenceType,
    PackageInfo,
    ResolvedReference,
)
from apm_cli.utils.diagnostics import CATEGORY_WARNING, DiagnosticCollector
from tests.utils.deployment_evidence import prove_overwrites, receipted_evidence

pytestmark = [pytest.mark.component, pytest.mark.promise("req-tg-009")]

_AGENTS = Path(".agents") / "agents"


def _package_info(package_dir: Path, name: str = "test-pkg") -> PackageInfo:
    return PackageInfo(
        package=APMPackage(
            name=name,
            version="1.0.0",
            package_path=package_dir,
            source=f"github.com/test/{name}",
        ),
        install_path=package_dir,
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        ),
        installed_at=datetime.now().isoformat(),
    )


def _write_agent(project: Path, filename: str, content: str) -> Path:
    agents = project / "pkg" / ".apm" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    source = agents / filename
    source.write_text(content, encoding="utf-8")
    return source


def _integrate(project: Path, **kwargs):
    diagnostics = kwargs.pop("diagnostics", DiagnosticCollector())
    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["antigravity"],
        _package_info(project / "pkg"),
        project,
        diagnostics=diagnostics,
        **kwargs,
    )
    return result, diagnostics


def _frontmatter(text: str) -> dict:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, text
    return yaml.safe_load(match.group(1))


def _warnings(diagnostics: DiagnosticCollector) -> list[str]:
    return [d.message for d in diagnostics.by_category().get(CATEGORY_WARNING, [])]


def _messages(diagnostics: DiagnosticCollector) -> list[str]:
    return [d.message for ds in diagnostics.by_category().values() for d in ds]


def test_antigravity_agent_renders_only_written_keys(tmp_path: Path) -> None:
    _write_agent(
        tmp_path,
        "reviewer.agent.md",
        "---\n"
        "name: reviewer\n"
        "description: Reviews diffs\n"
        "tools:\n- read_file\n- run_command\n- send_message\n"
        "model: pro\n"
        "color: blue\n"
        "argument-hint: '[path]'\n"
        "---\n\n# System Prompt\n\nReview the diff.\n",
    )

    result, diagnostics = _integrate(tmp_path)

    deployed = tmp_path / _AGENTS / "reviewer.md"
    assert result.files_integrated == 1
    assert result.target_paths == [deployed]
    text = deployed.read_text(encoding="utf-8")
    assert _frontmatter(text) == {
        "name": "reviewer",
        "description": "Reviews diffs",
        "tools": ["read_file", "run_command", "send_message"],
        "model": "pro",
    }
    assert text.endswith("# System Prompt\n\nReview the diff.\n")
    [dropped] = _messages(diagnostics)
    assert "'color', 'argument-hint' were dropped" in dropped
    assert dropped.startswith("Antigravity agent reviewer.agent.md")


def test_antigravity_agent_name_defaults_to_stem_and_tools_stay_omitted(tmp_path: Path) -> None:
    # An omitted 'tools' gets Antigravity's default tool set; APM never
    # synthesizes a list (#2990 scope).
    _write_agent(tmp_path, "build-worker.md", "---\ndescription: Runs the build\n---\nBuild.\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    deployed = tmp_path / _AGENTS / "build-worker.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8")) == {
        "name": "build-worker",
        "description": "Runs the build",
    }
    assert _messages(diagnostics) == []


def test_antigravity_agent_empty_tools_list_is_kept(tmp_path: Path) -> None:
    _write_agent(tmp_path, "x.agent.md", "---\ndescription: No tools\ntools: []\n---\nBody\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert _frontmatter((tmp_path / _AGENTS / "x.md").read_text())["tools"] == []


def test_antigravity_agent_string_values_are_written_quoted(tmp_path: Path) -> None:
    _write_agent(tmp_path, "1e3.agent.md", "---\ndescription: '0o17'\nmodel: flash\n---\nB\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    text = (tmp_path / _AGENTS / "1e3.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: '1e3'\ndescription: '0o17'\nmodel: 'flash'\n---\n")


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        ("a.agent.md", "Body only, no frontmatter.\n", "'description' is required"),
        ("a.agent.md", "---\nname: a\n---\nBody\n", "'description' is required"),
        ("a.agent.md", "---\ndescription: '  '\n---\nBody\n", "'description' is required"),
        ("a.agent.md", "---\nname: Code Reviewer\ndescription: d\n---\nB\n", "lowercase slug"),
        ("a.agent.md", "---\nname: 'a:b'\ndescription: d\n---\nB\n", "lowercase slug"),
        ("Reviewer.agent.md", "---\ndescription: d\n---\nB\n", "lowercase slug"),
        ("code-review.agent.md", "---\nname: reviewer\ndescription: d\n---\nB\n", "rename"),
        ("a.agent.md", "---\ndescription: d\ntools: [Read, Grep]\n---\nB\n", "'Grep', 'Read'"),
        ("a.agent.md", "---\ndescription: d\ntools: [view_file]\n---\nB\n", "'view_file'"),
        ("a.agent.md", "---\ndescription: d\ntools: [list_dir]\n---\nB\n", "'list_dir'"),
        ("a.agent.md", "---\ndescription: d\ntools: [mcp_github_x]\n---\nB\n", "'mcp_github_x'"),
        ("a.agent.md", "---\ndescription: d\ntools: [3]\n---\nB\n", "'3'"),
        ("a.agent.md", "---\ndescription: d\ntools: read_file\n---\nB\n", "must be a list"),
        ("a.agent.md", "---\ndescription: d\nmodel: claude-sonnet-4-5\n---\nB\n", "'model'"),
        ("a.agent.md", "---\ndescription: d\nmodel: gemini-3-pro\n---\nB\n", "'model'"),
        ("a.agent.md", "---\ndescription: d\nmodel: Flash\n---\nB\n", "'model'"),
        ("a.agent.md", "---\ndescription: d\nmainAgent: false\n---\nB\n", "mainAgent: false"),
        ("a.agent.md", "---\ndescription: d\nsubagent: false\n---\nB\n", "subagent: false"),
        (
            "a.agent.md",
            "---\ndescription: d\ncommandExecutionPolicy: eager\n---\nB\n",
            "commandExecutionPolicy: 'eager'",
        ),
        (
            "a.agent.md",
            "---\ndescription: d\nexcludeDefaultComponents: true\n---\nB\n",
            "excludeDefaultComponents: true",
        ),
        ("a.agent.md", "---\ndescription: d\nskills: [skills/x]\n---\nB\n", "skills: ['skills/x']"),
        ("a.agent.md", "---\ndescription: d\nrules: [r.md]\n---\nB\n", "rules: ['r.md']"),
        ("a.agent.md", "---\ndescription: d\nplugins: [p]\n---\nB\n", "plugins: ['p']"),
        ("a.agent.md", "---\ndescription: d\nagents: [x]\n---\nB\n", "agents: ['x']"),
        ("a.agent.md", "---\ndescription: d\nmcpServers: []\n---\nB\n", "'mcpServers'"),
        ("a.agent.md", "---\ndescription: d\nmcp_servers: {}\n---\nB\n", "'mcp_servers'"),
        ("a.agent.md", "---\ndescription: d\nkind: remote\n---\nB\n", "kind: 'remote'"),
        (
            "a.agent.md",
            "---\ndescription: d\nkind: remote\nagent_card_url: https://example.com/card\n---\nB\n",
            "'agent_card_url', \"kind: 'remote'\"",
        ),
        ("a.agent.md", "---\ndescription: d\nauth: {type: oauth}\n---\nB\n", "'auth'"),
        ("a.agent.md", "---\ndescription: d\nhooks: []\n---\nB\n", "'hooks'"),
        ("a.agent.md", "---\ndescription: d\ndisallowedTools: [x]\n---\nB\n", "'disallowedTools'"),
        ("a.agent.md", "---\ndescription: d\npermissionMode: plan\n---\nB\n", "'permissionMode'"),
        ("a.agent.md", "---\ndescription: d\nreadonly: true\n---\nB\n", "readonly: true"),
        ("a.agent.md", "---\ndescription: d\ninfer: false\n---\nB\n", "infer: false"),
        ("a.agent.md", "---\ndescription: [unclosed\n---\nB\n", "not valid YAML"),
        ("a.agent.md", "---\n- a\n- b\n---\nB\n", "'description' is required"),
    ],
)
def test_antigravity_agent_rejected_with_warning_and_nothing_written(
    tmp_path: Path, filename: str, content: str, expected: str
) -> None:
    _write_agent(tmp_path, filename, content)

    result, diagnostics = _integrate(tmp_path)

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert result.target_paths == []
    # Fail closed before any mutation: the agents directory is not created.
    assert not (tmp_path / _AGENTS).exists()
    [message] = _warnings(diagnostics)
    assert expected in message
    assert "agent will not be deployed" in message
    refs = [urlparse(url) for url in re.findall(r"https?://[^\s'\"]+", message)]
    assert ("https", "antigravity.google", "/docs/subagents") in [
        (ref.scheme, ref.hostname, ref.path) for ref in refs
    ]


def test_antigravity_tool_rejection_names_every_documented_tool(tmp_path: Path) -> None:
    _write_agent(tmp_path, "a.agent.md", "---\ndescription: d\ntools: [Read]\n---\nB\n")

    _, diagnostics = _integrate(tmp_path)

    [message] = _warnings(diagnostics)
    assert all(tool in message for tool in ANTIGRAVITY_AGENT_TOOLS)
    assert not (tmp_path / _AGENTS / "a.md").exists()


@pytest.mark.parametrize(
    "line",
    [
        "mainAgent: true",
        "subagent: true",
        "commandExecutionPolicy: sandbox",
        "excludeDefaultComponents: false",
        "skills: []",
        "readonly: false",
        "infer: true",
        "kind: local",
    ],
)
def test_antigravity_default_values_deploy_with_dropped_warning(tmp_path: Path, line: str) -> None:
    _write_agent(tmp_path, "f.agent.md", f"---\ndescription: d\n{line}\n---\nB\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    deployed = tmp_path / _AGENTS / "f.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8")) == {"name": "f", "description": "d"}
    key = line.split(":")[0]
    assert any(f"'{key}' was dropped" in m for m in _messages(diagnostics))


@pytest.mark.parametrize("model", ["inherit", "flash", "pro"])
def test_antigravity_documented_model_tiers_deploy(tmp_path: Path, model: str) -> None:
    _write_agent(tmp_path, "m.agent.md", f"---\ndescription: d\nmodel: {model}\n---\nB\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert _frontmatter((tmp_path / _AGENTS / "m.md").read_text())["model"] == model


@pytest.mark.parametrize("name", ["research", "browser", "image-generator", "self"])
def test_antigravity_builtin_agent_name_is_rejected(tmp_path: Path, name: str) -> None:
    _write_agent(tmp_path, f"{name}.agent.md", "---\ndescription: d\n---\nB\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 0
    assert not (tmp_path / _AGENTS).exists()
    [message] = _warnings(diagnostics)
    assert "built-in subagent" in message


@pytest.mark.parametrize("existing", ["z-custom.md", "z-custom/agent.md", "_draft.md"])
def test_antigravity_declared_name_of_unmanaged_agent_blocks_deploy(
    tmp_path: Path, existing: str
) -> None:
    # Antigravity loads <name>.md and <name>/agent.md, '_' files included, and
    # keeps one agent per name.
    _write_agent(tmp_path, "a-reviewer.agent.md", "---\ndescription: Pkg\n---\nPkg.\n")
    user_agent = tmp_path / _AGENTS / existing
    user_agent.parent.mkdir(parents=True)
    user_agent.write_text("---\nname: a-reviewer\ndescription: Mine\n---\nMine.\n", "utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert not (tmp_path / _AGENTS / "a-reviewer.md").exists()
    assert user_agent.read_text(encoding="utf-8").endswith("Mine.\n")
    [message] = _warnings(diagnostics)
    assert f"'a-reviewer' is already declared by {existing}" in message


def test_antigravity_declared_name_ignores_files_antigravity_does_not_load(
    tmp_path: Path,
) -> None:
    _write_agent(tmp_path, "a-reviewer.agent.md", "---\ndescription: Pkg\n---\nPkg.\n")
    agents = tmp_path / _AGENTS
    (agents / "deep" / "deeper").mkdir(parents=True)
    claim = "---\nname: a-reviewer\ndescription: Not loaded\n---\nX\n"
    (agents / "notes.txt").write_text(claim, encoding="utf-8")
    (agents / "deep" / "other.md").write_text(claim, encoding="utf-8")
    (agents / "deep" / "deeper" / "agent.md").write_text(claim, encoding="utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert result.files_integrated == 1
    assert (agents / "a-reviewer.md").is_file()
    assert _warnings(diagnostics) == []


def test_antigravity_declared_names_are_read_once_per_run(tmp_path: Path, monkeypatch) -> None:
    for stem in ("a", "b", "c"):
        _write_agent(tmp_path, f"{stem}.agent.md", f"---\ndescription: {stem}\n---\nB\n")
    agents = tmp_path / _AGENTS
    (agents / "u2").mkdir(parents=True)
    (agents / "u1.md").write_text("---\nname: u1\ndescription: u\n---\nU\n", "utf-8")
    (agents / "u2" / "agent.md").write_text("---\nname: u2\ndescription: u\n---\nU\n", "utf-8")
    reads: list[str] = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        if Path(path).name in ("u1.md", "agent.md"):
            reads.append(Path(path).name)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)

    result, _ = _integrate(tmp_path, managed_files=set())

    assert result.files_integrated == 3
    assert sorted(p.name for p in agents.iterdir()) == ["a.md", "b.md", "c.md", "u1.md", "u2"]
    assert sorted(reads) == ["agent.md", "u1.md"]


@pytest.mark.parametrize(
    ("target_name", "agents_rel"),
    [("antigravity", _AGENTS), ("gemini", Path(".gemini") / "agents")],
)
def test_declared_names_are_read_once_per_install_across_packages(
    tmp_path: Path, monkeypatch, target_name: str, agents_rel: Path
) -> None:
    """One integrator serves every package of an install, so the folder's
    declared names are read once, and a later package still sees a conflict."""
    agents = tmp_path / agents_rel
    agents.mkdir(parents=True)
    (agents / "mine.md").write_text("---\nname: dup\ndescription: u\n---\nU\n", "utf-8")
    packages = []
    for pkg, stem in (("pkg-a", "a"), ("pkg-b", "dup")):
        source = tmp_path / pkg / ".apm" / "agents"
        source.mkdir(parents=True)
        (source / f"{stem}.agent.md").write_text(f"---\ndescription: {stem}\n---\nB\n", "utf-8")
        packages.append(_package_info(tmp_path / pkg, name=pkg))
    reads: list[str] = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        if Path(path).name == "mine.md":
            reads.append(Path(path).name)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)
    integrator = AgentIntegrator()
    diagnostics = DiagnosticCollector()

    results = [
        integrator.integrate_agents_for_target(
            KNOWN_TARGETS[target_name], info, tmp_path, diagnostics=diagnostics
        )
        for info in packages
    ]

    assert [(r.files_integrated, r.files_skipped) for r in results] == [(1, 0), (0, 1)]
    assert sorted(p.name for p in agents.iterdir()) == ["a.md", "mine.md"]
    assert reads == ["mine.md"]
    [warning] = _warnings(diagnostics)
    assert "mine.md" in warning


def test_antigravity_invalid_agent_does_not_block_siblings(tmp_path: Path) -> None:
    _write_agent(tmp_path, "good.agent.md", "---\ndescription: Good\n---\nGood.\n")
    _write_agent(tmp_path, "bad.agent.md", "---\ndescription: Bad\ntools: [Bash]\n---\nBad.\n")

    result, diagnostics = _integrate(tmp_path)

    assert (result.files_integrated, result.files_skipped) == (1, 1)
    assert (tmp_path / _AGENTS / "good.md").exists()
    assert not (tmp_path / _AGENTS / "bad.md").exists()
    assert len(_warnings(diagnostics)) == 1


def test_antigravity_preflight_runs_before_adopt(tmp_path: Path) -> None:
    """A pre-seeded target byte-identical to an invalid source is not adopted."""
    bad = "---\ndescription: Bad\ntools: [Read]\n---\nBad.\n"
    _write_agent(tmp_path, "agent.agent.md", bad)
    preset = tmp_path / _AGENTS / "agent.md"
    preset.parent.mkdir(parents=True)
    preset.write_text(bad, encoding="utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files={".agents/agents/agent.md"})

    assert (result.files_adopted, result.files_integrated) == (0, 0)
    assert result.target_paths == []
    assert "'Read'" in _warnings(diagnostics)[0]
    assert preset.read_text(encoding="utf-8") == bad


def test_antigravity_reinstall_adopts_and_update_rewrites(tmp_path: Path, monkeypatch) -> None:
    prove_overwrites(monkeypatch)
    source = _write_agent(tmp_path, "w.agent.md", "---\ndescription: v1\n---\nOne.\n")
    first, _ = _integrate(tmp_path)
    deployed = first.target_paths[0]
    managed = {".agents/agents/w.md"}

    again, _ = _integrate(tmp_path, managed_files=managed)
    assert (again.files_integrated, again.files_adopted) == (0, 1)
    assert again.target_paths == [deployed]

    source.write_text("---\ndescription: v2\n---\nTwo.\n", encoding="utf-8")
    updated, _ = _integrate(tmp_path, managed_files=managed)
    assert updated.files_integrated == 1
    assert _frontmatter(deployed.read_text())["description"] == "v2"
    assert deployed.read_text().endswith("Two.\n")


def test_antigravity_user_authored_file_is_not_overwritten(tmp_path: Path) -> None:
    _write_agent(tmp_path, "mine.agent.md", "---\ndescription: From package\n---\nPkg.\n")
    user_file = tmp_path / _AGENTS / "mine.md"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("---\nname: mine\ndescription: Mine\n---\nUser.\n", encoding="utf-8")

    result, _ = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert user_file.read_text(encoding="utf-8").endswith("User.\n")


def test_antigravity_sync_removes_managed_agent(tmp_path: Path) -> None:
    managed = tmp_path / _AGENTS / "old.md"
    managed.parent.mkdir(parents=True)
    managed.write_text("---\nname: old\ndescription: Old\n---\nOld.\n", encoding="utf-8")
    unmanaged = managed.parent / "keep.md"
    unmanaged.write_text("---\nname: keep\ndescription: Keep\n---\nKeep.\n", encoding="utf-8")

    result = AgentIntegrator().sync_for_target(
        KNOWN_TARGETS["antigravity"],
        APMPackage(name="test-pkg", version="1.0.0", package_path=tmp_path),
        tmp_path,
        managed_files={".agents/agents/old.md"},
        evidence=receipted_evidence(tmp_path),
    )

    assert result["files_removed"] == 1
    assert not managed.exists()
    assert unmanaged.exists()


def test_antigravity_agent_body_links_resolve_from_deployed_location(tmp_path: Path) -> None:
    package_dir = tmp_path / "apm_modules" / "owner" / "pkg"
    agents = package_dir / ".apm" / "agents"
    agents.mkdir(parents=True)
    skill = package_dir / ".apm" / "skills" / "guide" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: guide\ndescription: Guide\n---\nGuide.\n", encoding="utf-8")
    (agents / "reviewer.agent.md").write_text(
        "---\ndescription: Review\n---\nUse the [guide](../skills/guide/SKILL.md#usage).\n",
        encoding="utf-8",
    )

    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["antigravity"], _package_info(package_dir), tmp_path
    )

    deployed = tmp_path / _AGENTS / "reviewer.md"
    assert result.links_resolved == 1
    link = re.search(r"\]\(([^)]+)\)", deployed.read_text()).group(1)
    path, _, fragment = link.partition("#")
    assert fragment == "usage"
    assert (deployed.parent / path).resolve() == skill.resolve()


def test_antigravity_agent_user_invocable_false_warns_lossy(tmp_path: Path) -> None:
    _write_agent(
        tmp_path, "i.agent.md", "---\ndescription: Internal\nuser-invocable: false\n---\nB\n"
    )

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert any("Antigravity agent i.agent.md" in m for m in _messages(diagnostics))
    deployed = tmp_path / _AGENTS / "i.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8")) == {
        "name": "i",
        "description": "Internal",
    }


def test_antigravity_user_scope_deploys_under_gemini_config(tmp_path: Path) -> None:
    _write_agent(tmp_path, "w.agent.md", "---\ndescription: Worker\n---\nWork.\n")
    user = KNOWN_TARGETS["antigravity"].for_scope(user_scope=True)
    config = tmp_path / ".gemini" / "config"
    config.mkdir(parents=True)
    (config / "mcp_config.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")

    result = AgentIntegrator().integrate_agents_for_target(
        user, _package_info(tmp_path / "pkg"), tmp_path, diagnostics=DiagnosticCollector()
    )

    deployed = config / "agents" / "w.md"
    assert result.target_paths == [deployed]
    assert _frontmatter(deployed.read_text(encoding="utf-8")) == {
        "name": "w",
        "description": "Worker",
    }
    # Existing Antigravity user state is left as it was.
    assert (config / "mcp_config.json").read_text(encoding="utf-8") == '{"mcpServers": {}}\n'
    assert sorted(p.name for p in config.iterdir()) == ["agents", "mcp_config.json"]
