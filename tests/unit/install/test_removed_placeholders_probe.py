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


@pytest.mark.parametrize("dependency", ["'::not a ref::'", "{git: 123}", "''"])
def test_the_probe_never_parses_an_apm_dependency(tmp_path: Path, dependency: str) -> None:
    """The probe reads only the MCP groups: it never resolves an apm dependency (a
    realpath, or a kernel path proof on Linux, each, that the command's own parse
    pays; install floor table, CLI validation phase). So an apm entry the probe
    cannot parse no longer hides a <VAR> server from it, on every OS."""
    clear_apm_yml_cache()
    (tmp_path / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\ndependencies:\n  apm:\n    - {dependency}\n"
        "  mcp:\n    - name: s\n      registry: false\n      transport: stdio\n"
        "      command: x\n      env:\n        K: '<K>'\n",
        encoding="utf-8",
    )

    declared = declares_removed_placeholders(tmp_path)

    clear_apm_yml_cache()
    assert declared is True


def test_a_user_scope_entry_with_nothing_to_refuse_resolves_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At user scope the refusal names the resolved ~/.apm/apm.yml, so it resolves that
    path only when a server needs refusing (Path.resolve is a realpath on every OS)."""
    import os

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.removed_placeholders import refuse_removed_mcp_placeholders

    clear_apm_yml_cache()
    monkeypatch.delenv("APM_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".apm").mkdir()
    (tmp_path / ".apm" / "apm.yml").write_text(
        "name: u\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: s\n"
        "      registry: false\n      transport: stdio\n      command: x\n"
        "      env:\n        K: '${K}'\n",
        encoding="utf-8",
    )
    resolved: list[str] = []
    real = os.path.realpath

    def counting_realpath(path, *args, **kwargs):
        resolved.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counting_realpath)

    refuse_removed_mcp_placeholders(InstallScope.USER, logger=None)

    clear_apm_yml_cache()
    assert [path for path in resolved if path.endswith("apm.yml")] == []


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


def _once_only_registries() -> dict[str, set]:
    """Every module-level once-only warning registry APM has loaded, by qualified name."""
    import re
    import sys

    named = re.compile(r"warn|announc|emitted", re.IGNORECASE)
    return {
        f"{module_name}.{name}": value
        for module_name, module in list(sys.modules.items())
        if module_name.startswith("apm_cli") and module is not None
        for name, value in list(vars(module).items())
        if isinstance(value, set) and named.search(name)
    }


_ONCE_ONLY_TRIGGERS = {
    "newer-openapm": (
        "$schema: https://microsoft.github.io/apm/specs/schemas/manifest-1.1.0.schema.json\n",
        "",
    ),
    "target-key": ("target: claude\n", ""),
    "vendor-target": ("targets: [claude, x-acme-tool]\n", ""),
    "mcp-passthrough": ("", "      x-{server}-extra: 1\n"),
}


@pytest.mark.parametrize("trigger", sorted(_ONCE_ONLY_TRIGGERS))
def test_the_probe_records_nothing_in_any_once_only_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trigger: str
) -> None:
    """S79 class (#6660): whatever once-only notice the project manifest triggers, the
    probe leaves every module-level once-only registry APM has loaded empty, so the
    command's own parse prints each notice once. A registry added later is covered too."""
    from apm_cli.install.removed_placeholders import _authored_mcp_servers

    top, server_extra = _ONCE_ONLY_TRIGGERS[trigger]

    def write(root: Path, top: str, server_extra: str) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        manifest = root / "apm.yml"
        manifest.write_text(
            f"{top}name: p\nversion: 1.0.0\ndependencies:\n  mcp:\n"
            "    - name: probed\n      command: echo\n" + server_extra.format(server="probed"),
            encoding="utf-8",
        )
        return manifest

    clear_apm_yml_cache()
    # A plain manifest loads every module (so every registry) the probe reaches.
    _authored_mcp_servers(write(tmp_path / "warm", "", ""))
    project = tmp_path / "project"
    manifest = write(project, top, server_extra)
    monkeypatch.chdir(project)  # manifest-key notices fire for the consumer manifest
    registries = _once_only_registries()
    saved = {name: set(registry) for name, registry in registries.items()}
    for registry in registries.values():
        registry.clear()
    try:
        servers = _authored_mcp_servers(manifest)
        recorded = {name: sorted(map(str, r)) for name, r in registries.items() if r}
    finally:
        for name, registry in registries.items():
            registry.clear()
            registry.update(saved[name])
        clear_apm_yml_cache()

    assert [server.name for server in servers] == ["probed"]
    assert recorded == {}
