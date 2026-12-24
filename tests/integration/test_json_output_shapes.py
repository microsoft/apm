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
is JSON null; any other value (``1``) pins that exact value and type.

Every document whose top level is an object carries ``"schema_version": 1``;
the two top-level arrays keep their bare shape with an implicit version 1.

SARIF (``apm audit --format sarif``) and the SBOM documents of
``apm lock export`` follow external standards and are not pinned here.
"""

from __future__ import annotations

import json
import os
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.deps.lockfile import LOCKFILE_NAME, LockedDependency, LockFile
from apm_cli.utils.content_hash import compute_file_hash
from tests.integration._target_compile_kit import write_package, write_project
from tests.utils.audit_ci_schema import audit_ci_schema_errors
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_gitlab_policy_https_fixture import local_gitlab_policy_fixture
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-DOC-json-output-shapes"),
]

_STR_OR_NULL = (str, None)
_V1 = {"schema_version": 1}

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
    **_V1,
    "cache_age_human": str,
    "cache_age_seconds": (int, float, None),
    "cache_stale": bool,
    "cached": bool,
    "discovery_hint": _STR_OR_NULL,
    "enforcement": str,
    "error": _STR_OR_NULL,
    "extends_chain": [str],
    "fetch_error": _STR_OR_NULL,
    "layers": [{"layer": str, "source": str, "state": str}],
    "outcome": str,
    "rule_counts": {},
    "rule_summary": [str],
    "scope": str,
    "source": str,
    "warnings": [str],
}
POLICY_WITH_RULES = {
    **POLICY_STATUS,
    "rule_counts": {
        "dependencies_deny": int,
        "dependencies_allow": int,
        "dependencies_require": int,
        "mcp_deny": int,
        "mcp_allow": int,
        "mcp_transports_allowed": int,
        "compilation_strategy_enforced": int,
        "compilation_target_enforced": int,
        "compilation_targets_allowed": int,
        "manifest_required_fields": int,
        "unmanaged_files_directories": int,
    },
}

_REPLACEMENT = {
    "source": ({"path": str}, {"git": str, "ref": str, "path?": str}),
    "requests": [
        {
            "parent": _STR_OR_NULL,
            "ref": _STR_OR_NULL,
            "skills": ([str], None),
            "targets": ([str], None),
            "dev": bool,
            "alias": _STR_OR_NULL,
        },
    ],
}
WHY = {
    **_V1,
    "package": {
        "repo_url": str,
        "version": _STR_OR_NULL,
        "source": str,
        "is_direct": bool,
        "replacement?": _REPLACEMENT,
    },
    "paths": [
        {"chain": [{"repo_url": str, "constraint": _STR_OR_NULL, "is_direct": bool}]},
    ],
}
WHY_NO_LOCKFILE = {**_V1, "error": str}
WHY_AMBIGUOUS = {**_V1, "error": str, "query": str, "matches": [str]}
WHY_NOT_INSTALLED = {**_V1, "error": str, "query": str}

_PACK_ERROR = {"code": str, "message": str}
_MARKETPLACE_OUTPUT = {
    "format": str,
    "path": str,
    "added": int,
    "updated": int,
    "unchanged": int,
    "skipped": int,
}
_VERSION_ALIGNMENT = {
    "strategy": str,
    "expected": _STR_OR_NULL,
    "ok": bool,
    "packages": [{"path": str, "version": _STR_OR_NULL, "ok": bool, "reason": str}],
}
# A diff can add or remove a whole subtree, not just a scalar.
_JSON_VALUE = (str, int, float, bool, dict, list, None)
_DRIFT_OUTPUT = {
    "format": str,
    "path": str,
    "status": str,
    "differences": [{"path": str, "old": _JSON_VALUE, "new": _JSON_VALUE}],
    "metadata_warnings": [str],
}
_LOCK_CHECK = {
    "lockfile": _STR_OR_NULL,
    "verified": [str],
    "mismatched": [str],
    "not_verified": [str],
    "entries": [
        {
            "package": str,
            "status": str,
            "source": _STR_OR_NULL,
            "catalog_commit": _STR_OR_NULL,
            "lock_commit": _STR_OR_NULL,
        }
    ],
}
_PACK_COMMON = {
    **_V1,
    "ok": bool,
    "dry_run": bool,
    "warnings": [str],
    "errors": [_PACK_ERROR],
    "metadata_enrichment": {
        "certifiable": bool,
        "outcomes": [{"package": str, "status": str, "cause?": str}],
    },
    "marketplace": {"outputs": [_MARKETPLACE_OUTPUT]},
    "bundle": ({"path": str, "files": [str]}, None),
}
PACK = {
    **_PACK_COMMON,
    "plugin_manifests": {"written": [str], "skipped": [str], "dry_run": [str]},
    "version_alignment": (_VERSION_ALIGNMENT, None),
    "drift": ({"ok": bool, "outputs": [_DRIFT_OUTPUT]}, None),
    "lock_check": (_LOCK_CHECK, None),
}
# A --strict-lock refusal (exit 6) also reports the lock comparison.
PACK_FAILURE = {**_PACK_COMMON, "lock_check?": _LOCK_CHECK}

_FINDING = {"severity": str, "file": str, "category": str, "description": str}
_CONTENT = {**_FINDING, "codepoint": str}
_PHYSICAL = {**_CONTENT, "line": int, "column": int}
_DECODED = {
    **_CONTENT,
    "coordinate_space": str,
    "decoded_line": int,
    "decoded_column": int,
    "pointer": str,
}
_OWNER = {
    **_FINDING,
    "locator": {
        "key": str,
        "kind": str,
        "target": str,
        "value": str,
        "runtime": _STR_OR_NULL,
        "scope": str,
    },
    "owners": [str],
    "active_owner": str,
    "invalid_owners": [str],
    "invalid_active_owner": _STR_OR_NULL,
    "remediation": str,
}
_PRIMITIVE = {
    "file": str,
    "target": str,
    "kind": str,
    "pointer": str,
    "tracked": bool,
    "status": str,
    "diagnostic": _STR_OR_NULL,
    "strippable": bool,
    "owned_entry": bool,
}
AUDIT_SCAN = {
    **_V1,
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
    "findings": [(_PHYSICAL, _DECODED, _OWNER)],
    "coverage?": {"complete": bool, "primitives": [_PRIMITIVE]},
}
_REMEDIATION = {"id": str, "command": str, "fixes": str, "before?": str, "then?": str}
AUDIT_CI_REFUSAL = {
    **_V1,
    "passed": bool,
    # False when a check or the audit left a part unexamined (#7358).
    "complete": bool,
    "not_run?": [{"subject": str, "reason": str}],
    "checks": [
        {
            "content_findings?": [(_PHYSICAL, _DECODED)],
            "primitive_coverage?": [_PRIMITIVE],
            "name": str,
            "passed": bool,
            "warned?": bool,
            "message": str,
            "details": [str],
            "remediation?": _REMEDIATION,
            "remediations?": [_REMEDIATION],
            "not_run?": [{"subject": str, "reason": str}],
        },
    ],
    "summary": {"total": int, "passed": int, "failed": int, "warned": int, "not_run": int},
}
# One row per failed or warned policy violation and triggering rule (#6000).
_POLICY_ATTRIBUTION = {
    "detail_index": (int, None),
    "rule": _STR_OR_NULL,
    "basis": str,
    "sources": [int],
}
AUDIT_CI = {
    **AUDIT_CI_REFUSAL,
    "checks": [{**AUDIT_CI_REFUSAL["checks"][0], "policy_attribution?": [_POLICY_ATTRIBUTION]}],
    "drift?": {"drift": [{"path": str, "kind": str, "package": str, "inline_diff": str}]},
    "policy": {
        "enforced": bool,
        "source": _STR_OR_NULL,
        "enforcement": _STR_OR_NULL,
        "chain?": [str],
    },
}
AUDIT_ERROR = {**_V1, "ok": bool, "errors": [{"code": str, "message": str}]}

_LIST_HEADER = {"schema_version": int, "command": str, "apm_version": str, "ok": bool}
_LIST_SOURCE = {
    "layer": str,
    "owner": str,
    "tier": str,
    "where?": str,
    "package?": str,
    "profile?": str,
    "plugin_id?": str,
    "record_kind?": str,
    "declared_in?": str,
    "locked?": {"ref?": str, "commit?": str, "version?": str},
    "self_reported?": {
        "github-repo?": str,
        "github-ref?": str,
        "github-tree-sha?": str,
        "github-path?": str,
        "github-pinned?": str,
        "local-path?": str,
    },
}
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
            "personal": int,
            "modified": int,
            "missing": int,
            "orphaned": int,
            "edits_not_tracked": int,
            "kept": int,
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
            "mcp?": (
                {"transport": str, "arg_count": int, "env_keys": [str]},
                {"transport": str, "url_origin": _STR_OR_NULL, "header_keys": [str]},
                {"transport": str},
            ),
            "source": _LIST_SOURCE,
            # A personal harness's receipt-only copy (#6608 F1): pinned to true, else absent.
            "personal?": True,
            "state": str,
            "locations": [
                {
                    "path": str,
                    "entry?": str,
                    "targets": [str],
                    "harnesses": [
                        {
                            "harness": str,
                            "detected": bool,
                            "order": (int, None),
                            "order_rank": (int, None),
                            "rule_url?": str,
                        },
                    ],
                    "evidence": {
                        "declared": str,
                        "present": str,
                        "content": str,
                        "configured?": str,
                        "content_check?": str,
                        "evidence_source?": str,
                        "reason?": str,
                    },
                    "status": str,
                    "package": _STR_OR_NULL,
                    "files": str,
                    "lock_target": ([str], None),
                    "origin": str,
                },
            ],
        },
    ],
    "duplicates": [{"kind": str, "name": str, "count": int}],
    "different_files": [str],
    "coverage": [
        {
            "harness": str,
            "scope": str,
            "source": str,
            "status": str,
            "doc_url?": str,
            "reason?": str,
        },
    ],
    "not_visible": [{"harness": str, "channel": str, "os": [str], "doc_url": str}],
}
LIST_GLOBAL = {**LIST, "context": {**LIST["context"], "roots": {"user": str}}}
LIST_ERROR = {**_LIST_HEADER, "errors": [{"code": str, "message": str}]}

# #2070: apm outdated / apm deps list share the apm list envelope, payload under "data".
_ERRORS = [{"code": str, "message": str, "package?": _STR_OR_NULL}]
OUTDATED_ROW = {
    "package": str,
    "lock_key": str,
    "status": str,
    "basis": _STR_OR_NULL,
    "current": _STR_OR_NULL,
    "wanted": _STR_OR_NULL,
    "latest": _STR_OR_NULL,
    "locked": {"version": _STR_OR_NULL, "ref": _STR_OR_NULL, "commit": _STR_OR_NULL},
    "source": _STR_OR_NULL,
    "outside_constraint": bool,
    "replacement": bool,
    "available_tags": [str],
    "reason": _STR_OR_NULL,
}
OUTDATED = {
    **_LIST_HEADER,
    "data": {
        "scope": str,
        "coverage": {"locked": int, "compared": int, "not_compared": int, "complete": bool},
        "summary": {
            "outdated": int,
            "up-to-date": int,
            "unknown": int,
            "not-comparable": int,
            "skipped": int,
            "origin-conflict": int,
            "access-denied": int,
        },
        "packages": [OUTDATED_ROW],
    },
    "errors?": _ERRORS,
}
JSON_ERROR = {**_LIST_HEADER, "errors": _ERRORS}
_UPDATE_PIN = {"ref": _STR_OR_NULL, "commit": _STR_OR_NULL}
UPDATE_CHANGE = {
    "package": str,
    "lock_key": str,
    "action": str,
    "from": _UPDATE_PIN,
    "to": _UPDATE_PIN,
    "observed": _STR_OR_NULL,
}
UPDATE = {
    **_LIST_HEADER,
    "data": {
        "scope": str,
        "selected": [str],
        "dry_run": bool,
        "assume_yes": bool,
        "outcome": str,
        "plan": {"available": bool, "changes": [UPDATE_CHANGE], "unchanged": int},
        "observed": {"applied": int, "not-applied": int, "unknown": int, "attempted": bool},
        "cache_restored": bool,
    },
    "errors?": _ERRORS,
}
DEPS_LIST_PACKAGE = {
    "name": str,
    "version": _STR_OR_NULL,
    "source": str,
    "orphaned": bool,
    "insecure": bool,
    "insecure_via": _STR_OR_NULL,
    "primitives": {"prompts": int, "instructions": int, "agents": int, "skills": int, "hooks": int},
    "mcp_servers": (int, None),
    "targets": {"evidence": str, "names": [str], "notes": [str]},
}
DEPS_LIST = {
    **_LIST_HEADER,
    "data": {
        "filters": {"insecure": bool},
        "complete": bool,
        "scopes": [
            {
                "scope": str,
                "installed": bool,
                "packages": [DEPS_LIST_PACKAGE],
                "orphaned": [str],
                "uninspected": [str],
            }
        ],
    },
}

DISCOVERY = {
    **_V1,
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


def _leaf_mismatches(value: Any, spec: Any, where: str) -> list[str]:
    """Check a JSON type, null or pinned value, keeping booleans distinct from integers."""
    if spec is None:
        return [] if value is None else [f"{where}: expected null, got {type(value).__name__}"]
    if not isinstance(spec, type):
        if type(value) is type(spec) and value == spec:
            return []
        return [f"{where}: expected {spec!r}, got {value!r}"]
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


def _assert_nested_breaks(payload: dict, spec: dict, *path: str | int) -> None:
    """Mutate a populated row through the enclosing report, not a detached subshape."""
    changed = deepcopy(payload)
    parent: Any = changed
    for key in path[:-1]:
        parent = parent[key]
    for mutation in _seeded(parent[path[-1]]):
        parent[path[-1]] = mutation
        assert _mismatches(changed, spec), (path, mutation)


class _Cli:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.env = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.binary = str(apm_binary_path)
        self.project = self.env.work_root / "project"
        self.project.mkdir()
        (self.project / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")

    def run(
        self, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, *args],
            cwd=self.project,
            env=self.env.subprocess_env() if env is None else env,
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

    def record_skill(self, *, missing_owner: bool = False) -> None:
        """Record the same deployment with or without its owning dependency."""
        owner = "acme/tools"
        path = ".agents/skills/demo/SKILL.md"
        self.write(path, "---\nname: demo\ndescription: Demo\n---\nDemo\n")
        lock = LockFile()
        if not missing_owner:
            lock.add_dependency(
                LockedDependency(
                    repo_url=owner, version="1.0.0", resolved_ref="v1.0.0", resolved_commit="a" * 40
                )
            )
        locator = DeploymentLocator(LocatorKind.PROJECT_RELATIVE, "copilot", path, None, "project")
        record = DeploymentRecord(locator, (owner,), owner, compute_file_hash(self.project / path))
        DeploymentLedgerCodec.apply_to_lockfile(DeploymentLedger({locator.key: record}), lock)
        lock.write(self.project / LOCKFILE_NAME)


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


def test_policy_status_json_with_local_rules(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write(
        "apm-policy.yml",
        "name: demo\nversion: 1.0.0\nenforcement: block\ndependencies:\n  deny: ['acme/*']\n",
    )
    result = cli.run(
        "policy", "status", "--policy-source", str(cli.project / "apm-policy.yml"), "--json"
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["rule_counts"] and payload["rule_summary"]
    assert _mismatches(payload, POLICY_WITH_RULES) == []
    assert _seeded_breaks(payload, POLICY_WITH_RULES)
    assert _seeded_breaks(payload["rule_counts"], POLICY_WITH_RULES["rule_counts"])
    assert _mismatches({**payload, "rule_summary": [False]}, POLICY_WITH_RULES)


def test_deps_why_json_keeps_its_explanation_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.lock(("acme/big-skills", "1.2.4", 1, None), ("acme/shared", "1.4.2", 2, "acme/big-skills"))

    result = cli.run("deps", "why", "shared", "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert _mismatches(payload, WHY) == []
    assert _seeded_breaks(payload, WHY)


@pytest.mark.parametrize(
    "source",
    [
        {"path": "../fork"},
        {"git": "https://github.com/acme/fork.git", "path": "packages/tool", "ref": "stable"},
    ],
    ids=["local", "git"],
)
def test_deps_why_json_replacement(
    tmp_path: Path, apm_binary_path: Path, source: dict[str, str]
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    lock = LockFile(
        replacements=[{"for": {"git": "https://github.com/acme/tool.git"}, "with": source}]
    )
    request = {
        "parent": None,
        "ref": "main",
        "dev": False,
        "alias": None,
        "skills": ["review"],
        "targets": ["claude"],
    }
    lock.add_dependency(
        LockedDependency.from_dict(
            {
                "repo_url": "acme/tool",
                "depth": 1,
                "replacement": {"source": source, "requests": [request]},
            }
        )
    )
    lock.write(cli.project / LOCKFILE_NAME)
    result = cli.run("deps", "why", "tool", "--json")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    replacement = payload["package"]["replacement"]
    assert replacement["source"] and replacement["requests"]
    assert _mismatches(payload, WHY) == []
    assert _seeded_breaks(payload, WHY)
    _assert_nested_breaks(payload, WHY, "package", "replacement", "source")
    _assert_nested_breaks(payload, WHY, "package", "replacement", "requests", 0)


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


def test_pack_json_marketplace_checks(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write(
        "apm.yml",
        "name: demo\nversion: 1.0.0\ndescription: Catalog\n"
        "marketplace:\n  owner: {name: Acme}\n  outputs: {copilot: {}}\n"
        "  packages:\n    - name: tool\n      source: ./plugins/tool\n"
        "      description: Tool\n      version: 1.0.0\n",
    )
    cli.write("plugins/tool/apm.yml", "name: tool\nversion: 1.0.0\ndescription: Tool\n")
    cli.write(".github/plugin/marketplace.json", '{"name":"outdated"}\n')
    result = cli.run(
        "pack", "--json", "--offline", "--dry-run", "--check-versions", "--check-clean"
    )
    assert result.returncode == 4, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["metadata_enrichment"]["outcomes"] and payload["marketplace"]["outputs"]
    assert (
        payload["version_alignment"]["packages"] and payload["drift"]["outputs"][0]["differences"]
    )
    assert _mismatches(payload, PACK) == []
    assert _seeded_breaks(payload, PACK)
    _assert_nested_breaks(payload, PACK, "metadata_enrichment", "outcomes", 0)
    _assert_nested_breaks(payload, PACK, "marketplace", "outputs", 0)
    _assert_nested_breaks(payload, PACK, "version_alignment", "packages", 0)
    _assert_nested_breaks(payload, PACK, "drift", "outputs", 0)
    _assert_nested_breaks(payload, PACK, "drift", "outputs", 0, "differences", 0)
    assert payload["lock_check"]["entries"]
    _assert_nested_breaks(payload, PACK, "lock_check")
    _assert_nested_breaks(payload, PACK, "lock_check", "entries", 0)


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
    assert audit_ci_schema_errors(payload)
    assert _seeded_breaks(payload, AUDIT_SCAN)
    if hidden:
        (finding,) = payload["findings"]
        assert _mismatches(finding, _PHYSICAL) == []
        for key in ("line", "column"):
            incomplete = {k: v for k, v in finding.items() if k != key}
            assert _mismatches(incomplete, AUDIT_SCAN["findings"][0])


def test_audit_json_invalid_deployment_owner(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.record_skill(missing_owner=True)
    result = cli.run("audit", "--no-drift", "--format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    (finding,) = payload["findings"]
    assert finding["category"] == "deployment-owner" and finding["invalid_owners"]
    assert _mismatches(payload, AUDIT_SCAN) == []
    assert _seeded_breaks(payload, AUDIT_SCAN)


@pytest.mark.parametrize("ci", [False, True], ids=["scan", "ci"])
def test_audit_json_structured_prompt(tmp_path: Path, apm_binary_path: Path, ci: bool) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm.yml", "name: demo\nversion: 1.0.0\ntargets: [claude]\n")
    cli.lock()
    prompt = {"type": "prompt", "prompt": "safe \u202e"}
    cli.write(".claude/settings.json", json.dumps({"hooks": {"Stop": [{"hooks": [prompt]}]}}))
    args = ("--ci", "--no-fail-fast") if ci else ()
    result = cli.run("audit", "--no-drift", "--format", "json", *args)
    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    if ci:
        check = next(c for c in payload["checks"] if c["name"] == "content-integrity")
        assert check["primitive_coverage"]
        (finding,) = check["content_findings"]
        spec = AUDIT_CI
        assert audit_ci_schema_errors(payload) == []
    else:
        assert audit_ci_schema_errors(payload)
        assert payload["coverage"]["primitives"]
        (finding,) = payload["findings"]
        spec = AUDIT_SCAN
    assert finding["coordinate_space"] == "decoded-prompt" and finding["pointer"]
    assert _mismatches(finding, _DECODED) == []
    for key in ("decoded_line", "decoded_column", "pointer", "coordinate_space"):
        incomplete = {k: v for k, v in finding.items() if k != key}
        assert _mismatches(incomplete, AUDIT_SCAN["findings"][0])
    assert _mismatches(payload, spec) == []
    assert _seeded_breaks(payload, spec)


def test_audit_ci_json_keeps_its_check_report_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    result = cli.run("audit", "--ci", "--format", "json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert _mismatches(payload, AUDIT_CI) == []
    assert audit_ci_schema_errors(payload) == []
    assert _seeded_breaks(payload, AUDIT_CI)


def test_audit_ci_json_drift_findings(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    write_package(cli.project.parent / "pkg")
    write_project(cli.project, ("copilot",))
    installed = cli.run("install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    prompt = cli.project / ".github/prompts/hello.prompt.md"
    prompt.write_text(prompt.read_text(encoding="utf-8") + "edited\n", encoding="utf-8")
    result = cli.run("audit", "--ci", "--no-fail-fast", "--format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["drift"]["drift"], result.stdout
    assert _mismatches(payload, AUDIT_CI) == []
    assert audit_ci_schema_errors(payload) == []
    assert _seeded_breaks(payload, AUDIT_CI)
    _assert_nested_breaks(payload, AUDIT_CI, "drift", "drift", 0)


def test_audit_ci_json_lockfile_remedies(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm.yml", "name: demo\nversion: 1.0.0\ndependencies:\n  apm: [acme/tool]\n")
    result = cli.run("audit", "--ci", "--no-drift", "--format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    checks = payload["checks"]
    index = next(i for i, row in enumerate(checks) if row["name"] == "lockfile-exists")
    failed = checks[index]
    assert failed["passed"] is False and failed["details"]
    assert failed["remediation"] == failed["remediations"][0]
    assert _mismatches(payload, AUDIT_CI) == []
    assert audit_ci_schema_errors(payload) == []
    assert _seeded_breaks(payload, AUDIT_CI)
    _assert_nested_breaks(payload, AUDIT_CI, "checks", index, "remediation")
    _assert_nested_breaks(payload, AUDIT_CI, "checks", index, "remediations", 0)
    failed["details"] = [False]
    assert _mismatches(payload, AUDIT_CI)


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
def test_audit_ci_json_policy_chain(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    env = cli.env.subprocess_env()
    origin = "https://gitlab.com/acme/team/project.git"
    for args in (("init", "--quiet"), ("remote", "add", "origin", origin)):
        subprocess.run(["git", *args], cwd=cli.project, env=env, check=True, capture_output=True)
    with local_gitlab_policy_fixture(tmp_path / "certs") as fixture:
        fixture.publish(
            {
                "acme/apm-policy": "name: root\ndependencies:\n  deny: [blocked/*]\n",
                "acme/team/apm-policy": "name: team\ndependencies:\n  deny: [other/*]\n",
            }
        )
        result = cli.run(
            "audit", "--ci", "--no-drift", "-f", "json", env=fixture.child_environment(env)
        )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert len(payload["policy"]["chain"]) == 2
    assert _mismatches(payload, AUDIT_CI) == []
    assert audit_ci_schema_errors(payload) == []
    assert _seeded_breaks(payload, AUDIT_CI)
    payload["policy"]["chain"] = [False]
    assert _mismatches(payload, AUDIT_CI)


def test_audit_ci_json_policy_attribution(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm.yml", "name: demo\nversion: 1.0.0\ndependencies:\n  apm: [blocked/pkg]\n")
    cli.write(
        "org-policy.yml", "name: org\nenforcement: block\ndependencies:\n  deny: [blocked/*]\n"
    )
    result = cli.run(
        "audit", "--ci", "--no-drift", "--no-fail-fast", "-f", "json", "--policy", "org-policy.yml"
    )
    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    checks = payload["checks"]
    index = next(i for i, row in enumerate(checks) if row["name"] == "dependency-denylist")
    assert checks[index]["policy_attribution"] == [
        {"detail_index": 0, "rule": "dependencies.deny", "basis": "direct", "sources": [0]}
    ]
    assert _mismatches(payload, AUDIT_CI) == []
    assert audit_ci_schema_errors(payload) == []
    assert _seeded_breaks(payload, AUDIT_CI)
    _assert_nested_breaks(payload, AUDIT_CI, "checks", index, "policy_attribution", 0)
    checks[index]["policy_attribution"][0]["sources"] = ["0"]
    assert _mismatches(payload, AUDIT_CI)


def test_audit_ci_json_uncertifiable_lock(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write(LOCKFILE_NAME, LockFile().to_yaml() + "\nfuture_top_field: true\n")
    before = (cli.project / LOCKFILE_NAME).read_bytes()
    result = cli.run("audit", "--ci", "--format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    assert (cli.project / LOCKFILE_NAME).read_bytes() == before
    payload = json.loads(result.stdout)
    (check,) = payload["checks"]
    assert check["name"] == "lockfile-fields-certifiable" and check["details"]
    assert payload["passed"] is False and "policy" not in payload
    assert payload["summary"]["warned"] == 0 and "warned" not in check
    assert _mismatches(payload, AUDIT_CI_REFUSAL) == []
    assert audit_ci_schema_errors(payload) == []
    assert _seeded_breaks(payload, AUDIT_CI_REFUSAL)
    _assert_nested_breaks(payload, AUDIT_CI_REFUSAL, "summary")
    assert _mismatches(payload, AUDIT_CI)
    assert _mismatches(payload, AUDIT_ERROR)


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
    assert audit_ci_schema_errors(payload)
    assert _seeded_breaks(payload, AUDIT_ERROR)


@pytest.mark.parametrize("case", ["lockfile-directory", "unloadable-policy"])
def test_audit_json_click_and_exit_errors_keep_the_error_envelope_shape(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """#6318: an APM ClickException and a report-less error exit print AUDIT_ERROR."""
    cli = _Cli(tmp_path, apm_binary_path)
    if case == "lockfile-directory":
        (cli.project / LOCKFILE_NAME).mkdir()
        result = cli.run("audit", "--ci", "--format", "json")
    else:
        result = cli.run("audit", "--ci", "--format", "json", "--policy", str(tmp_path / "x.yml"))

    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert _mismatches(payload, AUDIT_ERROR) == []
    assert audit_ci_schema_errors(payload)
    assert _seeded_breaks(payload, AUDIT_ERROR)


def test_list_json_keeps_its_document_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm.yml", "name: demo\nversion: 1.0.0\ntargets: [copilot, claude]\n")
    cli.write(".claude/skills/x/SKILL.md", "---\nname: x\ndescription: x\n---\nx\n")
    cli.write(".agents/skills/x/SKILL.md", "---\nname: x\ndescription: x\n---\nother\n")

    result = cli.run("list", "--format", "json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    loose = next(item for item in payload["items"] if item["name"] == "x")
    assert loose["source"]["where"]
    assert loose["locations"][0]["lock_target"] is None
    assert payload["duplicates"] and payload["different_files"], result.stdout
    assert _mismatches(payload, LIST) == []
    assert _seeded_breaks(payload, LIST)
    _assert_nested_breaks(payload, LIST, "duplicates", 0)
    assert _mismatches({**payload, "different_files": [False]}, LIST)


def test_list_json_pins_the_personal_harness_additions(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6608 F1: a personal harness's copy adds three schema-1 fields, all pinned:
    the "personal" location status, item "personal": true and summary.copies.personal."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    cli = _Cli(tmp_path, apm_binary_path)
    # A developer's clone, never CI (which deploys the team only): no runner marker.
    env = {k: v for k, v in cli.env.subprocess_env().items() if k not in CI_ENV_VARS}
    subprocess.run(["git", "init", "-q", str(cli.project)], env=env, check=True)
    factory = LocalPackageFactory(cli.project / "vendor")
    kit = factory.create("kit", version="1.0.0")
    factory.add_skill(
        kit, "kit-skill", "---\nname: kit-skill\ndescription: Kit.\n---\n\nUse kit.\n"
    )
    cli.write(
        "apm.yml",
        "name: demo\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm: [./vendor/kit]\n",
    )
    (cli.project / ".claude").mkdir()  # an untracked project folder: this developer's claude

    installed = cli.run("install", env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    result = cli.run("list", "--format", "json", env=env)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == 1
    mine = [i for i, item in enumerate(payload["items"]) if "personal" in item]
    assert mine, result.stdout
    assert all(payload["items"][i]["personal"] is True for i in mine)
    statuses = {loc["status"] for i in mine for loc in payload["items"][i]["locations"]}
    assert "personal" in statuses, statuses
    # #6608 C3i (#6844 thread 5): a receipt-only copy never claims the lockfile.
    origins = {
        (loc["origin"], loc["lock_target"])
        for i in mine
        for loc in payload["items"][i]["locations"]
    }
    assert origins == {("unknown", None)}, origins
    # #6612 FYmgi: whatever its status, an edited receipt-only copy never claims the lock.
    edited = next((cli.project / ".claude" / "skills").rglob("SKILL.md"))
    edited.write_text(edited.read_text(encoding="utf-8") + "\nMine.\n", encoding="utf-8")
    after = json.loads(cli.run("list", "--format", "json", env=env).stdout)
    copies = [loc for item in after["items"] if "personal" in item for loc in item["locations"]]
    assert {loc["status"] for loc in copies} - {"personal"}, copies
    assert all((c["origin"], c["lock_target"]) == ("unknown", None) for c in copies), copies
    assert payload["summary"]["copies"]["personal"] >= 1, payload["summary"]
    assert _mismatches(payload, LIST) == []
    assert _seeded_breaks(payload, LIST)
    _assert_nested_breaks(payload, LIST, "items", mine[0])
    flipped = deepcopy(payload)
    flipped["items"][mine[0]]["personal"] = False
    assert _mismatches(flipped, LIST), "item personal is pinned to true"


def test_list_json_managed_and_self_reported_sources(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.record_skill()
    cli.write(
        ".agents/skills/other/SKILL.md",
        "---\nname: other\nmetadata:\n  github-repo: acme/other\n  github-ref: main\n---\n",
    )
    result = cli.run("list", "--format", "json")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    items = {item["name"]: item for item in payload["items"]}
    managed = items["demo"]
    assert managed["source"]["package"] and managed["source"]["declared_in"]
    assert set(managed["source"]["locked"]) == {"ref", "commit", "version"}
    assert managed["locations"][0]["lock_target"] == ["copilot"]
    assert set(items["other"]["source"]["self_reported"]) == {"github-repo", "github-ref"}
    assert _mismatches(payload, LIST) == []
    assert _seeded_breaks(payload, LIST)


def test_list_json_mcp_transports(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm.yml", "name: demo\nversion: 1.0.0\ntargets: [claude]\n")
    servers = {
        "local": {"command": "echo", "args": ["example"], "env": {"MODE": "test"}},
        "remote": {"url": "https://example.invalid/mcp", "headers": {"Accept": "text/plain"}},
        "unspecified": {"type": "http"},
        "unknown": None,
    }
    cli.write(".mcp.json", json.dumps({"mcpServers": servers}))
    result = cli.run("list", "--format", "json", "--target", "claude")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    entries = {i["name"]: i["mcp"] for i in payload["items"] if i["kind"] == "mcp"}
    assert set(entries) == set(servers)
    assert entries["local"]["env_keys"] and entries["local"]["arg_count"] == 1
    assert entries["remote"]["header_keys"] and entries["remote"]["url_origin"] is not None
    assert entries["unspecified"]["url_origin"] is None
    assert set(entries["unknown"]) == {"transport"}
    assert _mismatches(payload, LIST) == []
    assert _seeded_breaks(payload, LIST)
    for entry in entries.values():
        assert _seeded_breaks(entry, LIST["items"][0]["mcp?"])


def test_list_json_plugin_source(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    plugins = cli.env.home / ".claude/plugins/installed_plugins.json"
    plugins.parent.mkdir(parents=True)
    plugins.write_text(
        json.dumps({"version": 2, "plugins": {"review@market": []}}), encoding="utf-8"
    )
    result = cli.run("list", "--global", "--target", "claude", "--format", "json")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    item = next(item for item in payload["items"] if item["kind"] == "plugin")
    assert item["source"]["plugin_id"] and item["source"]["record_kind"]
    assert _mismatches(payload, LIST_GLOBAL) == []
    assert _seeded_breaks(payload, LIST_GLOBAL)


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


def test_outdated_json_keeps_its_report_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    lockfile = LockFile()
    lockfile.add_dependency(
        LockedDependency(repo_url="_local/tool", source="local", version="1.0.0")
    )
    (cli.project / LOCKFILE_NAME).write_text(lockfile.to_yaml(), encoding="utf-8")

    result = cli.run("outdated", "--format", "json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["data"]["packages"][0]["status"] == "skipped"
    assert _mismatches(payload, OUTDATED) == []
    assert _seeded_breaks(payload, OUTDATED)
    _assert_nested_breaks(payload, OUTDATED, "data", "packages", 0)


def test_outdated_json_without_lockfile_keeps_its_error_shape(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    cli = _Cli(tmp_path, apm_binary_path)

    result = cli.run("outdated", "--format", "json")

    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert _mismatches(payload, JSON_ERROR) == []
    assert _seeded_breaks(payload, JSON_ERROR)


def test_deps_list_json_keeps_its_inventory_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("apm_modules/acme/tools/apm.yml", "name: tools\nversion: 1.0.0\n")
    cli.write(
        "apm_modules/acme/tools/.apm/skills/x/SKILL.md", "---\nname: x\ndescription: x\n---\nx\n"
    )
    cli.lock(("acme/tools", "1.0.0", 1, None))

    result = cli.run("deps", "list", "--format", "json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["data"]["scopes"][0]["packages"], result.stdout
    assert _mismatches(payload, DEPS_LIST) == []
    assert _seeded_breaks(payload, DEPS_LIST)
    _assert_nested_breaks(payload, DEPS_LIST, "data", "scopes", 0, "packages", 0)


def test_update_json_preview_keeps_its_report_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)
    cli.write("pkg/apm.yml", "name: pkg\nversion: 1.0.0\n")
    cli.write("pkg/.apm/instructions/a.instructions.md", "---\napplyTo: '**'\n---\nA\n")
    cli.write(
        "apm.yml",
        "name: demo\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - ./pkg\n",
    )

    result = cli.run("update", "--dry-run", "--format", "json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["data"]["outcome"] == "preview"
    assert payload["data"]["plan"]["changes"], result.stdout
    assert _mismatches(payload, UPDATE) == []
    assert _seeded_breaks(payload, UPDATE)
    _assert_nested_breaks(payload, UPDATE, "data", "plan", "changes", 0)


def test_update_json_refusal_keeps_its_error_shape(tmp_path: Path, apm_binary_path: Path) -> None:
    cli = _Cli(tmp_path, apm_binary_path)

    result = cli.run("update", "--check", "--format", "json")

    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["errors"][0]["code"] == "self-update-forward-refused"
    assert _mismatches(payload, JSON_ERROR) == []
    assert _seeded_breaks(payload, JSON_ERROR)
