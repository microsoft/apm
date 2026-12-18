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


_SCHEMA_1_1 = "$schema: https://microsoft.github.io/apm/specs/schemas/manifest-1.1.0.schema.json\n"
_SERVER = "    - name: probed\n      command: echo\n"
_PASSTHROUGH = "      x-probed-extra: 1\n"
# Each row makes the command's own manifest parse print a once-only notice.
_NOTICE_TRIGGERS = {
    "newer-openapm": (_SCHEMA_1_1, ""),
    "legacy-all": ("targets: [all]\n", ""),
    "target-key": ("target: claude\n", ""),
    "vendor-target": ("targets: [claude, x-acme-tool]\n", ""),
    "mcp-passthrough": ("", _PASSTHROUGH),
    "every-notice": (_SCHEMA_1_1 + "targets: [all, x-acme-tool]\n", _PASSTHROUGH),
}


def _fingerprint(value: object, depth: int = 0) -> object:
    """A comparable, name-free and type-free picture of one module global's state."""
    if isinstance(value, (str, bytes, int, float, bool, type(None))):
        return value
    shaped = _shaped_fingerprint(value, depth)
    if shaped is not None:
        return shaped
    state = getattr(value, "__dict__", None)
    if isinstance(state, dict):
        return ("object", type(value).__name__, id(value), _fingerprint(state, depth + 1))
    return ("opaque", type(value).__name__, id(value))


def _shaped_fingerprint(value: object, depth: int) -> object:
    """The fingerprint of a weak container, ContextVar or container; None otherwise."""
    import weakref
    from contextvars import ContextVar

    if isinstance(value, (weakref.WeakValueDictionary, weakref.WeakKeyDictionary, weakref.WeakSet)):
        # A weak container cannot be a once-latch: its entries vanish on collection.
        return ("weak", type(value).__name__)
    if depth > 5:
        return ("deep", type(value).__name__, id(value))
    if isinstance(value, ContextVar):
        return ("contextvar", _fingerprint(value.get(None), depth + 1))
    if isinstance(value, (set, frozenset)):
        return ("set", tuple(sorted(repr(_fingerprint(item, depth + 1)) for item in value)))
    if isinstance(value, dict):
        items = list(value.items())
        return (
            "dict",
            tuple(
                sorted(
                    (repr(_fingerprint(key, depth + 1)), repr(_fingerprint(item, depth + 1)))
                    for key, item in items
                )
            ),
        )
    if isinstance(value, (list, tuple)):
        return (type(value).__name__, tuple(_fingerprint(item, depth + 1) for item in value))
    return None


def _apm_globals() -> dict[str, object]:
    """Every non-callable, non-module global of every loaded apm_cli module.

    Collected garbage first: a weak container (a WeakValueDictionary of locks) loses
    entries whenever the collector runs, which is no probe's doing.
    """
    import gc
    import inspect
    import sys

    gc.collect()
    return {
        f"{module_name}.{name}": _fingerprint(value)
        for module_name, module in list(sys.modules.items())
        if module_name.startswith("apm_cli") and module is not None
        for name, value in list(vars(module).items())
        if not (callable(value) or inspect.ismodule(value) or name.startswith("__"))
    }


def _changed_globals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trigger: str, probe) -> list:
    """The apm_cli globals *probe* changes while reading a consumer manifest that makes
    the command's parse print *trigger*'s once-only notice."""
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.manifest_io import load_manifest

    top, server_extra = _NOTICE_TRIGGERS[trigger]
    plain = tmp_path / "plain" / "apm.yml"
    plain.parent.mkdir()
    plain.write_text(f"name: p\nversion: 1.0.0\ndependencies:\n  mcp:\n{_SERVER}")
    # Load every module the full manifest parse reaches, so every latch exists.
    APMPackage.from_mapping(
        load_manifest(plain), package_path=plain.parent, manifest_path=plain, create_config=False
    )
    project = tmp_path / "project"
    project.mkdir()
    manifest = project / "apm.yml"
    manifest.write_text(
        f"{top}name: p\nversion: 1.0.0\ndependencies:\n  mcp:\n{_SERVER}{server_extra}"
    )
    monkeypatch.chdir(project)  # the notices fire for the consumer manifest
    clear_apm_yml_cache()
    before = _apm_globals()
    probe(manifest)
    after = _apm_globals()
    clear_apm_yml_cache()
    return sorted(name for name in before if after.get(name) != before[name])


@pytest.mark.parametrize("trigger", sorted(_NOTICE_TRIGGERS))
def test_the_probe_changes_no_apm_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trigger: str
) -> None:
    """S79 class (#6660), name-free and type-free: whatever once-only notice the
    manifest makes the command print (any latch: set, bool, ContextVar, object), the
    <VAR> probe changes no global of any loaded apm_cli module, so the command's own
    parse still prints each notice once."""
    from apm_cli.install.removed_placeholders import _authored_mcp_entries

    assert _changed_globals(tmp_path, monkeypatch, trigger, _authored_mcp_entries) == []


def test_the_oracle_counts_no_collected_weak_entry_as_a_probe_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lifecycle lock held only by a reference cycle stays in locking._locks (a
    WeakValueDictionary) until the collector runs; a collection inside the probe window
    is no probe mutation (D5 21e97b0e, B&T shard 2)."""
    import gc

    from apm_cli.install import locking

    def collecting_probe(manifest: Path) -> None:
        gc.collect()

    gc.disable()
    try:
        holder: dict[str, object] = {"lock": locking._process_lock(tmp_path / "cycle.lock")}
        holder["self"] = holder
        del holder
        changed = _changed_globals(tmp_path, monkeypatch, "vendor-target", collecting_probe)
    finally:
        gc.enable()

    assert changed == []


@pytest.mark.parametrize("trigger", ["newer-openapm", "legacy-all", "every-notice"])
def test_the_oracle_sees_a_probe_that_parses_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trigger: str
) -> None:
    """Negative control: the pre-91cd1c30 probe shape, a muted APMPackage.from_mapping,
    changes a latch the oracle above must see."""
    from apm_cli.install.fast_output import quiet
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.manifest_io import load_manifest

    def model_probe(manifest: Path) -> None:
        with quiet():
            APMPackage.from_mapping(
                load_manifest(manifest),
                package_path=manifest.parent,
                manifest_path=manifest,
                create_config=False,
            )

    assert _changed_globals(tmp_path, monkeypatch, trigger, model_probe) != []


_PARITY_CORPUS = {
    "no-mcp": "dependencies:\n  apm: []\n",
    "string-shorthand": "dependencies:\n  mcp:\n    - io.github.acme/tools\n",
    "registry-form": (
        "dependencies:\n  mcp:\n    - name: io.github.acme/tools\n"
        "      env:\n        TOKEN: '<TOKEN>'\n"
    ),
    "env": "dependencies:\n  mcp:\n    - name: s\n      command: x\n      env: {K: '<K>'}\n",
    "args": "dependencies:\n  mcp:\n    - name: s\n      command: x\n      args: ['-k', '<K>']\n",
    "headers": (
        "dependencies:\n  mcp:\n    - name: s\n      transport: http\n"
        "      url: https://e.example/mcp\n      headers: {Authorization: 'Bearer <K>'}\n"
    ),
    "url": (
        "dependencies:\n  mcp:\n    - name: s\n      transport: http\n"
        "      url: 'https://e.example/<K>/mcp'\n"
    ),
    "dev-only": (
        "devDependencies:\n  mcp:\n    - name: d\n      command: x\n      env: {K: '<K>'}\n"
    ),
    "mixed": (
        "dependencies:\n  mcp:\n    - io.github.acme/tools\n"
        "    - name: a\n      command: x\n      args: ['<A>', '${B}']\n      env: {A: '<A>', C: '<C>'}\n"
        "    - name: b\n      transport: http\n      url: 'https://e.example/<D>'\n"
        "      headers: {X: '<D>', Y: plain}\n"
        "devDependencies:\n  mcp:\n    - name: c\n      command: x\n      env: {E: '${E}'}\n"
    ),
    "dollar-brace-only": (
        "dependencies:\n  mcp:\n    - name: s\n      command: x\n      env: {K: '${K}'}\n"
    ),
}


@pytest.mark.parametrize("shape", sorted(_PARITY_CORPUS))
def test_the_raw_probe_finds_exactly_what_the_model_parse_finds(tmp_path: Path, shape: str) -> None:
    """Parity: for every authored MCP shape, the raw walk's <VAR> findings equal those of
    MCPDependency.removed_placeholders on the parsed manifest (the pre-raw detector), so
    no form the model parse normalizes escapes the refusal."""
    from apm_cli.install.removed_placeholders import _authored_mcp_entries
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.mcp import authored_removed_placeholders
    from apm_cli.models.manifest_io import load_manifest

    manifest = tmp_path / "apm.yml"
    manifest.write_text(f"name: p\nversion: 1.0.0\n{_PARITY_CORPUS[shape]}", encoding="utf-8")
    model = APMPackage.from_mapping(
        load_manifest(manifest), package_path=tmp_path, manifest_path=manifest, create_config=False
    ).get_all_mcp_dependencies()

    raw = [
        (entry.get("name"), hits)
        for entry in _authored_mcp_entries(manifest)
        if (hits := authored_removed_placeholders(entry))
    ]

    expected = [(dep.name, dep.removed_placeholders()) for dep in model]
    clear_apm_yml_cache()
    assert raw == [(name, hits) for name, hits in expected if hits]
