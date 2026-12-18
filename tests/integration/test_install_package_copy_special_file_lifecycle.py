"""Install never blocks on a non-regular file in an installed package copy (#6397).

PROMISE: P-LAW-filesystem.regular_files_only -- APM never blocks on or reads
a non-regular file (FIFO, socket, device) in an installed package copy; the
pre-deploy source scan reads only through ``path_security``'s regular-file
open, so install refuses within bounded time, names the path, exits 1 and
leaves the project as it was (source: #6397 apm-scope:v1 record).
CELL: OP=install SRC=local PRIM=instructions SCOPE=project LOCK=present
DEPLOYED=yes FTYPE={fifo,socket} (the file sits in apm_modules/_local/<pkg>);
and OP=install SRC=git FTYPE=fifo with the fast path declined (root .apm/): the
full pipeline's deploy plan admits regular files only, so it never reads the
FIFO, never deploys it and never blocks.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import write
from tests.integration.test_hook_config_special_file_lifecycle import _full_state, _world

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(
        sys.platform == "win32", reason="FIFOs and UNIX socket files are POSIX-only"
    ),
    pytest.mark.promise(
        "P-LAW-filesystem.regular_files_only",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I6",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

_TARGET = "copilot"
_DEPLOYED = f"{KNOWN_TARGETS[_TARGET].root_dir}/instructions/a.instructions.md"


def _make_special(path: Path, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if kind == "fifo":
        os.mkfifo(path)
        return
    # Bind by a relative name: an absolute tmp path can exceed the AF_UNIX limit.
    with monkeypatch.context() as patch:
        patch.chdir(path.parent)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(path.name)


@pytest.mark.parametrize("kind", ["fifo", "socket"])
def test_install_refuses_a_special_file_in_an_installed_package_copy(
    tmp_path: Path, apm_binary_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A FIFO or socket in the installed copy is refused by name; install never blocks."""
    # The bounded runner (60s) fails a blocked read here instead of hanging the job.
    world = _world(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    write(package / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(package / ".apm/instructions/a.instructions.md", '---\napplyTo: "**"\n---\nBe kind.\n')
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [_TARGET],
            "dependencies": {"apm": ["./vendor/p"]},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    copy = world.project / "apm_modules" / "_local" / "p"
    assert (copy / "apm.yml").is_file(), sorted(p.name for p in copy.parent.iterdir())
    special = copy / f"special-{kind}"
    _make_special(special, kind, monkeypatch)
    rel = special.relative_to(world.project).as_posix()
    before = _full_state(world.project)

    result = world.apm("install", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    refusal = (
        f"Refusing to read a package file that is not a regular file: {rel}. "
        "Remove it, then run 'apm install' to finish the install."
    )
    assert text.count(refusal) == 1, text
    assert "Traceback" not in text and text.isascii(), text
    assert _full_state(world.project) == before
    # The printed hint: remove it, then run apm install.
    special.unlink()
    world.apm("install")
    assert "Be kind." in (world.project / _DEPLOYED).read_text(encoding="utf-8")


def test_the_full_pipeline_never_reads_or_deploys_a_fifo_in_a_package_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With the fast path declined, a FIFO in a cached copy is neither read nor deployed."""
    world = _world(tmp_path, apm_binary_path)

    def author(root: Path, name: str) -> None:
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
        write(root / ".apm/instructions/a.instructions.md", '---\napplyTo: "**"\n---\nBe kind.\n')

    dep = world.publish("p", author)
    dump_yaml(
        {"name": "proj", "version": "1.0.0", "targets": [_TARGET], "dependencies": {"apm": [dep]}},
        world.project / "apm.yml",
    )
    # Root project primitives send every install through the full pipeline.
    write(world.project / ".apm/instructions/r.instructions.md", '---\napplyTo: "**"\n---\nR.\n')
    world.apm("install")
    fifo = world.project / "apm_modules" / dep / ".apm/instructions/b.instructions.md"
    os.mkfifo(fifo)
    before = _full_state(world.project)

    result = world.apm("install", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "Traceback" not in text and text.isascii(), text
    assert _full_state(world.project) == before
    deployed = world.project / _DEPLOYED
    assert not (deployed.parent / "b.instructions.md").exists()
    assert "Be kind." in deployed.read_text(encoding="utf-8")
