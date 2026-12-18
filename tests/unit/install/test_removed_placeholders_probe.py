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


@pytest.mark.parametrize("token", ["${API_KEY}", "<API_KEY>"])
def test_the_probe_resolves_no_apm_dependency_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    """The probe reads only the MCP groups: it never pays the per-dependency realpath
    the command's own parse already pays (install floor table, CLI validation phase),
    and it still sees every authored server's placeholder."""
    import os

    clear_apm_yml_cache()
    plugins = [tmp_path / "plugins" / f"p{index}" for index in range(3)]
    for plugin in plugins:
        plugin.mkdir(parents=True)
    apm_lines = "".join(f"    - {plugin.as_posix()}\n" for plugin in plugins)
    (tmp_path / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n  apm:\n"
        + apm_lines
        + "  mcp:\n    - name: s\n      registry: false\n      transport: stdio\n"
        + f"      command: x\n      env:\n        API_KEY: '{token}'\n",
        encoding="utf-8",
    )
    resolved: list[str] = []
    real = os.path.realpath

    def counting_realpath(path, *args, **kwargs):
        resolved.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counting_realpath)

    declared = declares_removed_placeholders(tmp_path)

    clear_apm_yml_cache()
    assert resolved == []
    assert declared is (token == "<API_KEY>")


_SURFACES = {
    "env": "      transport: stdio\n      command: x\n      env:\n        K: '<K>'\n",
    "args": "      transport: stdio\n      command: x\n      args: ['--key', '<K>']\n",
    "headers": (
        "      transport: http\n      url: https://example.com/mcp\n"
        "      headers:\n        Authorization: 'Bearer <K>'\n"
    ),
    "url": "      transport: http\n      url: 'https://example.com/<K>/mcp'\n",
}


@pytest.mark.parametrize("field", sorted(_SURFACES))
@pytest.mark.parametrize("group", ["dependencies", "devDependencies"])
def test_the_narrowed_probe_refuses_every_authored_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, group: str, field: str
) -> None:
    """Beside apm dependencies (which the probe no longer parses), a <VAR> in each field
    removed_placeholders() reads, in either MCP group, is still refused before any write."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.removed_placeholders import refuse_removed_mcp_placeholders

    clear_apm_yml_cache()
    plugin = tmp_path / "plugins" / "p"
    plugin.mkdir(parents=True)
    (tmp_path / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\n{group}:\n  apm:\n    - {plugin.as_posix()}\n"
        f"  mcp:\n    - name: s\n      registry: false\n{_SURFACES[field]}",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    errors: list[str] = []

    class _Logger:
        def error(self, message: str) -> None:
            errors.append(message)

    with pytest.raises(InstallFailureAlreadyRendered):
        refuse_removed_mcp_placeholders(InstallScope.PROJECT, logger=_Logger())

    clear_apm_yml_cache()
    assert len(errors) == 1, errors
    assert "MCP server 's' in apm.yml uses '<K>'" in errors[0]
    assert f" in {field}" in errors[0], errors[0]
    assert "${K}" in errors[0]
