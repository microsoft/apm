"""RESEARCH ONLY, NEVER SHIPPED: L1 oracle variant C for #5838 (one-pass local plugin image).

Installs NEW local skills-only Claude plugins at user scope (POSIX only) doing what
the compliant one-pass design must still do, per the AUD rulings of 2026-12-12:
the same policy-gate owner and the same validator owner before any write; one
strict walk/read/sha256 per source file; ContentScanner once per UTF-8 file; the
real normalization synthesis; every new image and skill directory built under a
sibling temp name through dir fds (mkdir/open with dir_fd, O_NOFOLLOW|O_DIRECTORY
on every component, O_CREAT|O_EXCL|O_NOFOLLOW files, short-write check) and
published with ONE rename per directory; an in-memory rollback journal on held
dir fds; real deploy-store blobs and records (body and policy fields), lockfile
and receipt; the normalized-image stamp written last.

Any shape it does not model (Windows, --dry-run, --frozen, project scope, an
org policy, an existing destination) returns None and the full pipeline runs.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any

_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


class _Journal:
    """Paths this command created, recorded before their bytes; removed on failure."""

    def __init__(self) -> None:
        self.trees: list[_FreshTree] = []

    def rollback(self) -> None:
        for tree in reversed(self.trees):
            tree.remove()


class _FreshTree:
    """One new directory tree built under a temp name from a held parent dir fd."""

    def __init__(self, parent_fd: int, final: str, journal: _Journal) -> None:
        self.parent_fd = parent_fd
        self.final = final
        self.name = f".{final}.apm-{os.getpid()}-{secrets.token_hex(4)}"
        journal.trees.append(self)
        self.created: list[tuple[str, bool]] = []
        os.mkdir(self.name, 0o777, dir_fd=parent_fd)
        self.root_fd = os.open(self.name, _DIR, dir_fd=parent_fd)
        self._fds: dict[str, int] = {"": self.root_fd}

    def _dir(self, rel: str) -> int:
        fd = self._fds.get(rel)
        if fd is not None:
            return fd
        parent, _, name = rel.rpartition("/")
        parent_fd = self._dir(parent)
        self.created.append((rel, True))
        os.mkdir(name, 0o777, dir_fd=parent_fd)
        fd = os.open(name, _DIR, dir_fd=parent_fd)
        self._fds[rel] = fd
        return fd

    def put(self, rel: str, data: bytes) -> None:
        parent, _, name = rel.rpartition("/")
        dir_fd = self._dir(parent)
        self.created.append((rel, False))
        fd = os.open(name, _NEW_FILE, 0o666, dir_fd=dir_fd)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
        finally:
            os.close(fd)

    def seal(self) -> None:
        """Close every sub-directory fd; keep the root fd for rollback."""
        for rel, fd in self._fds.items():
            if rel:
                os.close(fd)
        self._fds = {"": self.root_fd}

    def publish(self) -> None:
        """ONE rename onto the final name; an existing entry refuses (full path)."""
        try:
            os.stat(self.final, dir_fd=self.parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError(self.final)
        os.rename(self.name, self.final, src_dir_fd=self.parent_fd, dst_dir_fd=self.parent_fd)
        self.name = self.final

    def remove(self) -> None:
        """Unlink only journalled entries, via dir fds, never following a link."""
        for rel, is_dir in reversed(self.created):
            parent, _, name = rel.rpartition("/")
            try:
                fd = self.root_fd
                opened = []
                for part in [p for p in parent.split("/") if p]:
                    fd = os.open(part, _DIR, dir_fd=fd)
                    opened.append(fd)
                try:
                    if is_dir:
                        os.rmdir(name, dir_fd=fd)
                    else:
                        os.unlink(name, dir_fd=fd)
                finally:
                    for o in opened:
                        os.close(o)
            except OSError:
                continue
        try:
            os.rmdir(self.name, dir_fd=self.parent_fd)
        except OSError:
            pass

    def close(self) -> None:
        self.seal()
        os.close(self.root_fd)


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

    if os.environ.get("APM_L1_ORACLE_OFF") or os.name == "nt":
        return None
    if (
        options.get("scope") is not InstallScope.USER
        or options.get("dry_run")
        or options.get("frozen")
        or options.get("update_refs")
    ):
        return None
    sources = _local_sources(apm_package, only_packages)
    if not sources:
        return None
    return _install(apm_package, sources, get_apm_home(), options)


def _policy_gate(apm_package: Any, home: str, lock: Any, deps: list, options: dict) -> Any:
    """The install's policy-gate owner, run before any write (fast_output pattern)."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.phases import policy_gate

    gate = SimpleNamespace(
        project_root=Path(home),
        scope=InstallScope.USER,
        apm_package=apm_package,
        logger=options.get("logger"),
        no_policy=bool(options.get("no_policy", False)),
        dry_run=False,
        only_packages=None,
        deps_to_install=deps,
        all_apm_deps=list(apm_package.get_apm_dependencies()),
        existing_lockfile=lock,
        dependency_graph=None,
        declared_direct_refs=None,
        marketplace_provenance=None,
        prefetch_policy_denials=[],
        direct_mcp_deps=list(apm_package.get_all_mcp_dependencies()),
        policy_fetch=None,
        policy_enforcement_active=False,
    )
    policy_gate.run(gate)
    return gate


def _plan(sources, lock, skills_rel, skills_root, modules_root):
    from apm_cli.deps.plugin_parser import expected_skills_only_normalization
    from apm_cli.install.local_plugin_image import _plain_legacy_plugin, _skills_only
    from apm_cli.security.content_scanner import ContentScanner
    from apm_cli.utils.content_hash import scan_package_tree

    plans = []
    for source in sources:
        src = os.path.realpath(source)
        plain, plugin_json = _plain_legacy_plugin(None, Path(src))
        if not plain or not _skills_only(Path(src), plugin_json):
            return None
        scan = scan_package_tree(Path(src), strict=True)
        if scan.regular is None:
            return None
        name = os.path.basename(src)
        if os.path.lexists(os.path.join(modules_root, name)) or ("_local/" + name) in (
            lock.dependencies
        ):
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
            if os.path.lexists(os.path.join(skills_root, dest.split("/")[3])):
                return None
        plans.append((src, name, scan, manifest, receipt, copied, meta, deployed))
    return plans


def _install(apm_package: Any, sources: list[Path], apm_home: Path, options: dict) -> Any:
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    home = os.path.realpath(os.path.expanduser("~"))
    apm_root = os.path.realpath(apm_home)
    skills_rel = ".config/opencode/skills"
    skills_root = os.path.join(home, *skills_rel.split("/"))
    modules_root = os.path.join(apm_root, "apm_modules", "_local")
    lock_path = get_lockfile_path(Path(apm_root))
    lock = LockFile.read(lock_path)
    if lock is None or not os.path.isdir(skills_root):
        return None
    plans = _plan(sources, lock, skills_rel, skills_root, modules_root)
    if not plans:
        return None
    gate = _policy_gate(apm_package, home, lock, [], options)
    fetch = gate.policy_fetch
    if fetch is not None and getattr(fetch, "policy", None) is not None:
        return None  # a present org policy: full path until it has a parity cell
    journal = _Journal()
    try:
        return _write(plans, lock, lock_path, home, apm_root, skills_rel, skills_root,
                      modules_root, journal, gate, options)
    except BaseException:
        journal.rollback()
        raise
    finally:
        for tree in journal.trees:
            try:
                tree.close()
            except OSError:
                pass


def _write(plans, lock, lock_path, home, apm_root, skills_rel, skills_root, modules_root,
           journal, gate, options):
    from apm_cli.cache.deploy_store import (
        DeployStore,
        instruction_record_key,
        package_record_key,
    )
    from apm_cli.core.deployment_state import (
        DeploymentLedger,
        DeploymentLocator,
        DeploymentRecord,
        LocatorKind,
    )
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.install.diff_apply import _BODIES, capture_body
    from apm_cli.install.local_plugin_image import stamp_normalized_image
    from apm_cli.models.results import InstallResult
    from apm_cli.models.validation import validate_apm_package
    from apm_cli.policy.outcome_routing import effective_policy_fingerprint
    from apm_cli.utils.content_hash import canonical_digest
    from apm_cli.version import get_version

    os.makedirs(modules_root, exist_ok=True)
    modules_fd = os.open(modules_root, _DIR)
    skills_fd = os.open(skills_root, _DIR)
    store = DeployStore.open_default()
    version = get_version()
    policy = effective_policy_fingerprint(gate.policy_fetch, disabled=gate.no_policy)
    logger = options.get("logger")
    ledger = dict(lock.deployment_ledger.records)
    records = []
    try:
        for src, name, scan, manifest, receipt, copied, meta, deployed in plans:
            image = _FreshTree(modules_fd, name, journal)
            for rel in sorted(scan.payload):
                image.put(rel, scan.kept[rel])
            image.put("apm.yml", manifest)
            image.put(".apm/.plugin-skill-sources.json", receipt)
            for rel, member in sorted(copied.items()):
                image.put(member, scan.kept[rel])
            image.seal()
            # The same validator owner over the unpublished image (read-only: it writes
            # nothing). Research cost stand-in: the design runs it over the in-memory tree.
            verdict = validate_apm_package(
                Path(modules_root) / image.name, source_path=Path(src), read_only=True
            )
            if not verdict.is_valid:
                raise RuntimeError(f"l1 oracle: validator refused {src}: {verdict.errors}")
            image.publish()
            hashes: dict[str, str] = {}
            files: dict[str, list[str]] = {}
            skills: dict[str, _FreshTree] = {}
            for rel, dest in sorted(deployed.items()):
                skill, _, inner = dest[len(skills_rel) + 1 :].partition("/")
                tree = skills.get(skill)
                if tree is None:
                    tree = skills[skill] = _FreshTree(skills_fd, skill, journal)
                data = scan.kept[rel]
                tree.put(inner, data)
                canon = canonical_digest(data)
                hashes[dest] = "sha256:" + canon
                files[dest] = [canon, scan.file_digests[rel]]
                if store is not None:
                    store.put(canon, data)
            for tree in skills.values():
                tree.seal()
                tree.publish()
            dirs = sorted(skills_rel + "/" + s for s in skills)
            digests = scan.digests(legacy=False)
            row = {
                "repo_url": "_local/" + name,
                "name": meta.get("name", name),
                "version": meta.get("version"),
                "package_type": "marketplace_plugin",
                "deployed_files": sorted([*dirs, *hashes]),
                "deployed_file_hashes": dict(sorted(hashes.items())),
                "source": "local",
                "local_path": src,
                "content_hash": digests.framed,
            }
            dep = LockedDependency.from_dict(row)
            lock.add_dependency(dep, project_ledger=False)
            for value in row["deployed_files"]:
                locator = DeploymentLocator(
                    LocatorKind.PROJECT_RELATIVE, "opencode", value, None, "user"
                )
                ledger[locator.key] = DeploymentRecord(locator, (src,), src, hashes.get(value))
            body_logger = capture_body(logger, dep.get_unique_key())
            if body_logger is not None:
                body_logger.tree_item(f"  |-- {len(skills)} skill(s) integrated -> {skills_rel}/")
            records.append((dep, files, digests.framed, image))
        lock.deployment_ledger = DeploymentLedger(records=ledger)
        lock.write(lock_path)
        if store is not None:
            for dep, files, content_hash, _image in records:
                key = package_record_key(
                    dep.repo_url, dep.resolved_commit, content_hash, ["opencode"], version, "user"
                )
                record = {
                    "v": 1,
                    "files": files,
                    "ascii_only": False,
                    "body": _BODIES.get(dep.get_unique_key()),
                }
                if policy is not None:
                    record["policy"] = policy
                store.put_record(key, record)
                store.put_record(
                    instruction_record_key(dep.get_unique_key(), content_hash),
                    {"v": 1, "kind": "instructions", "instructions": []},
                )
        _write_receipt(apm_root, home, plans)
        for _dep, _files, _hash, _image in records:
            stamp_normalized_image(Path(modules_root) / _dep.repo_url.split("/", 1)[1])
    finally:
        os.close(modules_fd)
        os.close(skills_fd)
    print(f"[*] Installed {len(plans)} APM dependencies.")
    sys.stdout.flush()
    return InstallResult(installed_count=len(plans), committed=True)


def _write_receipt(apm_root: str, home: str, plans: list) -> None:
    """The receipt: one read, one parse, one atomic write with every new binding."""
    import glob

    from apm_cli.utils.content_hash import canonical_digest

    paths = glob.glob(os.path.join(apm_root, "deployment-receipts", "*.json"))
    if len(paths) != 1:
        return
    path = paths[0]
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    for src, _name, scan, _m, _r, _c, _meta, deployed in plans:
        for rel, dest in deployed.items():
            key = f"opencode||user|{dest}"
            inner = [[f"opencode||project|{dest}", [src], src]]
            data["bindings"][key] = [src, json.dumps(inner, separators=(",", ":"))]
            data["destinations"][key] = os.path.join(home, *dest.split("/"))
            data["records"].append(
                {
                    "active_owner": src,
                    "content_hash": "sha256:" + canonical_digest(scan.kept[rel]),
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
    tmp = path + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
    os.replace(tmp, path)
