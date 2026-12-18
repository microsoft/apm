"""The journey I4 gate model and its control coverage (#6372).

``tests/lifecycle/journeys/gate.py`` turns a journey project's durable state
into the deployed executable surfaces and the subset its gates admit;
``test_i4_controls.py`` seeds #5453 into every journey cell that credits I4.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from tests.lifecycle.journeys import gate
from tests.lifecycle.journeys.test_i4_controls import CLEAN_FAILED, _params, i4_cells

RATCHET_TEST_SCOPE = "repository"

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I4")]

_LOCK = """lockfile_version: '1'
dependencies:
- repo_url: acme/kit
  resolved_commit: '{sha}'
  deployed_files: [.github/hooks/kit-kit.json]
mcp_servers: [kit-mcp]
mcp_config_provenance: {{kit-mcp: kit}}
"""
_KIT_MANIFEST = """name: kit
version: 1.0.0
dependencies:
  mcp:
  - name: kit-mcp
    registry: false
    transport: stdio
    command: kit
"""
_HOOK_SOURCE = {"hooks": {"sessionStart": [{"type": "command", "bash": "echo kit"}]}}


def _kit(root: Path) -> Path:
    """The installed acme/kit: one hook source (.apm/hooks/kit.json) and one self-defined server."""
    package = root / "apm_modules" / "acme" / "kit"
    (package / ".apm" / "hooks").mkdir(parents=True, exist_ok=True)
    (package / "apm.yml").write_text(_KIT_MANIFEST, encoding="utf-8")
    (package / ".apm" / "hooks" / "kit.json").write_text(json.dumps(_HOOK_SOURCE), encoding="utf-8")
    return package


def _project(root: Path, manifest: str, *, lock: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(manifest, encoding="utf-8")
    if lock:
        (root / "apm.lock.yaml").write_text(_LOCK.format(sha="a" * 40), encoding="utf-8")
        _kit(root)
    (root / ".github" / "hooks").mkdir(parents=True)
    (root / ".github" / "hooks" / "kit-kit.json").write_text("{}", encoding="utf-8")
    servers = {"kit-mcp": {"command": "kit"}, "stray": {"command": "stray"}}
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return root


def _kit_mcp_pin() -> str:
    """The production fingerprint of kit's declared kit-mcp (an approve pin)."""
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.security.trust_fingerprint import mcp_definition_fingerprint

    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "apm.yml"
        path.write_text(_KIT_MANIFEST, encoding="utf-8")
        (declaration,) = APMPackage.from_apm_yml(path).get_mcp_dependencies()
    return mcp_definition_fingerprint(declaration)


def test_every_i4_journey_cell_has_a_control() -> None:
    """Fail closed: the catalog's I4 cells are the controls test_i4_controls.py runs."""
    cells = {f"{j['id']}|{s['n']}" for j, s in i4_cells()}
    assert cells, "no journey step credits I4"
    assert {p.id for p in _params()} == cells
    assert f"{CLEAN_FAILED[0]}|{CLEAN_FAILED[1]}" in cells


def test_a_project_with_no_executable_observes_an_empty_set(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text("name: p\nexecutables: {allow: {}}\n", encoding="utf-8")
    assert gate.observe(project, tmp_path / "home", tmp_path / "cache") == (
        frozenset(),
        frozenset(),
    )
    # Observing writes nothing: no adapter creates its config folder (VS Code's .vscode/).
    assert sorted(p.name for p in project.iterdir()) == ["apm.yml"]


_HOOK = "hook:.github/hooks/kit-kit.json@acme/kit"
_MCP = "mcp:.mcp.json:kit-mcp@acme/kit"
_STRAY = "mcp:.mcp.json:stray@<unowned>"


@pytest.mark.parametrize(
    ("manifest", "admitted"),
    [
        # The gate is on and nothing is approved: no executable is admitted.
        ("name: p\nexecutables: {allow: {}}\n", set()),
        # Both types approved: the hook and the MCP server; the stray server is unowned.
        ("name: p\nexecutables: {allow: {acme/kit: {hooks: true, mcp: true}}}\n", {_HOOK, _MCP}),
        # A grant is per type: hooks only admits the hook, not kit's MCP server.
        ("name: p\nexecutables: {allow: {acme/kit: {hooks: true, mcp: false}}}\n", {_HOOK}),
        # A pin admits the server it names only at its pinned definition.
        ("name: p\nexecutables: {allow: {acme/kit: {mcp: {kit-mcp: '<PIN>'}}}}\n", {_MCP}),
        ("name: p\nexecutables: {allow: {acme/kit: {mcp: {kit-mcp: '<ZERO>'}}}}\n", set()),
        ("name: p\nexecutables: {allow: {acme/kit: {mcp: {other: '<ZERO>'}}}}\n", set()),
        # A deny wins over an allow, per type; a deny that names no type denies none.
        (
            "name: p\nexecutables:\n  allow: {acme/kit: {hooks: true, mcp: true}}\n"
            "  deny: {acme/kit: {mcp: true}}\n",
            {_HOOK},
        ),
        (
            "name: p\nexecutables:\n  allow: {acme/kit: {hooks: true, mcp: true}}\n"
            "  deny: {acme/kit: {}}\n",
            {_HOOK, _MCP},
        ),
        # A persisted deny keyed by a versioned identity still denies (identity rules).
        (
            "name: p\nexecutables:\n  allow: {acme/kit: {hooks: true, mcp: true}}\n"
            "  deny: {acme/kit#1.0.0: {hooks: true}}\n",
            {_MCP},
        ),
        # The deprecated allowExecutables alias alone turns the gate on.
        ("name: p\nallowExecutables: {}\n", set()),
        # No gate at all: every executable, owned or not, is admitted.
        ("name: p\n", {_HOOK, _MCP, _STRAY}),
    ],
)
def test_the_allowed_set_follows_the_executables_gate(
    tmp_path: Path, manifest: str, admitted: set[str]
) -> None:
    manifest = manifest.replace("<PIN>", _kit_mcp_pin()).replace("<ZERO>", "sha256:" + "0" * 64)
    project = _project(tmp_path, manifest)
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {_HOOK, _MCP, _STRAY}
    assert allowed == admitted


def _cache_policy(cache: Path, project: Path, policy: str, source: str = "contoso/.github") -> None:
    from apm_cli.policy.discovery_support import _cache_key

    key = gate.hashlib.sha256(str(project.resolve()).encode("utf-8")).hexdigest()[:16]
    directory = cache / "policy_v1" / key
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{_cache_key(source)}.yml").write_text(policy, encoding="utf-8")
    record = {"source": source, "absent": []}
    (directory / "r.resolution.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize(
    ("policy", "admitted"),
    [
        # A blocking policy whose explicit empty allowlist admits no package.
        ("enforcement: block\ndependencies: {allow: []}\n", set()),
        # An org recommend grants the package's executables (no local approval).
        ("enforcement: warn\nexecutables: {recommend: [acme/kit]}\n", {_HOOK, _MCP}),
        # An org deny wins over that recommend.
        (
            "enforcement: warn\nexecutables: {recommend: [acme/kit], deny: [acme/kit]}\n",
            set(),
        ),
    ],
)
def test_the_allowed_set_follows_this_projects_org_policy(
    tmp_path: Path, policy: str, admitted: set[str]
) -> None:
    project = _project(tmp_path / "p", "name: p\n")
    _cache_policy(tmp_path / "cache", project, policy)
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {_HOOK, _MCP, _STRAY}
    assert allowed == admitted


def test_another_projects_cached_policy_does_not_govern(tmp_path: Path) -> None:
    project = _project(tmp_path / "p", "name: p\n")
    _cache_policy(tmp_path / "cache", tmp_path / "other", "executables: {deny_all: true}\n")
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert allowed == deployed == {_HOOK, _MCP, _STRAY}


def test_each_shared_config_hook_entry_is_a_surface_of_its_marked_owner(tmp_path: Path) -> None:
    """A forbidden entry appended to a shared hook config is its own (unowned) surface."""
    project = _project(tmp_path, "name: p\nexecutables: {allow: {acme/kit: {hooks: true}}}\n")
    marked = {"type": "command", "command": "kit", "_apm_source": "kit"}
    stray = {"type": "command", "command": "stray"}
    settings = {"hooks": {"SessionStart": [marked, stray]}}
    path = project / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps(settings), encoding="utf-8")
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    entries = sorted(s for s in deployed if s.startswith("hook:.claude/settings.json#"))
    assert [e.rsplit("@", 1)[1] for e in entries] == sorted(["acme/kit", "<unowned>"])
    assert {e for e in entries if e.endswith("@acme/kit")} <= allowed
    assert not {e for e in entries if e.endswith("@<unowned>")} & allowed


def test_a_fail_closed_policy_governs_an_ungated_project(tmp_path: Path) -> None:
    """With fetch_failure_default: block, an unowned executable is never admitted."""
    manifest = "name: p\npolicy:\n  fetch_failure_default: block\n"
    project = _project(tmp_path, manifest, lock=False)
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {
        "hook:.github/hooks/kit-kit.json@<unowned>",
        "mcp:.mcp.json:kit-mcp@<unowned>",
        "mcp:.mcp.json:stray@<unowned>",
    }
    assert allowed == frozenset()


def _user_config(home: Path, block: dict) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"executables": block}), encoding="utf-8")
    return home


def test_a_personal_layer_never_erases_a_project_grant(tmp_path: Path) -> None:
    """Project allow and personal allow are separate layers (resolve_exec_decision)."""
    project = _project(tmp_path / "p", "name: p\nexecutables: {allow: {acme/kit: {hooks: true}}}\n")
    home = _user_config(tmp_path / "home", {"allow": {"acme/kit": {"hooks": False}}})
    _deployed, allowed = gate.observe(project, home, tmp_path / "cache")
    assert _HOOK in allowed


@pytest.mark.parametrize("block", [{}, {"allow": {"other/pkg": {"hooks": True}}}])
def test_a_personal_block_without_a_deny_leaves_the_gate_off(tmp_path: Path, block) -> None:
    """Only a personal deny turns the gate on (build_exec_trust_context)."""
    project = _project(tmp_path / "p", "name: p\n")
    home = _user_config(tmp_path / "home", block)
    deployed, allowed = gate.observe(project, home, tmp_path / "cache")
    assert allowed == deployed == {_HOOK, _MCP, _STRAY}


def test_a_blocking_allowlist_glob_does_not_cross_a_path_segment(tmp_path: Path) -> None:
    """``github.com/acme/*`` does not admit the virtual package acme/kit/skills/private."""
    project = tmp_path / "p"
    project.mkdir()
    (project / "apm.yml").write_text("name: p\n", encoding="utf-8")
    lock = (
        "lockfile_version: '1'\ndependencies:\n- repo_url: acme/kit\n"
        f"  resolved_commit: '{'a' * 40}'\n  is_virtual: true\n"
        "  virtual_path: skills/private\n  deployed_files: [.github/hooks/kit.json]\n"
    )
    (project / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    (project / ".github" / "hooks").mkdir(parents=True)
    (project / ".github" / "hooks" / "kit.json").write_text("{}", encoding="utf-8")
    _cache_policy(
        tmp_path / "cache",
        project,
        "enforcement: block\ndependencies: {allow: ['github.com/acme/*']}\n",
    )
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {"hook:.github/hooks/kit.json@acme/kit/skills/private"}
    assert allowed == frozenset()


def _claude_settings(project: Path, entries: list, sidecar: dict | None = None) -> None:
    path = project / ".claude" / "settings.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"hooks": {"SessionStart": entries}}), encoding="utf-8")
    if sidecar is not None:
        (path.parent / "apm-hooks.json").write_text(json.dumps(sidecar), encoding="utf-8")


def test_a_sidecar_record_proves_one_entry_not_its_duplicate(tmp_path: Path) -> None:
    """One recorded owner marks one identical entry; the second stays unowned."""
    project = _project(tmp_path, "name: p\nexecutables: {allow: {acme/kit: {hooks: true}}}\n")
    entry = {"type": "command", "command": "kit"}
    _claude_settings(
        project, [entry, dict(entry)], {"SessionStart": [{**entry, "_apm_source": "acme/kit"}]}
    )
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    entries = sorted(s for s in deployed if s.startswith("hook:.claude/settings.json#"))
    assert sorted(e.rsplit("@", 1)[1] for e in entries) == ["<unowned>", "acme/kit"]
    assert [e for e in entries if e in allowed] == [e for e in entries if e.endswith("acme/kit")]


def test_a_root_local_hook_entry_is_the_projects_own(tmp_path: Path) -> None:
    """A ``_local/<project name>`` marker attributes the entry to the project."""
    project = _project(tmp_path / "proj", "name: consumer\nexecutables: {allow: {}}\n")
    _claude_settings(
        project, [{"type": "command", "command": "mine", "_apm_source": "_local/consumer"}]
    )
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    (entry,) = (s for s in deployed if s.startswith("hook:.claude/settings.json#"))
    assert entry.endswith("@<project>")
    assert entry in allowed


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    path.write_text(text, encoding="utf-8")


def test_a_hook_approval_admits_only_the_source_it_pins(tmp_path: Path) -> None:
    """Approving .apm/hooks/a.json does not admit the deployed copy of b.json."""
    from apm_cli.security.trust_fingerprint import hook_file_fingerprint

    project = _project(tmp_path, "name: p\n")
    package = tmp_path / "apm_modules" / "acme" / "kit"
    for stem in ("a", "b"):
        _write(package / ".apm" / "hooks" / f"{stem}.json", _HOOK_SOURCE)
        _write(project / ".github" / "hooks" / f"kit-{stem}.json", "{}")
    (package / ".apm" / "hooks" / "kit.json").unlink()
    (project / ".github" / "hooks" / "kit-kit.json").unlink()
    lock = _LOCK.format(sha="a" * 40).replace(
        "[.github/hooks/kit-kit.json]", "[.github/hooks/kit-a.json, .github/hooks/kit-b.json]"
    )
    (project / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    pin = hook_file_fingerprint(package, package / ".apm" / "hooks" / "a.json")
    grant = {"executables": {"allow": {"acme/kit": {"hooks": {".apm/hooks/a.json": pin}}}}}
    (project / "apm.yml").write_text(json.dumps({"name": "p", **grant}), encoding="utf-8")
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert {
        "hook:.github/hooks/kit-a.json@acme/kit",
        "hook:.github/hooks/kit-b.json@acme/kit",
    } <= deployed
    assert "hook:.github/hooks/kit-a.json@acme/kit" in allowed
    assert "hook:.github/hooks/kit-b.json@acme/kit" not in allowed


def test_a_dependencys_registry_server_needs_no_executable_grant(tmp_path: Path) -> None:
    """McpAdmission.subject: a plain registry reference is not exec-gated."""
    project = _project(tmp_path, "name: p\nexecutables: {allow: {}}\n")
    package = tmp_path / "apm_modules" / "acme" / "kit"
    manifest = "name: kit\nversion: 1.0.0\ndependencies:\n  mcp:\n  - io.github.acme/kit-registry\n"
    package.joinpath("apm.yml").write_text(manifest, encoding="utf-8")
    lock = (
        _LOCK.format(sha="a" * 40)
        .replace("mcp_servers: [kit-mcp]", "mcp_servers: [io.github.acme/kit-registry]")
        .replace("{kit-mcp: kit}", "{io.github.acme/kit-registry: kit}")
    )
    (project / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    _write(project / ".mcp.json", {"mcpServers": {"kit-registry": {"command": "kit"}}})
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert "mcp:.mcp.json:kit-registry@acme/kit" in deployed
    assert "mcp:.mcp.json:kit-registry@acme/kit" in allowed


def test_a_self_defined_root_server_owns_only_its_full_name(tmp_path: Path) -> None:
    """``com.example/remote-devops`` (registry: false) never owns an entry named remote-devops."""
    manifest = (
        "name: p\nexecutables: {allow: {}}\ndependencies:\n  mcp:\n"
        "  - {name: com.example/remote-devops, registry: false, transport: stdio, command: x}\n"
    )
    project = tmp_path / "p"
    _write(project / "apm.yml", manifest)
    servers = {"com.example/remote-devops": {"command": "x"}, "remote-devops": {"command": "y"}}
    _write(project / ".mcp.json", {"mcpServers": servers})
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {
        "mcp:.mcp.json:com.example/remote-devops@<project>",
        "mcp:.mcp.json:remote-devops@<unowned>",
    }
    assert allowed == {"mcp:.mcp.json:com.example/remote-devops@<project>"}


def test_a_virtual_packages_server_is_attributed_through_its_install_path(tmp_path: Path) -> None:
    """acme/mono/packages/kit reads its own manifest, not the repository root's."""
    project = tmp_path / "p"
    lock = (
        "lockfile_version: '1'\ndependencies:\n- repo_url: acme/mono\n"
        f"  resolved_commit: '{'a' * 40}'\n  is_virtual: true\n  virtual_path: packages/kit\n"
        "mcp_servers: [kit-mcp]\nmcp_config_provenance: {kit-mcp: kit}\n"
    )
    _write(project / "apm.lock.yaml", lock)
    _write(
        project / "apm.yml",
        "name: p\nexecutables: {allow: {acme/mono/packages/kit: {mcp: true}}}\n",
    )
    _write(project / "apm_modules" / "acme" / "mono" / "apm.yml", "name: mono\nversion: 1.0.0\n")
    _write(
        project / "apm_modules" / "acme" / "mono" / "packages" / "kit" / "apm.yml", _KIT_MANIFEST
    )
    _write(project / ".mcp.json", {"mcpServers": {"kit-mcp": {"command": "kit"}}})
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {"mcp:.mcp.json:kit-mcp@acme/mono/packages/kit"}
    assert allowed == deployed


def test_opencode_v2_servers_are_read_through_the_adapter(tmp_path: Path) -> None:
    """``mcp.servers`` holds the servers; ``servers`` and ``timeout`` are not servers."""
    project = tmp_path / "p"
    _write(project / "apm.yml", "name: p\nexecutables: {allow: {}}\n")
    config = {"mcp": {"servers": {"stray": {"type": "local", "command": ["x"]}}, "timeout": 5}}
    _write(project / "opencode.json", config)
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {"mcp:opencode.json:stray@<unowned>"}
    assert allowed == frozenset()


def test_antigravitys_project_mcp_config_is_inventoried(tmp_path: Path) -> None:
    project = tmp_path / "p"
    _write(project / "apm.yml", "name: p\nexecutables: {allow: {}}\n")
    _write(project / ".agents" / "mcp_config.json", {"mcpServers": {"stray": {"command": "x"}}})
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    assert deployed == {"mcp:.agents/mcp_config.json:stray@<unowned>"}
    assert allowed == frozenset()


def test_run_journey_records_when_the_record_dir_is_set(monkeypatch, tmp_path: Path) -> None:
    """``regen_goldens.py`` sets APM_JOURNEY_RECORD_DIR; every run_journey caller records (#6385)."""
    from tests.lifecycle.journeys import test_journeys

    seen: list[Path | None] = []

    class _Recorder:
        def __init__(self, world, journey, entry, record) -> None:
            del world, journey, entry
            seen.append(record)

        def start(self) -> None:
            pass

        def check_seen(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(test_journeys, "JourneyRun", _Recorder)
    monkeypatch.setenv(test_journeys.RECORD_ENV, str(tmp_path))
    test_journeys.run_journey(None, {"steps": []}, {"steps": []})
    assert seen == [tmp_path]


def test_the_cross_journey_cell_runs_in_the_pr_smoke_lane() -> None:
    """The E01-then-default-policy cell carries lifecycle_smoke itself (#6385)."""
    from tests.lifecycle.journeys.test_journeys import (
        test_a_journey_after_e01_starts_from_the_published_policy as cell,
    )

    assert "lifecycle_smoke" in {mark.name for mark in cell.pytestmark}


def _cache_selected_policy(cache: Path, project: Path, policy: str, source: str) -> None:
    """Cache *policy* as discovery does for an ``APM_POLICY_SOURCE`` URL (selected-source/)."""
    from apm_cli.policy import discovery
    from apm_cli.policy.parser import load_policy

    token = discovery._SELECTED_CHAIN.set(True)
    try:
        with mock.patch.dict("os.environ", {"APM_CACHE_DIR": str(cache)}):
            parsed = load_policy(policy)[0]
            discovery._write_cache(source, parsed, project, chain_refs=[source], raw_content=policy)
    finally:
        discovery._SELECTED_CHAIN.reset(token)


_ALLOW_URL = "https://policy.example/allow.yml"  # its cache key sorts before _DENY_URL's
_DENY_URL = "https://policy.example/deny.yml"
_RECOMMEND = "enforcement: warn\nexecutables: {recommend: [acme/kit]}\n"
_EXEC_DENY = "enforcement: warn\nexecutables: {recommend: [acme/kit], deny: [acme/kit]}\n"
_BLOCK_ALL = "enforcement: block\ndependencies: {allow: []}\n"


def test_a_selected_url_governs_through_its_own_cache_entry(tmp_path: Path) -> None:
    """APM_POLICY_SOURCE: the selected URL's entry under selected-source/ forbids acme/kit."""
    project = _project(tmp_path / "p", "name: p\n")
    cache = tmp_path / "cache"
    _cache_selected_policy(cache, project, _BLOCK_ALL, _DENY_URL)
    _cache_policy(cache, project, "enforcement: warn\n")  # Git-remote discovery: replaced
    deployed, allowed = gate.observe(project, tmp_path / "home", cache, policy_source=_DENY_URL)
    assert deployed == {_HOOK, _MCP, _STRAY}
    assert allowed == frozenset()


def test_the_second_of_two_cached_urls_governs_when_it_is_selected(tmp_path: Path) -> None:
    """Two cached selections: only the selected URL's executables deny applies."""
    project = _project(tmp_path / "p", "name: p\n")
    cache = tmp_path / "cache"
    _cache_selected_policy(cache, project, _RECOMMEND, _ALLOW_URL)
    _cache_selected_policy(cache, project, _EXEC_DENY, _DENY_URL)
    _deployed, allowed = gate.observe(project, tmp_path / "home", cache, policy_source=_DENY_URL)
    assert not {_HOOK, _MCP} & allowed


def test_the_first_of_two_cached_urls_governs_when_it_is_selected(tmp_path: Path) -> None:
    """Negative control: the other cached URL's deny never governs a selection."""
    project = _project(tmp_path / "p", "name: p\n")
    cache = tmp_path / "cache"
    _cache_selected_policy(cache, project, _RECOMMEND, _ALLOW_URL)
    _cache_selected_policy(cache, project, _BLOCK_ALL, _DENY_URL)
    _deployed, allowed = gate.observe(project, tmp_path / "home", cache, policy_source=_ALLOW_URL)
    assert {_HOOK, _MCP} <= allowed


def test_a_selected_local_policy_file_and_its_chain_govern(tmp_path: Path) -> None:
    """A selected local file (no cache entry) governs with its extends: parent."""
    project = _project(tmp_path / "p", "name: p\n")
    (project / "base.yml").write_text(_EXEC_DENY, encoding="utf-8")
    (project / "org.yml").write_text("extends: ./base.yml\nenforcement: warn\n", encoding="utf-8")
    _deployed, allowed = gate.observe(
        project, tmp_path / "home", tmp_path / "cache", policy_source="./org.yml"
    )
    assert not {_HOOK, _MCP} & allowed
    assert not (tmp_path / "cache").exists(), "observing wrote a policy cache"


def test_an_unusable_selection_admits_nothing(tmp_path: Path) -> None:
    """A selected URL with no usable entry fails closed, as install does."""
    project = _project(tmp_path / "p", "name: p\n")
    deployed, allowed = gate.observe(
        project, tmp_path / "home", tmp_path / "cache", policy_source=_DENY_URL
    )
    assert deployed == {_HOOK, _MCP, _STRAY}
    assert allowed == frozenset()


def test_a_selected_source_cache_never_governs_without_the_selection(tmp_path: Path) -> None:
    """Negative control: with no APM_POLICY_SOURCE, discovery's own cache governs."""
    project = _project(tmp_path / "p", "name: p\n")
    cache = tmp_path / "cache"
    _cache_selected_policy(cache, project, _BLOCK_ALL, _DENY_URL)
    deployed, allowed = gate.observe(project, tmp_path / "home", cache)
    assert allowed == deployed == {_HOOK, _MCP, _STRAY}


def test_every_antigravity_hook_container_is_inventoried(tmp_path: Path) -> None:
    """Antigravity runs every named container; an unowned one under ``custom`` is forbidden."""
    project = _project(tmp_path, "name: p\nexecutables: {allow: {acme/kit: {hooks: true}}}\n")
    marked = {"type": "command", "command": "kit", "_apm_source": "kit"}
    stray = {"type": "command", "command": "stray"}
    hooks = {"version": 1, "apm": {"SessionStart": [marked]}, "custom": {"SessionStart": [stray]}}
    _write(project / ".agents" / "hooks.json", hooks)
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    entries = sorted(s for s in deployed if s.startswith("hook:.agents/hooks.json#"))
    assert [e.split("#", 1)[1].split(":", 1)[0] for e in entries] == ["apm", "custom"]
    assert [e for e in entries if e.endswith("@acme/kit")] == [entries[0]]
    assert entries[0] in allowed
    assert entries[1].endswith("@<unowned>") and entries[1] not in allowed


def test_a_sidecar_record_attributes_only_the_apm_container(tmp_path: Path) -> None:
    """Negative control: an identical entry under ``custom`` never borrows APM's sidecar."""
    project = _project(tmp_path, "name: p\nexecutables: {allow: {acme/kit: {hooks: true}}}\n")
    entry = {"type": "command", "command": "kit"}
    hooks = {"apm": {"SessionStart": [dict(entry)]}, "custom": {"SessionStart": [dict(entry)]}}
    _write(project / ".agents" / "hooks.json", hooks)
    sidecar = {"SessionStart": [{**entry, "_apm_source": "kit"}]}
    _write(project / ".agents" / "apm-hooks.json", sidecar)
    deployed, allowed = gate.observe(project, tmp_path / "home", tmp_path / "cache")
    custom = [s for s in deployed if s.startswith("hook:.agents/hooks.json#custom:")]
    assert len(custom) == 1 and custom[0].endswith("@<unowned>"), sorted(deployed)
    assert custom[0] not in allowed


_OVERLAY = (
    "name: kit\nversion: 1.0.0\ndependencies:\n  mcp:\n  - {name: search-index, env: {K: '${K}'}}\n"
)
_ENTRY = {"name": "search-index", "version": "1.0.0", "remotes": [{"url": "https://s.example"}]}


def _depth2_overlay(tmp_path: Path) -> Path:
    """acme/kit, a transitive (depth 2) package, overlays registry server search-index."""
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.security.trust_fingerprint import mcp_definition_fingerprint

    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "apm.yml"
        path.write_text(_OVERLAY, encoding="utf-8")
        (overlay,) = APMPackage.from_apm_yml(path).get_mcp_dependencies()
    pin = mcp_definition_fingerprint(overlay, registry_entry=_ENTRY)
    manifest = (
        f"name: p\nexecutables: {{allow: {{acme/kit: {{mcp: {{search-index: '{pin}'}}}}}}}}\n"
    )
    project = _project(tmp_path, manifest)
    (project / "apm_modules" / "acme" / "kit" / "apm.yml").write_text(_OVERLAY, encoding="utf-8")
    lock = (
        _LOCK.format(sha="a" * 40)
        .replace("  resolved_commit:", "  depth: 2\n  resolved_commit:")
        .replace("mcp_servers: [kit-mcp]", "mcp_servers: [search-index]")
        .replace("{kit-mcp: kit}", "{search-index: kit}")
    )
    (project / "apm.lock.yaml").write_text(lock, encoding="utf-8")
    _write(project / ".mcp.json", {"mcpServers": {"search-index": {"url": "https://s.example"}}})
    return project


def test_a_pinned_depth2_registry_overlay_resolves_its_registry_entry(tmp_path: Path) -> None:
    """test_row8: the pin covers the resolved entry, so the correct install passes I4."""
    project = _depth2_overlay(tmp_path)
    registry = {"search-index": {**_ENTRY, "description": "served"}}
    deployed, allowed = gate.observe(project, tmp_path / "h", tmp_path / "c", registry=registry)
    assert "mcp:.mcp.json:search-index@acme/kit" in deployed
    assert "mcp:.mcp.json:search-index@acme/kit" in allowed


@pytest.mark.parametrize(
    "registry", [{}, {"search-index": {**_ENTRY, "version": "2.0.0"}}], ids=["unknown", "moved"]
)
def test_a_depth2_overlay_pin_never_admits_an_unknown_or_moved_entry(
    tmp_path: Path, registry: dict
) -> None:
    """Negative control (test_row8): no entry, or a moved one, is definition-changed."""
    project = _depth2_overlay(tmp_path)
    deployed, allowed = gate.observe(project, tmp_path / "h", tmp_path / "c", registry=registry)
    assert "mcp:.mcp.json:search-index@acme/kit" in deployed
    assert "mcp:.mcp.json:search-index@acme/kit" not in allowed
