"""The installed ``apm list`` attributes an APM-enabled Claude plugin and nothing else (#6764).

A project holds a Claude Code plugin the lock records (``native_plugin``) and a
plugin enabled by hand, next to Copilot and Cursor content. The fix changes one
row: the Claude settings entry APM enabled names its package. Every other row,
section and total stays byte-identical to the pre-fix output recorded in
``goldens/list_native_plugin_attribution_prefix.json`` (captured with #6766's
src reverted, from this same world).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.native_plugins.record import NativePluginRecord
from apm_cli.native_plugins.scopes import PROJECT_MARKETPLACE_PATH
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

GOLDEN = Path(__file__).parent / "goldens" / "list_native_plugin_attribution_prefix.json"
_MARKETPLACE = "apm-p-2f4bb778"
_ENABLED = {f"commit-commands@{_MARKETPLACE}": True, "hand-made@users-market": True}
_CLAUDE_SETTINGS = ".claude/settings.json"


def build_world(root: Path) -> tuple[Path, dict[str, str]]:
    """The project and env: an APM-recorded and a hand-enabled plugin, plus other harnesses."""
    isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
    project = isolated.work_root / "project"
    (project / ".agents" / "plugins" / "commit-commands").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude, copilot, cursor]\n"
        "dependencies:\n  apm:\n    - acme/commit-commands\n",
        "utf-8",
    )
    row = LockedDependency.from_dependency_ref(
        DependencyReference.parse("acme/commit-commands"),
        resolved_commit="a" * 40,
        depth=1,
        resolved_by=None,
    )
    row.native_plugin = NativePluginRecord(
        "commit-commands", "sha256:" + "0" * 64, _MARKETPLACE, PROJECT_MARKETPLACE_PATH
    )
    lock = LockFile()
    lock.add_dependency(row)
    lock.write(project / "apm.lock.yaml")
    files = {
        _CLAUDE_SETTINGS: json.dumps({"enabledPlugins": _ENABLED}, indent=2),
        ".github/copilot/settings.json": json.dumps({"enabledPlugins": _ENABLED}, indent=2),
        ".claude/commands/hello.md": "Say hello.\n",
        ".github/instructions/style.instructions.md": "---\napplyTo: '**'\n---\nUse names.\n",
        ".cursor/rules/style.mdc": "---\nalwaysApply: true\n---\nUse names.\n",
    }
    for rel, text in files.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, "utf-8")
    env = isolated.subprocess_env()
    for name in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILD_ID", "GITLAB_CI", "BUILDKITE"):
        env.pop(name, None)
    return project, env


def listed(binary: str, project: Path, env: dict[str, str]) -> dict:
    """Normalized ``apm list`` text and ``apm list -f json`` of *project*."""
    out = {}
    for key, args in (("text", ()), ("json", ("-f", "json"))):
        result = subprocess.run(
            [binary, "list", *args],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        out[key] = result.stdout
    roots = _roots(project, Path(env["HOME"]))
    # JSON is decoded first, so escaped separators never hide a root (Windows).
    data = _masked_value(json.loads(out["json"]), roots)
    data.pop("apm_version")
    return {"text": _masked(out["text"], roots), "json": data}


def _roots(project: Path, home: Path) -> list[tuple[str, str]]:
    """Every spelling of the two roots, longest first, with its mark."""
    forms = []
    for path, mark in ((project, "<PROJECT>"), (home, "<HOME>")):
        for form in {str(path), str(path.resolve()), os.path.realpath(path)}:
            forms += [(form, mark), (form.replace("\\", "/"), mark)]
    return sorted(set(forms), key=lambda pair: len(pair[0]), reverse=True)


def _masked(text: str, roots: list[tuple[str, str]]) -> str:
    for form, mark in roots:
        text = text.replace(form, mark)
    return text


def _masked_value(value, roots: list[tuple[str, str]]):
    if isinstance(value, dict):
        return {key: _masked_value(item, roots) for key, item in value.items()}
    if isinstance(value, list):
        return [_masked_value(item, roots) for item in value]
    if isinstance(value, str):
        masked = _masked(value, roots)
        return masked.replace("\\", "/") if masked.startswith(("<PROJECT>", "<HOME>")) else masked
    return value


def _sections(text: str) -> list[str]:
    return [block for block in text.split("\n\n") if block.strip()]


def _is_claude_plugin(item: dict) -> bool:
    return item["kind"] == "plugin" and item["source"].get("where") == _CLAUDE_SETTINGS


def test_list_attributes_only_the_apm_enabled_claude_plugin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env = build_world(tmp_path / "world")
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))

    now = listed(str(apm_binary_path), project, env)
    text, data = now["text"], now["json"]

    # The fix: the entry APM enabled names its package; the hand-enabled one stays untracked.
    claude_sections = [s for s in _sections(text) if s.startswith("./.claude/settings")]
    assert len(claude_sections) == 1, f"no Claude settings section in apm list:\n{text}"
    section = claude_sections[0]
    (row,) = [line for line in section.splitlines() if line.lstrip().startswith("commit-commands")]
    assert "edits not tracked" in row and "commit-commands@aaaaaaa" in row, text
    assert "Edits not tracked (project-scope plugins): commit-commands" in text, text
    claude = {item["name"]: item for item in data["items"] if _is_claude_plugin(item)}
    (location,) = claude["commit-commands"]["locations"]
    assert (location["status"], location["package"]) == (
        "edits not tracked",
        "commit-commands@aaaaaaa",
    ), claude
    assert claude["commit-commands"]["source"]["package"] == "acme/commit-commands", claude
    (hand,) = claude["hand-made"]["locations"]
    assert (hand["status"], hand["package"]) == ("untracked", None), claude

    # Everything else is the pre-fix output, byte for byte: every row and section of
    # another harness (the header's example name and the totals block aside), and the
    # totals once the Claude settings entries are taken out of both sides.
    others = [item for item in data["items"] if not _is_claude_plugin(item)]
    before = [item for item in golden["json"]["items"] if not _is_claude_plugin(item)]
    # The one named change: pre-fix, the Claude and Copilot entries of one plugin id
    # folded into one row, so each Copilot plugin row was its name's "only copy". Now
    # the Claude entry is its own row, and the Copilot row has a sibling it does not
    # compare. Pinned here, never masked.
    assert _copilot_plugin_files(before) == {
        "commit-commands": "only copy",
        "hand-made": "only copy",
    }
    assert _copilot_plugin_files(others) == {
        "commit-commands": "not compared",
        "hand-made": "not compared",
    }
    assert json.dumps(_without_copilot_plugin_files(others), sort_keys=True) == json.dumps(
        _without_copilot_plugin_files(before), sort_keys=True
    )
    assert _other_sections(text) == _other_sections(golden["text"]), text
    assert _totals_without_claude(data) == _totals_without_claude(golden["json"]), data
    # The text footer prints the same totals: its untracked count is the JSON one.
    assert _footer_untracked(text) == data["summary"]["copies"]["untracked"], text
    assert _footer_untracked(golden["text"]) == golden["json"]["summary"]["copies"]["untracked"]


def _copilot_plugins(items: list[dict]) -> list[dict]:
    return [
        item
        for item in items
        if item["kind"] == "plugin"
        and item["source"].get("where") == ".github/copilot/settings.json"
    ]


def _copilot_plugin_files(items: list[dict]) -> dict[str, str]:
    return {item["name"]: item["locations"][0]["files"] for item in _copilot_plugins(items)}


def _without_copilot_plugin_files(items: list[dict]) -> list[dict]:
    copied = json.loads(json.dumps(items))
    for item in _copilot_plugins(copied):
        for location in item["locations"]:
            location.pop("files")
    return copied


def _other_sections(text: str) -> list[str]:
    """Sections of other harnesses: not the header, the Claude settings or the totals."""
    sections = _sections(text)[1:]
    return [s for s in sections if not s.startswith(("./.claude/settings", "[+]", "[i]"))]


def _totals_without_claude(data: dict) -> dict:
    """The whole summary, less what each Claude settings plugin entry adds to it."""
    summary = json.loads(json.dumps(data["summary"]))
    copies, apm = summary["copies"], summary["apm"]
    for item in data["items"]:
        if not _is_claude_plugin(item):
            continue
        summary["items"] -= 1
        for location in item["locations"]:
            summary["locations"] -= 1
            copies["total"] -= 1
            copies["project_scope"] -= 1
            copies[location["status"].replace(" ", "_")] -= 1
            if location["status"] == "untracked":
                summary["not_apm"] -= 1
            elif location["status"] == "edits not tracked":
                apm["unverifiable"] -= 1
    return summary


def _footer_untracked(text: str) -> int:
    """The untracked count the text totals footer prints."""
    (line,) = [line for line in text.splitlines() if "untracked (no APM package)." in line]
    return int(line.split()[0])
