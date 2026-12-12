"""RESEARCH ONLY, NEVER SHIPPED: L1 zero-cost oracle for #5838 (one-pass local plugin image).

Installs a set of NEW local skills-only Claude plugins at user scope for one
target doing only the work a compliant one-pass design must still do:
resolve each root once; per plugin, one walk of the source (one scandir per
directory), one read and one sha256 per file, one ContentScanner pass per text
file, the in-memory normalization synthesis; each output written once (the
apm_modules image, each deployed file, each deploy-store blob and record, the
normalized-image stamp, the lockfile and the receipt), into directories this
run created (mkdir proves no prior entry; files opened O_CREAT|O_EXCL|O_NOFOLLOW).

Any shape it does not model returns None and the full pipeline runs.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


def _write_new(path: str, data: bytes) -> None:
    fd = os.open(path, _FLAGS, 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


class _Writer:
    """Creates each directory once (mkdir fails on any prior entry) and each file once."""

    def __init__(self) -> None:
        self.made: set[str] = set()

    def ensure(self, directory: str, root: str) -> None:
        if directory in self.made or directory == root:
            return
        parent = os.path.dirname(directory)
        self.ensure(parent, root)
        os.mkdir(directory)
        self.made.add(directory)

    def put(self, root: str, rel: str, data: bytes, *, atomic: bool = False) -> None:
        path = os.path.join(root, *rel.split("/"))
        self.ensure(os.path.dirname(path), root)
        if not atomic:
            _write_new(path, data)
            return
        # Deployed files keep base's temp-file-then-rename write (crash atomicity).
        temp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".apm-tmp")
        _write_new(temp, data)
        os.replace(temp, path)


def _local_sources(apm_package: Any, only_packages: list[str] | None) -> list[Path] | None:
    if not only_packages:
        return None
    wanted = set(only_packages)
    out: list[Path] = []
    for dep in apm_package.get_apm_dependencies():
        local = getattr(dep, "local_path", None)
        if not local:
            continue
        key = dep.get_unique_key()
        if key in wanted or str(local) in wanted:
            out.append(Path(local))
    return out if len(out) == len(wanted) else None


def try_install(apm_package: Any, only_packages: list[str] | None, options: dict) -> Any:
    from apm_cli.core.scope import InstallScope, get_apm_home

    if os.environ.get("APM_L1_ORACLE_OFF"):
        return None
    scope = options.get("scope")
    if scope is not InstallScope.USER or options.get("dry_run") or options.get("update_refs"):
        return None
    targets = options.get("target")
    sources = _local_sources(apm_package, only_packages)
    if not sources:
        return None
    return _install(sources, get_apm_home(), targets)


def _install(sources: list[Path], apm_home: Path, target: Any) -> Any:
    from apm_cli.cache.deploy_store import (
        DeployStore,
        instruction_record_key,
        package_record_key,
    )
    from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
    from apm_cli.deps.plugin_parser import expected_skills_only_normalization
    from apm_cli.install.local_plugin_image import (
        _plain_legacy_plugin,
        _skills_only,
        stamp_normalized_image,
    )
    from apm_cli.models.results import InstallResult
    from apm_cli.security.content_scanner import ContentScanner
    from apm_cli.utils.content_hash import canonical_digest, scan_package_tree

    # Resolve each root once; every path below is a string join under it.
    home = os.path.realpath(os.path.expanduser("~"))
    apm_root = os.path.realpath(apm_home)
    skills_rel = ".config/opencode/skills"
    skills_root = os.path.join(home, *skills_rel.split("/"))
    modules_root = os.path.join(apm_root, "apm_modules", "_local")
    lock_path = get_lockfile_path(Path(apm_root))
    lock = LockFile.read(lock_path)
    if lock is None or not os.path.isdir(skills_root):
        return None

    plans = []
    for source in sources:
        src = os.path.realpath(source)
        plain, plugin_json = _plain_legacy_plugin(None, Path(src))
        if not plain or not _skills_only(Path(src), plugin_json):
            return None
        scan = scan_package_tree(Path(src), strict=True)
        if scan.regular is None:  # a link, special or hard-linked file: full path
            return None
        name = os.path.basename(src)
        image = os.path.join(modules_root, name)
        if os.path.lexists(image) or ("_local/" + name) in lock.dependencies:
            return None
        findings = []
        for rel in sorted(scan.payload):
            try:
                text = scan.kept[rel].decode("utf-8")
            except UnicodeDecodeError:
                continue
            findings.extend(ContentScanner.scan_text(text, filename=rel))
        if ContentScanner.has_critical(findings):
            return None
        manifest, receipt, copied = expected_skills_only_normalization(
            Path(src), plugin_json, scan.payload
        )
        meta = json.loads(scan.kept[".claude-plugin/plugin.json"])
        deployed = {
            rel: skills_rel + "/" + rel[len("skills/") :]
            for rel in scan.payload
            if rel.startswith("skills/")
        }
        for dest in deployed.values():
            skill = dest.split("/")[3]
            if os.path.lexists(os.path.join(skills_root, skill)):
                return None
        plans.append((src, name, image, scan, manifest, receipt, copied, meta, deployed))

    from apm_cli.core.deployment_state import (
        DeploymentLedger,
        DeploymentLocator,
        DeploymentRecord,
        LocatorKind,
    )

    ledger = dict(lock.deployment_ledger.records)
    writer = _Writer()
    store = DeployStore.open_default()
    framed = True
    version = "0.0.0"
    try:
        from apm_cli.version import get_version

        version = get_version()
    except Exception:  # pragma: no cover - research
        pass
    for src, name, image, scan, manifest, receipt, copied, meta, deployed in plans:
        # The apm_modules image: raw payload, synthesized manifest/receipt, .apm/ copies.
        os.makedirs(modules_root, exist_ok=True)
        os.mkdir(image)  # fresh: fails on any prior entry
        for rel in sorted(scan.payload):
            writer.put(image, rel, scan.kept[rel])
        writer.put(image, "apm.yml", manifest)
        writer.put(image, ".apm/.plugin-skill-sources.json", receipt)
        for rel, member in sorted(copied.items()):
            writer.put(image, member, scan.kept[rel])
        stamp_normalized_image(Path(image))
        # Deploy each skill file once; hash it once for the lockfile.
        hashes: dict[str, str] = {}
        files: dict[str, list[str]] = {}
        dirs: set[str] = set()
        for rel, dest in sorted(deployed.items()):
            data = scan.kept[rel]
            writer.put(skills_root, dest[len(skills_rel) + 1 :], data, atomic=True)
            canon = canonical_digest(data)
            hashes[dest] = "sha256:" + canon
            files[dest] = [canon, scan.file_digests[rel]]
            dirs.add("/".join(dest.split("/")[:4]))
            if store is not None:
                store.put(canon, data)
        digests = scan.digests(legacy=not framed)
        content_hash = digests.framed if framed else digests.legacy
        row = {
            "repo_url": "_local/" + name,
            "name": meta.get("name", name),
            "version": meta.get("version"),
            "package_type": "marketplace_plugin",
            "deployed_files": sorted([*dirs, *hashes]),
            "deployed_file_hashes": dict(sorted(hashes.items())),
            "source": "local",
            "local_path": src,
            "content_hash": content_hash,
        }
        dep = LockedDependency.from_dict(row)
        lock.add_dependency(dep, project_ledger=False)
        for value in row["deployed_files"]:
            locator = DeploymentLocator(LocatorKind.PROJECT_RELATIVE, "opencode", value, None, "user")
            ledger[locator.key] = DeploymentRecord(locator, (src,), src, hashes.get(value))
        if store is not None:
            key = package_record_key(
                dep.repo_url, dep.resolved_commit, content_hash, ["opencode"], version, "user"
            )
            store.put_record(key, {"v": 1, "files": files, "ascii_only": False, "body": None})
            store.put_record(
                instruction_record_key(dep.get_unique_key(), content_hash),
                {"v": 1, "kind": "instructions", "instructions": []},
            )
        print(f"  [+] {src} (local)\n  |-- {len(dirs)} skill(s) integrated -> {skills_rel}/")
    lock.deployment_ledger = DeploymentLedger(records=ledger)
    lock.write(lock_path)
    _write_receipt(apm_root, home, plans)
    print(f"[*] Installed {len(plans)} APM dependencies.")
    sys.stdout.flush()
    return InstallResult(installed_count=len(plans), committed=True)


def _write_receipt(apm_root: str, home: str, plans: list) -> None:
    """Equal-cost stand-in: one read, one parse, one write of the receipt with every new binding."""
    import glob

    paths = glob.glob(os.path.join(apm_root, "deployment-receipts", "*.json"))
    if len(paths) != 1:
        return
    path = paths[0]
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    for src, _name, _image, scan, _m, _r, _c, _meta, deployed in plans:
        for rel, dest in deployed.items():
            key = f"opencode||user|{dest}"
            inner = [[f"opencode||project|{dest}", [src], src]]
            data["bindings"][key] = [src, json.dumps(inner, separators=(",", ":"))]
            data["destinations"][key] = os.path.join(home, *dest.split("/"))
            data["records"].append(
                {
                    "active_owner": src,
                    "content_hash": "sha256:" + scan.file_digests[rel],
                    "kind": "project-relative",
                    "owners": [src],
                    "runtime": None,
                    "scope": "user",
                    "target": "opencode",
                    "value": dest,
                }
            )
    data["records"].sort(key=lambda r: (r["target"], r["value"]))
    data["bindings"] = dict(sorted(data["bindings"].items()))
    data["destinations"] = dict(sorted(data["destinations"].items()))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
    os.replace(tmp, path)
