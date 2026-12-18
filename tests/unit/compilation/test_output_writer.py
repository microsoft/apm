"""Unit tests for compilation/output_writer.py.

Verifies the chokepoint contract: every persisted compiled file must have
its ``BUILD_ID_PLACEHOLDER`` resolved before reaching disk, and the writer
asserts this invariant defensively so future code paths cannot bypass it.
"""

import os
import re
from pathlib import Path

import pytest

from apm_cli.compilation.constants import BUILD_ID_PLACEHOLDER
from apm_cli.compilation.output_writer import CompiledOutputWriter

pytestmark = pytest.mark.component

_HASH_LINE_RE = re.compile(r"<!-- Build ID: [a-f0-9]{12} -->")


def test_stabilizes_build_id_before_writing(tmp_path: Path):
    target = tmp_path / "AGENTS.md"
    content = f"# AGENTS.md\n{BUILD_ID_PLACEHOLDER}\n<!-- APM Version: 1.0.0 -->\n"

    CompiledOutputWriter().write(target, content)

    written = target.read_text(encoding="utf-8")
    assert BUILD_ID_PLACEHOLDER not in written
    assert _HASH_LINE_RE.search(written), written


def test_creates_parent_directories(tmp_path: Path):
    target = tmp_path / "deep" / "nested" / "AGENTS.md"
    content = f"# A\n{BUILD_ID_PLACEHOLDER}\n"

    CompiledOutputWriter().write(target, content)

    assert target.exists()


def test_writes_utf8_encoded(tmp_path: Path):
    target = tmp_path / "AGENTS.md"
    title = "\u4e2d\u6587\u6a19\u984c"
    content = f"# {title}\n{BUILD_ID_PLACEHOLDER}\nbody\n"

    CompiledOutputWriter().write(target, content)

    assert target.read_text(encoding="utf-8").startswith(f"# {title}")


def test_passes_through_content_without_placeholder(tmp_path: Path):
    target = tmp_path / "AGENTS.md"
    content = "# A\n<!-- no placeholder here -->\nbody\n"

    CompiledOutputWriter().write(target, content)

    assert target.read_text(encoding="utf-8") == content


def test_preserves_line_endings_per_output_in_a_batch(tmp_path: Path):
    managed_target = tmp_path / "managed" / "AGENTS.md"
    generated_target = tmp_path / "generated" / "AGENTS.md"

    CompiledOutputWriter().write_many(
        {
            managed_target: "Hand-authored\r\ncontent\r\n",
            generated_target: "Generated\r\ncontent\r\n",
        },
        preserve_line_endings={managed_target: True, generated_target: False},
    )

    assert managed_target.read_bytes() == b"Hand-authored\r\ncontent\r\n"
    assert generated_target.read_bytes() == b"Generated\ncontent\n"


def test_raises_when_placeholder_unresolvable(tmp_path: Path, monkeypatch):
    """Defense-in-depth: if a future code path mutates content so the
    placeholder survives stabilization, the writer must refuse to persist.
    """
    target = tmp_path / "AGENTS.md"
    # Inject a sentinel that simulates a stabilization failure: stub
    # ``stabilize_build_id`` to a no-op so the placeholder survives.
    import apm_cli.compilation.output_writer as ow

    monkeypatch.setattr(ow, "stabilize_build_id", lambda c: c)

    with pytest.raises(RuntimeError, match="build_id stabilization bypassed"):
        CompiledOutputWriter().write(target, f"# A\n{BUILD_ID_PLACEHOLDER}\n")

    assert not target.exists()


def test_atomic_write_no_partial_file_on_failure(tmp_path: Path, monkeypatch):
    """Failed writes must not leave a half-written file at the target path."""
    target = tmp_path / "AGENTS.md"
    target.write_text("PRE-EXISTING\n", encoding="utf-8")

    import apm_cli.utils.atomic_io as atomic_io  # noqa: PLR0402

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(atomic_io.os, "replace", boom)

    with pytest.raises(OSError):
        CompiledOutputWriter().write(target, f"# A\n{BUILD_ID_PLACEHOLDER}\n")

    # Pre-existing file must remain untouched
    assert target.read_text(encoding="utf-8") == "PRE-EXISTING\n"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_replaces_final_path_symlink_without_writing_its_target(tmp_path: Path):
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"outside content\n")
    outside.chmod(0o600)
    before = (outside.read_bytes(), outside.stat().st_mode, outside.stat().st_mtime_ns)
    project = tmp_path / "project"
    project.mkdir()
    link = project / "AGENTS.md"
    link.symlink_to(outside)

    CompiledOutputWriter(base_dir=project).write(link, "# A\n")

    assert not link.is_symlink()
    assert link.is_file()
    assert link.read_text(encoding="utf-8") == "# A\n"
    assert (outside.read_bytes(), outside.stat().st_mode, outside.stat().st_mtime_ns) == before


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_refuses_whole_batch_when_one_output_crosses_a_linked_directory(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".github").symlink_to(outside, target_is_directory=True)
    regular = project / "AGENTS.md"
    linked = project / ".github" / "copilot-instructions.md"

    with pytest.raises(OSError, match="Refusing deployment through a symlinked path component"):
        CompiledOutputWriter(base_dir=project).write_many({regular: "# A\n", linked: "# B\n"})

    assert not regular.exists()
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
@pytest.mark.parametrize("linked_spelling", ["base_dir", "output"])
def test_refuses_linked_directory_when_root_spellings_differ(tmp_path: Path, linked_spelling: str):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".github").symlink_to(outside, target_is_directory=True)
    alias = tmp_path / "alias"
    alias.symlink_to(project, target_is_directory=True)
    base_dir, output_root = (alias, project) if linked_spelling == "base_dir" else (project, alias)

    with pytest.raises(OSError, match="Refusing deployment through a symlinked path component"):
        CompiledOutputWriter(base_dir=base_dir).write(
            output_root / ".github" / "copilot-instructions.md", "# B\n"
        )

    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_refuses_batch_when_missing_directory_and_dotdot_reach_a_linked_directory(
    tmp_path: Path,
):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".github").symlink_to(outside, target_is_directory=True)
    regular = project / "AGENTS.md"
    linked = project / "new" / ".." / ".github" / "custom.md"

    with pytest.raises(OSError, match="Refusing deployment through a symlinked path component"):
        CompiledOutputWriter(base_dir=project).write_many({regular: "# A\n", linked: "# B\n"})

    assert not regular.exists()
    assert not (project / "new").exists()
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_a_special_file_refusal_names_the_path_as_printable_ascii(tmp_path: Path) -> None:
    """A directory name with ESC or a newline is shown printable in the refusal (#5187)."""
    from apm_cli.compilation.output_writer import (
        CompiledOutputSpecialFileError,
        refuse_unsafe_output,
    )

    folder = tmp_path / "docs\x1b[31m\nx"
    folder.mkdir()
    fifo = folder / "AGENTS.md"
    os.mkfifo(fifo)

    with pytest.raises(CompiledOutputSpecialFileError) as refused:
        refuse_unsafe_output(fifo, tmp_path, managed=False)

    message = str(refused.value)
    assert message.isascii() and message.isprintable(), message
    assert "\x1b" not in message and "\n" not in message
    assert fifo.is_fifo()


def test_each_output_is_checked_in_the_preflight_and_again_before_its_write(
    tmp_path: Path, monkeypatch
):
    import apm_cli.compilation.output_writer as ow

    project = tmp_path / "project"
    project.mkdir()
    outputs = {
        project / "AGENTS.md": "# root\n",
        project / "a" / "b" / "x.md": "# x\n",
        project / "a" / "b" / "y.md": "# y\n",
        project / "a" / "c" / "z.md": "# z\n",
    }
    checked: list[tuple[str, str]] = []
    real_check = ow.has_symlink_component

    def recording_check(base: Path, path: Path, **kwargs):
        checked.append((base.relative_to(project).as_posix(), path.relative_to(project).as_posix()))
        return real_check(base, path, **kwargs)

    monkeypatch.setattr(ow, "has_symlink_component", recording_check)

    CompiledOutputWriter(base_dir=project).write_many(outputs)

    per_output = [(".", "."), (".", "a/b"), (".", "a/b"), (".", "a/c")]
    assert checked == per_output + per_output
    assert {path: path.read_text(encoding="utf-8") for path in outputs} == outputs


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_batch_still_refuses_a_link_below_an_already_checked_directory(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / "a" / "b").mkdir(parents=True)
    (project / "a" / "link").symlink_to(outside, target_is_directory=True)
    regular = project / "a" / "b" / "x.md"
    linked = project / "a" / "link" / "y.md"

    pointer = os.readlink(project / "a" / "link")
    with pytest.raises(
        OSError, match=re.escape(f"symlinked path component: a/link -> {pointer}. ")
    ):
        CompiledOutputWriter(base_dir=project).write_many({regular: "# x\n", linked: "# y\n"})

    assert not regular.exists()
    assert list(outside.iterdir()) == []


def _record_checks(monkeypatch, project: Path) -> list[tuple[str, str]]:
    import apm_cli.compilation.output_writer as ow

    checked: list[tuple[str, str]] = []
    real_check = ow.has_symlink_component

    def recording_check(base: Path, path: Path, **kwargs):
        checked.append((base.relative_to(project).as_posix(), path.relative_to(project).as_posix()))
        return real_check(base, path, **kwargs)

    monkeypatch.setattr(ow, "has_symlink_component", recording_check)
    return checked


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_directory_swapped_for_a_link_during_the_batch_is_refused_at_write(
    tmp_path: Path, monkeypatch
):
    import apm_cli.compilation.output_writer as ow

    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / "a" / "b").mkdir(parents=True)
    (project / "a" / "c").mkdir()
    first = project / "a" / "b" / "x.md"
    swapped = project / "a" / "c" / "y.md"
    real_write = ow.atomic_write_text

    def write_then_swap(path, *args, **kwargs):
        real_write(path, *args, **kwargs)
        if path == first:
            (project / "a" / "c").rmdir()
            (project / "a" / "c").symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(ow, "atomic_write_text", write_then_swap)

    with pytest.raises(OSError, match=re.escape(f"symlinked path component: a/c -> {outside}. ")):
        CompiledOutputWriter(base_dir=project).write_many({first: "# x\n", swapped: "# y\n"})

    assert first.read_text(encoding="utf-8") == "# x\n"
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
@pytest.mark.parametrize(
    ("verified", "respelled"),
    [
        pytest.param("a", "A", id="case"),
        pytest.param("caf\u00e9", "cafe\u0301", id="nfd"),
    ],
)
def test_respelled_ancestor_misses_the_batch_cache(
    tmp_path: Path, monkeypatch, verified: str, respelled: str
):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / verified / "b").mkdir(parents=True)
    try:
        (project / respelled).symlink_to(outside, target_is_directory=True)
    except FileExistsError:
        pytest.skip("filesystem folds this spelling onto the verified directory")
    checked = _record_checks(monkeypatch, project)
    outputs = {
        project / verified / "b" / "x.md": "# x\n",
        project / respelled / "b" / "y.md": "# y\n",
    }

    with pytest.raises(OSError, match="symlinked path component"):
        CompiledOutputWriter(base_dir=project).write_many(outputs)

    assert checked == [(".", f"{verified}/b"), (".", f"{respelled}/b")]
    assert list(outside.iterdir()) == []
    assert not (project / verified / "b" / "x.md").exists()


def test_dotdot_directories_are_checked_in_full_and_not_cached(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    checked = _record_checks(monkeypatch, project)
    outputs = {
        project / "a" / "b" / "x.md": "# x\n",
        project / "a" / "b" / ".." / "b" / "y.md": "# y\n",
        project / "a" / "b" / ".." / "b" / "z.md": "# z\n",
    }

    CompiledOutputWriter(base_dir=project).write_many(outputs)

    full_checks = [(".", "a/b"), (".", "a/b/../b"), (".", "a/b/../b")]
    assert checked == full_checks + full_checks
    assert {path: path.read_text(encoding="utf-8") for path in outputs} == outputs


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_differently_cased_root_aliases_are_resolved_separately(tmp_path: Path):
    outside = tmp_path / "outside"
    (outside / "elsewhere").mkdir(parents=True)
    linked = tmp_path / "linked"
    linked.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".github").symlink_to(linked, target_is_directory=True)
    try:
        (tmp_path / "alias").symlink_to(outside, target_is_directory=True)
        (tmp_path / "ALIAS").symlink_to(project, target_is_directory=True)
    except FileExistsError:
        pytest.skip("filesystem folds differently cased names")
    outputs = {
        tmp_path / "alias" / "elsewhere" / "x.md": "# x\n",
        tmp_path / "ALIAS" / ".github" / "y.md": "# y\n",
    }

    pointer = os.readlink(project / ".github")
    with pytest.raises(
        OSError, match=re.escape(f"symlinked path component: .github -> {pointer}. ")
    ):
        CompiledOutputWriter(base_dir=project).write_many(outputs)

    assert list(linked.iterdir()) == []
    assert list((outside / "elsewhere").iterdir()) == []


@pytest.mark.windows_compat
def test_root_alias_ancestor_is_resolved_afresh_for_each_output(tmp_path: Path, monkeypatch):
    """A resolution reused across outputs could skip the check for a distinct alias.

    On Windows, ``alias`` and ``ALIAS`` are equal Path keys while able to name
    different links. The same reuse is simulated here hermetically: one alias
    spelling resolves outside the project first, then into it.
    """
    import apm_cli.compilation.output_writer as ow

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    alias = tmp_path / "alias"
    answers = iter((outside, project.resolve()))
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == alias:
            return next(answers)
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    checked: list[Path] = []

    def linked(base: Path, path: Path, **kwargs):
        checked.append(path)
        return True

    monkeypatch.setattr(ow, "has_symlink_component", linked)
    outputs = {alias / "elsewhere" / "x.md": "# x\n", alias / ".github" / "y.md": "# y\n"}

    with pytest.raises(OSError, match=r"symlinked path component: \.github/y\.md"):
        CompiledOutputWriter(base_dir=project).write_many(outputs)

    assert checked == [alias / ".github"]
    assert not alias.exists()
