"""The shared ``--format json`` envelope owner (#2070)."""

from __future__ import annotations

import json
import re

import pytest

from apm_cli.core import json_envelope
from apm_cli.lens import render

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-DOC-json-output-shapes"),
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]


def test_apm_list_envelope_is_unchanged_by_delegation() -> None:
    doc = render.envelope(ok=True, apm_version="9.9.9")
    assert json.dumps(doc) == (
        '{"schema_version": 1, "command": "list", "apm_version": "9.9.9", "ok": true}'
    )


def test_report_puts_payload_under_data_and_omits_empty_errors() -> None:
    doc = json_envelope.report("outdated", ok=True, data={"x": 1}, errors=[])
    assert list(doc) == ["schema_version", "command", "apm_version", "ok", "data"]


@pytest.mark.parametrize(
    ("raw", "leak"),
    [
        ("fetch https://user:s3cret@host.example/org/repo.git failed", "s3cret"),
        ("https://host.example/org/repo?token=abc123", "abc123"),
        ("https://reader:password@host.example/repo?auth=private", "private"),
        ("Failed to parse /home/alice/proj/apm.yml: bad", "/home/alice"),
        (r"Failed to parse C:\Users\alice\apm.yml", "alice"),
        ("~/secret/dir/file", "secret"),
    ],
)
def test_safe_text_strips_credentials_queries_and_absolute_paths(raw: str, leak: str) -> None:
    shown = json_envelope.safe_text(raw)
    assert leak not in shown
    assert shown.isascii()


def test_safe_text_keeps_relative_paths_and_hosts() -> None:
    assert json_envelope.safe_text("replacement: ../fork (git tags)") == (
        "replacement: ../fork (git tags)"
    )
    assert json_envelope.safe_text("https://github.com/acme/tool") == (
        "https://github.com/acme/tool"
    )


def test_error_entry_message_is_sanitized() -> None:
    entry = json_envelope.error_entry("manifest-invalid", "bad /root/x/apm.yml\x1b[31m")
    assert entry["code"] == "manifest-invalid"
    assert "/root" not in entry["message"] and "\x1b" not in entry["message"]


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("clone https://reader:canary\u00e9xyz@host.example/repo failed", "canary"),
        ("clone https://us\u00e9rsecret:pw@host.example/repo failed", "rsecret"),
        ("clone https://reader:hostpw@h\u00f6st.example/repo failed", "hostpw"),
        ("clone https://reader:p%40sssecret@host.example/repo failed", "sssecret"),
        ("fetch https://host.example/r?token=t\u00f6kensecret failed", "kensecret"),
    ],
    ids=["non-ascii-password", "non-ascii-user", "non-ascii-host", "percent-password", "query"],
)
def test_safe_text_redacts_before_ascii_conversion(raw: str, secret: str) -> None:
    """#2070: no fragment of a credential survives, whatever its encoding."""
    shown = json_envelope.safe_text(raw)
    assert secret not in shown
    assert "@" not in shown
    assert shown.isascii()


@pytest.mark.parametrize(
    ("raw", "leak"),
    [
        ("read file:///home/alice/private/apm.yml failed", "alice"),
        ('read "C:\\Users\\Alice Smith\\private\\apm.yml" failed', "private"),
        ("read 'C:\\Users\\Alice Smith\\private\\apm.yml' failed", "Smith"),
        ("read \\\\server\\share\\alice\\apm.yml failed", "alice"),
    ],
    ids=["file-uri", "double-quoted-windows", "single-quoted-windows", "unc"],
)
def test_safe_text_removes_whole_local_paths(raw: str, leak: str) -> None:
    shown = json_envelope.safe_text(raw)
    assert leak not in shown
    assert shown.startswith("read ") and shown.endswith(" failed")


def test_outdated_json_error_never_echoes_a_credential(tmp_path, monkeypatch) -> None:
    """The secret is absent from every JSON field and from stderr."""
    from unittest.mock import patch

    from click.testing import CliRunner

    from apm_cli.cli import cli

    monkeypatch.chdir(tmp_path)
    raw = "bad source https://reader:canary\u00e9xyz@host.example/repo?token=t\u00f6kensecret"
    with patch("apm_cli.deps.lockfile.LockFile.read", side_effect=ValueError(raw)):
        result = CliRunner().invoke(cli, ["outdated", "--format", "json"])

    assert result.exit_code == 1
    assert json.loads(result.stdout)["errors"][0]["code"] == "outdated-failed"
    for fragment in ("canary", "kensecret"):
        assert fragment not in result.stdout and fragment not in result.stderr


@pytest.mark.parametrize(
    ("raw", "leak"),
    [
        ("local:/home/alice/private/tool", "alice"),
        ("local:C:/Users/alice/private/tool", "alice"),
        ("local:C:\\Users\\alice\\private\\tool", "alice"),
    ],
    ids=["posix", "windows-forward", "windows-back"],
)
def test_safe_text_redacts_canonical_local_keys(raw: str, leak: str) -> None:
    shown = json_envelope.safe_text(raw)
    assert leak not in shown
    assert shown.startswith("local:")


_HOME = "/home/Alice Smith"


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        ("/home/Alice Smith/Client-One/basetool", r"\[local-path\] basetool #[0-9a-f]{6}"),
        ("~/Client-One/basetool/", r"\[local-path\] basetool #[0-9a-f]{6}"),
        (_HOME, r"\[local-path\]"),
        ("~", r"\[local-path\]"),
        ("/home", r"\[local-path\]"),
        ("/", r"\[local-path\]"),
    ],
)
def test_ci_text_never_names_the_full_path_its_parents_or_the_user(
    monkeypatch: pytest.MonkeyPatch, path: str, shown: str
) -> None:
    """#6518: in CI only the label and, below HOME, the folder name are printed."""
    monkeypatch.setenv("HOME", _HOME)
    monkeypatch.setenv("USERPROFILE", _HOME)  # expanduser on Windows
    monkeypatch.setenv("CI", "true")

    text = json_envelope.local_path_field(path, mode="text")

    assert re.fullmatch(shown, text), text
    for leak in ("Alice", "Smith", "Client-One", "/home", "~"):
        assert leak not in text


def test_outside_ci_a_local_path_is_printed_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", _HOME)
    monkeypatch.setenv("USERPROFILE", _HOME)  # expanduser on Windows
    for name in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI", "JENKINS_URL"):
        monkeypatch.delenv(name, raising=False)

    path = "/home/Alice Smith/Client-One/basetool"

    assert json_envelope.local_path_field(path, mode="text") == path


def test_two_local_folders_with_one_name_print_two_distinct_ci_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#6518: one folder name at two paths stays two lines (I9); JSON stays bare."""
    monkeypatch.setenv("HOME", _HOME)
    monkeypatch.setenv("USERPROFILE", _HOME)  # expanduser on Windows
    monkeypatch.setenv("CI", "true")
    first, second = "/srv/a/Shared Package", "/srv/b/Shared Package"

    shown = [json_envelope.local_path_field(path, mode="text") for path in (first, second)]

    assert shown[0] != shown[1]
    assert all(re.fullmatch(r"\[local-path\] Shared Package #[0-9a-f]{6}", text) for text in shown)
    assert shown == [json_envelope.local_path_field(path, mode="text") for path in (first, second)]
    assert json_envelope.local_path_field(first) == json_envelope.local_path_field(second)
    assert json_envelope.local_path_field(first) == "[local-path]"


@pytest.mark.parametrize("spelling", ["absolute", "tilde"])
def test_a_ci_label_digest_never_depends_on_the_user_s_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path, spelling: str
) -> None:
    """#6518: one layout under two homes digests alike, so a label cannot confirm a
    guessed user name; inside the project the digest is project-relative."""
    monkeypatch.setenv("CI", "true")
    monkeypatch.chdir(tmp_path)
    shown = []
    for home in ("/home/alice", "/home/bob"):
        monkeypatch.setenv("HOME", home)
        monkeypatch.setenv("USERPROFILE", home)  # expanduser on Windows
        path = f"{home}/work/Shared Package" if spelling == "absolute" else "~/work/Shared Package"
        shown.append(json_envelope.local_path_field(path, mode="text"))

    assert shown[0] == shown[1]
    assert re.fullmatch(r"\[local-path\] Shared Package #[0-9a-f]{6}", shown[0])
    in_project = [
        json_envelope.local_path_field(str(root / "vendor" / "Shared Package"), mode="text")
        for root in (tmp_path / "one", tmp_path / "two")
    ]
    assert in_project[0] != in_project[1]


def test_a_ci_label_prints_when_the_working_directory_was_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """os.getcwd() raises once the cwd is gone; the label falls back to ~/ or the full path."""
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setenv("USERPROFILE", "/home/alice")  # expanduser on Windows

    def gone() -> str:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(json_envelope.os, "getcwd", gone)

    under_home = json_envelope.local_path_field("/home/alice/work/tool", mode="text")
    elsewhere = json_envelope.local_path_field("/srv/work/tool", mode="text")

    assert re.fullmatch(r"\[local-path\] tool #[0-9a-f]{6}", under_home or "")
    assert re.fullmatch(r"\[local-path\] tool #[0-9a-f]{6}", elsewhere or "")
    assert under_home != elsewhere


def test_emit_keeps_json_keys_while_masking_secret_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A short credential that spells a key never rewrites the key (#6826)."""
    monkeypatch.setenv("LIFECYCLE_SHORT_TOKEN", "status")
    monkeypatch.setenv("LIFECYCLE_LONG_TOKEN", "s3cr3t-value-0123456789")

    json_envelope.emit({"status": "ok", "detail": "s3cr3t-value-0123456789"})

    out = capsys.readouterr().out
    assert json.loads(out) == {"status": "ok", "detail": "[REDACTED]"}
    assert "s3cr3t-value-0123456789" not in out
