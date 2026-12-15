"""The team's harnesses: apm.yml ``targets:`` edited by ``apm targets add/remove`` (#5955).

apm.yml ``targets:`` is the team set: every developer's install deploys it and
the lockfile records it. These bodies edit it comment-preserving and atomic;
a singular ``target:`` is folded into the list on the first edit.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.core.scope import manifest_file
from apm_cli.core.target_catalog import canonical_target_token


def _declared(data) -> list[str]:
    value = data.get("targets", data.get("target"))
    if value is None:
        return []
    parts = value.split(",") if isinstance(value, str) else [str(part) for part in value]
    return [canonical_target_token(part.strip()) for part in parts if part.strip()]


def _validated(names: Iterable[str]) -> list[str]:
    from apm_cli.core.target_detection import _validate_canonical_v2

    tokens = list(dict.fromkeys(canonical_target_token(str(n).strip().lower()) for n in names))
    _validate_canonical_v2(tokens)
    return tokens


def _write(project_root: Path, update) -> list[str]:
    from apm_cli.models.manifest_io import load_manifest_roundtrip
    from apm_cli.utils.yaml_io import write_yaml_text_atomic, yaml_roundtrip_to_str

    path = manifest_file(project_root)
    data = load_manifest_roundtrip(path)
    if data is None:
        raise FileNotFoundError(f"{path} not found")
    targets = update(_declared(data))
    data.pop("target", None)
    data["targets"] = targets
    write_yaml_text_atomic(path, yaml_roundtrip_to_str(data))
    return targets


def add_team_target(project_root: Path, names: Iterable[str]) -> list[str]:
    """Add *names* to apm.yml ``targets:``; return the resulting team set."""
    added = _validated(names)
    return _write(project_root, lambda current: [*current, *(n for n in added if n not in current)])


def remove_team_target(project_root: Path, names: Iterable[str]) -> list[str]:
    """Remove *names* from apm.yml ``targets:``; return the resulting team set."""
    removed = set(_validated(names))
    return _write(project_root, lambda current: [n for n in current if n not in removed])
