"""The shared ``--format json`` envelope owner (#2070)."""

from __future__ import annotations

import json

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
