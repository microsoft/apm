"""Drift replay served from render records never changes an audit verdict (#4940).

A package whose deployed files are byte copies of its sources is replayed from
its render record; every other package (here, hooks) replays live. The audit
output and exit code must be identical with records on and with
``APM_AUDIT_RECORDS=0``, on a clean project and after a hand edit.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import (
    ReplayWorld,
    apm_package,
    hooks_package,
    write,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-ci-audit-scratch-materialization"),
]


def _verbatim_package(root: Path, name: str) -> None:
    """Instructions, an agent, a prompt and a skill whose deployed files are byte copies."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    write(root / ".apm/instructions/style.instructions.md", '---\napplyTo: "**"\n---\nBe brief.\n')
    write(
        root / ".apm/agents/plain-rev.agent.md",
        "---\nname: plain-rev\ndescription: Reviewer\n---\nReview.\n",
    )
    write(root / ".apm/prompts/plain-hello.prompt.md", "---\ndescription: Hello\n---\nSay hello.\n")
    write(
        root / ".apm/skills/plain-helper/SKILL.md",
        "---\nname: plain-helper\ndescription: Help\n---\nHelp.\n",
    )
    write(root / ".apm/skills/plain-helper/references/ref.md", "Ref.\n")


_SUMMARY = re.compile(r"^\[i\] drift replay: (\d+) package\(s\) from records, (\d+) live$", re.M)


def _audit(world: ReplayWorld, *args: str, records: bool) -> CommandResult:
    env = dict(world.env)
    env["APM_AUDIT_RECORDS"] = "1" if records else "0"
    return world.runner.run(("audit", *args), cwd=world.project, env=env)


def _same_verdict(world: ReplayWorld, *args: str) -> tuple[CommandResult, CommandResult]:
    served = _audit(world, *args, records=True)
    live = _audit(world, *args, records=False)
    evidence = f"served={served.stdout!r} {served.stderr!r}\nlive={live.stdout!r} {live.stderr!r}"
    assert served.returncode == live.returncode, evidence
    assert served.stdout == live.stdout, evidence
    # Default output is unchanged by records: the served/live line is --verbose only.
    assert _SUMMARY.search(served.stderr) is None, evidence
    assert _SUMMARY.search(live.stderr) is None, evidence
    assert served.stderr == live.stderr, evidence
    return served, live


def _replay_counts(world: ReplayWorld, *, records: bool) -> tuple[str, str]:
    """(served, live) package counts from the --verbose drift replay summary."""
    result = _audit(world, "--ci", "--no-fail-fast", "--verbose", records=records)
    found = _SUMMARY.search(result.stderr)
    assert found is not None, result.stdout + result.stderr
    return found.groups()


def test_record_served_replay_gives_the_live_verdict(tmp_path: Path, apm_binary_path: Path) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    # A verbatim package (served), a linking one (rendered, live) and hooks (live).
    deps = [
        world.publish("plain", _verbatim_package),
        world.publish("pkg", apm_package),
        world.publish("hk", hooks_package),
    ]
    listed = "".join(f"    - {dep}\n" for dep in deps)
    write(
        world.project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n{listed}",
    )
    world.apm("install")

    served, _live = _same_verdict(world, "--ci", "--no-fail-fast")
    assert served.returncode == 0, served.stdout + served.stderr
    assert _replay_counts(world, records=True) == ("1", "2")
    assert _replay_counts(world, records=False) == ("0", "3")
    _same_verdict(world)

    edited = world.project / ".github" / "instructions" / "style.instructions.md"
    edited.write_text(edited.read_text(encoding="ascii") + "Hand edit.\n", encoding="ascii")

    served, _live = _same_verdict(world, "--ci", "--no-fail-fast")
    assert served.returncode != 0
    assert "style.instructions.md" in served.stdout
    _same_verdict(world)


def _clashing_hooks_package(root: Path, name: str) -> None:
    """A live (hooks) package that also deploys the served package's instruction file."""
    hooks_package(root, name)
    write(root / ".apm/instructions/style.instructions.md", '---\napplyTo: "**"\n---\nOther.\n')


def test_a_served_file_keeps_its_recorded_owner_served(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    # Replayed after "plain" (lock order), so the live package renders over a served file.
    deps = [
        world.publish("plain", _verbatim_package),
        world.publish("zclash", _clashing_hooks_package),
    ]
    listed = "".join(f"    - {dep}\n" for dep in deps)
    write(
        world.project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n{listed}",
    )
    world.apm("install", expect=None)

    served, live = _same_verdict(world, "--ci", "--no-fail-fast")
    assert served.returncode == live.returncode
    assert _SUMMARY.search(live.stderr) is None
    # The recorded owner keeps its served file; only the live package replays (#6751).
    assert _replay_counts(world, records=True) == ("1", "1")
    assert _replay_counts(world, records=False) == ("0", "2")
    _same_verdict(world)


def _project_tree(root: Path) -> dict[str, tuple[str, bytes | str]]:
    """Every node under *root* (lstat kind, plus bytes or link target), apm_modules aside."""
    tree: dict[str, tuple[str, bytes | str]] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("apm_modules"):
            continue
        mode = os.lstat(path).st_mode
        if stat.S_ISLNK(mode):
            tree[rel] = ("link", os.readlink(path))
        elif stat.S_ISFIFO(mode):
            tree[rel] = ("fifo", b"")
        elif stat.S_ISDIR(mode):
            tree[rel] = ("dir", b"")
        else:
            tree[rel] = ("file", path.read_bytes())
    return tree


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and FIFOs")
@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory"])
def test_a_served_destination_replaced_on_disk_is_refused_by_audit_and_frozen(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """#5103 at the CLI (#6693 (b)): a link, FIFO or directory where a served file was
    deployed fails `audit --ci` (records on or off) and `install --frozen`, naming the
    path, and the refused frozen install writes nothing."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    dep = world.publish("plain", _verbatim_package)
    write(
        world.project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - {dep}\n",
    )
    world.apm("install")
    rel = ".github/agents/plain-rev.agent.md"
    dest = world.project / rel
    dest.unlink()
    if kind == "symlink":
        write(world.project / "elsewhere.md", "x\n")
        dest.symlink_to(world.project / "elsewhere.md")
    elif kind == "fifo":
        os.mkfifo(dest)
    else:
        dest.mkdir()
    before = _project_tree(world.project)

    for records in (True, False):
        audit = _audit(world, "--ci", "--no-fail-fast", records=records)
        assert audit.returncode == 1, (records, audit.stdout, audit.stderr)
        assert rel in audit.stdout + audit.stderr, (records, audit.stdout, audit.stderr)
    frozen = world.apm("install", "--frozen", expect=1)
    said = frozen.stdout + frozen.stderr
    assert f"{rel}: unsafe or unresolved deployed path" in said, said
    assert "nothing was deployed" in said, said
    assert _project_tree(world.project) == before


@pytest.mark.parametrize(
    "prompt",
    [
        b"---\ndescription: Odd\n---\nBare\rreturn.\n",
        b"---\ndescription: Odd\n---\nNot \xff utf-8.\n",
    ],
    ids=["bare-cr", "not-utf8"],
)
def test_an_adopted_prompt_a_text_read_changes_gives_the_live_verdict(
    tmp_path: Path, apm_binary_path: Path, prompt: bytes
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)

    def package(root: Path, name: str) -> None:
        _verbatim_package(root, name)
        (root / ".apm/prompts/odd.prompt.md").write_bytes(prompt)

    dep = world.publish("odd", package)
    # The deployed prompt already holds the source bytes, so install adopts it unchanged.
    existing = world.project / ".github" / "prompts" / "odd.prompt.md"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(prompt)
    write(
        world.project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - {dep}\n",
    )
    world.apm("install", expect=None)

    served, live = _same_verdict(world, "--ci", "--no-fail-fast")
    assert served.returncode == live.returncode
    _same_verdict(world)


# -- adversarial deployed destinations (#5151 cut hunt: link, path, encoding classes) --

_STYLE = Path(".github/instructions/style.instructions.md")


def _plain_world(tmp_path: Path, binary: Path, package=_verbatim_package) -> ReplayWorld:
    world = ReplayWorld.create(tmp_path, binary)
    dep = world.publish("plain", package)
    write(
        world.project / "apm.yml",
        f"name: proj\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - {dep}\n",
    )
    world.apm("install")
    return world


def _same_bytes_elsewhere(project: Path, target: Path) -> None:
    copy = project.parent / "elsewhere.md"
    copy.write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(copy)


def _dangling(project: Path, target: Path) -> None:
    target.unlink()
    target.symlink_to(project.parent / "missing.md")


def _directory(project: Path, target: Path) -> None:
    target.unlink()
    target.mkdir()


def _linked_parent(project: Path, target: Path) -> None:
    parent = target.parent
    copy = project.parent / "instructions-copy"
    shutil.copytree(parent, copy)
    shutil.rmtree(parent)
    parent.symlink_to(copy, target_is_directory=True)


_ADVERSARIAL = {
    "link-to-same-bytes": (_same_bytes_elsewhere, None),
    "dangling-link": (_dangling, True),
    "directory": (_directory, True),
    "linked-parent-dir": (_linked_parent, None),
}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")
@pytest.mark.parametrize("kind", sorted(_ADVERSARIAL))
def test_an_adversarial_deployed_destination_gives_the_live_verdict(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """Whatever stands at a served file's deployed path (a link, a dangling link,
    a directory, a linked parent), the record-served audit gives the live verdict,
    finishes, and prints ASCII only; a destination that cannot hold the deployed bytes
    fails the audit (#5151)."""
    world = _plain_world(tmp_path, apm_binary_path)
    tamper, must_fail = _ADVERSARIAL[kind]
    tamper(world.project, world.project / _STYLE)

    served, _live = _same_verdict(world, "--ci", "--no-fail-fast")
    output = served.stdout + served.stderr
    assert output.isascii(), output
    if must_fail:
        assert served.returncode != 0, output
        assert "style.instructions.md" in output, output


@pytest.mark.parametrize(
    "file_name",
    [
        pytest.param("r\u00e9f\u00e9rence.md", id="non-ascii"),
        pytest.param(
            "line\n[+] all checks passed.md",
            id="newline",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX file names"),
        ),
    ],
)
def test_an_edited_file_with_an_unusual_name_is_reported_on_one_ascii_line(
    tmp_path: Path, apm_binary_path: Path, file_name: str
) -> None:
    """A served skill file named with non-ASCII text or a newline, then hand-edited, gets
    the live verdict, in ASCII, and its name cannot start a verdict line (#5151)."""

    def package(root: Path, name: str) -> None:
        _verbatim_package(root, name)
        write(root / ".apm/skills/plain-helper/references" / file_name, "Ref.\n")

    world = _plain_world(tmp_path, apm_binary_path, package)
    (deployed,) = [
        path
        for path in world.project.rglob("plain-helper/references/*")
        if path.name == file_name and "apm_modules" not in path.parts
    ]
    deployed.write_text(deployed.read_text(encoding="utf-8") + "Edit.\n", encoding="utf-8")

    served, _live = _same_verdict(world, "--ci", "--no-fail-fast")
    output = served.stdout + served.stderr
    assert served.returncode != 0, output
    assert output.isascii(), output
    assert not any(line.startswith("[+] all checks passed") for line in output.splitlines()), output
    # The edited file is one drift-list entry, whatever escaping it uses: the printable
    # ASCII text around its unusual characters survives on that one line.
    unusual = [i for i, char in enumerate(file_name) if not " " <= char <= "~"]
    head, tail = file_name[: unusual[0]], file_name[unusual[-1] + 1 :]
    entries = [
        line
        for line in output.splitlines()
        if line.startswith("    - .agents/skills/plain-helper/references/")
        and line.endswith("  [test/plain]")
    ]
    assert len(entries) == 1, output
    entry = entries[0].removeprefix("    - .agents/skills/plain-helper/references/")
    assert entry.startswith(head) and entry.removesuffix("  [test/plain]").endswith(tail), output


def _bounded_audit(world: ReplayWorld, binary: Path, *, records: bool) -> CommandResult:
    """``audit --ci --no-fail-fast`` with a 60 s budget; a block is an assertion failure."""
    env = dict(world.env)
    env["APM_AUDIT_RECORDS"] = "1" if records else "0"
    command = (str(binary), "audit", "--ci", "--no-fail-fast")
    try:
        done = subprocess.run(
            command, cwd=world.project, env=env, capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired:
        raise AssertionError(
            f"audit --ci blocked on the FIFO (records={records}, no exit in 60 s)"
        ) from None
    return CommandResult(command, done.returncode, done.stdout, done.stderr, world.project)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFOs")
def test_a_fifo_at_a_deployed_path_fails_the_audit_without_blocking(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A FIFO standing at a served file's path is drift: the audit finishes, fails and
    names the path, instead of blocking on the read (#5151)."""
    world = _plain_world(tmp_path, apm_binary_path)
    target = world.project / _STYLE
    target.unlink()
    os.mkfifo(target)

    served = _bounded_audit(world, apm_binary_path, records=True)
    live = _bounded_audit(world, apm_binary_path, records=False)

    output = served.stdout + served.stderr
    evidence = f"served={output!r}\nlive={live.stdout + live.stderr!r}"
    assert (served.returncode, served.stdout, served.stderr) == (
        live.returncode,
        live.stdout,
        live.stderr,
    ), evidence
    assert served.returncode != 0, output
    assert "style.instructions.md" in output, output
    assert output.isascii(), output
