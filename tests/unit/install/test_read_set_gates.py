"""The read set's pure gates: where it captures, which /proc files it may skip, and
which warning lines a recording run may print."""

from __future__ import annotations

import os

import pytest

from apm_cli.install import local_repass_record, read_set

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def test_windows_takes_the_full_path(monkeypatch) -> None:
    monkeypatch.setattr(os, "name", "nt")

    assert local_repass_record.parse(["install", "-g", "plugins"]) is None
    assert local_repass_record.replay(["install", "-g", "plugins"]) is False
    assert read_set.start() is None


def test_only_the_named_status_files_are_excluded_from_the_read_set() -> None:
    assert {
        "/proc/self/status": "umask",
        "/proc/thread-self/status": "umask",
        f"/proc/{os.getpid()}/status": "umask",
    } == read_set.PROCESS_FILES


def test_a_wrapped_call_keeps_its_platform_capabilities() -> None:
    supported = {name for name in ("open", "stat") if getattr(os, name) in os.supports_dir_fd}
    reads = read_set.start()
    try:
        during = {name for name in ("open", "stat") if getattr(os, name) in os.supports_dir_fd}
    finally:
        read_set.stop(reads)

    assert during == supported
    assert {name for name in ("open", "stat") if getattr(os, name) in os.supports_dir_fd} == (
        supported
    )
    assert all(fn.__name__ != "wrapper" for fn in os.supports_dir_fd)


# How a non-allowlisted warning reaches the recorder: plain (NO_COLOR or a pipe),
# SGR-styled (FORCE_COLOR) and, on a terminal, styled with an OSC 8 hyperlink.
_NOOP = "[i] No changes -- install state already up to date in 0.4s.\n"


@pytest.mark.parametrize(
    "printed",
    [
        "[!] Something went wrong\n",
        "\x1b[33m[!] Something went wrong\x1b[0m\n",
        "\x1b[1;33m  [!] \x1b]8;;https://example.invalid\x07Something\x1b]8;;\x07 went wrong\x1b[0m\n",
    ],
    ids=["no-color", "force-color", "pty-hyperlink"],
)
def test_a_warning_however_it_is_styled_is_never_recorded(printed) -> None:
    """#6053 (c): the local record judges warnings through the one owner
    (verdict_write.unsettled_line): styling stripped, any other escape refused."""
    refusal = local_repass_record._output_refusal(_NOOP + printed, "")

    assert refusal.startswith("a warning or error line"), refusal
    assert local_repass_record._output_refusal(_NOOP, "") == ""


def test_a_styled_allowlisted_notice_still_records() -> None:
    """#6053 (c): styling is stripped, not refused: a coloured allowlisted static
    notice is judged as its text, so the run still records."""
    from apm_cli.install import static_notices

    static_notices.reset()
    try:
        text = static_notices.note("unsupported_user_scope", ("opencode",))
        styled = f"\x1b[33m[!] {text}\x1b[0m\n"

        assert local_repass_record._output_refusal(_NOOP + styled, "") == ""
    finally:
        static_notices.reset()


@pytest.mark.parametrize(
    ("line", "refuses"),
    [
        ("[!] Org policy at org:acme/.github is present but empty; no enforcement applied", False),
        ("[!] Org policy at this project is present but empty; no enforcement applied", False),
        ("[!] Org policy at org:acme/.github is present but empty; no enforcement applied!", True),
        ("[!] Org policy at org:acme/.github is malformed; no enforcement applied", True),
        ("[!] Some other warning", True),
    ],
    ids=[
        "empty-policy-banner",
        "local-source-banner",
        "banner-lookalike",
        "other-policy-warning",
        "other-warning",
    ],
)
def test_only_the_exact_empty_policy_banner_is_a_live_notice(line: str, refuses: bool) -> None:
    """#6616 (QL): the empty org-policy banner is printed live by the replay's own policy
    gate, so it never refuses attestation; it matches its owner's exact text
    (core/command_logger.EMPTY_POLICY_BANNER), and any other [!] line still refuses."""
    from apm_cli.install.verdict_write import unsettled_line

    refused = unsettled_line(f"[>] Installing...\n{line}\n")

    assert (refused is not None) is refuses, refused


@pytest.mark.skipif(os.name != "posix", reason="the read set is POSIX-only")
def test_a_no_op_that_marks_and_clears_its_workspace_still_records(tmp_path, monkeypatch) -> None:
    """#6649: the marker is written and removed relative to apm_modules held open; the
    read set judges those events by the path they name, so a re-pass that leaves no
    marker records, while an fd-relative removal in a folder no owner holds still doubts."""
    from apm_cli.install import unfinished_marker

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    (workspace / "apm_modules").mkdir(parents=True)
    stray = tmp_path / "stray"
    stray.mkdir()
    (stray / "file").write_text("x", encoding="utf-8")
    reads = read_set.start()
    try:
        unfinished_marker.mark(workspace)
        unfinished_marker.clear(workspace, lambda: False)
        clean = list(reads.doubts)
        folder = os.open(stray, os.O_RDONLY)
        try:
            os.unlink("file", dir_fd=folder)
        finally:
            os.close(folder)
    finally:
        read_set.stop(reads)

    assert clean == []
    assert not unfinished_marker.marker_path(workspace).exists()
    assert str(unfinished_marker.marker_path(workspace)) in reads.journaled
    assert reads.doubts == ["os.remove relative to a directory fd"]
