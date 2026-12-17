"""The <VAR> probe (#6297) parses apm.yml silently and leaves no trace for the command."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.removed_placeholders import declares_removed_placeholders
from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]


def test_the_probe_never_silences_the_commands_own_manifest_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """After the quiet probe, the command's own parse (same cache key) prints the
    req-mf-021 notice exactly once: the probe never caches its silent parse."""
    clear_apm_yml_cache()
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: p\nversion: 1.0.0\nworkspaces: [a]\n", encoding="utf-8")

    assert declares_removed_placeholders(tmp_path) is False
    assert "reserved for OpenAPM v0.2" not in capsys.readouterr().out
    APMPackage.from_apm_yml(manifest, create_config=False)

    out = capsys.readouterr().out
    clear_apm_yml_cache()
    assert out.count("reserved for OpenAPM v0.2") == 1, out


def test_the_probe_never_consumes_a_once_only_mcp_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The quiet probe leaves the once-per-process MCP passthrough warning for the
    command's own parse: 'unknown key(s) preserved' still prints, exactly once."""
    clear_apm_yml_cache()
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n  mcp:\n"
        "    - name: probe-srv\n      command: echo\n      x-probe-extra: 1\n",
        encoding="utf-8",
    )

    assert declares_removed_placeholders(tmp_path) is False
    assert "unknown key(s) preserved" not in capsys.readouterr().out
    APMPackage.from_apm_yml(manifest, create_config=False)

    out = capsys.readouterr().out
    clear_apm_yml_cache()
    assert out.count("MCP dependency 'probe-srv': unknown key(s) preserved") == 1, out
