"""Shape snapshots of every JSON document the CLI prints (#6310).

Each test drives the installed CLI in a hermetic project and checks the
document against a pinned shape: its top-level type, every key, which keys
are optional, and each value's type. Values themselves are free to change.
A removed or renamed key, an unknown key, or a changed type fails the test,
and every test proves that against a seeded rename and a seeded type change
of its own payload.

Shape notation: a dict pins its exact key set (a key ending in ``?`` is
optional); ``[spec]`` is a list whose every element matches *spec*; ``list``
is a list with unconstrained elements; a tuple is a union of types; ``None``
is JSON null.

SARIF (``apm audit --format sarif``) and the SBOM documents of
``apm lock export`` follow external standards and are not pinned here.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from apm_cli.deps.lockfile import LOCKFILE_NAME, LockedDependency, LockFile
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-DOC-json-output-shapes"),
]

_STR_OR_NULL = (str, None)

TARGET_ROW = {
    "target": str,
    "status": str,
    "source": _STR_OR_NULL,
    "deploy_dir": str,
    "needs": _STR_OR_NULL,
    "meta_target?": bool,
}
TARGETS = [TARGET_ROW]

EXPERIMENTAL = [
    {"name": str, "enabled": bool, "default": bool, "description": str, "source": str},
]

POLICY_STATUS = {
    "cache_age_human": str,
    "cache_age_seconds": (int, float, None),
    "cache_stale": bool,
    "cached": bool,
    "discovery_hint": _STR_OR_NULL,
    "enforcement": str,
    "error": _STR_OR_NULL,
    "extends_chain": [str],
    "fetch_error": _STR_OR_NULL,
    "outcome": str,
    "rule_counts": dict,
    "rule_summary": list,
    "scope": str,
    "source": str,
    "warnings": [str],
}

WHY = {
    "package": {
        "repo_url": str,
        "version": _STR_OR_NULL,
        "source": str,
        "is_direct": bool,
        "replacement?": dict,
    },
    "paths": [
        {"chain": [{"repo_url": str, "constraint": _STR_OR_NULL, "is_direct": bool}]},
    ],
}
WHY_NO_LOCKFILE = {"error": str}
WHY_AMBIGUOUS = {"error": str, "query": str, "matches": [str]}
WHY_NOT_INSTALLED = {"error": str, "query": str}

_PACK_ERROR = {"code": str, "message": str}
_PACK_COMMON = {
    "ok": bool,
    "dry_run": bool,
    "warnings": [str],
    "errors": [_PACK_ERROR],
    "metadata_enrichment": {"certifiable": bool, "outcomes": list},
    "marketplace": {"outputs": list},
    "bundle": ({"path": str, "files": [str]}, None),
}
PACK = {
    **_PACK_COMMON,
    "plugin_manifests": {"written": [str], "skipped": list, "dry_run": [str]},
    "version_alignment": (dict, None),
    "drift": (dict, None),
}
PACK_FAILURE = _PACK_COMMON

AUDIT_SCAN = {
    "version": str,
    "passed": bool,
    "exit_code": int,
    "summary": {
        "files_scanned": int,
        "files_affected": int,
        "critical": int,
        "warning": int,
        "info": int,
    },
    "findings": [
        {
            "severity": str,
            "file": str,
            "line?": int,
            "column?": int,
            "coordinate_space?": str,
            "decoded_line?": int,
            "decoded_column?": int,
            "codepoint": str,
            "category": str,
            "description": str,
            "pointer?": str,
        },
    ],
    "coverage?": {"complete": bool, "primitives": [dict]},
}
AUDIT_CI = {
    "passed": bool,
    "checks": [
        {
            "name": str,
            "passed": bool,
            "message": str,
            "details": list,
            "remediation?": dict,
            "remediations?": [dict],
        },
    ],
    "summary": {"total": int, "passed": int, "failed": int},
    "drift?": {"drift": list},
    "policy": {"enforced": bool, "source": _STR_OR_NULL, "enforcement": _STR_OR_NULL},
}
AUDIT_ERROR = {"ok": bool, "errors": [{"code": str, "message": str}]}

_LIST_HEADER = {"schema_version": int, "command": str, "apm_version": str, "ok": bool}
LIST = {
    **_LIST_HEADER,
    "scope_note": str,
    "context": {
        "roots": {"project": str, "user": str},
        "scopes": [str],
        "scopes_not_read": list,
        "harnesses": [str],
        "skipped": list,
        "target": _STR_OR_NULL,
        "profiles_applied": list,
        "name": _STR_OR_NULL,
    },
    "summary": {
        "items": int,
        "locations": int,
        "apm": {"ok": int, "modified": int, "missing": int, "orphaned": int, "unverifiable": int},
        "not_apm": int,
        "not_checked": int,
        "copies": {
            "total": int,
            "locked": int,
            "modified": int,
            "missing": int,
            "orphaned": int,
            "edits_not_tracked": int,
            "untracked": int,
            "not_checked": int,
            "project_scope": int,
            "user_scope": int,
        },
    },
    "items": [
        {
            "kind": str,
            "name": str,
            "scope": str,
            "description?": str,
            "source": {"layer": str, "owner": str, "tier": str, "where": str},
            "state": str,
            "locations": [
                {
                    "path": str,
                    "targets": list,
                    "harnesses": [
                        {
                            "harness": str,
                            "detected": bool,
                            "order": (int, None),
                            "order_rank": (int, None),
                        },
                    ],
                    "evidence": {"declared": str, "present": str, "content": str},
                    "status": str,
                    "package": _STR_OR_NULL,
                    "files": str,
                    "lock_target": _STR_OR_NULL,
                    "origin": str,
                },
            ],
        },
    ],
    "duplicates": list,
    "different_files": list,
    "coverage": [
        {"harness": str, "scope": str, "source": str, "status": str, "doc_url?": str},
    ],
    "not_visible": [{"harness": str, "channel": str, "os": [str], "doc_url": str}],
}
LIST_ERROR = {**_LIST_HEADER, "errors": [{"code": str, "message": str}]}

DISCOVERY = {
    "scope": str,
    "root": str,
    "manifest": str,
    "findings": [
        {
            "path": str,
            "kind": str,
            "status": str,
            "reason": str,
            "dependency": ({"path": str}, None),
        },
    ],
    "additions": [{"path": str}],
    "applied": bool,
}


def _type_name(spec: Any) -> str:
    return "null" if spec is None else getattr(spec, "__name__", type(spec).__name__)


def _mismatches(value: Any, spec: Any, where: str = "$") -> list[str]:
    """Every way *value* departs from *spec*; empty when the shape holds."""
    if isinstance(spec, tuple):
        if any(not _mismatches(value, option, where) for option in spec):
            return []
        return [f"{where}: {type(value).__name__} is none of {[_type_name(s) for s in spec]}"]
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            return [f"{where}: expected object, got {type(value).__name__}"]
        found: list[str] = []
        known = {key.rstrip("?") for key in spec}
        for key, child in spec.items():
            name = key.rstrip("?")
            if name in value:
                found += _mismatches(value[name], child, f"{where}.{name}")
            elif not key.endswith("?"):
                found.append(f"{where}: missing key {name!r}")
        found += [f"{where}: unknown key {key!r}" for key in value if key not in known]
        return found
    if isinstance(spec, list):
        if not isinstance(value, list):
            return [f"{where}: expected array, got {type(value).__name__}"]
        return [
            m for i, item in enumerate(value) for m in _mismatches(item, spec[0], f"{where}[{i}]")
        ]
    return _leaf_mismatches(value, spec, where)


def _leaf_mismatches(value: Any, spec: type | None, where: str) -> list[str]:
    """Check a JSON type or null, keeping booleans distinct from integers."""
    if spec is None:
        return [] if value is None else [f"{where}: expected null, got {type(value).__name__}"]
    if spec is int and isinstance(value, bool):
        return [f"{where}: expected int, got bool"]
    return [] if isinstance(value, spec) else [f"{where}: expected {_type_name(spec)}"]


def _seeded(payload: Any) -> tuple[Any, Any]:
    """The payload with its first key renamed, and with that key's value retyped."""
    holder = payload[0] if isinstance(payload, list) else payload
    key = next(iter(holder))
    renamed = {(f"{k}_renamed" if k == key else k): v for k, v in holder.items()}
    current = holder[key]
    other = next(c for c in ([1.5], {"x": 1}, 1.5, "x") if type(c) is not type(current))
    retyped = {**holder, key: other}
    if isinstance(payload, list):
        return [renamed, *payload[1:]], [retyped, *payload[1:]]
    return renamed, retyped


def _seeded_breaks(payload: Any, spec: Any) -> bool:
    """Negative control: a seeded rename and a seeded type change both fail the shape."""
    renamed, retyped = _seeded(payload)
    return bool(_mismatches(renamed, spec)) and bool(_mismatches(retyped, spec))


class _Cli:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.env = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.binary = str(apm_binary_path)
        self.project = self.env.work_root / "project"
        self.project.mkdir()
        (self.project / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, *args],
            cwd=self.project,
            env=dict(self.env.subprocess_env()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )

    def write(self, relative: str, text: str) -> None:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def lock(self, *deps: tuple[str, str, int, str | None]) -> None:
        lockfile = LockFile()
        for repo_url, version, depth, resolved_by in deps:
            lockfile.add_dependency(
                LockedDependency(
                    repo_url=repo_url, version=version, depth=depth, resolved_by=resolved_by
                )
            )
        (self.project / LOCKFILE_NAME).write_text(lockfile.to_yaml(), encoding="utf-8")


@pytest.mark.parametrize("args", [("--json",), ("--json", "--all")], ids=["default", "all"])
def test_targets_json_is_a_top_level_array_of_target_rows(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("targets", *args)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert isinstance(payload, list) and payload, result.stdout
    assert _mismatches(payload, TARGETS) == []
    assert _seeded_breaks(payload, TARGETS)


def test_experimental_list_json_is_a_top_level_array_of_flag_rows(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("experimental", "list", "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert isinstance(payload, list) and payload, result.stdout
    assert _mismatches(payload, EXPERIMENTAL) == []
    assert _seeded_breaks(payload, EXPERIMENTAL)


@pytest.mark.parametrize("flag", [("--json",), ("-o", "json")], ids=["json-flag", "output-json"])
def test_policy_status_json_keeps_its_report_shape(
    tmp_path: Path, apm_binary_path: Path, flag: tuple[str, ...]
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("policy", "status", *flag)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert _mismatches(payload, POLICY_STATUS) == []
    assert _seeded_breaks(payload, POLICY_STATUS)


def test_deps_why_json_keeps_its_explanation_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.lock(("acme/big-skills", "1.2.4", 1, None), ("acme/shared", "1.4.2", 2, "acme/big-skills"))

    result = cli.run("deps", "why", "shared", "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert _mismatches(payload, WHY) == []
    assert _seeded_breaks(payload, WHY)


@pytest.mark.parametrize(
    ("lock", "query", "code", "spec"),
    [
        (False, "shared", 2, WHY_NO_LOCKFILE),
        (True, "shared", 1, WHY_AMBIGUOUS),
        (True, "absent", 1, WHY_NOT_INSTALLED),
    ],
    ids=["no-lockfile", "ambiguous", "not-installed"],
)
def test_deps_why_json_errors_keep_their_payload_shape(
    tmp_path: Path, apm_binary_path: Path, lock: bool, query: str, code: int, spec: dict
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    if lock:
        cli.lock(("acme/shared", "1.0.0", 1, None), ("other/shared", "2.0.0", 1, None))

    result = cli.run("deps", "why", query, "--json")

    assert result.returncode == code, result.stdout + result.stderr
    assert result.stdout == ""
    payload = json.loads(result.stderr.strip().splitlines()[-1])
    assert _mismatches(payload, spec) == []
    assert _seeded_breaks(payload, spec)


@pytest.mark.parametrize("args", [("--json",), ("--json", "--dry-run")], ids=["write", "dry-run"])
def test_pack_json_keeps_its_envelope_shape(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm.yml", "name: demo\nversion: 1.0.0\ntargets: [claude]\n")
    cli.write(".apm/skills/hello/SKILL.md", "---\nname: hello\ndescription: hi\n---\nbody\n")

    result = cli.run("pack", *args)

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert _mismatches(payload, PACK) == []
    assert _seeded_breaks(payload, PACK)


def test_pack_json_failure_keeps_its_error_envelope_shape(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("pack", "--json")

    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["errors"], result.stdout
    assert _mismatches(payload, PACK_FAILURE) == []
    assert _seeded_breaks(payload, PACK_FAILURE)


@pytest.mark.parametrize("hidden", [False, True], ids=["clean", "finding"])
def test_audit_json_keeps_its_scan_report_shape(
    tmp_path: Path, apm_binary_path: Path, hidden: bool
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    body = "hid\u200bden\n" if hidden else "plain\n"
    cli.write(".apm/instructions/x.instructions.md", f'---\napplyTo: "**"\n---\n{body}')

    result = cli.run("audit", "--format", "json", "--file", ".apm/instructions/x.instructions.md")

    assert result.returncode == (2 if hidden else 0), result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert bool(payload["findings"]) is hidden
    assert _mismatches(payload, AUDIT_SCAN) == []
    assert _seeded_breaks(payload, AUDIT_SCAN)


def test_audit_ci_json_keeps_its_check_report_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("audit", "--ci", "--format", "json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert _mismatches(payload, AUDIT_CI) == []
    assert _seeded_breaks(payload, AUDIT_CI)


def test_audit_json_unexpected_error_keeps_its_error_envelope_shape(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write(LOCKFILE_NAME, 'lockfile_version: "1"\ndependencies:\n- 5\n')

    result = cli.run("audit", "--ci", "--format", "json")

    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert _mismatches(payload, AUDIT_ERROR) == []
    assert _seeded_breaks(payload, AUDIT_ERROR)


def test_list_json_keeps_its_document_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write(".claude/skills/x/SKILL.md", "---\nname: x\ndescription: x\n---\nx\n")

    result = cli.run("list", "--format", "json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["items"], result.stdout
    assert _mismatches(payload, LIST) == []
    assert _seeded_breaks(payload, LIST)


def test_list_json_error_keeps_its_document_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("list", "--format", "json", "--target", "bogus")

    assert result.returncode == 2, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert _mismatches(payload, LIST_ERROR) == []
    assert _seeded_breaks(payload, LIST_ERROR)


def test_discovery_report_json_keeps_its_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write(".claude/skills/x/SKILL.md", "---\nname: x\ndescription: x\n---\nx\n")
    cli.write("CLAUDE.md", "Use x.\n")

    result = cli.run("init", "--discover", "--format", "json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["findings"], result.stdout
    assert _mismatches(payload, DISCOVERY) == []
    assert _seeded_breaks(payload, DISCOVERY)
