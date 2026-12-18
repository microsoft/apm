"""Per-harness reader records: what each harness documents reading, as data.

One ``ReaderRecord`` per registry target (``integration/targets.KNOWN_TARGETS``).
Every ``ReaderSource`` cites the vendor page
that documents it (``doc_url``) and the date it was checked (``doc_checked``). A
location no vendor documents has NO row, so it is never read.

This module is registry data: no I/O, no harness-specific code. The
scanner (``lens.readers.sources``) and the renderer read these rows generically.

Path templates:

* project scope: a POSIX path relative to the anchor (``cwd`` by default,
  ``repo`` for the git root); ``walk_up`` also reads every ancestor up to the
  repo root;
* user scope: ``~/...`` or ``${VAR:-~/...}/...`` (the harness's root variable);
* system scope: an absolute path for the OSes in ``os``; ``%VAR%`` and
  ``${VAR:-default}`` prefixes come from the environment.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

# The native plugin activation keys are spelled once, by their settings owner.
from apm_cli.native_plugins import CLAUDE_MANAGED_ROOTS
from apm_cli.native_plugins.settings import ENABLED_KEY, MARKETPLACES_KEY

DOC_CHECKED = "2026-12-02"

Scope = Literal["project", "user", "system"]
# The apm list contract words (sys.platform is mapped once, in sources.platform_name).
OsName = Literal["linux", "macos", "windows"]

ALL_OS: tuple[OsName, ...] = ("linux", "macos", "windows")
POSIX_OS: tuple[OsName, ...] = ("linux", "macos")

# Settings keys APM may read from a harness settings file: each is documented by
# two or more harnesses or by a standard (the absorb rule). Values are never
# emitted; only key names, entry names and counts.
ABSORB_KEYS: frozenset[str] = frozenset(
    {
        ENABLED_KEY,
        MARKETPLACES_KEY,
        "strictKnownMarketplaces",
        "mcpServers",
        "allowedMcpServers",
        "deniedMcpServers",
    }
)

# Each harness's documented MCP server table key (a dotted path into the file).
MCP_KEYS: frozenset[str] = frozenset({"mcpServers", "mcp_servers", "mcp.servers", "mcp"})

# Keys whose entries become items, and the item kind each yields.
ITEM_KEYS: Mapping[str, str] = MappingProxyType(
    {
        "mcpServers": "mcp",
        "mcp_servers": "mcp",
        "mcp.servers": "mcp",
        "mcp": "mcp",
        ENABLED_KEY: "plugin",
    }
)

# Source kind -> logical item kind (the renderer's sections).
ITEM_KIND: Mapping[str, str] = MappingProxyType(
    {
        "skills": "skill",
        "agents": "agent",
        "commands": "command",
        "prompts": "prompt",
        "workflows": "prompt",
        "rules": "instruction",
        "steering": "instruction",
        "instructions": "instruction",
        "hooks": "hook",
        "mcp": "mcp",
        "plugins": "plugin",
        "settings": "settings",
        "managed": "settings",
    }
)

SourceKind = Literal[
    "skills",
    "agents",
    "commands",
    "prompts",
    "workflows",
    "rules",
    "steering",
    "instructions",
    "hooks",
    "mcp",
    "plugins",
    "settings",
    "managed",
]

# skill-dirs: each child directory holding SKILL.md is one item.
# md-files:   each child file with a listed suffix is one item.
# json-files: each child *.json file is one item.
# file:       the path itself is one item (or, for settings, one file read).
# json / jsonc / toml / yaml: a settings or MCP file; ``keys`` are read.
# plugin-json: a documented plugin install record (``plugins`` object keys).
# record-dirs: each directory at ``depth`` is one installed plugin/extension.
SourceFormat = Literal[
    "skill-dirs",
    "md-files",
    "json-files",
    "file",
    "json",
    "jsonc",
    "toml",
    "yaml",
    "plugin-json",
    "record-dirs",
]

Anchor = Literal["cwd", "repo", "workspace"]


@dataclass(frozen=True)
class ReaderSource:
    """One documented location a harness reads."""

    scope: Scope
    kind: SourceKind
    path_template: str
    format: SourceFormat
    doc_url: str
    doc_checked: str = DOC_CHECKED
    keys: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = ()
    depth: int = 1
    walk_up: bool = False
    anchor: Anchor = "cwd"
    trust_gate: bool = False
    tier: str = ""
    os: tuple[OsName, ...] = ALL_OS
    record_kind: str | None = None
    exclude: tuple[str, ...] = ()
    root_owned: bool = False
    max_bytes: int = 1 << 20

    @property
    def order_tier(self) -> str:
        """The tier an ORDER rule ranks this source by (defaults to its scope)."""
        return self.tier or self.scope


@dataclass(frozen=True)
class OrderRule:
    """A documented same-name rule for one item kind.

    ``rule``: ``ranked`` (``ranking`` lists tiers, highest first; copies in
    one tier tie and are ``unknown``), ``coexist`` (both copies appear), or
    ``unknown`` (no documented rule).
    """

    kind: str
    rule: Literal["ranked", "coexist", "unknown"]
    doc_url: str
    ranking: tuple[str, ...] = ()
    ties: Literal["unknown", "coexist"] = "unknown"
    text: str = ""
    doc_checked: str = DOC_CHECKED


@dataclass(frozen=True)
class Unobservable:
    """A channel that configures the harness but that a local file scan cannot see."""

    channel: str
    doc_url: str
    os: tuple[OsName, ...] = ALL_OS


@dataclass(frozen=True)
class ProvenanceKeySet:
    """A registered "self-reported provenance" key set read from item frontmatter."""

    id: str
    container: str
    keys: tuple[str, ...]
    id_key: str
    id_pattern: str
    local_key: str | None
    doc_url: str
    doc_checked: str = DOC_CHECKED


@dataclass(frozen=True)
class ReaderRecord:
    """Everything APM knows a harness documents reading, plus what it cannot see."""

    target: str
    sources: tuple[ReaderSource, ...]
    order_rules: tuple[OrderRule, ...] = ()
    unobservable: tuple[Unobservable, ...] = ()
    never_scan: tuple[str, ...] = ()
    is_harness: bool = True
    doc_checked: str = DOC_CHECKED


# -- shorthand -----------------------------------------------------------------

_P: Scope = "project"
_U: Scope = "user"
_S: Scope = "system"

_ABSORB5 = (
    ENABLED_KEY,
    MARKETPLACES_KEY,
    "strictKnownMarketplaces",
    "allowedMcpServers",
    "deniedMcpServers",
)

_AGENTSKILLS = "https://agentskills.io/client-implementation/adding-skills-support"

# claude ----------------------------------------------------------------------
_CL = "https://code.claude.com/docs/en/"
_CLH = "${CLAUDE_CONFIG_DIR:-~/.claude}"
# Claude's managed roots have one owner, shared with the managed-policy reader.
_CL_MANAGED = CLAUDE_MANAGED_ROOTS


def _claude_managed() -> tuple[ReaderSource, ...]:
    rows: list[ReaderSource] = []
    for os_name, root in _CL_MANAGED:
        pin: tuple[OsName, ...] = (os_name,)  # type: ignore[assignment]
        rows += [
            ReaderSource(
                _S,
                "managed",
                f"{root}/managed-settings.json",
                "json",
                _CL + "managed-settings",
                keys=_ABSORB5,
                os=pin,
            ),
            ReaderSource(
                _S,
                "mcp",
                f"{root}/managed-mcp.json",
                "json",
                _CL + "managed-settings",
                keys=("mcpServers",),
                os=pin,
            ),
            ReaderSource(
                _S, "skills", f"{root}/.claude/skills", "skill-dirs", _CL + "skills", os=pin
            ),
            ReaderSource(_S, "instructions", f"{root}/CLAUDE.md", "file", _CL + "memory", os=pin),
        ]
    return tuple(rows)


_CLAUDE = ReaderRecord(
    target="claude",
    sources=(
        ReaderSource(_P, "skills", ".claude/skills", "skill-dirs", _CL + "skills"),
        ReaderSource(
            _P, "commands", ".claude/commands", "md-files", _CL + "skills", suffixes=(".md",)
        ),
        ReaderSource(
            _P,
            "agents",
            ".claude/agents",
            "md-files",
            _CL + "sub-agents",
            suffixes=(".md",),
            walk_up=True,
        ),
        ReaderSource(_P, "rules", ".claude/rules", "md-files", _CL + "memory", suffixes=(".md",)),
        ReaderSource(_P, "instructions", "CLAUDE.md", "file", _CL + "memory"),
        ReaderSource(_P, "instructions", ".claude/CLAUDE.md", "file", _CL + "memory"),
        ReaderSource(_P, "instructions", "CLAUDE.local.md", "file", _CL + "memory"),
        ReaderSource(
            _P, "settings", ".claude/settings.json", "json", _CL + "settings", keys=_ABSORB5
        ),
        ReaderSource(
            _P, "settings", ".claude/settings.local.json", "json", _CL + "settings", keys=_ABSORB5
        ),
        ReaderSource(_P, "mcp", ".mcp.json", "json", _CL + "mcp", keys=("mcpServers",)),
        ReaderSource(_U, "skills", f"{_CLH}/skills", "skill-dirs", _CL + "skills"),
        ReaderSource(
            _U, "commands", f"{_CLH}/commands", "md-files", _CL + "skills", suffixes=(".md",)
        ),
        ReaderSource(
            _U, "agents", f"{_CLH}/agents", "md-files", _CL + "sub-agents", suffixes=(".md",)
        ),
        ReaderSource(_U, "rules", f"{_CLH}/rules", "md-files", _CL + "memory", suffixes=(".md",)),
        ReaderSource(_U, "instructions", f"{_CLH}/CLAUDE.md", "file", _CL + "memory"),
        ReaderSource(
            _U, "settings", f"{_CLH}/settings.json", "json", _CL + "settings", keys=_ABSORB5
        ),
        # CL/claude-directory: with CLAUDE_CONFIG_DIR set, "The same applies to
        # .claude.json, which otherwise sits at ~/.claude.json" (APM's claude
        # adapter writes user MCP there too).
        ReaderSource(
            _U,
            "mcp",
            "${CLAUDE_CONFIG_DIR:-~}/.claude.json",
            "json",
            _CL + "claude-directory",
            keys=("mcpServers",),
            max_bytes=8 << 20,
        ),
        ReaderSource(
            _U,
            "plugins",
            f"{_CLH}/plugins/installed_plugins.json",
            "plugin-json",
            _CL + "plugins/loading",
            record_kind="plugin",
        ),
        *_claude_managed(),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _CL + "skills",
            ranking=("system", "user", "project"),
            text="enterprise over personal, personal over project; plugin skills coexist namespaced",
        ),
        OrderRule(
            "agent",
            "ranked",
            _CL + "sub-agents",
            ranking=("system", "project", "user"),
            text="managed over project over user",
        ),
        OrderRule(
            "mcp",
            "ranked",
            _CL + "mcp",
            ranking=("system", "project", "user"),
            text="managed over local and project, project over user",
        ),
    ),
    unobservable=(
        Unobservable("server-managed settings", _CL + "managed-settings"),
        Unobservable("account-synced plugins", _CL + "plugins/loading"),
        Unobservable("MDM configuration profile", _CL + "managed-settings", os=("macos",)),
        Unobservable("registry policy", _CL + "managed-settings", os=("windows",)),
        Unobservable("project trust state", _CL + "mcp"),
    ),
)

# codex -----------------------------------------------------------------------
_CX = "https://developers.openai.com/codex/"
_CXH = "${CODEX_HOME:-~/.codex}"

_CODEX = ReaderRecord(
    target="codex",
    sources=(
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _CX + "skills", walk_up=True),
        ReaderSource(
            _P, "agents", ".codex/agents", "md-files", _CX + "subagents", suffixes=(".toml",)
        ),
        ReaderSource(
            _P,
            "mcp",
            ".codex/config.toml",
            "toml",
            _CX + "mcp",
            keys=("mcp_servers",),
            trust_gate=True,
        ),
        ReaderSource(_P, "hooks", ".codex/hooks.json", "file", _CX + "hooks"),
        ReaderSource(
            _P, "instructions", "AGENTS.md", "file", _CX + "guides/agents-md", walk_up=True
        ),
        ReaderSource(
            _P, "instructions", "AGENTS.override.md", "file", _CX + "guides/agents-md", walk_up=True
        ),
        ReaderSource(_U, "skills", "~/.agents/skills", "skill-dirs", _CX + "skills"),
        ReaderSource(
            _U, "agents", f"{_CXH}/agents", "md-files", _CX + "subagents", suffixes=(".toml",)
        ),
        ReaderSource(_U, "mcp", f"{_CXH}/config.toml", "toml", _CX + "mcp", keys=("mcp_servers",)),
        ReaderSource(_U, "hooks", f"{_CXH}/hooks.json", "file", _CX + "hooks"),
        ReaderSource(_U, "instructions", f"{_CXH}/AGENTS.md", "file", _CX + "guides/agents-md"),
        ReaderSource(
            _U, "instructions", f"{_CXH}/AGENTS.override.md", "file", _CX + "guides/agents-md"
        ),
        ReaderSource(
            _U,
            "plugins",
            "~/.codex/plugins/cache",
            "record-dirs",
            _CX + "plugins/build",
            depth=2,
            record_kind="plugin",
        ),
        ReaderSource(_S, "skills", "/etc/codex/skills", "skill-dirs", _CX + "skills", os=POSIX_OS),
        ReaderSource(_S, "hooks", "/etc/codex/hooks.json", "file", _CX + "hooks", os=POSIX_OS),
        ReaderSource(
            _S,
            "hooks",
            "%ProgramData%/OpenAI/Codex/hooks.json",
            "file",
            _CX + "hooks",
            os=("windows",),
        ),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "coexist",
            _CX + "skills",
            ties="coexist",
            text="same-name skills are not merged; both can appear",
        ),
    ),
    unobservable=(
        Unobservable("cloud-managed requirements", _CX + "enterprise/managed-configuration"),
        Unobservable(
            "MDM managed configuration", _CX + "enterprise/managed-configuration", os=("macos",)
        ),
        Unobservable("project trust state", _CX + "config-advanced"),
    ),
)

# copilot ---------------------------------------------------------------------
_GH_CLI = (
    "https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference"
)
_GH_SKILLS = "https://docs.github.com/en/copilot/concepts/agents/about-agent-skills"
_GH_INSTR = "https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions"
_GH_HOOKS = "https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/use-hooks"
_GH_SERVER = (
    "https://docs.github.com/en/copilot/how-tos/administer-copilot/use-managed-settings/get-started"
)
_VSC_PROMPTS = "https://code.visualstudio.com/docs/copilot/customization/prompt-files"
_CPH = "${COPILOT_HOME:-~/.copilot}"
_GH_PROJECT_MCP = ".github/mcp.json"  # architecture-authority-exempt: read-only reader record
_GH_USER_MCP = f"{_CPH}/mcp-config.json"  # architecture-authority-exempt: read-only reader record

_COPILOT = ReaderRecord(
    target="copilot",
    sources=(
        ReaderSource(_P, "skills", ".github/skills", "skill-dirs", _GH_SKILLS),
        ReaderSource(_P, "skills", ".claude/skills", "skill-dirs", _GH_SKILLS),
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _GH_SKILLS),
        ReaderSource(_P, "agents", ".github/agents", "md-files", _GH_CLI, suffixes=(".agent.md",)),
        ReaderSource(_P, "instructions", ".github/copilot-instructions.md", "file", _GH_INSTR),
        ReaderSource(
            _P,
            "instructions",
            ".github/instructions",
            "md-files",
            _GH_INSTR,
            suffixes=(".instructions.md",),
            depth=4,
        ),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _GH_INSTR),
        ReaderSource(_P, "instructions", "CLAUDE.md", "file", _GH_INSTR),
        ReaderSource(_P, "instructions", ".claude/CLAUDE.md", "file", _GH_INSTR),
        ReaderSource(_P, "instructions", "GEMINI.md", "file", _GH_INSTR),
        ReaderSource(
            _P, "prompts", ".github/prompts", "md-files", _VSC_PROMPTS, suffixes=(".prompt.md",)
        ),
        ReaderSource(_P, "hooks", ".github/hooks", "json-files", _GH_HOOKS),
        ReaderSource(
            _P, "settings", ".github/copilot/settings.json", "json", _GH_CLI, keys=_ABSORB5
        ),
        ReaderSource(
            _P, "settings", ".github/copilot/settings.local.json", "json", _GH_CLI, keys=_ABSORB5
        ),
        ReaderSource(_P, "settings", ".claude/settings.json", "json", _GH_CLI, keys=_ABSORB5),
        ReaderSource(_P, "settings", ".claude/settings.local.json", "json", _GH_CLI, keys=_ABSORB5),
        ReaderSource(_P, "mcp", ".mcp.json", "json", _GH_CLI, keys=("mcpServers",)),
        ReaderSource(_P, "mcp", _GH_PROJECT_MCP, "json", _GH_CLI, keys=("mcpServers",)),
        ReaderSource(_U, "skills", f"{_CPH}/skills", "skill-dirs", _GH_SKILLS),
        ReaderSource(_U, "skills", "~/.agents/skills", "skill-dirs", _GH_SKILLS),
        ReaderSource(_U, "agents", f"{_CPH}/agents", "md-files", _GH_CLI, suffixes=(".agent.md",)),
        ReaderSource(_U, "instructions", f"{_CPH}/copilot-instructions.md", "file", _GH_INSTR),
        ReaderSource(
            _U,
            "instructions",
            f"{_CPH}/instructions",
            "md-files",
            _GH_INSTR,
            suffixes=(".instructions.md",),
            depth=4,
        ),
        ReaderSource(_U, "hooks", f"{_CPH}/hooks", "json-files", _GH_CLI),
        ReaderSource(_U, "settings", f"{_CPH}/settings.json", "json", _GH_CLI, keys=_ABSORB5),
        ReaderSource(_U, "mcp", _GH_USER_MCP, "json", _GH_CLI, keys=("mcpServers",)),
        ReaderSource(
            _U,
            "plugins",
            f"{_CPH}/installed-plugins",
            "record-dirs",
            _GH_CLI,
            depth=2,
            record_kind="plugin",
        ),
        ReaderSource(
            _S,
            "managed",
            "/Library/Application Support/GitHubCopilot/managed-settings.json",
            "json",
            _GH_CLI,
            keys=_ABSORB5,
            os=("macos",),
            root_owned=True,
        ),
        ReaderSource(
            _S,
            "managed",
            "/etc/github-copilot/managed-settings.json",
            "json",
            _GH_CLI,
            keys=_ABSORB5,
            os=("linux",),
            root_owned=True,
        ),
        ReaderSource(
            _S,
            "managed",
            "%ProgramFiles%/GitHubCopilot/managed-settings.json",
            "json",
            _GH_CLI,
            keys=_ABSORB5,
            os=("windows",),
        ),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _GH_CLI,
            ranking=("project", "user"),
            text="project over personal; order among project skill folders undocumented",
        ),
        OrderRule(
            "agent", "ranked", _GH_CLI, ranking=("user", "project"), text="personal over project"
        ),
        OrderRule("mcp", "ranked", _GH_CLI, ranking=("project", "user"), text="project over user"),
    ),
    unobservable=(
        Unobservable("server-managed settings", _GH_SERVER),
        Unobservable("MDM managed settings", _GH_CLI, os=("macos", "windows")),
    ),
    # R-only (APM's canvas integrator); ruled: never scanned for non-APM items.
    never_scan=(".github/extensions", "~/.copilot/extensions"),
)

# copilot-app / copilot-cowork --------------------------------------------------
_COPILOT_APP = ReaderRecord(
    target="copilot-app",
    sources=(),
    unobservable=(
        Unobservable(
            "automations (local and cloud)",
            "https://docs.github.com/en/copilot/how-tos/github-copilot-app/using-automations",
        ),
    ),
    # APM's private store; never scanned.
    never_scan=("~/.copilot/data.db",),
)

_COWORK = "https://learn.microsoft.com/en-us/copilot/cowork/use-cowork"
_COPILOT_COWORK = ReaderRecord(
    target="copilot-cowork",
    sources=(),
    unobservable=(
        Unobservable("cloud skills (OneDrive)", _COWORK),
        Unobservable("org-shared and plugin skills", _COWORK),
    ),
    # The local OneDrive mirror is APM-known only (R); ruled: never scanned.
    never_scan=("~/Library/CloudStorage",),
)

# cursor ----------------------------------------------------------------------
_CU = "https://cursor.com/docs/"

_CURSOR = ReaderRecord(
    target="cursor",
    sources=(
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(_P, "skills", ".cursor/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(_P, "skills", ".claude/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(_P, "skills", ".codex/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(
            _P,
            "agents",
            ".cursor/agents",
            "md-files",
            _CU + "subagents",
            suffixes=(".md",),
            tier="project-cursor",
        ),
        ReaderSource(
            _P,
            "agents",
            ".claude/agents",
            "md-files",
            _CU + "subagents",
            suffixes=(".md",),
            tier="project-compat",
        ),
        ReaderSource(
            _P,
            "agents",
            ".grok/agents",
            "md-files",
            _CU + "subagents",
            suffixes=(".md",),
            tier="project-compat",
        ),
        ReaderSource(_P, "rules", ".cursor/rules", "md-files", _CU + "rules", suffixes=(".mdc",)),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _CU + "rules"),
        ReaderSource(_P, "hooks", ".cursor/hooks.json", "file", _CU + "hooks"),
        ReaderSource(_P, "mcp", ".cursor/mcp.json", "json", _CU + "mcp", keys=("mcpServers",)),
        ReaderSource(_U, "skills", "~/.agents/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(_U, "skills", "~/.cursor/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(_U, "skills", "~/.claude/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(_U, "skills", "~/.codex/skills", "skill-dirs", _CU + "skills"),
        ReaderSource(
            _U,
            "agents",
            "~/.cursor/agents",
            "md-files",
            _CU + "subagents",
            suffixes=(".md",),
            tier="user-cursor",
        ),
        ReaderSource(
            _U,
            "agents",
            "~/.claude/agents",
            "md-files",
            _CU + "subagents",
            suffixes=(".md",),
            tier="user-compat",
        ),
        ReaderSource(
            _U,
            "agents",
            "~/.grok/agents",
            "md-files",
            _CU + "subagents",
            suffixes=(".md",),
            tier="user-compat",
        ),
        ReaderSource(_U, "hooks", "~/.cursor/hooks.json", "file", _CU + "hooks"),
        ReaderSource(_U, "mcp", "~/.cursor/mcp.json", "json", _CU + "mcp", keys=("mcpServers",)),
    ),
    order_rules=(
        OrderRule("skill", "unknown", _CU + "skills", text="no documented rule"),
        OrderRule(
            "agent",
            "ranked",
            _CU + "subagents",
            ranking=("project-cursor", "project-compat", "user-cursor", "user-compat"),
            text="project over user; .cursor over .claude and .grok",
        ),
    ),
    unobservable=(
        Unobservable("Team Rules", _CU + "rules"),
        Unobservable("team hooks", _CU + "hooks"),
        Unobservable("team MCP servers and marketplaces", _CU + "mcp"),
        Unobservable("Cloud Agents", _CU + "mcp"),
    ),
)

# gemini ----------------------------------------------------------------------
_GEM = "https://github.com/google-gemini/gemini-cli/blob/main/docs/"
_GEM_CFG = _GEM + "reference/configuration.md"
_GEM_SYSTEM = (
    ("linux", "/etc/gemini-cli"),
    ("windows", "%ProgramData%/gemini-cli"),
    ("macos", "/Library/Application Support/GeminiCli"),
)


def _gemini_system() -> tuple[ReaderSource, ...]:
    rows: list[ReaderSource] = []
    for os_name, root in _GEM_SYSTEM:
        pin: tuple[OsName, ...] = (os_name,)  # type: ignore[assignment]
        for name in ("system-defaults.json", "settings.json"):
            rows.append(
                ReaderSource(
                    _S, "managed", f"{root}/{name}", "json", _GEM_CFG, keys=("mcpServers",), os=pin
                )
            )
    return tuple(rows)


_GEMINI = ReaderRecord(
    target="gemini",
    sources=(
        ReaderSource(
            _P,
            "skills",
            ".gemini/skills",
            "skill-dirs",
            _GEM + "cli/skills.md",
            tier="project-gemini",
        ),
        ReaderSource(
            _P,
            "skills",
            ".agents/skills",
            "skill-dirs",
            _GEM + "cli/skills.md",
            tier="project-agents",
        ),
        ReaderSource(
            _P,
            "commands",
            ".gemini/commands",
            "md-files",
            _GEM + "cli/custom-commands.md",
            suffixes=(".toml",),
        ),
        ReaderSource(
            _P, "settings", ".gemini/settings.json", "json", _GEM_CFG, keys=("mcpServers",)
        ),
        ReaderSource(_P, "instructions", "GEMINI.md", "file", _GEM_CFG),
        ReaderSource(
            _U,
            "skills",
            "~/.gemini/skills",
            "skill-dirs",
            _GEM + "cli/skills.md",
            tier="user-gemini",
        ),
        ReaderSource(
            _U,
            "skills",
            "~/.agents/skills",
            "skill-dirs",
            _GEM + "cli/skills.md",
            tier="user-agents",
        ),
        ReaderSource(
            _U,
            "commands",
            "~/.gemini/commands",
            "md-files",
            _GEM + "cli/custom-commands.md",
            suffixes=(".toml",),
        ),
        ReaderSource(
            _U, "settings", "~/.gemini/settings.json", "json", _GEM_CFG, keys=("mcpServers",)
        ),
        ReaderSource(_U, "instructions", "~/.gemini/GEMINI.md", "file", _GEM_CFG),
        ReaderSource(
            _U,
            "plugins",
            "~/.gemini/extensions",
            "record-dirs",
            _GEM + "extensions/reference.md",
            record_kind="extension",
        ),
        *_gemini_system(),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _GEM + "cli/skills.md",
            ranking=("project-agents", "project-gemini", "user-agents", "user-gemini"),
            text="workspace over user; .agents over .gemini within a tier",
        ),
    ),
    unobservable=(Unobservable("extension enable state", _GEM + "extensions/reference.md"),),
)

# agent-skills (a shared directory, not a harness) -------------------------------
_AGENT_SKILLS = ReaderRecord(
    target="agent-skills",
    sources=(
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _AGENTSKILLS),
        ReaderSource(_U, "skills", "~/.agents/skills", "skill-dirs", _AGENTSKILLS),
    ),
    is_harness=False,
)

# pi (Pi 1.6.0) ---------------------------------------------------------------------
_PI = (
    "https://github.com/earendil-works/pi/blob/faac585884ae2c013a6b1400f3e9e77f10b34bac/"
    "packages/coding-agent/docs/"
)
_PIH = "${PI_CODING_AGENT_DIR:-~/.pi/agent}"

_PI_RECORD = ReaderRecord(
    target="pi",
    sources=(
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _PI + "skills.md", walk_up=True),
        ReaderSource(_P, "skills", ".pi/skills", "skill-dirs", _PI + "configuration.md"),
        ReaderSource(
            _P, "prompts", ".pi/prompts", "md-files", _PI + "configuration.md", suffixes=(".md",)
        ),
        ReaderSource(
            _P, "mcp", ".pi/mcp.json", "json", _PI + "mcp.md", keys=("mcpServers",), trust_gate=True
        ),
        ReaderSource(
            _P, "instructions", "AGENTS.md", "file", _PI + "configuration.md", walk_up=True
        ),
        ReaderSource(
            _P, "instructions", "CLAUDE.md", "file", _PI + "configuration.md", walk_up=True
        ),
        ReaderSource(_U, "skills", f"{_PIH}/skills", "skill-dirs", _PI + "configuration.md"),
        ReaderSource(_U, "skills", "~/.agents/skills", "skill-dirs", _PI + "skills.md"),
        ReaderSource(
            _U,
            "prompts",
            f"{_PIH}/prompts",
            "md-files",
            _PI + "configuration.md",
            suffixes=(".md",),
        ),
        ReaderSource(_U, "mcp", f"{_PIH}/mcp.json", "json", _PI + "mcp.md", keys=("mcpServers",)),
        ReaderSource(_U, "instructions", f"{_PIH}/AGENTS.md", "file", _PI + "configuration.md"),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "unknown",
            _PI + "skills.md",
            text="first discovered is kept; discovery order undocumented",
        ),
        OrderRule(
            "mcp",
            "ranked",
            _PI + "mcp.md",
            ranking=("project", "user"),
            text="a project entry replaces a user entry of the same name",
        ),
    ),
    unobservable=(
        Unobservable("runtime extension trust decisions", _PI + "security.md"),
        Unobservable("session-only packages", _PI + "packages.md"),
    ),
)

# antigravity -----------------------------------------------------------------
_AG = "https://antigravity.google/docs/"
_AGD = _AG + "customization-discovery/"

_ANTIGRAVITY = ReaderRecord(
    target="antigravity",
    sources=(
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _AGD, walk_up=True),
        ReaderSource(
            _P, "agents", ".agents/agents", "md-files", _AGD, suffixes=(".md",), walk_up=True
        ),
        ReaderSource(
            _P, "rules", ".agents/rules", "md-files", _AGD, suffixes=(".md",), walk_up=True
        ),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _AG + "rules", walk_up=True),
        ReaderSource(_P, "instructions", "GEMINI.md", "file", _AG + "rules", walk_up=True),
        ReaderSource(
            _P, "mcp", ".agents/mcp_config.json", "json", _AG + "mcp", keys=("mcpServers",)
        ),
        ReaderSource(_P, "hooks", ".agents/hooks.json", "file", _AG + "hooks"),
        ReaderSource(_U, "skills", "~/.gemini/config/skills", "skill-dirs", _AGD),
        ReaderSource(
            _U, "skills", "~/.gemini/antigravity-cli/skills", "skill-dirs", _AGD, tier="user-cli"
        ),
        ReaderSource(_U, "agents", "~/.gemini/config/agents", "md-files", _AGD, suffixes=(".md",)),
        ReaderSource(_U, "rules", "~/.gemini/config/rules", "md-files", _AGD, suffixes=(".md",)),
        ReaderSource(
            _U, "mcp", "~/.gemini/config/mcp_config.json", "json", _AG + "mcp", keys=("mcpServers",)
        ),
        ReaderSource(_U, "hooks", "~/.gemini/config/hooks.json", "file", _AG + "hooks"),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _AGD,
            ranking=("user-cli", "project", "user"),
            text="CLI skill roots over workspace over personal config",
        ),
    ),
    unobservable=(
        Unobservable("Remote Agents", _AG + "remote-agents/"),
        Unobservable("Gemini Enterprise controls", _AG + "enterprise"),
    ),
)

# grok-bot / grok-cloud (APM deploys there; no vendor reader contract) --------------
_GROK_BOT = ReaderRecord(
    target="grok-bot",
    sources=(),
    unobservable=(
        Unobservable(
            "hosted Bot skill library",
            "https://docs.grok.com/grok-bot/skills-routines-and-automations",
        ),
        Unobservable(
            "per-Bot enablement and routines",
            "https://docs.grok.com/grok-bot/skills-routines-and-automations",
        ),
        Unobservable(
            "Team Rules and Enterprise MCP allowlist",
            "https://docs.grok.com/grok-bot/teams-and-enterprises",
        ),
    ),
)

_GROK_CLOUD = ReaderRecord(
    target="grok-cloud",
    sources=(),
    unobservable=(
        Unobservable(
            "hosted Cloud Agent state", "https://docs.grok.com/build/agents-window/customize-cursor"
        ),
    ),
)

# grok-build ------------------------------------------------------------------
_GB_GUIDE = (
    "https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/"
)
_GB_SKILLS = _GB_GUIDE + "08-skills.md"
_GB = "https://docs.grok.com/build/"
_GBH = "${GROK_HOME:-~/.grok}"

_GROK_BUILD = ReaderRecord(
    target="grok-build",
    sources=(
        ReaderSource(_P, "skills", ".grok/skills", "skill-dirs", _GB_SKILLS, walk_up=True),
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _GB_SKILLS, walk_up=True),
        ReaderSource(_P, "commands", ".grok/commands", "md-files", _GB_SKILLS, suffixes=(".md",)),
        ReaderSource(_P, "commands", ".agents/commands", "md-files", _GB_SKILLS, suffixes=(".md",)),
        ReaderSource(
            _P,
            "rules",
            ".grok/rules",
            "md-files",
            _GB + "features/project-rules",
            suffixes=(".md",),
        ),
        ReaderSource(
            _P,
            "agents",
            ".grok/agents",
            "md-files",
            _GB_GUIDE + "16-subagents.md",
            suffixes=(".md",),
        ),
        ReaderSource(_P, "hooks", ".grok/hooks", "json-files", _GB + "features/hooks"),
        ReaderSource(
            _P,
            "mcp",
            ".grok/config.toml",
            "toml",
            _GB + "features/mcp-servers",
            keys=("mcp_servers",),
        ),
        ReaderSource(
            _P, "mcp", ".mcp.json", "json", _GB + "features/mcp-servers", keys=("mcpServers",)
        ),
        ReaderSource(_U, "skills", f"{_GBH}/skills", "skill-dirs", _GB_SKILLS),
        ReaderSource(
            _U,
            "rules",
            f"{_GBH}/rules",
            "md-files",
            _GB + "features/project-rules",
            suffixes=(".md",),
        ),
        ReaderSource(
            _U,
            "agents",
            f"{_GBH}/agents",
            "md-files",
            _GB_GUIDE + "16-subagents.md",
            suffixes=(".md",),
        ),
        ReaderSource(_U, "hooks", f"{_GBH}/hooks", "json-files", _GB + "features/hooks"),
        ReaderSource(
            _U,
            "mcp",
            f"{_GBH}/config.toml",
            "toml",
            _GB + "features/mcp-servers",
            keys=("mcp_servers",),
        ),
        ReaderSource(
            _U,
            "plugins",
            f"{_GBH}/plugins",
            "record-dirs",
            _GB + "features/skills-plugins-marketplaces",
            record_kind="plugin",
            exclude=("marketplaces",),
        ),
        ReaderSource(
            _S,
            "managed",
            "/etc/grok/managed_config.toml",
            "toml",
            _GB + "enterprise",
            keys=("mcp_servers",),
            os=POSIX_OS,
        ),
        ReaderSource(
            _S,
            "managed",
            "/etc/grok/requirements.toml",
            "toml",
            _GB + "enterprise",
            keys=("mcp_servers",),
            os=POSIX_OS,
        ),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _GB_SKILLS,
            ranking=("project", "user"),
            text="cwd over repo over user; collisions stay invocable by qualified name",
        ),
    ),
    unobservable=(
        Unobservable("server-synced skills", _GB_GUIDE + "09-plugins.md"),
        Unobservable("enterprise and MDM settings", _GB + "enterprise"),
        Unobservable("hosted agents", _GB + "agents-window/customize-cursor"),
    ),
)

# hermes ----------------------------------------------------------------------
_HM = "https://hermes-agent.nousresearch.com/docs/user-guide/"
_HMH = "${HERMES_HOME:-~/.hermes}"

_HERMES = ReaderRecord(
    target="hermes",
    sources=(
        ReaderSource(
            _P,
            "skills",
            ".hermes/skills",
            "skill-dirs",
            _HM + "features/skills",
            anchor="repo",
            trust_gate=True,
            depth=2,
        ),
        ReaderSource(
            _P,
            "skills",
            ".agents/skills",
            "skill-dirs",
            _HM + "features/skills",
            anchor="repo",
            trust_gate=True,
            depth=2,
        ),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _HM + "features/context-files"),
        ReaderSource(_P, "instructions", "HERMES.md", "file", _HM + "features/context-files"),
        ReaderSource(
            _U, "skills", f"{_HMH}/skills", "skill-dirs", _HM + "features/skills", depth=2
        ),
        ReaderSource(
            _U, "mcp", f"{_HMH}/config.yaml", "yaml", _HM + "features/mcp", keys=("mcp_servers",)
        ),
        ReaderSource(
            _S,
            "managed",
            "${HERMES_MANAGED_DIR:-/etc/hermes}/config.yaml",
            "yaml",
            _HM + "managed-scope",
            keys=("mcp_servers",),
            os=POSIX_OS,
        ),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _HM + "features/skills",
            ranking=("project", "user"),
            text="trusted project over home; trust state is not readable",
        ),
    ),
    unobservable=(
        Unobservable("remote-config mode", _HM + "remote-config"),
        Unobservable("tenant and owner locks", _HM + "remote-config"),
        Unobservable("project trust state", _HM + "features/skills"),
    ),
)

# kiro ------------------------------------------------------------------------
_KI = "https://kiro.dev/docs/"
_KIH = "${KIRO_HOME:-~/.kiro}"
_KI_MANAGED = (
    ("linux", "/etc/kiro/managed-settings.json"),
    ("macos", "/Library/Application Support/Kiro/managed-settings.json"),
    ("windows", "%ProgramData%/Kiro/managed-settings.json"),
)

_KIRO = ReaderRecord(
    target="kiro",
    sources=(
        ReaderSource(
            _P, "skills", ".kiro/skills", "skill-dirs", _KI + "skills.md", tier="project-kiro"
        ),
        ReaderSource(
            _P, "skills", ".agents/skills", "skill-dirs", _KI + "skills.md", tier="project-agents"
        ),
        ReaderSource(
            _P, "steering", ".kiro/steering", "md-files", _KI + "steering.md", suffixes=(".md",)
        ),
        ReaderSource(
            _P,
            "agents",
            ".kiro/agents",
            "md-files",
            _KI + "custom-agents/creating.md",
            suffixes=(".md", ".json"),
        ),
        ReaderSource(_P, "hooks", ".kiro/hooks", "json-files", _KI + "hooks.md"),
        ReaderSource(
            _P,
            "mcp",
            ".kiro/settings/mcp.json",
            "json",
            _KI + "mcp/configuration.md",
            keys=("mcpServers",),
        ),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _KI + "steering.md"),
        ReaderSource(
            _U, "skills", f"{_KIH}/skills", "skill-dirs", _KI + "skills.md", tier="user-kiro"
        ),
        ReaderSource(
            _U, "skills", "~/.agents/skills", "skill-dirs", _KI + "skills.md", tier="user-agents"
        ),
        ReaderSource(
            _U, "steering", f"{_KIH}/steering", "md-files", _KI + "steering.md", suffixes=(".md",)
        ),
        ReaderSource(
            _U,
            "agents",
            f"{_KIH}/agents",
            "md-files",
            _KI + "custom-agents/creating.md",
            suffixes=(".md", ".json"),
        ),
        ReaderSource(
            _U,
            "mcp",
            f"{_KIH}/settings/mcp.json",
            "json",
            _KI + "mcp/configuration.md",
            keys=("mcpServers",),
        ),
        ReaderSource(
            _U,
            "plugins",
            f"{_KIH}/powers",
            "record-dirs",
            _KI + "powers/installation.md",
            record_kind="power",
        ),
        *(
            ReaderSource(
                _S,
                "managed",
                path,
                "json",
                _KI + "enterprise/governance/sign-in.md",
                os=(os_name,),  # type: ignore[arg-type]
            )
            for os_name, path in _KI_MANAGED
        ),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _KI + "skills.md",
            ranking=("project-kiro", "project-agents", "user-kiro", "user-agents"),
            text="workspace over global; .kiro over .agents within a scope",
        ),
    ),
    unobservable=(
        Unobservable("Configuration Sync", _KI + "web/cloud-configuration.md"),
        Unobservable(
            "AWS enterprise management", _KI + "enterprise/enterprise-management/reference.md"
        ),
        Unobservable("MCP registry", _KI + "mcp/registry.md"),
    ),
)

# openclaw --------------------------------------------------------------------
_OC = "https://docs.openclaw.ai/"
_OCH = "${OPENCLAW_STATE_DIR:-~/.openclaw}"

_OPENCLAW = ReaderRecord(
    target="openclaw",
    sources=(
        # The configured agent workspace, not necessarily the cwd: not resolved
        # by a local scan, so these rows report ``unsupported``.
        ReaderSource(
            _P,
            "skills",
            "skills",
            "skill-dirs",
            _OC + "tools/skills",
            anchor="workspace",
            tier="project-skills",
        ),
        ReaderSource(
            _P,
            "skills",
            ".agents/skills",
            "skill-dirs",
            _OC + "tools/skills",
            anchor="workspace",
            tier="project-agents",
        ),
        ReaderSource(
            _U, "skills", "~/.agents/skills", "skill-dirs", _OC + "tools/skills", tier="user-agents"
        ),
        ReaderSource(
            _U, "skills", f"{_OCH}/skills", "skill-dirs", _OC + "tools/skills", tier="user-state"
        ),
        ReaderSource(
            _U,
            "mcp",
            f"{_OCH}/openclaw.json",
            "json",
            _OC + "gateway/config-extensions",
            keys=("mcp.servers",),
        ),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _OC + "tools/skills",
            ranking=("project-skills", "project-agents", "user-agents", "user-state"),
            text="workspace skills over workspace .agents over personal .agents over state",
        ),
    ),
    unobservable=(
        Unobservable("remote Gateway state", _OC + "gateway/remote"),
        Unobservable("paired-node skills and MCP", _OC + "nodes/mcp-and-skills"),
    ),
)

# opencode --------------------------------------------------------------------
_OP = "https://opencode.ai/docs/"
# _OP/config: the global config is "~/.config/opencode/opencode.json"; the
# docs name no XDG_CONFIG_HOME override for it (APM's adapter writes there too).
_OPH = "~/.config/opencode"
_OP_SYSTEM = (
    ("linux", "/etc/opencode"),
    ("macos", "/Library/Application Support/opencode"),
    ("windows", "%ProgramData%/opencode"),
)


def _opencode_system() -> tuple[ReaderSource, ...]:
    rows: list[ReaderSource] = []
    for os_name, root in _OP_SYSTEM:
        pin: tuple[OsName, ...] = (os_name,)  # type: ignore[assignment]
        rows += [
            ReaderSource(
                _S,
                "managed",
                f"{root}/opencode.json",
                "jsonc",
                _OP + "config/",
                keys=("mcp",),
                os=pin,
            ),
            ReaderSource(
                _S,
                "managed",
                f"{root}/opencode.jsonc",
                "jsonc",
                _OP + "config/",
                keys=("mcp",),
                os=pin,
            ),
            ReaderSource(_S, "skills", f"{root}/skills", "skill-dirs", _OP + "config/", os=pin),
            ReaderSource(
                _S,
                "agents",
                f"{root}/agents",
                "md-files",
                _OP + "config/",
                suffixes=(".md",),
                os=pin,
            ),
            ReaderSource(
                _S,
                "commands",
                f"{root}/commands",
                "md-files",
                _OP + "config/",
                suffixes=(".md",),
                os=pin,
            ),
        ]
    return tuple(rows)


_OPENCODE = ReaderRecord(
    target="opencode",
    sources=(
        ReaderSource(
            _P, "skills", ".opencode/skills", "skill-dirs", _OP + "skills/", tier="opencode-project"
        ),
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _OP + "skills/", tier="agents"),
        ReaderSource(_P, "skills", ".claude/skills", "skill-dirs", _OP + "skills/", tier="claude"),
        ReaderSource(
            _P, "agents", ".opencode/agents", "md-files", _OP + "agents/", suffixes=(".md",)
        ),
        ReaderSource(
            _P, "commands", ".opencode/commands", "md-files", _OP + "commands/", suffixes=(".md",)
        ),
        ReaderSource(_P, "mcp", "opencode.json", "jsonc", _OP + "mcp-servers/", keys=("mcp",)),
        ReaderSource(_P, "mcp", "opencode.jsonc", "jsonc", _OP + "mcp-servers/", keys=("mcp",)),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _OP + "instructions/"),
        ReaderSource(
            _U, "skills", f"{_OPH}/skills", "skill-dirs", _OP + "skills/", tier="opencode-user"
        ),
        ReaderSource(
            _U, "skills", "~/.agents/skills", "skill-dirs", _OP + "skills/", tier="agents"
        ),
        ReaderSource(
            _U, "skills", "~/.claude/skills", "skill-dirs", _OP + "skills/", tier="claude"
        ),
        ReaderSource(
            _U, "agents", f"{_OPH}/agents", "md-files", _OP + "agents/", suffixes=(".md",)
        ),
        ReaderSource(
            _U, "commands", f"{_OPH}/commands", "md-files", _OP + "commands/", suffixes=(".md",)
        ),
        ReaderSource(
            _U, "mcp", f"{_OPH}/opencode.json", "jsonc", _OP + "mcp-servers/", keys=("mcp",)
        ),
        ReaderSource(
            _U, "mcp", f"{_OPH}/opencode.jsonc", "jsonc", _OP + "mcp-servers/", keys=("mcp",)
        ),
        ReaderSource(_U, "instructions", f"{_OPH}/AGENTS.md", "file", _OP + "instructions/"),
        *_opencode_system(),
    ),
    order_rules=(
        OrderRule(
            "skill",
            "ranked",
            _OP + "skills/",
            ranking=("opencode-project", "opencode-user", "agents", "claude"),
            text="later source wins: .claude, .agents, global OpenCode, project OpenCode",
        ),
    ),
    unobservable=(
        Unobservable("Console policy", _OP + "console/"),
        Unobservable("remote skill catalogs", _OP + "skills/"),
        Unobservable("managed preferences", _OP + "config/", os=("macos",)),
    ),
)

# devin -----------------------------------------------------------------------
_DV = "https://docs.devin.ai/cli/"
_DVH = "${XDG_CONFIG_HOME:-~/.config}/devin"
_DVW = "${APPDATA:-~/AppData/Roaming}/devin"
_DV_SYSTEM = (
    ("macos", "/Library/Application Support/Devin"),
    ("linux", "/etc/devin"),
    ("windows", "%ProgramData%/Devin"),
)


def _devin_system() -> tuple[ReaderSource, ...]:
    rows: list[ReaderSource] = []
    for os_name, root in _DV_SYSTEM:
        pin: tuple[OsName, ...] = (os_name,)  # type: ignore[assignment]
        rows += [
            ReaderSource(
                _S,
                "rules",
                f"{root}/rules",
                "md-files",
                "https://docs.devin.ai/desktop/controls#system-level-files",
                suffixes=(".md",),
                os=pin,
            ),
            ReaderSource(
                _S,
                "skills",
                f"{root}/skills",
                "skill-dirs",
                "https://docs.devin.ai/desktop/controls#system-level-files",
                os=pin,
            ),
            ReaderSource(
                _S,
                "hooks",
                f"{root}/hooks.json",
                "file",
                "https://docs.devin.ai/desktop/controls#system-level-files",
                os=pin,
            ),
        ]
    return tuple(rows)


_DEVIN = ReaderRecord(
    target="devin",
    sources=(
        ReaderSource(
            _P, "skills", ".devin/skills", "skill-dirs", _DV + "extensibility/skills/overview"
        ),
        ReaderSource(
            _P, "skills", ".agents/skills", "skill-dirs", _DV + "extensibility/skills/overview"
        ),
        ReaderSource(
            _P,
            "rules",
            ".devin/rules",
            "md-files",
            _DV + "extensibility/rules",
            suffixes=(".md",),
        ),
        ReaderSource(_P, "rules", ".devin/global_rules.md", "file", _DV + "extensibility/rules"),
        ReaderSource(
            _P,
            "agents",
            ".devin/agents",
            "md-files",
            _DV + "subagents",
            suffixes=(".md",),
        ),
        ReaderSource(
            _P, "hooks", ".devin/hooks.v1.json", "file", _DV + "extensibility/hooks/overview"
        ),
        ReaderSource(
            _P,
            "hooks",
            ".devin/config.json",
            "file",
            _DV + "extensibility/hooks/overview",
        ),
        ReaderSource(
            _P,
            "mcp",
            ".devin/mcp_config.json",
            "json",
            _DV + "extensibility/mcp/configuration",
            keys=("mcpServers",),
        ),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _DV + "extensibility/rules"),
        ReaderSource(_P, "instructions", "AGENTS.local.md", "file", _DV + "extensibility/rules"),
        ReaderSource(
            _U,
            "skills",
            f"{_DVH}/skills",
            "skill-dirs",
            _DV + "extensibility/skills/overview",
        ),
        ReaderSource(
            _U,
            "skills",
            f"{_DVW}/skills",
            "skill-dirs",
            _DV + "extensibility/skills/overview",
        ),
        ReaderSource(
            _U, "skills", "~/.agents/skills", "skill-dirs", _DV + "extensibility/skills/overview"
        ),
        ReaderSource(
            _U,
            "instructions",
            f"{_DVH}/AGENTS.md",
            "file",
            _DV + "extensibility/rules",
        ),
        ReaderSource(
            _U,
            "instructions",
            f"{_DVW}/AGENTS.md",
            "file",
            _DV + "extensibility/rules",
        ),
        ReaderSource(
            _U,
            "rules",
            "~/.devin/rules",
            "md-files",
            _DV + "extensibility/rules",
            suffixes=(".md",),
        ),
        ReaderSource(
            _U,
            "agents",
            f"{_DVH}/agents",
            "md-files",
            _DV + "subagents",
            suffixes=(".md",),
        ),
        ReaderSource(
            _U,
            "agents",
            f"{_DVW}/agents",
            "md-files",
            _DV + "subagents",
            suffixes=(".md",),
        ),
        ReaderSource(
            _U,
            "hooks",
            f"{_DVH}/config.json",
            "file",
            _DV + "extensibility/hooks/overview",
        ),
        ReaderSource(
            _U,
            "hooks",
            f"{_DVW}/config.json",
            "file",
            _DV + "extensibility/hooks/overview",
        ),
        ReaderSource(
            _U,
            "mcp",
            f"{_DVH}/mcp_config.json",
            "json",
            _DV + "extensibility/mcp/configuration",
            keys=("mcpServers",),
        ),
        ReaderSource(
            _U,
            "mcp",
            f"{_DVW}/mcp_config.json",
            "json",
            _DV + "extensibility/mcp/configuration",
            keys=("mcpServers",),
        ),
        *_devin_system(),
    ),
    order_rules=(
        OrderRule(
            "skill", "unknown", _DV + "extensibility/skills/overview", text="no documented rule"
        ),
    ),
    unobservable=(
        Unobservable(
            "Enterprise organization MCP and plugin policies", _DV + "extensibility/plugins"
        ),
        Unobservable("Cloud Devin session plugins", _DV + "extensibility/plugins"),
    ),
)

# windsurf --------------------------------------------------------------------
# The English Windsurf URLs redirect to another product; these product-specific
# official pages were fetched instead.
_WS = "https://docs.windsurf.com/fr/windsurf/cascade/"
_WSH = "~/.codeium/windsurf"
_WS_SYSTEM = (
    ("macos", "/Library/Application Support/Windsurf"),
    ("linux", "/etc/windsurf"),
    ("windows", "%ProgramData%/Windsurf"),
)


def _windsurf_system() -> tuple[ReaderSource, ...]:
    rows: list[ReaderSource] = []
    for os_name, root in _WS_SYSTEM:
        pin: tuple[OsName, ...] = (os_name,)  # type: ignore[assignment]
        rows += [
            ReaderSource(
                _S,
                "rules",
                f"{root}/rules",
                "md-files",
                _WS + "memories",
                suffixes=(".md",),
                os=pin,
            ),
            ReaderSource(_S, "skills", f"{root}/skills", "skill-dirs", _WS + "skills", os=pin),
            ReaderSource(
                _S,
                "workflows",
                f"{root}/workflows",
                "md-files",
                _WS + "workflows",
                suffixes=(".md",),
                os=pin,
            ),
            ReaderSource(_S, "hooks", f"{root}/hooks.json", "file", _WS + "hooks", os=pin),
        ]
    return tuple(rows)


_WINDSURF = ReaderRecord(
    target="windsurf",
    sources=(
        ReaderSource(_P, "skills", ".windsurf/skills", "skill-dirs", _WS + "skills"),
        ReaderSource(_P, "skills", ".agents/skills", "skill-dirs", _WS + "skills"),
        ReaderSource(
            _P, "rules", ".windsurf/rules", "md-files", _WS + "memories", suffixes=(".md",)
        ),
        ReaderSource(
            _P, "workflows", ".windsurf/workflows", "md-files", _WS + "workflows", suffixes=(".md",)
        ),
        ReaderSource(_P, "hooks", ".windsurf/hooks.json", "file", _WS + "hooks"),
        ReaderSource(_P, "instructions", "AGENTS.md", "file", _WS + "agents-md"),
        ReaderSource(_U, "skills", f"{_WSH}/skills", "skill-dirs", _WS + "skills"),
        ReaderSource(_U, "skills", "~/.agents/skills", "skill-dirs", _WS + "skills"),
        ReaderSource(_U, "rules", f"{_WSH}/memories/global_rules.md", "file", _WS + "memories"),
        ReaderSource(
            _U,
            "workflows",
            f"{_WSH}/global_workflows",
            "md-files",
            _WS + "workflows",
            suffixes=(".md",),
        ),
        ReaderSource(_U, "hooks", f"{_WSH}/hooks.json", "file", _WS + "hooks"),
        ReaderSource(
            _U, "mcp", f"{_WSH}/mcp_config.json", "json", _WS + "mcp", keys=("mcpServers",)
        ),
        *_windsurf_system(),
    ),
    order_rules=(OrderRule("skill", "unknown", _WS + "skills", text="no documented rule"),),
    unobservable=(
        Unobservable("Teams and Enterprise MCP allowlists", _WS + "mcp"),
        Unobservable("dashboard hooks", _WS + "hooks"),
    ),
)

# -- registry ----------------------------------------------------------------------

_ALL: tuple[ReaderRecord, ...] = (
    _AGENT_SKILLS,
    _ANTIGRAVITY,
    _CLAUDE,
    _CODEX,
    _COPILOT,
    _COPILOT_APP,
    _COPILOT_COWORK,
    _CURSOR,
    _DEVIN,
    _GEMINI,
    _GROK_BOT,
    _GROK_BUILD,
    _GROK_CLOUD,
    _HERMES,
    _KIRO,
    _OPENCLAW,
    _OPENCODE,
    _PI_RECORD,
    _WINDSURF,
)

READERS: Mapping[str, ReaderRecord] = MappingProxyType({record.target: record for record in _ALL})
"""Reader records keyed like ``KNOWN_TARGETS``."""

PROVENANCE_KEYSETS: tuple[ProvenanceKeySet, ...] = (
    ProvenanceKeySet(
        id="gh-skill",
        container="metadata",
        keys=(
            "github-repo",
            "github-ref",
            "github-tree-sha",
            "github-path",
            "github-pinned",
            "local-path",
        ),
        id_key="github-repo",
        # owner/repo, or an https URL on a host ending in owner/repo.
        id_pattern=r"^(?:https://[A-Za-z0-9.-]+(?::[0-9]+)?/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
        local_key="local-path",
        doc_url=(
            "https://github.com/cli/cli/blob/88e8d7abc3e5b1429f05d6902e7da61b91f23f1b/"
            "pkg/cmd/skills/list/list.go#L399-L438"
        ),
    ),
)
