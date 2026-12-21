"""The published ``apm audit --ci`` JSON report schema, loaded for tests (#5999)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "docs/public/specs/schemas/audit-ci-output-v1.schema.json"
EXAMPLE_PATH = REPO_ROOT / "docs/public/specs/examples/audit-ci-output-v1.example.json"
SCHEMA_ID = "https://microsoft.github.io/apm/specs/schemas/audit-ci-output-v1.schema.json"


@lru_cache(maxsize=1)
def audit_ci_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def audit_ci_schema_errors(document: Any) -> list[str]:
    """Every validation error of *document* against the published schema, by location."""
    validator = Draft202012Validator(audit_ci_schema())
    return sorted(
        f"{error.json_path}: {error.message}" for error in validator.iter_errors(document)
    )


def audit_ci_schema_failures(document: Any) -> set[tuple[str, str]]:
    """The (JSON path, schema keyword) of every validation error, to pin why a document fails."""
    validator = Draft202012Validator(audit_ci_schema())
    return {(error.json_path, str(error.validator)) for error in validator.iter_errors(document)}


def expected_not_run(lock: Mapping[str, Any] | Path) -> int:
    """The ``summary.not_run`` an ``apm audit --ci`` report carries for a world (#7358).

    ``config-consistency`` compares MCP declarations with the lockfile and leaves the
    deployed MCP config files unread, one not-run part whenever *lock* (a lockfile
    mapping, or the path of ``apm.lock.yaml``; absent means none) records an MCP server.
    """
    if isinstance(lock, Path):
        import yaml

        lock = (yaml.safe_load(lock.read_text(encoding="utf-8")) or {}) if lock.is_file() else {}
    return 1 if lock.get("mcp_configs") else 0
