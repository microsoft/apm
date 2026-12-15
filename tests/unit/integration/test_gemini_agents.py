"""Gemini CLI agent deployment (#2990): .gemini/agents/<name>.md.

Gemini CLI v0.70.0 loads local subagents from ``.gemini/agents/*.md`` and
``~/.gemini/agents/*.md`` with a strict frontmatter schema, so APM renders
an allowlisted frontmatter and skips agents Gemini would reject or that it
cannot carry without changing their access.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.agent_integrator import AgentIntegrator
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

# Keys accepted by the Gemini CLI v0.70.0 local-agent schema.
_GEMINI_SCHEMA_KEYS = {
    "kind",
    "name",
    "description",
    "display_name",
    "tools",
    "mcp_servers",
    "model",
    "temperature",
    "max_turns",
    "timeout_mins",
}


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
    (project / ".gemini").mkdir(exist_ok=True)
    diagnostics = kwargs.pop("diagnostics", DiagnosticCollector())
    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["gemini"],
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


def test_gemini_agent_renders_only_schema_keys(tmp_path: Path) -> None:
    _write_agent(
        tmp_path,
        "reviewer.agent.md",
        "---\n"
        "name: reviewer\n"
        "description: Reviews diffs\n"
        "display_name: Reviewer\n"
        "tools:\n- read_file\n- grep_search\n- mcp_github_*\n"
        "model: gemini-3-flash-preview\n"
        "temperature: 0.2\n"
        "max_turns: 10\n"
        "timeout_mins: 5\n"
        "color: blue\n"
        "argument-hint: '[path]'\n"
        "handoffs: []\n"
        "---\n\n# Reviewer\n\nReview the diff.\n",
    )

    result, diagnostics = _integrate(tmp_path)

    deployed = tmp_path / ".gemini" / "agents" / "reviewer.md"
    assert result.files_integrated == 1
    assert result.target_paths == [deployed]
    text = deployed.read_text(encoding="utf-8")
    fm = _frontmatter(text)
    assert fm == {
        "name": "reviewer",
        "description": "Reviews diffs",
        "tools": ["read_file", "grep_search", "mcp_github_*"],
        "model": "gemini-3-flash-preview",
        "display_name": "Reviewer",
        "temperature": 0.2,
        "max_turns": 10,
        "timeout_mins": 5,
    }
    assert set(fm) <= _GEMINI_SCHEMA_KEYS
    assert text.endswith("# Reviewer\n\nReview the diff.\n")
    # Every dropped key is named, so none disappears silently.
    [dropped] = [d.message for ds in diagnostics.by_category().values() for d in ds]
    assert "'color', 'argument-hint', 'handoffs' were dropped" in dropped
    assert dropped.startswith("Gemini agent reviewer.agent.md")


def test_gemini_agent_name_defaults_to_file_stem_and_tools_stay_omitted(tmp_path: Path) -> None:
    _write_agent(tmp_path, "build-worker.md", "---\ndescription: Runs the build\n---\nBuild.\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    fm = _frontmatter((tmp_path / ".gemini" / "agents" / "build-worker.md").read_text())
    # No synthesized tools list: an omitted 'tools' inherits the session's tools.
    assert fm == {"name": "build-worker", "description": "Runs the build"}


def test_gemini_agent_with_utf8_bom_deploys_without_bom(tmp_path: Path) -> None:
    # Gemini's frontmatter regex accepts a leading BOM (skillLoader.ts FRONTMATTER_REGEX).
    agents = tmp_path / "pkg" / ".apm" / "agents"
    agents.mkdir(parents=True)
    (agents / "bom.agent.md").write_bytes(b"\xef\xbb\xbf---\ndescription: With BOM\n---\nBody\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    text = (tmp_path / ".gemini" / "agents" / "bom.md").read_text(encoding="utf-8")
    assert _frontmatter(text) == {"name": "bom", "description": "With BOM"}
    assert diagnostics.by_category() == {}


def test_gemini_agent_numeric_looking_strings_are_written_quoted(tmp_path: Path) -> None:
    # PyYAML reads plain 1e3 and 0o17 as strings and writes them unquoted, but
    # Gemini's js-yaml (YAML 1.2) reads them as numbers and rejects the agent
    # ("Expected string, received number"). Every string value is quoted.
    _write_agent(
        tmp_path,
        "1e3.agent.md",
        "---\n"
        "description: '0o17'\n"
        "display_name: 1e-3\n"
        "tools:\n- read_file\n"
        "model: inherit\n"
        "max_turns: 10\n"
        "---\nBody\n",
    )

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert diagnostics.by_category() == {}
    text = (tmp_path / ".gemini" / "agents" / "1e3.md").read_text(encoding="utf-8")
    assert _frontmatter(text) == {
        "name": "1e3",
        "description": "0o17",
        "tools": ["read_file"],
        "model": "inherit",
        "display_name": "1e-3",
        "max_turns": 10,
    }
    header = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL).group(1)
    root = yaml.compose(header)
    for key, value in root.value:
        assert key.style is None, key.value
        scalars = value.value if isinstance(value, yaml.SequenceNode) else [value]
        for scalar in scalars:
            quoted = scalar.tag == "tag:yaml.org,2002:str"
            assert (scalar.style == "'") is quoted, (key.value, scalar.value)


def test_gemini_agent_infinite_temperature_is_kept(tmp_path: Path) -> None:
    # Gemini's z.number() accepts Infinity and rejects only NaN.
    _write_agent(tmp_path, "t.agent.md", "---\ndescription: d\ntemperature: .inf\n---\nB\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    deployed = tmp_path / ".gemini" / "agents" / "t.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8"))["temperature"] == float("inf")


def test_gemini_agent_empty_tools_list_is_kept(tmp_path: Path) -> None:
    _write_agent(tmp_path, "x.agent.md", "---\ndescription: No tools\ntools: []\n---\nBody\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert _frontmatter((tmp_path / ".gemini" / "agents" / "x.md").read_text())["tools"] == []


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        ("a.agent.md", "Body only, no frontmatter.\n", "'description' is required"),
        ("a.agent.md", "---\nname: a\n---\nBody\n", "'description' is required"),
        ("a.agent.md", "---\ndescription: '  '\n---\nBody\n", "'description' is required"),
        ("a.agent.md", "---\nname: Code Reviewer\ndescription: d\n---\nB\n", "lowercase slug"),
        ("Reviewer.agent.md", "---\ndescription: d\n---\nB\n", "lowercase slug"),
        ("code-review.agent.md", "---\nname: reviewer\ndescription: d\n---\nB\n", "rename"),
        ("a.agent.md", "---\ndescription: d\ntools: [Read, Grep]\n---\nB\n", "'Grep', 'Read'"),
        ("a.agent.md", "---\ndescription: d\ntools: [codebase]\n---\nB\n", "'codebase'"),
        ("a.agent.md", "---\ndescription: d\ntools: read_file\n---\nB\n", "must be a list"),
        ("a.agent.md", "---\ndescription: d\ntools: [mcp__x]\n---\nB\n", "'mcp__x'"),
        ("a.agent.md", "---\ndescription: d\nmodel: claude-sonnet-4-5\n---\nB\n", "'model'"),
        ("a.agent.md", "---\ndescription: d\nmodel: sonnet\n---\nB\n", "'model'"),
        ("a.agent.md", "---\ndescription: d\nmcp_servers: {}\n---\nB\n", "'mcp_servers'"),
        ("a.agent.md", "---\ndescription: d\nmcpServers: {}\n---\nB\n", "'mcpServers'"),
        ("a.agent.md", "---\ndescription: d\nmcp-servers: {}\n---\nB\n", "'mcp-servers'"),
        ("a.agent.md", "---\ndescription: d\ndisallowedTools: [x]\n---\nB\n", "'disallowedTools'"),
        ("a.agent.md", "---\ndescription: d\npermissionMode: plan\n---\nB\n", "'permissionMode'"),
        ("a.agent.md", "---\ndescription: d\nkind: remote\n---\nB\n", "only local agents"),
        # Restriction-bearing keys of other harnesses, with no tools list: the
        # agent would otherwise get every Gemini session tool.
        ("a.agent.md", "---\ndescription: d\nhooks: {}\n---\nB\n", "'hooks'"),
        ("a.agent.md", "---\ndescription: d\nisolation: worktree\n---\nB\n", "'isolation'"),
        ("a.agent.md", "---\ndescription: d\npermissions: []\n---\nB\n", "'permissions'"),
        ("a.agent.md", "---\ndescription: d\npermission: {}\n---\nB\n", "'permission'"),
        ("a.agent.md", "---\ndescription: d\nreadonly: true\n---\nB\n", "readonly: true"),
        (
            "a.agent.md",
            "---\ndescription: d\ndisable-model-invocation: true\n---\nB\n",
            "disable-model-invocation: true",
        ),
        ("a.agent.md", "---\ndescription: d\ninfer: false\n---\nB\n", "infer: false"),
        ("a.agent.md", "---\ndescription: d\ndisabled: true\n---\nB\n", "disabled: true"),
        ("a.agent.md", "---\ndescription: d\ndisable: true\n---\nB\n", "disable: true"),
        ("a.agent.md", "---\ndescription: d\ntemperature: hot\n---\nB\n", "'temperature'"),
        ("a.agent.md", "---\ndescription: d\ntemperature: .nan\n---\nB\n", "'temperature'"),
        ("a.agent.md", "---\ndescription: d\nmax_turns: 0\n---\nB\n", "'max_turns'"),
        ("a.agent.md", "---\ndescription: d\nmax_turns: 10.5\n---\nB\n", "'max_turns'"),
        ("a.agent.md", "---\ndescription: d\nmax_turns: 0.0\n---\nB\n", "'max_turns'"),
        ("a.agent.md", "---\ndescription: d\nmax_turns: .inf\n---\nB\n", "'max_turns'"),
        ("a.agent.md", "---\ndescription: d\ntimeout_mins: true\n---\nB\n", "'timeout_mins'"),
        ("a.agent.md", "---\ndescription: d\ndisplay_name: 3\n---\nB\n", "'display_name'"),
        ("a.agent.md", "---\ndescription: [unclosed\n---\nB\n", "not valid YAML"),
        ("a.agent.md", "---\n- a\n- b\n---\nB\n", "'description' is required"),
        ("_hidden.agent.md", "---\ndescription: d\n---\nB\n", "starts with '_'"),
    ],
)
def test_gemini_agent_rejected_with_warning_and_nothing_written(
    tmp_path: Path, filename: str, content: str, expected: str
) -> None:
    _write_agent(tmp_path, filename, content)

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 0
    assert result.files_skipped == 1
    assert result.target_paths == []
    # Fail closed before any mutation: the agents directory is not created.
    assert not (tmp_path / ".gemini" / "agents").exists()
    [message] = _warnings(diagnostics)
    assert expected in message
    assert "agent will not be deployed" in message


def test_gemini_tool_rejection_names_the_full_approved_set(tmp_path: Path) -> None:
    from apm_cli.integration.agent_integrator import GEMINI_AGENT_BUILTIN_TOOLS

    _write_agent(tmp_path, "a.agent.md", "---\ndescription: d\ntools: [Read]\n---\nB\n")

    _, diagnostics = _integrate(tmp_path)

    [message] = _warnings(diagnostics)
    assert all(tool in message for tool in GEMINI_AGENT_BUILTIN_TOOLS)
    assert "mcp_<server>_<tool>" in message
    assert not (tmp_path / ".gemini" / "agents" / "a.md").exists()


@pytest.mark.parametrize(
    "flag",
    ["readonly: false", "disable-model-invocation: false", "infer: true", "disabled: false"],
)
def test_gemini_non_restricting_flag_values_deploy_with_dropped_warning(
    tmp_path: Path, flag: str
) -> None:
    _write_agent(tmp_path, "f.agent.md", f"---\ndescription: d\n{flag}\n---\nB\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    deployed = tmp_path / ".gemini" / "agents" / "f.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8")) == {"name": "f", "description": "d"}
    key = flag.split(":")[0]
    messages = [d.message for ds in diagnostics.by_category().values() for d in ds]
    assert any(f"'{key}' was dropped" in m for m in messages)


def test_gemini_name_mismatch_cannot_shadow_a_user_agent(tmp_path: Path) -> None:
    # A package file code-review.md naming itself "reviewer" would shadow the
    # user's reviewer.md in Gemini while APM saw no file collision.
    _write_agent(
        tmp_path, "code-review.agent.md", "---\nname: reviewer\ndescription: Pkg\n---\nPkg.\n"
    )
    user_agent = tmp_path / ".gemini" / "agents" / "reviewer.md"
    user_agent.parent.mkdir(parents=True)
    user_agent.write_text("---\nname: reviewer\ndescription: Mine\n---\nMine.\n", encoding="utf-8")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 0
    assert not (tmp_path / ".gemini" / "agents" / "code-review.md").exists()
    assert user_agent.read_text(encoding="utf-8").endswith("Mine.\n")
    [message] = _warnings(diagnostics)
    assert "rename the source to reviewer.agent.md" in message


@pytest.mark.parametrize(
    "name", ["codebase_investigator", "cli_help", "generalist", "browser_agent"]
)
def test_gemini_builtin_agent_name_is_rejected(tmp_path: Path, name: str) -> None:
    # Gemini v0.70.0 registers built-ins first and ignores later duplicates,
    # so a restricted package agent with this name would run the built-in.
    _write_agent(tmp_path, f"{name}.agent.md", "---\ndescription: d\ntools: []\n---\nB\n")

    result, diagnostics = _integrate(tmp_path)

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert not (tmp_path / ".gemini" / "agents").exists()
    [message] = _warnings(diagnostics)
    assert f"'{name}' is a Gemini CLI built-in agent" in message
    assert "agent will not be deployed" in message


def test_gemini_declared_name_of_unmanaged_agent_blocks_deploy(tmp_path: Path) -> None:
    # Gemini keeps the first agent registered under a name, so a package
    # a-reviewer.md could hide the user's z-custom.md that declares that name.
    _write_agent(tmp_path, "a-reviewer.agent.md", "---\ndescription: Pkg\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    user_agent = agents / "z-custom.md"
    user_agent.write_text("---\nname: a-reviewer\ndescription: Mine\n---\nMine.\n", "utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert sorted(p.name for p in agents.iterdir()) == ["z-custom.md"]
    assert user_agent.read_text(encoding="utf-8").endswith("Mine.\n")
    [message] = _warnings(diagnostics)
    assert "'a-reviewer' is already declared by z-custom.md" in message


@pytest.mark.parametrize(
    ("stem", "user_text"),
    [
        # Gemini reads YAML 1.2, so an unquoted off is the string "off".
        ("off", "---\nname: off\ndescription: Mine\n---\nMine.\n"),
        # agentLoader.ts accepts a list of remote agents, each with its own name.
        (
            "a-reviewer",
            "---\n- kind: remote\n  name: a-reviewer\n"
            "  agent_card_url: https://example.com/card.json\n---\n",
        ),
        ("a-reviewer", "---\n<<: {name: a-reviewer}\ndescription: Mine\n---\nMine.\n"),
    ],
    ids=["yaml11-boolean-name", "remote-agent-list", "merge-key-name"],
)
def test_gemini_name_as_gemini_reads_it_blocks_deploy(
    tmp_path: Path, stem: str, user_text: str
) -> None:
    _write_agent(tmp_path, f"{stem}.agent.md", "---\ndescription: Pkg\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    user_agent = agents / "z-custom.md"
    user_agent.write_text(user_text, encoding="utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert sorted(p.name for p in agents.iterdir()) == ["z-custom.md"]
    assert user_agent.read_text(encoding="utf-8") == user_text
    [message] = _warnings(diagnostics)
    assert f"'{stem}' is already declared by z-custom.md" in message


def test_gemini_explicit_name_wins_over_a_merged_name(tmp_path: Path) -> None:
    for stem in ("a-reviewer", "x"):
        _write_agent(tmp_path, f"{stem}.agent.md", f"---\ndescription: {stem}\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    (agents / "z-custom.md").write_text(
        "---\n<<: {name: x}\nname: a-reviewer\ndescription: Mine\n---\nMine.\n", "utf-8"
    )

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (1, 1)
    assert sorted(p.name for p in agents.iterdir()) == ["x.md", "z-custom.md"]
    [message] = _warnings(diagnostics)
    assert "'a-reviewer' is already declared by z-custom.md" in message


def test_gemini_deep_merge_chain_neither_crashes_nor_hides_the_name(tmp_path: Path) -> None:
    # A flat list whose last mapping inherits its name through a long acyclic
    # alias chain: the walk must not recurse per link.
    for stem in ("deep-name", "other"):
        _write_agent(tmp_path, f"{stem}.agent.md", f"---\ndescription: {stem}\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    chain = ["- &m0 {kind: remote, name: deep-name}"]
    chain += [f"- &m{i} {{<<: *m{i - 1}}}" for i in range(1, 1500)]
    (agents / "z-custom.md").write_text("---\n" + "\n".join(chain) + "\n---\n", "utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (1, 1)
    assert sorted(p.name for p in agents.iterdir()) == ["other.md", "z-custom.md"]
    [message] = _warnings(diagnostics)
    assert "'deep-name' is already declared by z-custom.md" in message


def test_gemini_shared_merge_chain_is_resolved_once_per_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 300 mappings all merging the end of one 300-link chain: each mapping's
    # entries are read once, not once per mapping that reaches it.
    _write_agent(tmp_path, "deep-name.agent.md", "---\ndescription: d\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    lines = ["- &m0 {kind: remote, name: deep-name}"]
    lines += [f"- &m{i} {{<<: *m{i - 1}}}" for i in range(1, 300)]
    lines += ["- {<<: *m299}"] * 300
    (agents / "z-custom.md").write_text("---\n" + "\n".join(lines) + "\n---\n", "utf-8")
    reads: dict[int, int] = {}

    class CountingMappingNode(yaml.MappingNode):
        @property
        def value(self):
            reads[id(self)] = reads.get(id(self), 0) + 1
            return self.__dict__["value"]

        @value.setter
        def value(self, new):
            self.__dict__["value"] = new

    real_compose = yaml.compose

    def counting_compose(*args, **kwargs):
        root = real_compose(*args, **kwargs)
        todo = [root]
        while todo:
            node = todo.pop()
            if isinstance(node, yaml.SequenceNode):
                todo.extend(node.value)
            elif type(node) is yaml.MappingNode:
                node.__class__ = CountingMappingNode
                todo.extend(value for _, value in node.__dict__["value"])
        return root

    monkeypatch.setattr(yaml, "compose", counting_compose)

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert (result.files_integrated, result.files_skipped) == (0, 1)
    assert sorted(p.name for p in agents.iterdir()) == ["z-custom.md"]
    assert "'deep-name' is already declared by z-custom.md" in _warnings(diagnostics)[0]
    assert len(reads) == 600
    assert max(reads.values()) == 1


def test_gemini_self_merging_header_declares_nothing(tmp_path: Path) -> None:
    _write_agent(tmp_path, "a-reviewer.agent.md", "---\ndescription: Pkg\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    (agents / "z-loop.md").write_text("---\n&a {<<: *a, description: loop}\n---\n", "utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert result.files_integrated == 1
    assert sorted(p.name for p in agents.iterdir()) == ["a-reviewer.md", "z-loop.md"]
    assert _warnings(diagnostics) == []


def test_gemini_declared_name_ignores_files_gemini_does_not_load(tmp_path: Path) -> None:
    _write_agent(tmp_path, "a-reviewer.agent.md", "---\ndescription: Pkg\n---\nPkg.\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    claim = "---\nname: a-reviewer\ndescription: Not loaded\n---\nX\n"
    (agents / "_draft.md").write_text(claim, encoding="utf-8")
    (agents / "notes.txt").write_text(claim, encoding="utf-8")
    (agents / "other.md").write_text("---\nname: other\ndescription: o\n---\nO\n", "utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files=set())

    assert result.files_integrated == 1
    assert (agents / "a-reviewer.md").is_file()
    assert _warnings(diagnostics) == []


def test_gemini_declared_names_are_read_once_per_run(tmp_path: Path, monkeypatch) -> None:
    for stem in ("a", "b", "c"):
        _write_agent(tmp_path, f"{stem}.agent.md", f"---\ndescription: {stem}\n---\nB\n")
    agents = tmp_path / ".gemini" / "agents"
    agents.mkdir(parents=True)
    for stem in ("u1", "u2"):
        (agents / f"{stem}.md").write_text(f"---\nname: {stem}\ndescription: u\n---\nU\n", "utf-8")
    reads: list[str] = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        if Path(path).parent == agents:
            reads.append(Path(path).name)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)

    result, _ = _integrate(tmp_path, managed_files=set())

    assert result.files_integrated == 3
    assert sorted(p.name for p in agents.iterdir()) == ["a.md", "b.md", "c.md", "u1.md", "u2.md"]
    assert sorted(n for n in reads if n.startswith("u")) == ["u1.md", "u2.md"]


def test_gemini_huge_integer_temperature_skips_only_that_agent(tmp_path: Path) -> None:
    # 401 digits overflow a double: Gemini's js-yaml reads it as a string and
    # rejects the agent, and float() raises OverflowError instead of skipping.
    huge = "9" * 401
    _write_agent(tmp_path, "hot.agent.md", f"---\ndescription: d\ntemperature: {huge}\n---\nB\n")
    _write_agent(tmp_path, "ok.agent.md", "---\ndescription: d\ntemperature: 1\n---\nB\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert result.files_skipped == 1
    assert (tmp_path / ".gemini" / "agents" / "ok.md").exists()
    assert not (tmp_path / ".gemini" / "agents" / "hot.md").exists()
    [message] = _warnings(diagnostics)
    assert "Gemini agent hot.agent.md: 'temperature' must be a number" in message


def test_gemini_large_finite_integer_temperature_is_kept(tmp_path: Path) -> None:
    # 308 digits still fit a double, and Gemini v0.70.0 loads the agent.
    _write_agent(tmp_path, "t.agent.md", f"---\ndescription: d\ntemperature: {'9' * 308}\n---\nB\n")

    result, _ = _integrate(tmp_path)

    assert result.files_integrated == 1
    deployed = tmp_path / ".gemini" / "agents" / "t.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8"))["temperature"] == int("9" * 308)


def test_gemini_integral_float_turns_and_timeout_deploy(tmp_path: Path) -> None:
    # Gemini v0.70.0's z.number().int() accepts 10.0 and 5.0: integrality is
    # checked on the value, not on how the YAML scalar is spelled.
    _write_agent(
        tmp_path,
        "w.agent.md",
        "---\ndescription: d\nmax_turns: 10.0\ntimeout_mins: 5.0\n---\nB\n",
    )

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    fm = _frontmatter((tmp_path / ".gemini" / "agents" / "w.md").read_text(encoding="utf-8"))
    assert (fm["max_turns"], fm["timeout_mins"]) == (10.0, 5.0)
    assert _warnings(diagnostics) == []


@pytest.mark.parametrize("field", ["max_turns", "timeout_mins"])
def test_gemini_huge_integer_turns_or_timeout_skip_the_agent(tmp_path: Path, field: str) -> None:
    # Gemini reads a 401-digit integer as a string, so the agent would not load.
    _write_agent(tmp_path, "a.agent.md", f"---\ndescription: d\n{field}: {'9' * 401}\n---\nB\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_skipped == 1
    assert not (tmp_path / ".gemini" / "agents").exists()
    [message] = _warnings(diagnostics)
    assert f"'{field}' must be a positive integer" in message


def test_gemini_invalid_agent_does_not_block_siblings(tmp_path: Path) -> None:
    _write_agent(tmp_path, "good.agent.md", "---\ndescription: Good\n---\nGood.\n")
    _write_agent(tmp_path, "bad.agent.md", "---\ndescription: Bad\ntools: [Bash]\n---\nBad.\n")

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    assert result.files_skipped == 1
    assert (tmp_path / ".gemini" / "agents" / "good.md").exists()
    assert not (tmp_path / ".gemini" / "agents" / "bad.md").exists()
    assert len(_warnings(diagnostics)) == 1


def test_gemini_preflight_runs_before_adopt(tmp_path: Path) -> None:
    """A pre-seeded target byte-identical to an invalid source is not adopted."""
    bad = "---\ndescription: Bad\ntools: [Read]\n---\nBad.\n"
    _write_agent(tmp_path, "agent.agent.md", bad)
    preset = tmp_path / ".gemini" / "agents" / "agent.md"
    preset.parent.mkdir(parents=True)
    preset.write_text(bad, encoding="utf-8")

    result, diagnostics = _integrate(tmp_path, managed_files={".gemini/agents/agent.md"})

    assert result.files_adopted == 0
    assert result.files_integrated == 0
    assert result.target_paths == []
    assert "'Read'" in _warnings(diagnostics)[0]
    assert preset.read_text(encoding="utf-8") == bad


def test_gemini_reinstall_adopts_and_update_rewrites(tmp_path: Path, monkeypatch) -> None:
    prove_overwrites(monkeypatch)
    source = _write_agent(tmp_path, "w.agent.md", "---\ndescription: v1\n---\nOne.\n")
    first, _ = _integrate(tmp_path)
    deployed = first.target_paths[0]
    managed = {".gemini/agents/w.md"}

    again, _ = _integrate(tmp_path, managed_files=managed)
    assert again.files_integrated == 0
    assert again.files_adopted == 1
    assert again.target_paths == [deployed]

    source.write_text("---\ndescription: v2\n---\nTwo.\n", encoding="utf-8")
    updated, _ = _integrate(tmp_path, managed_files=managed)
    assert updated.files_integrated == 1
    assert _frontmatter(deployed.read_text())["description"] == "v2"
    assert deployed.read_text().endswith("Two.\n")


def test_gemini_user_authored_file_is_not_overwritten(tmp_path: Path) -> None:
    _write_agent(tmp_path, "mine.agent.md", "---\ndescription: From package\n---\nPkg.\n")
    user_file = tmp_path / ".gemini" / "agents" / "mine.md"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("---\nname: mine\ndescription: Mine\n---\nUser.\n", encoding="utf-8")

    result, _ = _integrate(tmp_path, managed_files=set())

    assert result.files_integrated == 0
    assert result.files_skipped == 1
    assert user_file.read_text(encoding="utf-8").endswith("User.\n")


def test_gemini_sync_removes_managed_agent(tmp_path: Path) -> None:
    managed = tmp_path / ".gemini" / "agents" / "old.md"
    managed.parent.mkdir(parents=True)
    managed.write_text("---\nname: old\ndescription: Old\n---\nOld.\n", encoding="utf-8")
    unmanaged = managed.parent / "keep.md"
    unmanaged.write_text("---\nname: keep\ndescription: Keep\n---\nKeep.\n", encoding="utf-8")

    result = AgentIntegrator().sync_for_target(
        KNOWN_TARGETS["gemini"],
        APMPackage(name="test-pkg", version="1.0.0", package_path=tmp_path),
        tmp_path,
        managed_files={".gemini/agents/old.md"},
        evidence=receipted_evidence(tmp_path),
    )

    assert result["files_removed"] == 1
    assert not managed.exists()
    assert unmanaged.exists()


def test_gemini_agent_body_links_resolve_from_deployed_location(tmp_path: Path) -> None:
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
    (tmp_path / ".gemini").mkdir()

    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["gemini"], _package_info(package_dir), tmp_path
    )

    deployed = tmp_path / ".gemini" / "agents" / "reviewer.md"
    assert result.links_resolved == 1
    link = re.search(r"\]\(([^)]+)\)", deployed.read_text()).group(1)
    path, _, fragment = link.partition("#")
    assert fragment == "usage"
    assert (deployed.parent / path).resolve() == skill.resolve()


def test_gemini_agent_user_invocable_false_warns_lossy(tmp_path: Path) -> None:
    _write_agent(
        tmp_path, "i.agent.md", "---\ndescription: Internal\nuser-invocable: false\n---\nB\n"
    )

    result, diagnostics = _integrate(tmp_path)

    assert result.files_integrated == 1
    lossy = [d for ds in diagnostics.by_category().values() for d in ds]
    assert any("Gemini agent i.agent.md" in d.message for d in lossy)
    deployed = tmp_path / ".gemini" / "agents" / "i.md"
    assert _frontmatter(deployed.read_text(encoding="utf-8")) == {
        "name": "i",
        "description": "Internal",
    }


def test_gemini_agents_skipped_without_gemini_dir(tmp_path: Path) -> None:
    _write_agent(tmp_path, "a.agent.md", "---\ndescription: d\n---\nB\n")

    result = AgentIntegrator().integrate_agents_for_target(
        KNOWN_TARGETS["gemini"], _package_info(tmp_path / "pkg"), tmp_path
    )

    assert result.files_integrated == 0
    assert not (tmp_path / ".gemini").exists()
