"""Declared Git transport for lock-pinned scratch replay (#3374)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.replay_transport import DeclaredTransportIndex, project_declared_transports
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = pytest.mark.unit

_SHA = "a" * 40


def _locked(repo_url: str, **fields: object) -> LockedDependency:
    return LockedDependency(
        repo_url=repo_url,
        host="github.com",
        resolved_commit=_SHA,
        resolved_ref=_SHA,
        **fields,
    )


def _apply(index: DeclaredTransportIndex, lock_dep: LockedDependency) -> DependencyReference:
    return index.apply(lock_dep, lock_dep.to_dependency_ref())


def test_root_scp_declaration_replays_over_ssh() -> None:
    index = DeclaredTransportIndex()
    index.record([DependencyReference.parse("git@github.com:acme/pkg.git")])

    replayed = _apply(index, _locked("acme/pkg"))

    assert replayed.explicit_scheme == "ssh"
    assert replayed.ssh_user == "git"


def test_ssh_url_declaration_carries_user_and_lock_port() -> None:
    index = DeclaredTransportIndex()
    index.record([DependencyReference.parse("ssh://deploy@git.example.com:7999/acme/pkg.git")])
    lock_dep = LockedDependency(
        repo_url="acme/pkg",
        host="git.example.com",
        port=7999,
        resolved_commit=_SHA,
    )

    replayed = _apply(index, lock_dep)

    assert (replayed.explicit_scheme, replayed.ssh_user, replayed.port) == ("ssh", "deploy", 7999)


def test_https_and_shorthand_declarations_keep_their_selection() -> None:
    index = DeclaredTransportIndex()
    index.record(
        [
            DependencyReference.parse("https://github.com/acme/web.git"),
            DependencyReference.parse("acme/short"),
        ]
    )

    assert _apply(index, _locked("acme/web")).explicit_scheme == "https"
    assert _apply(index, _locked("acme/short")).explicit_scheme is None


def test_undeclared_lock_entry_is_unchanged() -> None:
    lock_dep = _locked("acme/other")
    original = lock_dep.to_dependency_ref()

    assert DeclaredTransportIndex().apply(lock_dep, original) is original


def test_first_declaration_wins() -> None:
    index = DeclaredTransportIndex()
    index.record([DependencyReference.parse("git@github.com:acme/pkg.git")])
    index.record([DependencyReference.parse("https://github.com/acme/pkg.git")])

    assert _apply(index, _locked("acme/pkg")).explicit_scheme == "ssh"


def test_replacement_rows_keep_their_projected_source() -> None:
    index = DeclaredTransportIndex()
    index.record([DependencyReference.parse("git@github.com:acme/pkg.git")])
    lock_dep = _locked("acme/pkg")
    lock_dep.replacement = MagicMock()
    dep_ref = DependencyReference.parse("acme/pkg")

    assert index.apply(lock_dep, dep_ref) is dep_ref


def test_project_transports_follow_root_and_installed_package_declarations(
    tmp_path: Path,
) -> None:
    """``apm outdated`` reads the transports install and audit replay use (#5954)."""
    host = "ssh.gitlab.test"
    dump_yaml(
        {
            "name": "consumer",
            "version": "1.0.0",
            "dependencies": {
                "apm": [
                    f"git@{host}:g/parent.git",
                    f"git@{host}:g/absent.git",
                    f"https://{host}/g/web.git",
                    "acme/short",
                ]
            },
        },
        tmp_path / "apm.yml",
    )
    modules = tmp_path / "apm_modules"
    lockfile = LockFile()
    rows = {}
    for repo_url, row_host, parent in [
        ("g/parent", host, None),
        ("g/absent", host, None),
        ("g/web", host, None),
        ("acme/short", "github.com", None),
        ("g/child", host, "g/parent"),
        ("g/orphan", host, "g/absent"),
    ]:
        rows[repo_url] = LockedDependency(
            repo_url=repo_url,
            host=row_host,
            resolved_commit=_SHA,
            depth=2 if parent else 1,
            resolved_by=rows[parent].get_unique_key() if parent else None,
        )
        lockfile.add_dependency(rows[repo_url])
    for parent, child in [("g/parent", "g/child"), ("g/absent", "g/orphan")]:
        manifest = rows[parent].to_dependency_ref().get_install_path(modules) / "apm.yml"
        if parent == "g/parent":
            manifest.parent.mkdir(parents=True)
            dump_yaml(
                {
                    "name": "parent",
                    "version": "1.0.0",
                    "dependencies": {"apm": [f"ssh://git@{host}/{child}.git"]},
                },
                manifest,
            )

    index = project_declared_transports(tmp_path, modules, lockfile)

    assert {repo_url: _apply(index, row).explicit_scheme for repo_url, row in rows.items()} == {
        "g/parent": "ssh",
        "g/absent": "ssh",
        "g/web": "https",
        "acme/short": None,
        "g/child": "ssh",
        "g/orphan": None,
    }


def _write_manifest(path: Path, name: str, children: list) -> None:
    path.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {"name": name, "version": "1.0.0", "dependencies": {"apm": children}},
        path / "apm.yml",
    )


def test_a_child_keeps_the_transport_of_the_parent_install_selected_it_from(
    tmp_path: Path,
) -> None:
    """Root [z, a]: z declares the child over SSH, a over HTTPS. Install selects z's
    declaration, while the lock row names the lowest-key parent, a (#5954 review)."""
    host = "ssh.gitlab.test"
    _write_manifest(
        tmp_path,
        "consumer",
        [f"https://{host}/g/z.git", f"https://{host}/g/a.git"],
    )
    modules = tmp_path / "apm_modules"
    lockfile = LockFile()
    rows = {}
    for repo_url, parent in [("g/z", None), ("g/a", None), ("g/child", "g/a")]:
        rows[repo_url] = LockedDependency(
            repo_url=repo_url,
            host=host,
            resolved_commit=_SHA,
            depth=2 if parent else 1,
            resolved_by=rows[parent].get_unique_key() if parent else None,
        )
        lockfile.add_dependency(rows[repo_url])
    for parent, child in [
        ("g/z", f"ssh://git@{host}/g/child.git"),
        ("g/a", f"https://{host}/g/child.git"),
    ]:
        _write_manifest(rows[parent].to_dependency_ref().get_install_path(modules), parent, [child])

    index = project_declared_transports(tmp_path, modules, lockfile)

    assert _apply(index, rows["g/child"]).explicit_scheme == "ssh"


def test_an_installed_local_parent_declares_its_childs_transport(tmp_path: Path) -> None:
    """A root ``path:`` package that declares an SSH child is read too (#5954 review)."""
    host = "ssh.gitlab.test"
    _write_manifest(tmp_path / "packages" / "parent", "parent", [f"ssh://git@{host}/g/child.git"])
    _write_manifest(tmp_path, "consumer", [{"path": "./packages/parent"}])
    modules = tmp_path / "apm_modules"
    lockfile = LockFile()
    local = LockedDependency(
        repo_url="_local/parent",
        source="local",
        local_path="./packages/parent",
        depth=1,
    )
    lockfile.add_dependency(local)
    child = LockedDependency(
        repo_url="g/child",
        host=host,
        resolved_commit=_SHA,
        depth=2,
        resolved_by=local.get_unique_key(),
    )
    lockfile.add_dependency(child)
    installed = local.to_dependency_ref().get_install_path(modules)
    _write_manifest(installed, "parent", [f"ssh://git@{host}/g/child.git"])

    index = project_declared_transports(tmp_path, modules, lockfile)

    assert _apply(index, child).explicit_scheme == "ssh"


def test_recording_many_packages_selects_declarations_once(tmp_path: Path) -> None:
    """N installed packages cost one declaration-selection pass, not one each (#5977)."""
    host = "ssh.gitlab.test"
    names = [f"p{index:02d}" for index in range(12)]
    _write_manifest(tmp_path, "consumer", [f"ssh://git@{host}/g/{name}.git" for name in names])
    modules = tmp_path / "apm_modules"
    lockfile = LockFile()
    rows = {}
    for name in names:
        rows[name] = LockedDependency(
            repo_url=f"g/{name}", host=host, resolved_commit=_SHA, depth=1
        )
        lockfile.add_dependency(rows[name])
        _write_manifest(
            rows[name].to_dependency_ref().get_install_path(modules),
            name,
            [f"ssh://git@{host}/g/{name}-child.git"],
        )
    children = []
    for name in names:
        child = LockedDependency(
            repo_url=f"g/{name}-child",
            host=host,
            resolved_commit=_SHA,
            depth=2,
            resolved_by=rows[name].get_unique_key(),
        )
        lockfile.add_dependency(child)
        children.append(child)

    index = project_declared_transports(tmp_path, modules, lockfile)

    assert {_apply(index, row).explicit_scheme for row in [*rows.values(), *children]} == {"ssh"}
    assert index.selection_passes == 1
