"""Reading Markdown frontmatter for ``hooks`` (#5248): one owner for bundles and skills."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.security.frontmatter_hooks import hooked_skill_folder, markdown_declares_hooks

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-local-bundle-hook-trust")]

_LONG = 10_000


def _assert_declares(path: Path, expected: bool, expected_when_converted: bool) -> None:
    assert markdown_declares_hooks(path) is expected
    assert markdown_declares_hooks(path, unreadable=False) is expected_when_converted


@pytest.mark.parametrize(
    ("rel_path", "folder"),
    [
        pytest.param("skills/hs/run.sh", "skills/hs", id="script"),
        pytest.param("skills/hs/ref/notes.md", "skills/hs", id="nested-file"),
        pytest.param("skills/hs/SKILL.md", "skills/hs", id="the-skill-file"),
        pytest.param("skills/ps/helper.sh", None, id="skill-without-hooks"),
        pytest.param("skills/hs/inner/tool.sh", "skills/hs", id="nested-in-a-hooked-skill"),
        pytest.param("skills/ps/hk/tool.sh", "skills/ps/hk", id="hooked-inside-a-plain-skill"),
        pytest.param("commands/run.md", None, id="no-skill-folder"),
        pytest.param("run.sh", None, id="bundle-root-is-no-skill"),
    ],
)
def test_a_file_waits_with_the_hooked_skill_folder_that_holds_it(
    tmp_path: Path, rel_path: str, folder: str | None
) -> None:
    hooked = "---\nname: hs\nhooks: {}\n---\n"
    plain = "---\nname: ps\n---\n"
    for rel, text in {
        "SKILL.md": hooked,
        "skills/hs/SKILL.md": hooked,
        "skills/hs/inner/SKILL.md": plain,
        "skills/ps/SKILL.md": plain,
        "skills/ps/hk/SKILL.md": hooked,
    }.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")

    assert hooked_skill_folder(tmp_path, rel_path) == folder


@pytest.mark.parametrize(
    ("name", "content", "expected", "expected_when_converted"),
    [
        pytest.param("a.md", b"---\nhooks: {}\n---\nbody\n", True, True, id="hooks"),
        pytest.param("a.md", b"---\nname: x\n---\nbody\n", False, False, id="no-hooks"),
        pytest.param("a.md", b"# body\n", False, False, id="no-frontmatter"),
        # Neither "hooks" nor a backslash: no YAML reader can find a hooks key.
        pytest.param("a.md", b"---\nname: [x\n---\nbody\n", False, False, id="bad-yaml"),
        pytest.param("a.md", b"---\nname: x\nbody\n", False, False, id="unclosed"),
        pytest.param(
            "a.md", b"---\nname: [x\nhooks: {}\n---\n", True, False, id="bad-yaml-with-hooks"
        ),
        pytest.param("a.md", b"---\nname: x\nhooks: {}\nbody\n", True, False, id="unclosed-hooks"),
        pytest.param("a.md", b"---\nname: [x\n---\nhooks\n", True, False, id="hooks-in-body"),
        pytest.param("a.md", b"---\nHOOKS: {}\n---\n", True, True, id="upper-case-key"),
        pytest.param("a.md", b"---\nHooks: {}\n---\n", True, True, id="title-case-key"),
        pytest.param("a.md", b'---\n"\\x68ooks": {}\n---\n', True, True, id="x-escaped-key"),
        pytest.param("a.md", b'---\n"\\u0068ooks": {}\n---\n', True, True, id="u-escaped-key"),
        pytest.param("a.md", b"---\nname: x\nnote: '\\'\n---\n", False, False, id="backslash"),
        pytest.param("a.md", b"---\nname: x\n---\nsee the hooks docs\n", False, False, id="word"),
        pytest.param(
            "a.md",
            "---\nhooks: {}\n---\n".encode("utf-16"),
            True,
            True,
            id="utf-16-bom",
        ),
        pytest.param("a.md", b"---\nname: x\x00\n---\n", True, True, id="nul-byte"),
        # Undecodable frontmatter fails closed even where a converter would judge YAML.
        pytest.param("a.md", b"---\nname: \xff\n---\nbody\n", True, True, id="bad-fm-bytes"),
        # The whole file is decoded strictly: undecodable bytes anywhere fail closed.
        pytest.param("a.md", b"---\nname: x\n---\n\xff\xfe\n", True, True, id="bad-body-bytes"),
        pytest.param("a.md", b"\xef\xbb\xbf---\nhooks: {}\n---\n", True, True, id="bom"),
        pytest.param(
            "a.md",
            b"---\npad: " + b"a" * _LONG + b"\nhooks: {}\n---\nbody\n",
            True,
            True,
            id="fence-closes-past-prefix",
        ),
        # Any packed file is checked: a .txt command still deploys as Markdown.
        pytest.param("a.txt", b"---\nhooks: {}\n---\n", True, True, id="txt-with-hooks"),
        pytest.param("a.json", b'{"hooks": {}}\n', False, False, id="json-no-fence"),
    ],
)
def test_frontmatter_hooks_are_read_from_the_fenced_block(
    tmp_path: Path, name: str, content: bytes, expected: bool, expected_when_converted: bool
) -> None:
    path = tmp_path / name
    path.write_bytes(content)

    _assert_declares(path, expected, expected_when_converted)


def test_only_a_prefix_is_read_when_the_fence_closes_inside_it(tmp_path: Path, monkeypatch):
    path = tmp_path / "a.md"
    path.write_bytes(b"---\nhooks: {}\n---\n" + b"b" * _LONG + b"\xff\n")
    reads: list[int] = []
    real_fdopen = os.fdopen

    class CountingReader:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._handle.close()

        def read(self, size=-1):
            data = self._handle.read(size)
            reads.append(len(data))
            return data

    def counting_fdopen(descriptor, *args, **kwargs):
        return CountingReader(real_fdopen(descriptor, *args, **kwargs))

    # The reader opens through a descriptor it has judged a regular file (#5268).
    monkeypatch.setattr(os, "fdopen", counting_fdopen)

    from apm_cli.utils.yaml_io import read_frontmatter_block

    assert read_frontmatter_block(path) == "---\nhooks: {}\n---"
    assert reads == [4096]
    # The hooks scan reads the whole file: the undecodable tail fails it closed.
    _assert_declares(path, True, True)


def _assert_skipped_as_hooks(rel: str, source: Path) -> None:
    from apm_cli.install.local_bundle_paths import (
        bundle_deploy_relative_path,
        bundle_deploy_skip_warning,
    )
    from apm_cli.integration.targets import KNOWN_TARGETS

    route = {
        "allowed_prefixes": frozenset(),
        "known_deploy_prefixes": frozenset(),
        "target": KNOWN_TARGETS["claude"],
        "hooks_approved": False,
        "canvas_approved": False,
        "source": source,
    }
    assert bundle_deploy_relative_path(rel, **route) is None
    warning = bundle_deploy_skip_warning(rel, **route)
    assert warning is not None
    assert f"Skipped packed bundle hooks file {rel!r}" in warning


def test_converted_instruction_with_undecodable_frontmatter_is_skipped_as_hooks(
    tmp_path: Path,
) -> None:
    rel = "instructions/bad.instructions.md"
    source = tmp_path / rel
    source.parent.mkdir(parents=True)
    source.write_bytes(b"---\napplyTo: '**'\nnote: \xff\n---\nbody\n")

    _assert_skipped_as_hooks(rel, source)


def test_txt_command_with_frontmatter_hooks_is_skipped_as_hooks(tmp_path: Path) -> None:
    rel = "commands/run.txt"
    source = tmp_path / rel
    source.parent.mkdir(parents=True)
    source.write_bytes(b"---\ndescription: Run\nhooks: {}\n---\nRun.\n")

    _assert_skipped_as_hooks(rel, source)


@pytest.mark.parametrize(
    ("content", "block"),
    [
        pytest.param(b"---\nname: x\n---\nbody\n", "---\nname: x\n---", id="closed"),
        pytest.param(b"\xef\xbb\xbf---\nname: x\n---\n", "---\nname: x\n---\n", id="bom"),
        pytest.param(b"# body\n", "", id="no-fence"),
    ],
)
def test_frontmatter_block_is_read_by_the_yaml_owner(
    tmp_path: Path, content: bytes, block: str
) -> None:
    from apm_cli.utils.yaml_io import read_frontmatter_block

    path = tmp_path / "a.md"
    path.write_bytes(content)

    _assert_block(read_frontmatter_block(path), block)


def _fifo(path: Path) -> None:
    os.mkfifo(path)


def _link(path: Path) -> None:
    target = path.with_name("target.md")
    target.write_bytes(b"---\nname: x\n---\n")
    path.symlink_to(target)


@pytest.mark.parametrize("make", [_fifo, _link], ids=["fifo", "symlink"])
def test_a_packed_file_that_is_not_regular_is_never_read_and_counts_as_hooks(
    tmp_path: Path, make
) -> None:
    """#5268: the frontmatter reader never blocks on a FIFO and never follows a link."""
    from apm_cli.utils.yaml_io import read_frontmatter_block

    path = tmp_path / "a.md"
    try:
        make(path)
    except (AttributeError, NotImplementedError, OSError):
        pytest.skip("named pipes or symbolic links are unavailable")

    with pytest.raises(OSError):
        read_frontmatter_block(path)
    _assert_declares(path, True, True)


def _assert_block(actual: str, expected: str) -> None:
    assert actual == expected


def _claude_record(
    project: Path, slug: str, key: str, files: list[str], hashes: dict | None = None
) -> None:
    from apm_cli.integration.hook_ownership import (
        BUNDLE_MARKDOWN_RECORD_FILE,
        BUNDLE_RECORD_MARKDOWN,
        write_per_file_bundle_record,
    )
    from apm_cli.utils.content_hash import compute_file_hash

    write_per_file_bundle_record(
        project / ".claude" / BUNDLE_MARKDOWN_RECORD_FILE,
        slug,
        key,
        files,
        kind=BUNDLE_RECORD_MARKDOWN,
        file_hashes=hashes
        if hashes is not None
        else {f: compute_file_hash(project / f) for f in files},
    )


def _lock_hashes(project: Path, rows: list[str]) -> dict:
    from apm_cli.utils.content_hash import compute_file_hash

    return {row: compute_file_hash(project / row) for row in rows}


def _assert_unadmitted(project: Path, allow: dict, rows: list[str], expected: dict) -> None:
    from apm_cli.install.local_bundle_markdown_hooks import _unadmitted
    from apm_cli.integration.targets import KNOWN_TARGETS

    holdings = _unadmitted(
        project, [KNOWN_TARGETS["claude"]], lambda: allow, rows, _lock_hashes(project, rows)
    )
    assert {(h.slug, h.reason): sorted(h.files) for h in holdings} == expected


def test_a_path_another_granted_bundle_records_is_never_retired(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shared = ".claude/commands/run.md"
    own = ".claude/commands/own.md"
    for rel in (shared, own):
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_bytes(b"---\nhooks: {}\n---\nRun.\n")
    _claude_record(project, "revoked", "revoked#1@sha256:aa", [shared, own])
    _claude_record(project, "granted", "granted#1@sha256:bb", [shared])
    allow = {"granted#1@sha256:bb": {"hooks": True}}

    _assert_unadmitted(
        project,
        allow,
        [shared, own],
        {("revoked", "approval no longer granted"): [own]},
    )


def test_a_hooked_row_no_record_names_fails_closed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    row = ".claude/commands/run.md"
    (project / row).parent.mkdir(parents=True)
    (project / row).write_bytes(b"---\nhooks: {}\n---\nRun.\n")

    _assert_unadmitted(project, {}, [row], {(None, "no approval record"): [row]})


def test_a_file_without_an_exact_lock_hash_is_kept(tmp_path: Path) -> None:
    from apm_cli.install.local_bundle_markdown_hooks import _remove_exact
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.content_hash import compute_file_hash

    base = ".claude/commands/"
    exact, unhashed, edited = (f"{base}{n}.md" for n in ("exact", "unhashed", "edited"))
    (tmp_path / base).mkdir(parents=True)
    for name in (exact, unhashed, edited):
        (tmp_path / name).write_bytes(b"---\nhooks: {}\n---\n")
    recorded = {exact: compute_file_hash(tmp_path / exact), edited: "sha256:" + "0" * 64}

    removed, kept = _remove_exact(
        tmp_path, [exact, unhashed, edited], recorded, [KNOWN_TARGETS["claude"]]
    )

    _assert_partition(tmp_path / base, removed, kept, {exact}, {unhashed, edited})


def _assert_partition(root: Path, removed, kept, want_removed, want_kept) -> None:
    assert (set(removed), set(kept)) == (want_removed, want_kept)
    assert {p.name for p in root.iterdir()} == {Path(k).name for k in want_kept}


def test_a_record_borrowing_another_bundles_granted_key_grants_nothing(tmp_path: Path) -> None:
    project = tmp_path / "project"
    row = ".claude/commands/run.md"
    (project / row).parent.mkdir(parents=True)
    (project / row).write_bytes(b"---\nhooks: {}\n---\nRun.\n")
    _claude_record(project, "revoked", "granted#1@sha256:bb", [row])
    allow = {"granted#1@sha256:bb": {"hooks": True}}

    _assert_unadmitted(project, allow, [row], {(None, "no approval record"): [row]})


def test_a_granted_record_protects_only_the_content_it_admitted(tmp_path: Path) -> None:
    """#5254 T4: --force overwrite by another bundle is not protected by a stale record."""
    project = tmp_path / "project"
    row = ".claude/commands/run.md"
    (project / row).parent.mkdir(parents=True)
    (project / row).write_bytes(b"---\nhooks: {}\n---\nFirst bundle.\n")
    _claude_record(project, "first", "first#1@sha256:aa", [row])
    (project / row).write_bytes(b"---\nhooks: {}\n---\nSecond bundle.\n")
    _claude_record(project, "second", "second#1@sha256:bb", [row])
    allow = {"first#1@sha256:aa": {"hooks": True}}

    _assert_unadmitted(project, allow, [row], {("second", "approval no longer granted"): [row]})


def test_codex_skill_under_a_primitive_deploy_root_is_scanned(tmp_path: Path) -> None:
    """#5254 T2: rows under a primitive deploy_root (.agents/skills) belong to the scan."""
    from apm_cli.install.local_bundle_markdown_hooks import _hooked_rows
    from apm_cli.integration.targets import KNOWN_TARGETS

    project = tmp_path / "project"
    row = ".agents/skills/hs/SKILL.md"
    (project / row).parent.mkdir(parents=True)
    (project / row).write_bytes(b"---\nname: hs\nhooks: {}\n---\n")

    _assert_block_rows(_hooked_rows(project, [KNOWN_TARGETS["codex"]], [row]), {row})


def _assert_block_rows(actual: set, expected: set) -> None:
    assert actual == expected


def test_an_unreadable_hooked_file_is_kept(tmp_path: Path, monkeypatch) -> None:
    """#5254 T5: a hash read failure keeps and names the file instead of aborting."""
    from apm_cli.install.local_bundle_markdown_hooks import _remove_exact

    (tmp_path / "a.md").write_bytes(b"---\nhooks: {}\n---\n")

    def unreadable(self):
        raise PermissionError(f"denied: {self}")

    monkeypatch.setattr(Path, "read_bytes", unreadable)

    removed, kept = _remove_exact(tmp_path, ["a.md"], {"a.md": "sha256:" + "0" * 64})

    monkeypatch.undo()
    _assert_partition(tmp_path, removed, kept, set(), {"a.md"})


def test_each_record_is_judged_by_its_own_key(tmp_path: Path) -> None:
    """#5254: withdrawing one version's key never retires another still-granted version's files."""
    from apm_cli.install.local_bundle_markdown_hooks import _unadmitted
    from apm_cli.integration.hook_ownership import (
        BUNDLE_MARKDOWN_RECORD_FILE,
        BUNDLE_RECORD_MARKDOWN,
        write_per_file_bundle_record,
    )
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.content_hash import compute_file_hash

    project = tmp_path / "project"
    old_row, new_row = ".claude/commands/run.md", ".github/prompts/run.prompt.md"
    for row in (old_row, new_row):
        (project / row).parent.mkdir(parents=True, exist_ok=True)
        (project / row).write_bytes(b"---\nhooks: {}\n---\nRun.\n")
    for root, key, row in (
        (".claude", "pkg#1@sha256:aa", old_row),
        (".github", "pkg#2@sha256:bb", new_row),
    ):
        write_per_file_bundle_record(
            project / root / BUNDLE_MARKDOWN_RECORD_FILE,
            "pkg",
            key,
            [row],
            kind=BUNDLE_RECORD_MARKDOWN,
            file_hashes={row: compute_file_hash(project / row)},
        )
    rows = [old_row, new_row]

    holdings = _unadmitted(
        project,
        [KNOWN_TARGETS["claude"], KNOWN_TARGETS["copilot"]],
        lambda: {"pkg#2@sha256:bb": {"hooks": True}},
        rows,
        _lock_hashes(project, rows),
    )

    _assert_holdings(holdings, {("pkg", "approval no longer granted"): [old_row]})


def _assert_holdings(holdings, expected: dict) -> None:
    assert {(h.slug, h.reason): sorted(h.files) for h in holdings} == expected


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_fifo_markdown_hook_record_is_refused_without_blocking(tmp_path: Path) -> None:
    """#5254 review: the record preflight never blocks on a named pipe."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.local_bundle_markdown_hooks import (
        BundleMarkdownRecordUnreadable,
        preflight_bundle_markdown_records,
    )
    from apm_cli.integration.hook_ownership import BUNDLE_MARKDOWN_RECORD_FILE
    from apm_cli.integration.targets import KNOWN_TARGETS

    record = tmp_path / ".claude" / BUNDLE_MARKDOWN_RECORD_FILE
    record.parent.mkdir()
    os.mkfifo(record)

    with pytest.raises(BundleMarkdownRecordUnreadable, match=BUNDLE_MARKDOWN_RECORD_FILE):
        preflight_bundle_markdown_records(
            tmp_path, [KNOWN_TARGETS["claude"]], scope=InstallScope.PROJECT
        )
    assert record.is_fifo()


@pytest.mark.parametrize("linked", [False, True], ids=["in-root", "ancestor-linked-after-scan"])
def test_a_retirement_removes_only_through_an_unlinked_frame(tmp_path: Path, linked: bool) -> None:
    """#5254 review: the frame is re-checked right before each removal (no TOCTOU)."""
    import shutil

    from apm_cli.install.local_bundle_markdown_hooks import _remove_exact
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.content_hash import compute_file_hash

    root, rel = tmp_path / "project", ".claude/commands/run.md"
    (root / rel).parent.mkdir(parents=True)
    (root / rel).write_bytes(b"hooked\n")
    recorded = {rel: compute_file_hash(root / rel)}
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "run.md").write_bytes(b"hooked\n")
    if linked:
        shutil.rmtree(root / ".claude" / "commands")
        try:
            (root / ".claude" / "commands").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are unavailable")

    removed, kept = _remove_exact(root, {rel}, recorded, [KNOWN_TARGETS["claude"]])

    assert (outside / "run.md").read_bytes() == b"hooked\n"
    assert (removed, kept) == ((set(), {rel}) if linked else ({rel}, set()))
    assert (root / rel).exists() is linked
