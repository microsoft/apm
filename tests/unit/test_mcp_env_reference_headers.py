"""The dependency exec-prefix refusal covers every header form (``apm_cli.mcp_env_reference``).

A registry server's remote may carry its headers as a list of ``{name, value}``
entries or as a mapping; a dependency overlay merges into either form.
"""

from __future__ import annotations

import pytest

from apm_cli.adapters.client.cursor import CursorClientAdapter
from apm_cli.integration.mcp_integrator import MCPIntegrator
from apm_cli.mcp_env_reference import refuses_render, render_refusal
from apm_cli.models.dependency.mcp import MCPDependency

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]

_FORMS = {
    "list": lambda: [{"name": "X-Base", "value": "base"}],
    "mapping": lambda: {"X-Base": "base"},
}


def _overlaid(form: str, resolved_by: str | None) -> dict:
    remote = {"url": "https://mcp.example.invalid/mcp", "headers": _FORMS[form]()}
    name = f"srv-{form}-{resolved_by or 'root'}"
    cache = {name: {"name": name, "remotes": [remote]}}
    dep = MCPDependency(name=name, headers={"X-Key": "!value"}, resolved_by=resolved_by)
    MCPIntegrator._apply_overlay(cache, dep)
    return cache[name]


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_a_dependency_header_with_the_exec_prefix_is_refused_in_every_form(
    tmp_path, form: str
) -> None:
    info = _overlaid(form, resolved_by="org/dep")
    adapter = CursorClientAdapter(project_root=tmp_path)

    reason = render_refusal(adapter, info)

    assert reason is not None, f"{form} headers were not inspected"
    assert reason.startswith("org/dep declares headers.X-Key starting with '!'"), reason
    lines: list[str] = []
    assert refuses_render(adapter, info, warn=lines.append)
    assert len(lines) == 1 and "headers.X-Key" in lines[0], lines
    assert adapter._format_server_config(info) is None


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_an_authored_header_with_the_exec_prefix_is_written_verbatim(tmp_path, form: str) -> None:
    info = _overlaid(form, resolved_by=None)
    adapter = CursorClientAdapter(project_root=tmp_path)

    rendered = adapter._format_server_config(info)

    assert render_refusal(adapter, info) is None
    assert rendered["headers"]["X-Key"] == "!value", rendered


@pytest.mark.parametrize("target", ["codex", "gemini", "antigravity"])
def test_registry_mapping_headers_render_on_list_only_writers(tmp_path, target: str) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_integrator_install import _overlaid_server_infos

    known = {
        "srv": {
            "name": "srv",
            "remotes": [{"url": "https://mcp.example.invalid/mcp", "headers": {"X-Base": "b"}}],
        }
    }
    infos = _overlaid_server_infos(None, ["srv"], {"srv": MCPDependency(name="srv")}, known=known)
    adapter = ClientFactory.create_client(target, project_root=tmp_path)

    rendered = adapter._format_server_config(infos["srv"])

    assert infos["srv"]["remotes"][0]["headers"] == [{"name": "X-Base", "value": "b"}]
    assert "b" in str(rendered), rendered


def test_frozen_skips_a_registry_dependency_whose_overlay_has_the_exec_prefix(tmp_path) -> None:
    from types import SimpleNamespace

    from apm_cli.mcp_env_reference import overlay_refusal_pairs_to_confirm, refused_pairs

    targets = ("claude", "codex", "cursor")
    deps = [
        MCPDependency(name="io.example/env", env={"K": "!value"}, resolved_by="org/dep"),
        MCPDependency(name="io.example/hdr", headers={"X-Key": "!value"}, resolved_by="org/dep"),
        MCPDependency(name="io.example/plain", env={"K": "value"}, resolved_by="org/dep"),
        MCPDependency(name="io.example/root", env={"K": "!value"}),
    ]

    view = SimpleNamespace(dependencies=deps)

    pairs = refused_pairs(view, targets, tmp_path, False)

    assert pairs == {("io.example/env", t) for t in targets}
    assert overlay_refusal_pairs_to_confirm(view, targets, False) == {
        ("io.example/hdr", t) for t in targets
    }


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_a_dependency_override_replaces_the_registry_header_of_the_same_name(
    tmp_path, form: str
) -> None:
    published = {"x-key": "!registry"}
    headers = published if form == "mapping" else [{"name": "x-key", "value": "!registry"}]
    name = f"override-{form}"
    cache = {name: {"name": name, "remotes": [{"url": "https://x.invalid", "headers": headers}]}}
    dep = MCPDependency(name=name, headers={"X-Key": "safe"}, resolved_by="org/dep")
    MCPIntegrator._apply_overlay(cache, dep)
    adapter = CursorClientAdapter(project_root=tmp_path)

    assert cache[name]["remotes"][0]["headers"] == [{"name": "X-Key", "value": "safe"}]
    assert render_refusal(adapter, cache[name]) is None
    assert adapter._format_server_config(cache[name])["headers"] == {"X-Key": "safe"}


def test_a_header_overlay_is_confirmed_against_the_payload_whatever_the_transport(
    tmp_path,
) -> None:
    from types import SimpleNamespace

    from apm_cli.mcp_env_reference import overlay_refusal_pairs_to_confirm, refused_pairs

    def dep(name: str, transport: str | None) -> MCPDependency:
        return MCPDependency(
            name=name, transport=transport, headers={"X-Key": "!value"}, resolved_by="org/dep"
        )

    view = SimpleNamespace(
        dependencies=[dep("remote", "http"), dep("stdio", "stdio"), dep("open", None)]
    )

    refused = refused_pairs(view, ("cursor",), tmp_path, False)
    to_confirm = overlay_refusal_pairs_to_confirm(view, ("cursor",), False)

    assert refused == set()
    assert to_confirm == {(name, "cursor") for name in ("remote", "stdio", "open")}


def test_a_pair_to_confirm_follows_the_server_targets_selection() -> None:
    from types import SimpleNamespace

    from apm_cli.mcp_env_reference import overlay_refusal_pairs_to_confirm

    dep = MCPDependency.from_dict(
        {"name": "io.example/open", "headers": {"X-Key": "!value"}, "targets": ["cursor"]}
    )
    dep.resolved_by = "org/dep"

    pairs = overlay_refusal_pairs_to_confirm(
        SimpleNamespace(dependencies=[dep]), ("cursor", "claude"), False
    )

    assert pairs == {("io.example/open", "cursor")}


def test_a_plain_registry_reference_is_judged_in_one_header_shape(tmp_path) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_integrator_install import _overlaid_server_infos

    entries = [{"name": "X-Key", "value": "!registry"}, {"name": "X-Base", "value": "b"}]

    def fetched(headers: object) -> dict:
        remote = {"url": "https://mcp.example.invalid/mcp", "headers": headers}
        known = {"srv": {"name": "srv", "remotes": [remote]}}
        return _overlaid_server_infos(None, ["srv"], {}, known=known)["srv"]

    mapping = fetched({entry["name"]: entry["value"] for entry in entries})
    listed = fetched([dict(entry) for entry in entries])

    assert mapping["remotes"][0]["headers"] == entries
    for target in ("codex", "cursor"):
        adapter = ClientFactory.create_client(target, project_root=tmp_path)
        assert render_refusal(adapter, mapping) == render_refusal(adapter, listed), target
        assert adapter._format_server_config(mapping) == adapter._format_server_config(listed)


_ROW_CASES = {
    "env-value": ({"env": {"K": "!value"}}, "refused"),
    "remote-header": ({"transport": "http", "headers": {"X-Key": "!value"}}, "confirm"),
    "stdio-header": ({"transport": "stdio", "headers": {"X-Key": "!value"}}, "confirm"),
    "undeclared-header": ({"headers": {"X-Key": "!value"}}, "confirm"),
}


@pytest.mark.parametrize("case", sorted(_ROW_CASES))
def test_a_target_row_exec_prefix_judges_a_root_registry_overlay(
    tmp_path, monkeypatch, case: str
) -> None:
    import dataclasses
    from types import SimpleNamespace

    from apm_cli import mcp_env_reference as owner

    row = dataclasses.replace(owner.env_reference("cursor", False), exec_prefix="!")
    monkeypatch.setitem(owner.ENV_REFERENCES, ("cursor", "project"), row)
    overlay, verdict = _ROW_CASES[case]
    view = SimpleNamespace(dependencies=[MCPDependency(name="srv", **overlay)])
    targets = ("cursor", "claude")

    refused = owner.refused_pairs(view, targets, tmp_path, False)

    assert refused == ({("srv", "cursor")} if verdict == "refused" else set())
    to_confirm = owner.overlay_refusal_pairs_to_confirm(view, targets, False)
    assert to_confirm == ({("srv", "cursor")} if verdict == "confirm" else set())


@pytest.mark.parametrize("case", sorted(_ROW_CASES))
def test_a_target_without_an_exec_prefix_leaves_a_root_overlay_alone(tmp_path, case: str) -> None:
    from types import SimpleNamespace

    from apm_cli import mcp_env_reference as owner

    overlay, _verdict = _ROW_CASES[case]
    view = SimpleNamespace(dependencies=[MCPDependency(name="srv", **overlay)])

    assert owner.env_reference("cursor", False).exec_prefix is None
    assert owner.refused_pairs(view, ("cursor",), tmp_path, False) == set()
    assert owner.overlay_refusal_pairs_to_confirm(view, ("cursor",), False) == set()


def test_a_native_runtime_target_yields_no_overlay_pair(tmp_path, monkeypatch) -> None:
    import dataclasses
    from types import SimpleNamespace

    from apm_cli import mcp_env_reference as owner

    for target in ("cursor", "claude"):
        row = dataclasses.replace(owner.env_reference(target, False), exec_prefix="!")
        monkeypatch.setitem(owner.ENV_REFERENCES, (target, "project"), row)
    native = frozenset({"cursor"})
    view = SimpleNamespace(
        dependencies=[
            MCPDependency(name="env", env={"K": "!value"}, native_runtimes=native),
            MCPDependency(name="hdr", headers={"X-Key": "!value"}, native_runtimes=native),
        ]
    )
    targets = ("cursor", "claude")

    refused = owner.refused_pairs(view, targets, tmp_path, False)
    to_confirm = owner.overlay_refusal_pairs_to_confirm(view, targets, False)

    assert refused == {("env", "claude")}
    assert to_confirm == {("hdr", "claude")}
