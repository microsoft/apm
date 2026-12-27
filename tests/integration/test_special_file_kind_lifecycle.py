"""A special file at a path install reads or writes is named, with one remedy that converges (#7554).

PROMISE: P-LAW-filesystem.regular_files_only -- a named pipe or socket where a deployed
skill file goes, or at a file inside a package's source, is refused before anything is
written; the refusal names the real kind of file and no raw system error is shown.
PROMISE: every printed hint reaches its stated outcome -- the one remedy (move it aside,
then run the same install again, named with -g at user scope) ends at rc 0.
PROMISE: the refusal never repeats the packages and options the user gave, whose values can
hold secrets; on a first install, running that same command again installs the package.
PROMISE: when links in the package lead to the special file, the refusal names a link and
the file it leads to, and the printed step (replace that file) ends at rc 0.
PROMISE: where the install is frozen (CI with a lock, or --frozen) the one printed step is to
restore the locked content and run the same command again, and it ends at rc 0.
CELL: OP=install PRIM=skill PLACE={deployed SKILL.md, deployed skill folder, package source}
      FTYPE={fifo,socket} SCOPE={project,user} TGT=claude POLICY=enforcement=block
      LINK={none, read before the file, read after it, chain of two} (package source)
      MODE={resolving, frozen by CI, --frozen} (package source)
"""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_hook_config_special_file_lifecycle import _full_state, _world

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="named pipes and socket files are POSIX"),
    pytest.mark.promise("P-LAW-filesystem.regular_files_only", "P-INV-I7", "P-INV-I8"),
]

_KINDS = {"fifo": "named pipe", "socket": "socket"}
_SKILL = ".claude/skills/s"
# Enforcement on: a blocking org policy (denying an unrelated package) every run is under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


@dataclass
class _Installed:
    """One scope with a local skill package installed under a blocking policy."""

    world: ReplayWorld
    package: Path
    base: Path  # the folder the skill deploys below
    command: tuple[str, ...]

    def install(self, *args: str):
        result = self.world.apm(*(args or self.command), cwd=self.base, expect=None)
        assert "enforcement=block" in _said(result), _said(result)
        return result

    def state(self) -> dict:
        return {
            "base": _full_state(self.base),
            "config": _full_state(self.world.isolated.config_root),
            "package": _full_state(self.package),
        }

    def shown(self, path: Path) -> str:
        if self.base == self.world.project and path.is_relative_to(self.base):
            return path.relative_to(self.base).as_posix()
        home = self.world.isolated.home
        return f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path)


def _said(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _installed(tmp_path: Path, apm_binary_path: Path, scope: str) -> _Installed:
    world = _world(tmp_path, apm_binary_path)  # each apm run is bounded: a hang fails
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    user = scope == "user"
    package = (world.isolated.package_root if user else world.project) / "pkg"
    write(package / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    write(package / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: d\n---\nbody\n")
    write(package / ".apm/skills/s/data.txt", "data\n")
    manifest = {
        "name": "p",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [str(package) if user else "./pkg"]},
    }
    if user:
        base, command = world.isolated.home, ("install", "-g")
        dump_yaml(manifest, world.isolated.config_root / "apm.yml")
        world.apm("config", "set", "policy-source", str(policy), cwd=base)
    else:
        base, command = world.project, ("install",)
        dump_yaml(manifest, base / "apm.yml")
        world.env["APM_POLICY_SOURCE"] = str(policy)
    (base / ".claude").mkdir(exist_ok=True)
    installed = _Installed(world, package, base, command)
    first = installed.install()
    assert first.returncode == 0, _said(first)
    assert (base / _SKILL / "SKILL.md").is_file(), _said(first)
    return installed


def _plant(path: Path, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    if kind == "fifo":
        os.mkfifo(path)
        return
    # Bind by a relative name: an absolute tmp path can exceed the AF_UNIX limit.
    with monkeypatch.context() as patch:
        patch.chdir(path.parent)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(path.name)


def _refused_then_converges(installed: _Installed, path: Path, kind: str) -> None:
    before, mode = installed.state(), path.lstat().st_mode
    refused = installed.install()
    said = _said(refused)
    printed = shlex.join(("apm", *installed.command))
    assert refused.returncode == 1, said
    assert (
        f"Refusing to install: {installed.shown(path)} is not a regular file "
        f"(it is a {_KINDS[kind]}), so it was not read. "
        f"Move it aside, then run the same '{printed}' command again to finish the install."
    ) in said, said
    # One remedy, once: no second "fix the cause and retry" after it.
    assert said.count("Move it aside") == 1 and "fix the cause" not in said, said
    assert "is a directory" not in said and "Errno" not in said and "Traceback" not in said, said
    assert said.isascii(), said
    assert installed.state() == before
    assert stat.S_IFMT(path.lstat().st_mode) == stat.S_IFMT(mode)

    path.rename(installed.world.isolated.work_root / "aside")  # the printed remedy
    rerun = installed.install(*shlex.split(printed)[1:])
    assert rerun.returncode == 0, _said(rerun)


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_special_file_at_a_deployed_skill_file_is_named_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, scope: str
) -> None:
    installed = _installed(tmp_path, apm_binary_path, scope)
    deployed = installed.base / _SKILL / "SKILL.md"
    content = deployed.read_bytes()
    _plant(deployed, kind, monkeypatch)

    _refused_then_converges(installed, deployed, kind)

    assert deployed.read_bytes() == content


@pytest.mark.parametrize("where", [_SKILL, ".claude/skills"])
@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_special_file_at_a_deployed_skill_folder_is_named_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, where: str
) -> None:
    installed = _installed(tmp_path, apm_binary_path, "project")
    folder = installed.base / where
    _plant(folder, kind, monkeypatch)

    _refused_then_converges(installed, folder, kind)

    assert (installed.base / _SKILL / "SKILL.md").is_file()


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_special_file_in_a_package_source_is_named_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, scope: str
) -> None:
    installed = _installed(tmp_path, apm_binary_path, scope)
    source = installed.package / ".apm/skills/s/data.txt"
    deployed = installed.base / _SKILL
    assert (deployed / "data.txt").read_text(encoding="utf-8") == "data\n"
    _plant(source, kind, monkeypatch)

    _refused_then_converges(installed, source, kind)

    # The rerun deploys the package as it now is: the moved file is gone, the skill stays.
    assert not (deployed / "data.txt").exists()
    assert (deployed / "SKILL.md").is_file()


@pytest.mark.parametrize(
    ("links", "kind", "scope"),
    [
        ({"a-link": "m-file"}, "fifo", "project"),
        ({"a-link": "m-file"}, "socket", "project"),
        ({"a-link": "m-file"}, "fifo", "user"),
        ({"z-link": "m-file"}, "fifo", "project"),
        ({"a-link": "b-link", "b-link": "m-file"}, "fifo", "project"),
    ],
    ids=["link-first", "link-first-socket", "link-first-user", "file-first", "chain"],
)
def test_a_link_to_a_special_file_in_a_package_source_names_both_and_converges(
    tmp_path: Path,
    apm_binary_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    links: dict[str, str],
    kind: str,
    scope: str,
) -> None:
    """Moving only the special file aside would leave the link dangling, refused again."""
    installed = _installed(tmp_path, apm_binary_path, scope)
    source = installed.package / ".apm/skills/s"
    real = source / "m-file"
    write(real, "placeholder")
    _plant(real, kind, monkeypatch)
    for name, target in links.items():
        (source / name).symlink_to(target)
    before = installed.state()

    refused = installed.install()

    said = _said(refused)
    printed = shlex.join(("apm", *installed.command))
    shown = installed.shown(real)
    assert refused.returncode == 1, said
    assert (
        f"Refusing to install: {installed.shown(source / min(links))} -> {shown} is not a "
        f"regular file (it is a {_KINDS[kind]}), so it was not read. Replace {shown} with a "
        f"regular file, then run the same '{printed}' command again to finish the install."
    ) in said, said
    assert "aside" not in said and "Errno" not in said and "Traceback" not in said, said
    assert said.isascii(), said
    assert installed.state() == before

    real.unlink()  # the printed remedy
    write(real, "real\n")
    rerun = installed.install(*shlex.split(printed)[1:])
    assert rerun.returncode == 0, _said(rerun)
    for name in ("m-file", *links):
        assert (installed.base / _SKILL / name).read_text(encoding="utf-8") == "real\n"


@pytest.mark.parametrize(
    ("case", "kind", "scope"),
    [
        ("locked", "fifo", "project"),
        ("locked", "socket", "project"),
        ("locked", "fifo", "user"),
        ("linked", "fifo", "project"),
        ("added", "fifo", "project"),
        ("flag", "fifo", "project"),
    ],
    ids=["ci", "ci-socket", "ci-user", "ci-linked", "ci-added", "flag"],
)
def test_a_special_file_refused_by_a_frozen_install_says_to_restore_the_locked_content(
    tmp_path: Path,
    apm_binary_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    kind: str,
    scope: str,
) -> None:
    """Moved aside or replaced, a locked file leaves content the frozen check refuses again."""
    installed = _installed(tmp_path, apm_binary_path, scope)
    source = installed.package / ".apm/skills/s"
    special = source / ("added.txt" if case == "added" else "data.txt")
    if case == "linked":
        (source / "a-link").symlink_to("data.txt")
        assert installed.install().returncode == 0
    locked = special.read_bytes() if special.exists() else None
    if locked is None:
        write(special, "placeholder")
    _plant(special, kind, monkeypatch)
    command = installed.command
    if case == "flag":
        command = (*command, "--frozen")
    else:
        installed.world.env["CI"] = "1"
    before = installed.state()

    refused = installed.world.apm(*command, cwd=installed.base, expect=None)

    said = _said(refused)
    printed = shlex.join(("apm", *installed.command))
    shown = installed.shown(special)
    if case == "linked":
        shown = f"{installed.shown(source / 'a-link')} -> {shown}"
    assert refused.returncode == 1, said
    assert (
        f"Refusing to install: {shown} is not a regular file (it is a {_KINDS[kind]}), "
        "so it was not read."
    ) in said, said
    assert (
        "Restore the locked local content, then run the same "
        f"'{printed}' command again to finish the install."
    ) in said, said
    # One remedy: neither the resolving install's step nor a flag that records other content.
    assert "aside" not in said and "Replace " not in said, said
    assert "to accept" not in said and said.count("command again") == 1, said
    assert "Errno" not in said and "Traceback" not in said and said.isascii(), said
    assert installed.state() == before

    special.unlink()  # the printed remedy: the package holds its locked content again
    if locked is not None:
        special.write_bytes(locked)
    rerun = installed.world.apm(*command, cwd=installed.base, expect=None)
    assert rerun.returncode == 0, _said(rerun)
    deployed = installed.base / _SKILL
    assert (deployed / "data.txt").read_bytes() == b"data\n"
    assert (deployed / "a-link").exists() == (case == "linked")
    assert not (deployed / "added.txt").exists()


def _skill_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    write(root / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: d\n---\nbody\n")


@pytest.mark.parametrize("case", ["local", "local-space", "local-user"])
def test_a_refused_first_install_says_to_run_the_same_command_and_it_installs(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """The refused install left no apm.yml entry, so a bare 'apm install' installs nothing."""
    world = _world(tmp_path, apm_binary_path)
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    user = case == "local-user"
    base = world.isolated.home if user else world.project
    if user:
        world.apm("config", "set", "policy-source", str(policy), cwd=base)
    folder = (world.isolated.package_root if user else base) / (
        "my pkg" if case == "local-space" else "pkg"
    )
    _skill_package(folder, "pkg")
    spec = str(folder) if user else f"./{folder.name}"
    special = folder / ".apm/skills/s/data.txt"
    world.env["APM_POLICY_SOURCE"] = str(policy)
    os.mkfifo(special)
    command = ("install", spec, "--target", "claude", *(("-g",) if user else ()))
    manifest = (world.isolated.config_root if user else base) / "apm.yml"

    refused = world.apm(*command, cwd=base, expect=None)

    said = _said(refused)
    assert refused.returncode == 1 and "enforcement=block" in said, said
    assert "(it is a named pipe), so it was not read." in said, said
    assert said.isascii() and said.count("Move it aside") == 1, said
    named = "apm install -g" if user else "apm install"
    assert f"then run the same '{named}' command again to finish the install." in said, said
    assert not manifest.exists() or spec not in manifest.read_text(encoding="utf-8")

    special.rename(world.isolated.work_root / "aside")  # the printed remedy
    rerun = world.apm(*command, cwd=base, expect=None)
    assert rerun.returncode == 0, _said(rerun)
    assert "body" in (base / _SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert spec in manifest.read_text(encoding="utf-8")


def test_an_update_refused_by_a_special_file_names_the_install_to_run(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its user ran no install, so the printed command is whole and runs as printed."""
    installed = _installed(tmp_path, apm_binary_path, "project")
    source = installed.package / ".apm/skills/s/data.txt"
    _plant(source, "fifo", monkeypatch)

    refused = installed.world.apm("update", "--yes", cwd=installed.base, expect=None)

    said = _said(refused)
    assert refused.returncode == 1, said
    assert "Move it aside, then run 'apm install' to finish the install." in said, said
    source.rename(installed.world.isolated.work_root / "aside")  # the printed remedy
    rerun = installed.install("install")
    assert rerun.returncode == 0, _said(rerun)


def test_a_directory_at_a_deployed_skill_file_keeps_its_wording(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: passes on main and with the change, byte for byte."""
    installed = _installed(tmp_path, apm_binary_path, "project")
    deployed = installed.base / _SKILL / "SKILL.md"
    deployed.unlink()
    deployed.mkdir()

    refused = installed.install()

    assert refused.returncode == 1, _said(refused)
    assert (
        f"{_SKILL}/SKILL.md is a directory that blocks an APM-managed path. "
        "Move it aside, then run the command again."
    ) in _said(refused), _said(refused)
