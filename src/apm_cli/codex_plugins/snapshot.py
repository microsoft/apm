"""APM-owned Git transport snapshots of the canonical admitted source plan."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from apm_cli.cache.cached_repo import (
    UntrustedCachedRepoError,
    cached_repo_env,
    inert_git_args,
    require_trusted_cached_repo,
)
from apm_cli.codex_plugins.client import CodexNativeError
from apm_cli.core.remediation import CODEX_NATIVE_REGISTRATION_UNVERIFIED
from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.utils.atomic_io import atomic_write_text
from apm_cli.utils.content_hash import compute_native_bundle_hash
from apm_cli.utils.git_env import (
    clear_git_auth_env,
    clear_git_platform_token_env,
    get_git_executable,
    git_no_hooks_args,
    git_no_templates_args,
    git_subprocess_env,
)
from apm_cli.utils.path_security import ensure_path_within, has_symlink_component, safe_rmtree
from apm_cli.utils.paths import portable_relpath


@dataclass(frozen=True)
class NativeSnapshot:
    """Transport/deployment identity, separate from the original dependency pin."""

    path: Path
    content_commit: str
    catalog_commit: str


def _git(root: Path, arguments: list[str], *, input_bytes: bytes | None = None) -> str:
    """Run only local Git plumbing without credentials, hooks, filters, or templates.

    A snapshot repository persists in ``apm_modules``, so every run after
    ``init`` first checks it holds only the Git state ``init`` writes.
    """
    if arguments[0] != "init":
        try:
            require_trusted_cached_repo(root, bare=False, origin_ok=lambda _url: False)
        except UntrustedCachedRepoError as error:
            raise CodexNativeError(
                "The local native transport snapshot holds unexpected Git state; "
                "remove it and retry."
            ) from error
    env = cached_repo_env(git_subprocess_env(), root)
    clear_git_platform_token_env(env, remove=True)
    clear_git_auth_env(env, remove_helpers=True)
    env.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "APM",
            "GIT_AUTHOR_EMAIL": "apm@localhost",
            "GIT_COMMITTER_NAME": "APM",
            "GIT_COMMITTER_EMAIL": "apm@localhost",
        }
    )
    try:
        result = subprocess.run(
            [
                get_git_executable(),
                *git_no_hooks_args(),
                *inert_git_args(),
                "-c",
                "core.autocrlf=false",
                "-c",
                "core.longpaths=true",
                "-c",
                "gc.auto=0",
                "-c",
                "commit.gpgsign=false",
                *arguments,
            ],
            cwd=root,
            env=env,
            input=input_bytes,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CodexNativeError("Cannot create the local native transport snapshot.") from error
    if result.returncode:
        raise CodexNativeError(
            "Local Git snapshot creation failed. Check Git and write permissions before retrying."
        )
    return result.stdout.decode("utf-8").strip()


def _index_files(root: Path, paths: list[Path]) -> None:
    """Stage exact bytes in one batch, without applying publisher Git attributes."""
    quoted_paths = "".join(json.dumps(str(path), ensure_ascii=False) + "\n" for path in paths)
    blobs = _git(
        root,
        ["hash-object", "--no-filters", "-w", "--stdin-paths"],
        input_bytes=quoted_paths.encode("utf-8"),
    ).splitlines()
    if len(blobs) != len(paths):
        raise CodexNativeError("Git did not record the complete native snapshot.")
    rows = []
    for path, blob in zip(paths, blobs, strict=True):
        mode = "100755" if path.stat().st_mode & stat.S_IXUSR else "100644"
        rows.append(f"{mode} {blob}\t{portable_relpath(path, root)}\0")
    _git(root, ["update-index", "--add", "-z", "--index-info"], input_bytes="".join(rows).encode())


def prepare_snapshot(
    plan: DeployableSourcePlan,
    destination: Path,
    marketplace: str,
    plugin_name: str,
    *,
    expected_hash: str,
    published_path: Path | None = None,
) -> NativeSnapshot:
    """Materialize only admitted bytes; Codex owns every native-cache mutation."""
    if compute_native_bundle_hash(plan.source_root) != expected_hash:
        raise CodexNativeError(
            "Codex plugin source changed after admission. "
            + CODEX_NATIVE_REGISTRATION_UNVERIFIED.sentence()
        )
    if destination.exists() or destination.is_symlink():
        raise CodexNativeError(
            "Native snapshot destination already exists; refusing to replace it."
        )
    destination.mkdir(parents=True)
    with ExitStack() as rollback:
        rollback.callback(safe_rmtree, destination, destination.parent)
        snapshot = _populate_snapshot(
            plan, destination, marketplace, plugin_name, expected_hash, published_path
        )
        rollback.pop_all()
        return snapshot


def _populate_snapshot(
    plan: DeployableSourcePlan,
    destination: Path,
    marketplace: str,
    plugin_name: str,
    expected_hash: str,
    published_path: Path | None,
) -> NativeSnapshot:
    """Populate a newly owned directory while the caller holds its rollback."""
    payload = destination / "plugins" / plugin_name
    ensure_path_within(payload, destination)
    payload.mkdir(parents=True)
    copied = []
    for relative in sorted(plan.paths):
        source = plan.source_root / relative
        target = payload / relative
        ensure_path_within(source, plan.source_root)
        ensure_path_within(target, payload)
        if has_symlink_component(plan.source_root, source):
            raise CodexNativeError("Codex plugin source changed to a symlink after admission.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(target)
    if compute_native_bundle_hash(payload) != expected_hash:
        raise CodexNativeError(
            "Native source plan does not contain the complete admitted bundle; registration refused."
        )
    _git(destination, ["init", "--initial-branch=main", *git_no_templates_args()])
    _index_files(destination, copied)
    _git(destination, ["commit", "-m", "APM admitted native package snapshot"])
    content_commit = _git(destination, ["rev-parse", "HEAD"])
    catalog = destination / _CATALOG
    catalog.parent.mkdir(parents=True)
    atomic_write_text(
        catalog,
        _catalog_text(published_path or destination, marketplace, plugin_name, content_commit),
    )
    _index_files(destination, [catalog])
    _git(destination, ["commit", "-m", "APM pinned native marketplace generation"])
    return NativeSnapshot(destination, content_commit, _git(destination, ["rev-parse", "HEAD"]))


_CATALOG = ".agents/plugins/marketplace.json"


def _catalog_text(path: Path, marketplace: str, name: str, commit: str) -> str:
    return (
        json.dumps(
            {
                "name": marketplace,
                "plugins": [
                    {
                        "name": name,
                        "source": {
                            "source": "url",
                            "url": path.as_uri(),
                            "path": f"plugins/{name}",
                            "sha": commit,
                        },
                        "policy": {"installation": "AVAILABLE", "authentication": "ON_USE"},
                    }
                ],
            },
            indent=2,
        )
        + "\n"
    )


def _verify_transport_controls(path: Path) -> None:
    from apm_cli.native_plugins.layout import checked_prepared_path, prepared_inventory

    git = checked_prepared_path(path / ".git")
    files = {name for name, directory in prepared_inventory(git).items() if not directory}
    allowed = {
        "HEAD",
        "config",
        "index",
        "COMMIT_EDITMSG",
        "refs/heads/main",
        "logs/HEAD",
        "logs/refs/heads/main",
    }
    if any(
        name not in allowed and not re.fullmatch(r"objects/[0-9a-f]{2}/[0-9a-f]{38}", name)
        for name in files
    ):
        raise CodexNativeError("Unexpected Git control files in the prepared Codex snapshot.")
    # Only git init's local defaults may be read by Git. In particular, no
    # includes, alternates, replacements, hooks, or helper settings are allowed.
    config = (git / "config").read_text(encoding="ascii").splitlines()
    if (
        not config
        or config[0] != "[core]"
        or any(
            not re.fullmatch(
                r"\s*(repositoryformatversion = 0|bare = false|"
                r"(filemode|logallrefupdates|ignorecase|symlinks) = (true|false))",
                line,
            )
            for line in config[1:]
        )
    ):
        raise CodexNativeError("Unexpected Git configuration in the prepared Codex snapshot.")
    if (git / "HEAD").read_bytes() != b"ref: refs/heads/main\n":
        raise CodexNativeError("Unexpected Git HEAD in the prepared Codex snapshot.")


def _verify_tree(root: Path, commit: str, files: set[str]) -> None:
    expected = set()
    for relative in files:
        path = root / relative
        info = path.stat()
        blob = hashlib.sha1(f"blob {info.st_size}\0".encode(), usedforsecurity=False)
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                blob.update(chunk)
        mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
        expected.add(f"{mode} blob {blob.hexdigest()}\t{relative}")
    entries = _git(root, ["ls-tree", "-r", "-z", commit]).split("\0")
    if set(entries[:-1]) != expected or len(entries) != len(expected) + 1:
        raise CodexNativeError("Git tree differs from the verified Codex snapshot files.")


def verify_prepared_snapshot(
    path: Path,
    published_path: Path,
    marketplace: str,
    name: str,
    paths: frozenset[str],
) -> NativeSnapshot:
    """Verify the pinned transport without trusting Git controls from a reused snapshot."""
    _verify_transport_controls(path)
    head = _git(path, ["rev-list", "--parents", "-n", "1", "HEAD"]).split()
    if len(head) != 2 or not all(re.fullmatch(r"[0-9a-f]{40}", oid) for oid in head):
        raise CodexNativeError("Invalid commit chain in the prepared Codex snapshot.")
    catalog, content = head
    if _git(path, ["rev-list", "--parents", "-n", "1", content]) != content:
        raise CodexNativeError("Unexpected publisher tree history in the Codex snapshot.")
    if (path / _CATALOG).read_bytes() != _catalog_text(
        published_path, marketplace, name, content
    ).encode():
        raise CodexNativeError("Prepared Codex catalog does not bind the verified transport.")
    _git(path, ["fsck", "--full", "--strict", "--no-reflogs"])
    payload = {f"plugins/{name}/{member}" for member in paths}
    _verify_tree(path, content, payload)
    _verify_tree(path, catalog, payload | {_CATALOG})
    return NativeSnapshot(path, content, catalog)


def repair_generation(snapshot: NativeSnapshot) -> NativeSnapshot:
    """Refresh transport identity without changing package bytes or their content pin."""
    _git(
        snapshot.path,
        ["commit", "--allow-empty", "-m", "APM owned native cache repair generation"],
    )
    return NativeSnapshot(
        snapshot.path, snapshot.content_commit, _git(snapshot.path, ["rev-parse", "HEAD"])
    )
