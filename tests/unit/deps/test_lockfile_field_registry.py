"""T8 (#5549): every lockfile field the writer emits is registered as additive or format-bound.

The registry (``deps/lockfile_fields.py``) is also the reader's list of known
keys, so a field the writer emits but the registry omits would be read back as
"unknown" and, when a newer APM wrote it, fail ``apm audit --ci``. Adding a
lockfile field therefore means classifying it in the registry first.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.lockfile_fields import DEPENDENCY, DEPLOYMENT, TOP_LEVEL, registered_fields

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-lockfile.unknown_fields_preserved", "P-COMPAT-field-registry"),
]


def _emitted_keys(function, target: str) -> set[str]:
    """String keys *function* writes into the mapping bound to *target*.

    Both ``target = {"key": ...}`` literals and ``target["key"] = ...`` stores
    count; nested sub-structures assigned to other names do not.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if target in names and isinstance(node.value, ast.Dict):
                keys.update(
                    key.value
                    for key in node.value.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                )
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Store)
            and isinstance(node.value, ast.Name)
            and node.value.id == target
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            keys.add(node.slice.value)
    return keys


_EMITTERS = {
    TOP_LEVEL: (LockFile._document, "data", {"lockfile_version", "apm_version", "deployments"}),
    DEPENDENCY: (LockedDependency.to_dict, "result", {"repo_url", "resolved_commit"}),
    DEPLOYMENT: (DeploymentLedgerCodec.rows, "row", {"kind", "active_owner", "content_hash"}),
}


@pytest.mark.parametrize("section", sorted(_EMITTERS))
def test_every_emitted_lockfile_field_is_registered(section: str) -> None:
    function, target, sentinel = _EMITTERS[section]
    emitted = _emitted_keys(function, target)
    # Negative control: the scan sees the writer, so an empty scan cannot pass.
    assert sentinel <= emitted, (section, sorted(emitted))
    unregistered = sorted(emitted - set(registered_fields(section)))
    assert not unregistered, (
        f"{section} lockfile field(s) {unregistered} are written but not registered in "
        "src/apm_cli/deps/lockfile_fields.py; classify each as additive or format-bound."
    )


def test_an_unregistered_emitted_field_fails_the_scan() -> None:
    """Mutation check: a writer that adds an unclassified key is caught."""

    def writer(self) -> dict:
        result = {"repo_url": self.repo_url}
        result["future_unclassified_field"] = 1
        return result

    emitted = _emitted_keys(writer, "result")
    assert sorted(emitted - set(registered_fields(DEPENDENCY))) == ["future_unclassified_field"]


_BASE_LOCK = """lockfile_version: '4'
apm_version: 0.1.0
dependencies:
- repo_url: _local/pkg
  name: pkg
  version: 1.0.0
  source: local
  local_path: ../pkg
"""

# Additive mapping-valued fields: an older APM keeps a key added INSIDE them.
# Fields it re-emits as parsed (carried_licenses, replacement, native_plugin,
# mcp_configs) must be format-bound instead (#5549 security fold 5).
_NESTED_ADDITIVE = {
    "lsp_configs": (TOP_LEVEL, {"srv": {"command": "x", "future_nested": 1}}),
    "lsp_config_provenance": (TOP_LEVEL, {"srv": {"future_nested": 1}}),
    "mcp_omissions": (TOP_LEVEL, {"srv": {"future_nested": 1}}),
    "extensions": (DEPENDENCY, {"future_nested": 1}),
    "subset_pairings": (DEPENDENCY, [{"future_nested": 1}]),
}


@pytest.mark.parametrize("field", sorted(_NESTED_ADDITIVE))
def test_additive_nested_field_keeps_a_nested_key_it_does_not_know(tmp_path, field: str) -> None:
    import yaml

    section, value = _NESTED_ADDITIVE[field]
    assert registered_fields(section)[field] == "additive"
    data = yaml.safe_load(_BASE_LOCK)
    (data if section == TOP_LEVEL else data["dependencies"][0])[field] = value
    path = tmp_path / "apm.lock.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    lock = LockFile.read(path)
    lock.mcp_servers = ["changed"]
    lock.write(path)

    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    holder = written if section == TOP_LEVEL else written["dependencies"][0]
    assert "future_nested" in str(holder[field]), (field, holder.get(field))
