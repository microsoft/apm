"""Read-only index of the primitives one package tree deploys (#6331).

``apm update`` compares two of these, the package copy it replaces and the
copy resolve fetched, to list the primitives a bump adds, removes and changes.
Each primitive kind is found through its integrator's own discovery, so the
index can never name a file the deploy would not. Reading never follows a
link: a linked file is indexed by its link text, a linked folder member is
skipped, and nothing outside the package root is read.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from apm_cli.utils.path_security import PathTraversalError, ensure_path_within

# Kind -> the plural label the update plan prints, in `apm list` section order.
KIND_LABELS: dict[str, str] = {
    "skill": "skills",
    "agent": "agents",
    "instruction": "instructions",
    "prompt": "prompts",
    "hook": "hooks",
    "mcp": "MCP servers",
}

PrimitiveIndex = dict[tuple[str, str], str]


def _strip(name: str, *suffixes: str) -> str:
    for suffix in suffixes:
        if name.endswith(suffix) and name != suffix:
            return name[: -len(suffix)]
    return name


def _file_digest(root: Path, path: Path) -> str | None:
    """sha256 over the package-relative path and its bytes; a link hashes its text."""
    try:
        ensure_path_within(path.parent, root)
        relative = path.relative_to(root).as_posix().encode("utf-8")
        payload = (b"link:" + str(path.readlink()).encode("utf-8")) if path.is_symlink() else None
        if payload is None:
            payload = path.read_bytes()
    except (OSError, ValueError, PathTraversalError):
        return None
    return hashlib.sha256(relative + b"\0" + payload).hexdigest()


def _folder_digest(root: Path, folder: Path) -> str | None:
    from apm_cli.utils.content_hash import compute_package_hash

    try:
        ensure_path_within(folder, root)
        if folder.is_symlink():
            return _file_digest(root, folder)
        return compute_package_hash(folder, framed=True)
    except (OSError, ValueError, PathTraversalError):
        return None


def _skills(root: Path, name: str) -> PrimitiveIndex:
    from apm_cli.integration.skill_integrator import SkillIntegrator

    if (root / "SKILL.md").is_file():
        digest = _folder_digest(root, root)
        return {("skill", name): digest} if digest else {}
    found: PrimitiveIndex = {}
    for skill, folder in sorted(SkillIntegrator.skill_source_paths(root).items()):
        digest = _folder_digest(root, folder)
        if digest:
            found[("skill", skill)] = digest
    return found


def _files(root: Path) -> PrimitiveIndex:
    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.instruction_integrator import InstructionIntegrator
    from apm_cli.integration.prompt_integrator import PromptIntegrator

    sources = (
        ("agent", AgentIntegrator().find_agent_files(root), (".agent.md", ".md")),
        (
            "instruction",
            InstructionIntegrator().find_instruction_files(root),
            (".instructions.md",),
        ),
        ("prompt", PromptIntegrator().find_prompt_files(root), (".prompt.md",)),
        ("hook", HookIntegrator().find_hook_files(root), (".json",)),
    )
    found: PrimitiveIndex = {}
    for kind, paths, suffixes in sources:
        for path in sorted(paths):
            digest = _file_digest(root, Path(path))
            if digest:
                found[(kind, _strip(Path(path).name, *suffixes))] = digest
    return found


def _mcp_servers(root: Path) -> PrimitiveIndex:
    from apm_cli.core.scope import manifest_file
    from apm_cli.utils.yaml_io import load_yaml

    manifest = manifest_file(root)
    if manifest.is_symlink() or not manifest.is_file():
        return {}
    try:
        data = load_yaml(manifest) or {}
    except Exception:
        return {}
    entries = ((data.get("dependencies") or {}) if isinstance(data, dict) else {}).get("mcp")
    found: PrimitiveIndex = {}
    for entry in entries if isinstance(entries, list) else ():
        name = entry if isinstance(entry, str) else (entry or {}).get("name")
        if isinstance(name, str) and name:
            canonical = json.dumps(entry, sort_keys=True, default=str).encode("utf-8")
            found[("mcp", name)] = hashlib.sha256(canonical).hexdigest()
    return found


def package_primitive_index(package_path: Path, name: str) -> PrimitiveIndex:
    """Return ``{(kind, name): digest}`` for every primitive *package_path* deploys.

    *name* names a package that is itself one skill (a root ``SKILL.md``).
    """
    root = Path(package_path)
    if root.is_symlink() or not root.is_dir():
        return {}
    return {**_skills(root, name), **_files(root), **_mcp_servers(root)}
