"""Antigravity custom agent rules (#2990), qualified against Antigravity CLI 1.6.2.

Sources (accessed 2026-12-22):
  https://antigravity.google/docs/subagents (locations, frontmatter table)
  https://antigravity.google/docs/hooks ("Supported tools": the tool names)
  https://antigravity.google/docs/customization-discovery (name precedence)

The renderer writes only ``name``, ``description``, ``tools`` and ``model``.
APM does not write Antigravity's execution policy, agent selection flags or
agent-scoped customizations, so an agent that declares one is not deployed
instead of losing it.
"""

from __future__ import annotations

import re
from pathlib import Path

from apm_cli.integration.native_agent_rules import FOREIGN_RESTRICTION_FIELDS, restriction_keys
from apm_cli.utils.yaml_io import frontmatter_scalar_texts

ANTIGRAVITY_AGENTS_REF = "Ref: https://antigravity.google/docs/subagents"

# The standard tool names of the hooks doc's "Supported tools" list
# (checked 2026-12-22). The subagents doc warns that an unmapped or misspelled
# name in 'tools' may hang the subagent, so only these names are deployed.
#
# hook_native_formats.ANTIGRAVITY_TOOL_NAMES answers a different question:
# which tool names a hook matcher can fire on. It also keeps names an earlier
# version of the same page listed (list_dir, grep_search, read_url_content,
# ...), which agy 1.6.2 still exposes in its tool registry, and lacks the MCP
# resource tools added since. test_antigravity_agent_rules pins the exact
# difference, so a change to either list has to be made on purpose.
ANTIGRAVITY_AGENT_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "search_web",
        "run_command",
        "manage_task",
        "schedule",
        "call_mcp_tool",
        "list_resources",
        "read_resource",
        "invoke_subagent",
        "define_subagent",
        "send_message",
        "manage_subagents",
        "ask_question",
        "generate_image",
    }
)

# The documented model tiers. Antigravity 1.6.2 does not load an agent whose
# model names a model instead of a tier.
ANTIGRAVITY_AGENT_MODELS: tuple[str, ...] = ("inherit", "flash", "pro")

# Documented Antigravity keys APM does not write, with their documented
# defaults: the selection flags, the execution policy, the default-component
# opt-out and the customization paths (which resolve from the agent file's own
# folder). Any other value would be lost, which changes what the agent may do,
# so it blocks deployment; the default itself is dropped losslessly.
ANTIGRAVITY_UNCARRIED_DEFAULTS: dict[str, object] = {
    "mainAgent": True,
    "subagent": True,
    "commandExecutionPolicy": "sandbox",
    "excludeDefaultComponents": False,
    "skills": [],
    "plugins": [],
    "rules": [],
    "agents": [],
}

# Built-in subagents. A workspace or user agent of the same name takes
# priority over a built-in (customization-discovery), so it would replace it.
ANTIGRAVITY_BUILTIN_AGENT_NAMES: frozenset[str] = frozenset(
    {"research", "browser", "image-generator", "self"}
)

_NAME_RE = re.compile(r"[a-z0-9_-]+")
_TOOLS_HINT = "Documented Antigravity tool names: " + ", ".join(sorted(ANTIGRAVITY_AGENT_TOOLS))


def is_antigravity_agent_tool(value: object) -> bool:
    """Return True when *value* is a documented Antigravity tool name."""
    return isinstance(value, str) and value in ANTIGRAVITY_AGENT_TOOLS


def is_antigravity_agent_model(value: object) -> bool:
    """Return True for one of the documented model tiers, spelled as documented."""
    return isinstance(value, str) and value in ANTIGRAVITY_AGENT_MODELS


def antigravity_agent_problem(fm: dict, filename: str) -> str | None:
    """Return why APM must not deploy *fm* to Antigravity, or None."""
    return _restriction_problem(fm) or _identity_problem(fm, filename) or _capability_problem(fm)


def _differs_from_default(value: object, default: object) -> bool:
    if isinstance(default, bool):
        return value is not default
    return value != default


def _restriction_problem(fm: dict) -> str | None:
    rejected = restriction_keys(fm, FOREIGN_RESTRICTION_FIELDS)
    # Gemini's 'kind: remote' (A2A) agent has no Antigravity form; 'local' is
    # the plain agent and is dropped like any other foreign key.
    if fm.get("kind", "local") != "local":
        rejected.append(f"kind: {fm['kind']!r}")
    rejected += [
        f"{k}: {str(fm[k]).lower() if isinstance(fm[k], bool) else repr(fm[k])}"
        for k, default in ANTIGRAVITY_UNCARRIED_DEFAULTS.items()
        if k in fm and _differs_from_default(fm[k], default)
    ]
    if not rejected:
        return None
    return (
        f"field(s) {rejected!a} cannot be deployed to Antigravity: APM does not write "
        "them and dropping them would change what the agent may do. Fix: remove them, "
        "or keep this agent out of the antigravity target"
    )


def _identity_problem(fm: dict, filename: str) -> str | None:
    name = fm.get("name", filename)
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        return (
            "'name' must be a lowercase slug (a-z, 0-9, '-', '_'). "
            "Fix: set 'name', or rename the file to a slug"
        )
    # Antigravity identifies an agent by 'name', APM by file path; keeping them
    # equal lets APM see a clash with another agent file in the same folder.
    if name != filename:
        return (
            f"'name' {name!a} does not match the file name {filename!a}. "
            f"Fix: rename the source to {name}.agent.md, or remove 'name'"
        )
    if name in ANTIGRAVITY_BUILTIN_AGENT_NAMES:
        return (
            f"{name!a} is an Antigravity built-in subagent, which this agent would "
            "replace. Fix: rename the source agent"
        )
    description = fm.get("description")
    if not isinstance(description, str) or not description.strip():
        return "'description' is required. Fix: add a one-line 'description'"
    return None


def _capability_problem(fm: dict) -> str | None:
    if "tools" in fm:
        tools = fm["tools"]
        if not isinstance(tools, list):
            return "'tools' must be a list of Antigravity tool names"
        invalid = sorted({str(t) for t in tools if not is_antigravity_agent_tool(t)})
        if invalid:
            return (
                f"unsupported tool(s) {invalid!a}; APM does not map other providers' "
                "tool names. Fix: use Antigravity tool names, or omit 'tools' for "
                f"Antigravity's default tool set. {_TOOLS_HINT}"
            )
    if "model" in fm and not is_antigravity_agent_model(fm["model"]):
        return (
            "'model' must be one of 'inherit', 'flash' or 'pro'; APM does not map "
            "model names to tiers. Fix: use a tier, or omit 'model' to inherit"
        )
    return None


def antigravity_declared_names(agents_dir: Path) -> dict[str, set[str]]:
    """Map each ``name`` declared in *agents_dir* to the files declaring it.

    Reads the two forms Antigravity loads one level deep: ``<name>.md`` and
    ``<name>/agent.md``. A file without a readable ``name`` declares nothing,
    since Antigravity does not load it.
    """
    index: dict[str, set[str]] = {}
    if not agents_dir.is_dir():
        return index
    for entry in sorted(agents_dir.iterdir()):
        if entry.is_symlink():
            continue
        if entry.is_dir():
            candidate, label = entry / "agent.md", f"{entry.name}/agent.md"
        elif entry.name.endswith(".md"):
            candidate, label = entry, entry.name
        else:
            continue
        if candidate.is_symlink() or not candidate.is_file():
            continue
        for name in frontmatter_scalar_texts(candidate, "name"):
            index.setdefault(name, set()).add(label)
    return index


def antigravity_name_conflict(
    target: Path, name: str, name_index: dict[Path, dict[str, set[str]]] | None = None
) -> str | None:
    """Another agent file Antigravity loads from *target*'s folder under *name*.

    The index is built once per folder per integrate run; *target* itself is
    excluded, and APM-deployed agents declare their own stem.
    """
    index = name_index if name_index is not None else {}
    agents_dir = target.parent
    if agents_dir not in index:
        index[agents_dir] = antigravity_declared_names(agents_dir)
    owners = sorted(index[agents_dir].get(name, set()) - {target.name})
    if not owners:
        return None
    return (
        f"{name!a} is already declared by {owners[0]}, and Antigravity keeps one "
        f"agent per name. Fix: rename the source agent, or rename {owners[0]}"
    )
