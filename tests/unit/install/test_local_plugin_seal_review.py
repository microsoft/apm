"""Sealed local plugin images: review and audit cells for #5877 (#5838 slice 5b).

Each cell seals an image the way a re-pass does, changes it after the seal, and
shows the reader either takes the verified bytes or refuses; an unsealed read
behaves as before.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sealed_skill_image(root: Path) -> dict[str, str]:
    """A normalized skills-only plugin image: raw skill, its .apm mirror and plugin.json."""
    files = {
        "skills/s0/SKILL.md": b"# s0\n",
        ".apm/skills/s0/SKILL.md": b"# s0\n",
        "skills/s1/SKILL.md": b"# s1\n",
        ".apm/skills/s1/SKILL.md": b"# s1\n",
        ".claude-plugin/plugin.json": b'{"name": "probe"}\n',
    }
    for relative, data in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(data)
    return {relative: _digest(data) for relative, data in files.items()}


@pytest.mark.parametrize("deleted", ["skills/s1/SKILL.md", "skills/s1", ".apm/skills/s1"])
def test_a_sealed_skill_deleted_after_the_seal_is_refused_by_the_plan(
    tmp_path: Path, deleted: str
) -> None:
    """Review 4827271419: membership comes from the seal, not from what still exists."""
    import shutil

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.deployable_source_plan import _require_sealed_skills
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    members = _sealed_skill_image(image)
    with invocation_scope():
        sealed_files.seal_image(image, {}, members, owner="probe")
        _require_sealed_skills(image, {"s0": image / "skills/s0", "s1": image / "skills/s1"}, None)
        target = image / deleted
        shutil.rmtree(target) if target.is_dir() else target.unlink()
        present = {"s0": image / "skills/s0"}  # what normalized_plugin_skill_sources still finds
        _require_sealed_skills(image, present, {"s0"})  # s1 not selected: nothing to deploy
        with pytest.raises(sealed_files.SealedImageChangedError, match=r"(?i)probe .*s1/SKILL\.md"):
            _require_sealed_skills(image, present, None)


def test_a_sealed_plugin_json_deleted_after_the_seal_is_refused(tmp_path: Path) -> None:
    """Review 4827271528: the manifest is located from the seal before the existence guard."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.primitive_classification import warn_unrecognized_plugin_schema
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    members = _sealed_skill_image(image)
    warned: list[str] = []
    diagnostics = SimpleNamespace(warn=lambda message, package: warned.append(message))
    with invocation_scope():
        sealed_files.seal_image(image, {}, members, owner="probe")
        warn_unrecognized_plugin_schema(diagnostics, "probe", image)
        (image / ".claude-plugin" / "plugin.json").unlink()
        with pytest.raises(sealed_files.SealedImageChangedError, match=r"plugin\.json"):
            warn_unrecognized_plugin_schema(diagnostics, "probe", image)
    assert warned == []
    # Unsealed, a missing manifest is still simply absent.
    warn_unrecognized_plugin_schema(diagnostics, "probe", image)


_HIDDEN = "\u202e"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_the_scanner_reports_the_same_findings_and_positions_sealed_or_not(
    tmp_path: Path, newline: str
) -> None:
    """Review 4827271603, AUD S5: sealed bytes decode with read_text's newline translation."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.content_scanner import ContentScanner
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    member = image / "skills" / "s0" / "SKILL.md"
    member.parent.mkdir(parents=True)
    data = newline.join(["# s0", "a", f"b{_HIDDEN}c", f"{_HIDDEN}"]).encode("utf-8")
    member.write_bytes(data)

    def positions() -> list[tuple]:
        return [
            (f.line, f.column, f.codepoint, f.severity) for f in ContentScanner.scan_file(member)
        ]

    unsealed = positions()
    assert [p[:2] for p in unsealed] == [(3, 2), (4, 1)]
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"skills/s0/SKILL.md": _digest(data)}, owner="probe")
        assert positions() == unsealed


def test_an_invalid_utf8_member_scans_clean_sealed_or_not(tmp_path: Path) -> None:
    """AUD S6: undecodable bytes are not scanned either way, and never crash the scan."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.security.content_scanner import ContentScanner
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    member = image / "skills" / "s0" / "blob.md"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"\xff\xfe\x00bad")
    assert ContentScanner.scan_file(member) == []
    with invocation_scope():
        sealed_files.seal_image(
            image, {}, {"skills/s0/blob.md": _digest(member.read_bytes())}, owner="probe"
        )
        assert ContentScanner.scan_file(member) == []


class _CountingMembers(dict):
    """A per-root member table that counts every key a lookup walks."""

    walked = 0

    def __iter__(self):
        for key in super().__iter__():
            type(self).walked += 1
            yield key

    def keys(self):
        return iter(self)

    def items(self):
        for key in self:
            yield key, self[key]


def test_listing_every_skill_of_one_large_image_visits_each_member_once(tmp_path: Path) -> None:
    """Review 4827271671: members are indexed by directory at seal time, so listing S
    skills of one M-member image costs O(M), never O(S*M)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    skills = 300
    members = {
        f"skills/s{i}/{name}": "0" * 64
        for i in range(skills)
        for name in ("SKILL.md", "references/r.md")
    }
    image = tmp_path / "image"
    with invocation_scope():
        sealed_files.seal_image(image, {}, members, owner="big")
        for root in list(sealed_files._ROOT_MEMBERS):
            sealed_files._ROOT_MEMBERS[root] = _CountingMembers(sealed_files._ROOT_MEMBERS[root])
        _CountingMembers.walked = 0
        listed = [sealed_files.members_under(image / "skills" / f"s{i}") for i in range(skills)]
        assert listed[7] == {sealed_files.member_name(n) for n in ("SKILL.md", "references/r.md")}
        assert _CountingMembers.walked <= len(members), _CountingMembers.walked
        sealed_files.unseal_image(image)
        assert sealed_files.members_under(image / "skills" / "s7") is None
        assert sealed_files._DIR_MEMBERS == {}


def _sealed_member(tmp_path: Path, data: bytes = b"# ref\n") -> tuple[Path, Path]:
    image = tmp_path / "image"
    member = image / "skills" / "s0" / "ref.md"
    member.parent.mkdir(parents=True)
    member.write_bytes(data)
    return image, member


@pytest.mark.skipif(os.name == "nt", reason="POSIX file links")
def test_a_member_swapped_for_a_link_to_identical_bytes_is_refused(tmp_path: Path) -> None:
    """AUD S4a: the reader never follows a link out of the image, even to the same bytes."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    image, member = _sealed_member(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_bytes(member.read_bytes())
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"skills/s0/ref.md": _digest(b"# ref\n")}, owner="p")
        member.unlink()
        member.symlink_to(outside)
        with pytest.raises(sealed_files.SealedImageChangedError, match=r"skills/s0/ref\.md"):
            sealed_files.read_sealed(member)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_member_swapped_for_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    """AUD S4b: a FIFO opens without blocking and is refused before any read."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    image, member = _sealed_member(tmp_path)
    outcome: list[BaseException | bytes | None] = []
    with invocation_scope():
        sealed_files.seal_image(image, {}, {"skills/s0/ref.md": _digest(b"# ref\n")}, owner="p")
        member.unlink()
        os.mkfifo(member)

        def read() -> None:
            try:
                outcome.append(sealed_files.read_sealed(member))
            except BaseException as exc:  # recorded for the assertion below
                outcome.append(exc)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(timeout=10)
        if reader.is_alive():  # release a blocked open so the test process can exit
            fd = os.open(member, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            reader.join(timeout=10)
            pytest.fail("read_sealed blocked on a FIFO")
    assert len(outcome) == 1 and isinstance(outcome[0], sealed_files.SealedImageChangedError)


def test_a_sealed_member_is_opened_and_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD: the bytes hashed are the bytes returned; no second read after the hash."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import sealed_files

    data = b"# ref\n" * 1000
    image, member = _sealed_member(tmp_path, data)
    opened: list[str] = []
    real_open = os.open

    def counted_open(path, *args, **kwargs):
        opened.append(os.fspath(path))
        return real_open(path, *args, **kwargs)

    with invocation_scope():
        sealed_files.seal_image(image, {}, {"skills/s0/ref.md": _digest(data)}, owner="p")
        monkeypatch.setattr(os, "open", counted_open)
        assert sealed_files.read_sealed(member) == data
    assert opened == [os.fspath(member)]


def test_a_rendered_skill_markdown_reads_the_verified_bytes(tmp_path: Path) -> None:
    """AUD S3: the skill link renderer takes a sealed member's verified bytes."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.skill_adoption import render_skill_markdown
    from apm_cli.utils import sealed_files

    image, member = _sealed_member(tmp_path, b"# verified\r\n")
    seen: list[str] = []

    def resolve_links(content, source, target, *, preserved_source_root):
        seen.append(content)
        return content, 0

    with invocation_scope():
        sealed_files.seal_image(
            image, {}, {"skills/s0/ref.md": _digest(b"# verified\r\n")}, owner="p"
        )
        render_skill_markdown(resolve_links, member, tmp_path / "out.md", image)
        assert seen == ["# verified\n"]
        member.write_bytes(b"# swapped!!\r\n")
        with pytest.raises(sealed_files.SealedImageChangedError):
            render_skill_markdown(resolve_links, member, tmp_path / "out.md", image)


def test_an_unrendered_sealed_member_is_expected_in_its_verified_bytes(tmp_path: Path) -> None:
    """QL N12: the adoption check expects a sealed non-Markdown member's verified bytes,
    and a member rewritten after the seal is refused, never compared as its new bytes."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.skill_adoption import _expected_bytes
    from apm_cli.utils import sealed_files

    image = tmp_path / "image"
    member = image / "skills" / "s0" / "run.sh"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"echo verified\n")
    target = tmp_path / "deployed" / "run.sh"

    def resolve_links(content, source, target, *, preserved_source_root):
        raise AssertionError("a non-Markdown member is never rendered")

    with invocation_scope():
        sealed_files.seal_image(
            image, {}, {"skills/s0/run.sh": _digest(b"echo verified\n")}, owner="probe"
        )
        assert _expected_bytes(resolve_links, member, target, image) == b"echo verified\n"
        member.write_bytes(b"echo swapped!\n")  # same size, different bytes
        with pytest.raises(sealed_files.SealedImageChangedError, match=r"skills/s0/run\.sh"):
            _expected_bytes(resolve_links, member, target, image)
