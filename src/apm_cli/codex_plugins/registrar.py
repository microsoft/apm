"""Ownership-aware Codex registration through the qualified public native API.

The journal owns transport metadata, never native settings or cache files.
Pending entries retain both prior and intended source identities so a failed
native operation can be retried without adopting another owner's registration.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.codex_plugins.admission import CodexNativeDeployment
from apm_cli.codex_plugins.client import (
    CodexNativeClient,
    CodexNativeError,
    CodexRpc,
    NativeUserConfig,
)
from apm_cli.codex_plugins.ledger import ledger_path_for
from apm_cli.codex_plugins.snapshot import NativeSnapshot, prepare_snapshot, repair_generation
from apm_cli.core.plugin_manifest import is_safe_codex_plugin_name
from apm_cli.core.remediation import (
    CODEX_NATIVE_CACHE_DIFFERS,
    CODEX_NATIVE_REGISTRATION_UNVERIFIED,
    CODEX_PROVENANCE_REINSTALL,
    CODEX_PROVENANCE_UNINSTALL,
)
from apm_cli.core.scope import InstallScope
from apm_cli.deps.plugin_parser import _bounded_read_json
from apm_cli.utils.atomic_io import atomic_write_text
from apm_cli.utils.content_hash import compute_native_bundle_hash
from apm_cli.utils.path_security import ensure_path_within, has_symlink_component, safe_rmtree

if TYPE_CHECKING:
    from apm_cli.deps.patch_evidence import LockedPatchEvidence
    from apm_cli.install.cache_pin import ColdPublisherEvidence
    from apm_cli.policy.schema import ApmPolicy

    from .prepared_snapshot import PreparedCodexSnapshot


def is_codex_source_pin(value: object) -> bool:
    """Return whether a value is a full commit identity, the only valid source pin."""
    return (
        isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value) is not None
    )


def marketplace_name(modules_dir: Path, dependency_key: str) -> str:
    """Namespace an owned marketplace by APM home and canonical dependency identity."""
    identity = f"{modules_dir.resolve().as_posix()}\0{dependency_key}".encode()
    return "apm-" + hashlib.sha256(identity).hexdigest()[:24]


def _safe_owned_path(path: Path, root: Path) -> Path:
    ensure_path_within(path, root)
    if has_symlink_component(root.parent, path):
        raise CodexNativeError(f"Codex transport ownership contains a symlink; inspect {path}.")
    return path


def _snapshot_data(snapshot: NativeSnapshot) -> dict[str, str]:
    return {
        "path": str(snapshot.path),
        "content_commit": snapshot.content_commit,
        "catalog_commit": snapshot.catalog_commit,
    }


def _read_snapshot(data: Any, root: Path) -> NativeSnapshot:
    if (
        not isinstance(data, dict)
        or set(data) != {"path", "content_commit", "catalog_commit"}
        or not all(isinstance(value, str) for value in data.values())
        or any(
            re.fullmatch(r"[0-9a-f]{40}", data[key]) is None
            for key in ("content_commit", "catalog_commit")
        )
    ):
        raise CodexNativeError(
            f"Invalid Codex transport ownership; inspect {root / 'ownership.json'} before retrying."
        )
    path = _safe_owned_path(Path(data["path"]), root / "snapshots")
    return NativeSnapshot(path, data["content_commit"], data["catalog_commit"])


@dataclass(frozen=True)
class _Record:
    name: str
    source_hash: str
    snapshot: NativeSnapshot
    config_path: Path
    previous: NativeSnapshot | None = None
    marketplace_path: Path | None = None
    installed_root: Path | None = None
    pending: bool = True
    source_commit: str | None = None
    publisher_hash: str | None = None
    patch_hash: str | None = None

    def data(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source_hash": self.source_hash,
            "snapshot": _snapshot_data(self.snapshot),
            "config_path": str(self.config_path),
            "previous": _snapshot_data(self.previous) if self.previous else None,
            "marketplace_path": str(self.marketplace_path) if self.marketplace_path else None,
            "installed_root": str(self.installed_root) if self.installed_root else None,
            "pending": self.pending,
            "source_commit": self.source_commit,
            **(
                {"publisher_hash": self.publisher_hash, "patch_hash": self.patch_hash}
                if self.publisher_hash is not None
                else {}
            ),
        }

    @classmethod
    def read(cls, data: Any, root: Path) -> _Record:
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("name"), str)
            or not is_safe_codex_plugin_name(data["name"])
            or not isinstance(data.get("source_hash"), str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", data["source_hash"]) is None
            or not isinstance(data.get("config_path"), str)
            or not isinstance(data.get("pending"), bool)
            or (
                data.get("source_commit") is not None
                and (not is_codex_source_pin(data["source_commit"]))
            )
            or any(
                data.get(key) is not None and not isinstance(data[key], str)
                for key in ("marketplace_path", "installed_root")
            )
        ):
            raise CodexNativeError(
                f"Invalid Codex ownership record; inspect {root / 'ownership.json'} before retrying."
            )
        from apm_cli.deps.patch_evidence import is_sha256

        publisher_hash, patch_hash = data.get("publisher_hash"), data.get("patch_hash")
        if (publisher_hash is not None or patch_hash is not None) and not (
            is_sha256(publisher_hash)
            and is_sha256(patch_hash)
            and is_codex_source_pin(data.get("source_commit"))
        ):
            raise CodexNativeError("Invalid patched Codex ownership evidence.")
        return cls(
            data["name"],
            data["source_hash"],
            _read_snapshot(data.get("snapshot"), root),
            Path(data["config_path"]),
            _read_snapshot(data["previous"], root) if data.get("previous") else None,
            Path(data["marketplace_path"]) if data.get("marketplace_path") else None,
            Path(data["installed_root"]) if data.get("installed_root") else None,
            data["pending"],
            data.get("source_commit"),
            publisher_hash,
            patch_hash,
        )


def _read_records(path: Path) -> dict[str, _Record]:
    _safe_owned_path(path, path.parent)
    if not path.exists():
        return {}
    data = _bounded_read_json(path)
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("plugins"), dict)
    ):
        raise CodexNativeError(f"Invalid Codex ownership journal; inspect {path} before retrying.")
    return {key: _Record.read(value, path.parent) for key, value in data["plugins"].items()}


def owns_codex_dependency(
    modules_dir: Path,
    dependency_key: str,
    *,
    ownership_cache: dict[Path, frozenset[str]] | None = None,
) -> bool:
    """Read durable native identity for cold-cache preflight without launching Codex."""
    keys = ownership_cache.get(modules_dir) if ownership_cache is not None else None
    if keys is None:
        keys = frozenset(_read_records(ledger_path_for(modules_dir)))
        if ownership_cache is not None:
            ownership_cache[modules_dir] = keys
    return dependency_key in keys


def deployed_codex_roots(modules_dir: Path) -> dict[str, Path | None] | None:
    """Dependency key -> the root Codex loads, for each journal-owned registration.

    ``None`` when the journal is missing. A ``None`` root marks a registration
    with no recorded root, such as a first registration interrupted after Codex
    accepted it but before the journal recorded its root; its state is uncertain.
    Raises ``ValueError`` (or ``OSError``) when the journal cannot be read.
    """
    path = ledger_path_for(modules_dir)
    if not path.is_file():
        return None
    return {key: record.installed_root for key, record in _read_records(path).items()}


def verify_codex_source_identity(
    modules_dir: Path,
    *,
    dependency_key: str,
    source_hash: str,
    source_commit: str | None,
    candidate: Path | None = None,
    records: dict[str, _Record] | None = None,
) -> dict[str, _Record]:
    """Reject cache drift without rebasing an immutable pin onto changed publisher bytes."""
    if records is None:
        records = _read_records(ledger_path_for(modules_dir))
    record = records.get(dependency_key)
    if source_commit is not None:
        if not is_codex_source_pin(source_commit):
            raise CodexNativeError(
                f"Invalid original Codex source pin for {dependency_key}; "
                "restore the pinned dependency before retrying."
            )
        if record is not None and record.source_commit is None:
            raise CodexNativeError(
                f"Codex native source provenance is missing for {dependency_key}; "
                "native state was retained. "
                + CODEX_PROVENANCE_UNINSTALL.bind(
                    dependency=dependency_key, reinstall=CODEX_PROVENANCE_REINSTALL.clause()
                ).sentence()
            )
    if (
        candidate is not None
        and (not candidate.is_dir() or compute_native_bundle_hash(candidate) != source_hash)
    ) or (
        source_commit is not None
        and record is not None
        and record.source_commit == source_commit
        and (record.publisher_hash or record.source_hash) != source_hash
    ):
        from apm_cli.core.cache_drift import package_cache_drift

        raise CodexNativeError(
            package_cache_drift(
                f"Codex native package {dependency_key}",
                "native state was retained. " + CODEX_NATIVE_CACHE_DIFFERS.sentence(),
            )
        )
    return records


def _write_records(path: Path, records: dict[str, _Record]) -> None:
    _safe_owned_path(path, path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        path,
        json.dumps(
            {
                "version": 1,
                "plugins": {key: record.data() for key, record in sorted(records.items())},
            },
            indent=2,
        )
        + "\n",
    )


def _marketplace(snapshot: NativeSnapshot) -> dict[str, str]:
    return {"source_type": "git", "source": snapshot.path.as_uri(), "ref": snapshot.catalog_commit}


def _table(config: NativeUserConfig, key: str) -> dict[str, Any]:
    value = config.values.get(key, {})
    if not isinstance(value, dict):
        raise CodexNativeError("Invalid native configuration table; inspect Codex configuration.")
    return value


def _preflight(
    config: NativeUserConfig,
    marketplace: str,
    name: str,
    record: _Record | None,
    *,
    removing: bool = False,
) -> None:
    if any(
        key.endswith(f"@{marketplace}") and key != f"{name}@{marketplace}"
        for key in _table(config, "plugins")
    ):
        raise CodexNativeError(
            "Codex native ownership collision: another plugin uses the owned marketplace. "
            "Retire that registration using Codex before retrying; native state was retained."
        )
    actual_marketplace = _table(config, "marketplaces").get(marketplace)
    actual_plugin = _table(config, "plugins").get(f"{name}@{marketplace}")
    if record is None:
        if actual_marketplace is not None or actual_plugin is not None:
            raise CodexNativeError(
                "Codex native ownership collision. Existing settings were retained; "
                "remove the conflicting registration yourself or use its original owner."
            )
        return
    expected = [_marketplace(record.snapshot)]
    if record.previous:
        expected.append(_marketplace(record.previous))
    if config.path.resolve() != record.config_path.resolve() or (
        actual_marketplace is not None and actual_marketplace not in expected
    ):
        raise CodexNativeError(
            "Codex native ownership changed. APM retained the registration; "
            "restore the recorded source or remove it using Codex before retrying."
        )
    if actual_plugin is not None and (
        not isinstance(actual_plugin, dict)
        or not isinstance(actual_plugin.get("enabled"), bool)
        or (removing and actual_plugin != {"enabled": False})
    ):
        raise CodexNativeError(
            "Codex plugin has user-managed settings. APM retained it rather than "
            "discard activation or MCP policy; remove it explicitly using Codex and retry."
        )


def native_skill_paths(paths: Iterable[str]) -> tuple[Path, ...]:
    """Source paths the existing app-server readback can use to prove an installed root."""
    return tuple(Path(path) for path in sorted(paths) if Path(path).name == "SKILL.md")


def _observed_root(
    detail: dict[str, Any],
    deployment: CodexNativeDeployment,
    record: _Record,
    marketplace: str,
) -> Path:
    """Derive installed root only from a selected public native skill path."""
    from apm_cli.native_plugins.layout import checked_prepared_path, prepared_inventory

    summary = detail.get("summary", {})
    if (
        not isinstance(summary, dict)
        or summary.get("id") != f"{record.name}@{marketplace}"
        or summary.get("installed") is not True
        or not isinstance(summary.get("source"), dict)
        or summary["source"].get("type") != "git"
        or summary["source"].get("url") != record.snapshot.path.as_uri()
        or summary["source"].get("sha") != record.snapshot.content_commit
    ):
        raise CodexNativeError(
            "Codex did not load the owned source pin. "
            + CODEX_NATIVE_REGISTRATION_UNVERIFIED.sentence()
        )
    skills = detail.get("skills")
    native_mcp = detail.get("mcpServers")
    if (
        not isinstance(native_mcp, list)
        or not all(isinstance(name, str) for name in native_mcp)
        or sorted(native_mcp) != list(deployment.plugin.mcp_server_names)
    ):
        raise CodexNativeError(
            "Codex did not discover every declared MCP server. Inspect the native "
            "MCP configuration and retry; APM will not claim a complete native load."
        )
    if not isinstance(skills, list):
        raise CodexNativeError(
            "Codex did not expose installed skill paths; native loading is unqualified."
        )
    relatives = native_skill_paths(deployment.source_plan.paths)
    roots: set[Path] = set()
    for skill in skills:
        path_value = skill.get("path") if isinstance(skill, dict) else None
        if not isinstance(path_value, str) or not Path(path_value).is_absolute():
            continue
        path = Path(path_value)
        for relative in relatives:
            if path.parts[-len(relative.parts) :] == relative.parts:
                root = path.parents[len(relative.parts) - 1]
                ensure_path_within(path, root)
                try:
                    checked_prepared_path(path)
                except (OSError, ValueError) as exc:
                    raise CodexNativeError(
                        "Native installed path contains a symlink or reparse point; inspect Codex state."
                    ) from exc
                roots.add(root)
    if len(roots) != 1:
        raise CodexNativeError(
            "This Codex bundle has no unambiguous public installed skill path. "
            "The qualified route requires a native-discoverable skill; no complete-load claim was made."
        )
    root = roots.pop()
    if any(
        root.resolve().is_relative_to(source.resolve())
        for source in (
            deployment.plugin.source_root,
            record.snapshot.path,
        )
    ):
        raise CodexNativeError("Codex returned source content instead of its installed copy.")
    if record.patch_hash is not None:
        files = {path for path, directory in prepared_inventory(root).items() if not directory}
        if files != deployment.source_plan.paths:
            raise CodexNativeError(
                "Installed Codex payload differs from verified snapshot inventory."
            )
    if compute_native_bundle_hash(root) != deployment.source_hash:
        raise CodexNativeError(
            "Codex installed bundle is incomplete or changed. "
            + CODEX_NATIVE_REGISTRATION_UNVERIFIED.sentence()
        )
    return root


def _remove(
    client: CodexNativeClient,
    rpc: CodexRpc,
    config: NativeUserConfig,
    marketplace: str,
    record: _Record,
) -> None:
    _preflight(config, marketplace, record.name, record, removing=True)
    plugin_id = f"{record.name}@{marketplace}"
    if plugin_id in _table(config, "plugins"):
        client.remove_plugin(rpc, plugin_id)
    current = client.read_config(rpc)
    _preflight(current, marketplace, record.name, record, removing=True)
    if marketplace in _table(current, "marketplaces"):
        client.remove_marketplace(rpc, marketplace)


def _refresh(
    client: CodexNativeClient,
    rpc: CodexRpc,
    deployment: CodexNativeDeployment,
    record: _Record,
    marketplace: str,
    config: NativeUserConfig,
) -> _Record:
    edits: list[dict[str, Any]] = []
    plugin_id = f"{record.name}@{marketplace}"
    if plugin_id not in _table(config, "plugins"):
        edits.append({"keyPath": f"plugins.{json.dumps(plugin_id)}", "value": {"enabled": False}})
    if _table(config, "marketplaces").get(marketplace) != _marketplace(record.snapshot):
        edits.append(
            {
                "keyPath": f"marketplaces.{json.dumps(marketplace)}",
                "value": _marketplace(record.snapshot),
            }
        )
    if edits:
        client.write_config(rpc, edits, config.version)
    roots = client.upgrade(rpc, marketplace)
    if len(roots) > 1:
        raise CodexNativeError(
            "Codex refreshed multiple roots for one marketplace; inspect native state."
        )
    manifest = roots[0] / ".agents/plugins/marketplace.json" if roots else record.marketplace_path
    if manifest is None:
        raise CodexNativeError(
            "Codex did not expose its installed marketplace. "
            + CODEX_NATIVE_REGISTRATION_UNVERIFIED.sentence()
        )
    detail = client.read_plugin(rpc, manifest, record.name)
    root = _observed_root(detail, deployment, record, marketplace)
    _preflight(client.read_config(rpc), marketplace, record.name, record)
    return replace(record, marketplace_path=manifest, installed_root=root, pending=False)


def _verify_patched_deployment(
    modules_dir: Path,
    item: CodexNativeDeployment,
    expected: PreparedCodexSnapshot,
    *,
    policy: ApmPolicy | None,
    upstream: Path | None = None,
    cold: ColdPublisherEvidence | None = None,
) -> None:
    from apm_cli.core.scope import get_apm_home
    from apm_cli.native_plugins.layout import prepared_inventory

    from .manifest import load_codex_compatibility_manifest
    from .prepared_snapshot import verify_codex_snapshot

    if modules_dir.resolve() != (get_apm_home() / "apm_modules").resolve():
        raise CodexNativeError("Prepared Codex snapshot belongs to a different APM home.")
    key = item.plugin.dependency_key
    actual = verify_codex_snapshot(key, policy=policy, upstream=upstream, cold=cold)
    payload = actual.snapshot.path / "plugins" / item.plugin.name
    manifest = load_codex_compatibility_manifest(payload)
    if (
        actual != expected
        or item.source_hash != actual.evidence.record.image_hash
        or item.plugin.source_commit != actual.publisher_commit
        or item.source_plan.source_root != payload
        or item.plugin.source_root != payload
        or manifest.name != item.plugin.name
        or manifest.mcp_server_names != item.plugin.mcp_server_names
        or not native_skill_paths(item.source_plan.paths)
        or item.source_plan.paths
        != {path for path, directory in prepared_inventory(payload).items() if not directory}
    ):
        raise CodexNativeError(
            f"{key}: native deployment does not match the verified patched snapshot."
        )


def _verify_codex_patch_retirement(
    client: CodexNativeClient,
    rpc: CodexRpc,
    item: CodexNativeDeployment,
    record: _Record,
    evidence: LockedPatchEvidence,
    marketplace: str,
    config: NativeUserConfig,
) -> None:
    from apm_cli.native_plugins.layout import prepared_inventory

    from .manifest import load_codex_compatibility_manifest

    if record.patch_hash is None:
        # A previous attempt may have settled native ownership before the lock committed.
        if (
            record.source_hash != item.source_hash
            or record.source_commit != item.plugin.source_commit
        ):
            raise CodexNativeError("Restored Codex ownership differs from the admitted publisher.")
        return
    if (
        record.patch_hash != evidence.hash
        or record.source_hash != evidence.image_hash
        or record.source_commit != item.plugin.source_commit
        or record.pending
        or record.marketplace_path is None
        or record.installed_root is None
        or _table(config, "marketplaces").get(marketplace) != _marketplace(record.snapshot)
        or f"{record.name}@{marketplace}" not in _table(config, "plugins")
    ):
        raise CodexNativeError("Codex retained ownership does not match the patch being removed.")
    payload = record.snapshot.path / "plugins" / record.name
    paths = frozenset(
        path for path, directory in prepared_inventory(payload).items() if not directory
    )
    if compute_native_bundle_hash(payload) != evidence.image_hash:
        raise CodexNativeError("The previously registered Codex payload differs from the lockfile.")
    plugin = replace(
        item.plugin,
        source_root=payload,
        mcp_server_names=load_codex_compatibility_manifest(payload).mcp_server_names,
    )
    prior = replace(
        item,
        plugin=plugin,
        source_plan=replace(item.source_plan, source_root=payload, paths=paths),
        source_hash=evidence.image_hash,
    )
    detail = client.read_plugin(rpc, record.marketplace_path, record.name)
    if _observed_root(detail, prior, record, marketplace) != record.installed_root:
        raise CodexNativeError("The installed Codex root differs from its settled ownership.")


def synchronize_codex_plugins(
    deployments: Sequence[CodexNativeDeployment],
    *,
    modules_dir: Path,
    cwd: Path,
    scope: InstallScope,
    retained_keys: set[str],
    patched_snapshots: Mapping[str, PreparedCodexSnapshot] | None = None,
    retiring_patch: LockedPatchEvidence | None = None,
) -> tuple[str, ...]:
    """Reconcile only admitted bundles and journal-owned native registrations."""
    ledger = ledger_path_for(modules_dir)
    records = _read_records(ledger)
    if not deployments and set(records).issubset(retained_keys):
        return ()
    desired = {item.plugin.dependency_key: item for item in deployments}
    from apm_cli.models.patch_registration import native_reconciliation_patch_keys

    patches = patched_snapshots or {}
    intents = native_reconciliation_patch_keys(modules_dir.parent)
    if any(
        key not in retained_keys and (record.patch_hash is not None or key in intents)
        for key, record in records.items()
    ):
        raise CodexNativeError("Cannot retire Codex ownership with retained patch intent.")
    for key, item in desired.items():
        removing_patch = retiring_patch is not None and key == retiring_patch.package
        if removing_patch and (
            key not in records or key in intents or not native_skill_paths(item.source_plan.paths)
        ):
            raise CodexNativeError(
                "Codex patch removal requires owned registration and a discoverable skill."
            )
        if key in records and records[key].name != item.plugin.name:
            raise CodexNativeError(
                "Codex native plugin name changed. Uninstall the prior dependency before "
                "installing its renamed version; its registration was retained."
            )
        if patched := patches.get(key):
            from apm_cli.policy.outcome_routing import resolve_trust_policy

            policy = resolve_trust_policy(modules_dir.parent, announce=False)
            _verify_patched_deployment(modules_dir, item, patched, policy=policy)
            continue
        if key in intents or (
            key in records and records[key].patch_hash is not None and not removing_patch
        ):
            raise CodexNativeError(
                f"{key}: patched Codex ownership requires verified retained intent."
            )
        verify_codex_source_identity(modules_dir, records=records, **item.plugin.source_identity())
    client = CodexNativeClient.for_scope(scope, cwd)
    changed: list[str] = []
    with client.connect() as rpc:
        config = client.read_config(rpc)
        for key, record in records.items():
            item = desired.get(key)
            removing = key not in retained_keys or (
                item is not None and item.plugin.name != record.name
            )
            if item is not None or removing:
                _preflight(
                    config,
                    marketplace_name(modules_dir, key),
                    record.name,
                    record,
                    removing=removing,
                )
        for key, item in desired.items():
            if key not in records:
                _preflight(config, marketplace_name(modules_dir, key), item.plugin.name, None)
        for key, record in list(records.items()):
            item = desired.get(key)
            if key in retained_keys and (item is None or item.plugin.name == record.name):
                continue
            _remove(
                client, rpc, client.read_config(rpc), marketplace_name(modules_dir, key), record
            )
            for snapshot in (record.snapshot, record.previous):
                if snapshot and snapshot.path.exists():
                    safe_rmtree(snapshot.path, ledger.parent / "snapshots")
            del records[key]
            _write_records(ledger, records)
            changed.append(key)
        for key, item in desired.items():
            record = records.get(key)
            name = marketplace_name(modules_dir, key)
            config = client.read_config(rpc)
            _preflight(config, name, item.plugin.name, record)
            if retiring_patch is not None and key == retiring_patch.package:
                _verify_codex_patch_retirement(
                    client, rpc, item, record, retiring_patch, name, config
                )
            patched = patches.get(key)
            current_patch_hash = None if patched is None else patched.evidence.record.hash
            healthy = (
                record is not None
                and record.patch_hash == current_patch_hash
                and (patched is None or record.snapshot == patched.snapshot)
                and not record.pending
                and record.source_hash == item.source_hash
                and record.installed_root is not None
                and record.marketplace_path is not None
                and record.marketplace_path.is_file()
                and record.snapshot.path.is_dir()
                and _table(config, "marketplaces").get(name) == _marketplace(record.snapshot)
                and f"{record.name}@{name}" in _table(config, "plugins")
                and compute_native_bundle_hash(record.installed_root) == item.source_hash
            )
            if healthy:
                detail = client.read_plugin(rpc, record.marketplace_path, record.name)
                _observed_root(detail, item, record, name)
                if record.source_commit != item.plugin.source_commit:
                    records[key] = replace(record, source_commit=item.plugin.source_commit)
                    _write_records(ledger, records)
                continue
            if patched is not None:
                record = _Record(
                    item.plugin.name,
                    item.source_hash,
                    patched.snapshot,
                    config.path,
                    source_commit=patched.publisher_commit,
                    previous=_prior_transport(record, config, name, patched.snapshot),
                    publisher_hash=patched.publisher_bundle_hash,
                    patch_hash=current_patch_hash,
                )
            elif (
                record is None
                or record.patch_hash is not None
                or record.source_hash != item.source_hash
                or not record.snapshot.path.is_dir()
            ):
                destination = _safe_owned_path(
                    ledger.parent / "snapshots" / uuid.uuid4().hex,
                    ledger.parent,
                )
                snapshot = prepare_snapshot(
                    item.source_plan,
                    destination,
                    name,
                    item.plugin.name,
                    expected_hash=item.source_hash,
                )
                record = _Record(
                    item.plugin.name,
                    item.source_hash,
                    snapshot,
                    config.path,
                    source_commit=item.plugin.source_commit,
                    previous=(
                        record.previous
                        if record
                        and record.previous
                        and _table(config, "marketplaces").get(name)
                        == _marketplace(record.previous)
                        else record.snapshot
                        if record
                        else None
                    ),
                )
            elif not record.pending:
                record = replace(
                    record,
                    snapshot=repair_generation(record.snapshot),
                    previous=record.snapshot,
                    pending=True,
                )
            record = replace(record, source_commit=item.plugin.source_commit)
            records[key] = record
            _write_records(ledger, records)
            record = _refresh(client, rpc, item, record, name, config)
            records[key] = replace(record, previous=None)
            # Keep the previous transport available until verified ownership
            # is durable. A failed write leaves the pending record retryable.
            _write_records(ledger, records)
            if record.previous is not None:
                _retire_unreferenced_snapshot(record.previous, records, ledger.parent)
            changed.append(key)
    return tuple(changed)


def verify_registered_codex_snapshot(
    modules_dir: Path,
    deployment: CodexNativeDeployment,
    expected: PreparedCodexSnapshot,
    *,
    client: CodexNativeClient,
    policy: ApmPolicy | None,
    upstream: Path | None = None,
    cold: ColdPublisherEvidence | None = None,
) -> Path:
    """Read authoritative native settings and installed bytes for a settled snapshot."""
    _verify_patched_deployment(
        modules_dir, deployment, expected, policy=policy, upstream=upstream, cold=cold
    )
    return _read_registered_codex_snapshot(modules_dir, deployment, expected, client=client)


def verify_codex_deployment(
    modules_dir: Path,
    key: str,
    upstream: Path,
    *,
    policy: ApmPolicy | None,
    cold: ColdPublisherEvidence | None = None,
) -> PreparedCodexSnapshot:
    """Verify a settled native deployment through the production read-only client."""
    from .prepared_snapshot import verify_codex_snapshot

    prepared = verify_codex_snapshot(key, policy=policy, upstream=upstream, cold=cold)
    verify_registered_snapshot(modules_dir, key, prepared)
    return prepared


def reconcile_prepared_snapshot(
    modules_dir: Path,
    cwd: Path,
    scope: InstallScope,
    key: str,
    prepared: PreparedCodexSnapshot,
) -> None:
    """Settle one staged patch while preserving unrelated native registrations."""
    retained = set(_read_records(ledger_path_for(modules_dir))) | {key}
    synchronize_codex_plugins(
        [deployment_from_prepared_snapshot(key, prepared)],
        modules_dir=modules_dir,
        cwd=cwd,
        scope=scope,
        retained_keys=retained,
        patched_snapshots={key: prepared},
    )
    verify_registered_snapshot(modules_dir, key, prepared)


def verify_registered_snapshot(
    modules_dir: Path, key: str, prepared: PreparedCodexSnapshot
) -> None:
    deployment = deployment_from_prepared_snapshot(key, prepared)
    _read_registered_codex_snapshot(modules_dir, deployment, prepared)


def deployment_from_prepared_snapshot(
    key: str, prepared: PreparedCodexSnapshot
) -> CodexNativeDeployment:
    """Route registration and readback through the same prepared payload layout."""
    from apm_cli.codex_plugins.admission import CodexNativePlugin
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.native_plugins.layout import prepared_inventory

    from .manifest import load_codex_compatibility_manifest

    plugins = prepared.snapshot.path / "plugins"
    payload = next(plugins.iterdir())
    manifest = load_codex_compatibility_manifest(payload)
    image_hash = prepared.evidence.record.image_hash
    paths = frozenset(path for path, is_dir in prepared_inventory(payload).items() if not is_dir)
    return CodexNativeDeployment(
        CodexNativePlugin(
            key,
            manifest.name,
            payload,
            image_hash,
            manifest.mcp_server_names,
            prepared.publisher_commit,
        ),
        DeployableSourcePlan(payload, paths),
        image_hash,
    )


def _read_registered_codex_snapshot(
    modules_dir: Path,
    deployment: CodexNativeDeployment,
    expected: PreparedCodexSnapshot,
    *,
    client: CodexNativeClient | None = None,
) -> Path:
    key = deployment.plugin.dependency_key
    record = _read_records(ledger_path_for(modules_dir)).get(key)
    if (
        record is None
        or record.pending
        or record.marketplace_path is None
        or record.installed_root is None
        or record.snapshot != expected.snapshot
        or record.source_commit != expected.publisher_commit
        or record.publisher_hash != expected.publisher_bundle_hash
        or record.patch_hash != expected.evidence.record.hash
        or record.source_hash != expected.evidence.record.image_hash
    ):
        raise CodexNativeError(f"{key}: patched Codex reconciliation is incomplete or stale.")
    marketplace = marketplace_name(modules_dir, key)
    if client is None:
        client = CodexNativeClient.for_scope(InstallScope.USER, modules_dir.parent)
    with client.connect() as rpc:
        config = client.read_config(rpc)
        _preflight(config, marketplace, record.name, record)
        if _table(config, "marketplaces").get(marketplace) != _marketplace(
            record.snapshot
        ) or f"{record.name}@{marketplace}" not in _table(config, "plugins"):
            raise CodexNativeError(f"{key}: native Codex registration is missing or stale.")
        detail = client.read_plugin(rpc, record.marketplace_path, record.name)
        deployed = _observed_root(detail, deployment, record, marketplace)
    if deployed != record.installed_root:
        raise CodexNativeError(f"{key}: installed Codex root differs from settled ownership.")
    return deployed


def _prior_transport(
    record: _Record | None, config: NativeUserConfig, marketplace: str, target: NativeSnapshot
) -> NativeSnapshot | None:
    if record is None:
        return None
    current = _table(config, "marketplaces").get(marketplace)
    if record.previous is not None and current == _marketplace(record.previous):
        return record.previous
    if record.snapshot == target:
        return record.previous
    return record.snapshot


def _retire_unreferenced_snapshot(
    snapshot: NativeSnapshot, records: dict[str, _Record], owner: Path
) -> None:
    """Preserve every snapshot still referenced by settled or pending ownership."""
    path = snapshot.path.resolve()
    if path.is_relative_to((owner / "snapshots" / "prepared").resolve()):
        return  # The preparation owner retains immutable generations.
    if any(
        reference is not None and reference.path.resolve() == path
        for record in records.values()
        for reference in (record.snapshot, record.previous)
    ):
        return
    if snapshot.path.exists():
        safe_rmtree(snapshot.path, owner / "snapshots")


def remove_codex_plugins(
    *,
    modules_dir: Path,
    dependency_keys: set[str],
    cwd: Path,
    scope: InstallScope,
) -> None:
    """Retire selected native registrations before uninstall releases APM ownership."""
    records = _read_records(ledger_path_for(modules_dir))
    if not dependency_keys.intersection(records):
        return
    synchronize_codex_plugins(
        [],
        modules_dir=modules_dir,
        cwd=cwd,
        scope=scope,
        retained_keys=set(records) - dependency_keys,
    )
