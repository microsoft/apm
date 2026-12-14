"""The read set's pure gates: where it captures, which /proc files it may skip, and
which warning lines a recording run may print."""

from __future__ import annotations

import os

import pytest

from apm_cli.install import listing_capability, local_repass_record, read_set

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def test_an_unsupported_platform_takes_the_full_path(monkeypatch) -> None:
    """Car D engages POSIX and Windows; any other platform never captures or replays."""
    monkeypatch.setattr(os, "name", "java")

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
    ("field", "point"),
    [
        ("/mnt/a\\040b", "/mnt/a b"),
        ("/mnt/a\\011b", "/mnt/a\tb"),
        ("/mnt/a\\012b", "/mnt/a\nb"),
        ("/mnt/a\\134b", "/mnt/a\\b"),
    ],
    ids=["space", "tab", "newline", "backslash"],
)
def test_a_mount_point_decodes_every_kernel_escape(field, point) -> None:
    """AUD T5: an undecoded mount point never matches, so the parent mount's type
    would be trusted for a FUSE or NFS listing under it."""
    assert listing_capability._unescape_mount(field) == point
