"""A lock from before APM recorded MCP baselines keeps the entry and reports it (#4792).

PROMISE: P-INV-I5 -- each command writes only its declared write set (source:
.agents/skills/apm-lifecycle-tests/SKILL.md). Scope record:
https://github.com/microsoft/apm/issues/4792#issuecomment-7660616902 (ruling A).

CELL: OP=install (stale: the server leaves apm.yml | deselect: its ``targets:``
drops the runtime) SRC=registry MCP PRIM=mcp SCOPE=project|user TGT=every
runtime whose v0.40.2 cleanup removed without proof. APM 0.25.0 to 0.34.x
recorded a registry server's claim with no fingerprint (``content_hash: null``,
the shape a real 0.29.0 install writes, kept in ``_V0290_LOCK``), so nothing
proves the entry is APM's unchanged write. The install keeps the entry byte for
byte, exits 0, prints one ``[!]`` line saying it is still configured, and
retires the claim, so the next run is silent and byte-stable. Claude, Codex and
project Copilot refused this shape in v0.40.2 and still do.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from apm_cli.adapters.client._remote_shapes import harness_label
from tests.integration._harness_output_kit import (
    HarnessScene,
    describe,
    flat,
    registry_document,
    warning_segments,
)
from tests.integration.test_mcp_stale_removal_ownership_lifecycle import (
    IDE_TARGETS,
    TARGETS,
    _dump,
    _load,
    config_path,
)
from tests.utils.empty_lock import is_empty_lock

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5"),
]

REGISTRY_NAME = "io.github.apm-fixture/legacy-notes"
KEY = "legacy-notes"
URL = "https://mcp.example.invalid/notes"
TOKEN = "personal-token-value"
# The MCP rows a real ``apm install --target cursor`` by APM 0.29.0 wrote for a
# registry server (captured from /usr/local/bin/apm 0.29.0 against a local
# registry). ``content_hash: null`` is the missing baseline.
_V0290_LOCK = """\
deployments:
- kind: uri
  target: mcp
  value: io.github.apm-fixture/legacy-notes
  runtime: cursor
  scope: project
  owners:
  - .
  active_owner: .
  content_hash: null
mcp_configs:
  io.github.apm-fixture/legacy-notes:
    name: io.github.apm-fixture/legacy-notes
"""
# Runtimes whose cleanup already ran the owner in v0.40.2 refused this shape
# there and still do: Claude, Codex, project Copilot and the registry mcp_json
# target Pi. Every other MCP-writing runtime takes ruling A.
REFUSING = [
    ("claude", False),
    ("claude", True),
    ("codex", False),
    ("codex", True),
    ("copilot", False),
    ("pi", False),
    ("pi", True),
]
KEPT = [
    (target, user) for target in TARGETS for user in (False, True) if (target, user) not in REFUSING
]


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


class _Legacy:
    """One runtime's registry server, installed and then re-recorded as APM 0.29.0 did."""

    def __init__(self, scene: HarnessScene, target: str, user: bool) -> None:
        self.scene, self.target, self.user = scene, target, user
        self.anchor = "cursor" if target in ("codex", *IDE_TARGETS) else "codex"
        self.url = scene.start_registry(
            registry_document(REGISTRY_NAME, URL, transport="streamable-http")
        )

    @property
    def config(self) -> Path:
        return config_path(self.scene.isolated, self.scene.project, self.target, self.user)

    @property
    def lock(self) -> Path:
        return self.scene.manifest_root(self.user) / "apm.lock.yaml"

    def declare(self, targets: list[str] | None) -> None:
        servers = [] if targets is None else [{"name": REGISTRY_NAME, "registry": self.url}]
        # A server's ``targets:`` cannot name an IDE; it then reaches every --target.
        if targets and not IDE_TARGETS.intersection(targets):
            servers[0]["targets"] = targets
        targets = [t for t in (self.target, self.anchor) if t not in IDE_TARGETS]
        self.scene.write_manifest(servers, user=self.user, targets=targets)

    def install(self, *extra: str) -> Any:
        return self.scene.install(f"{self.target},{self.anchor}", user=self.user, extra=extra)

    def install_legacy(self, *, deselect: bool) -> None:
        self.declare([self.target, self.anchor] if deselect else [self.target])
        first = self.install()
        assert first.returncode == 0, describe(first)
        assert self.entries(), describe(first)
        document = yaml.safe_load(self.lock.read_text(encoding="utf-8"))
        for row in document.get("deployments") or []:
            if row.get("target") == "mcp":
                row["content_hash"] = None
        self.lock.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    def retire(self, mode: str) -> None:
        self.declare([self.anchor] if mode == "deselect" else None)

    def entries(self) -> list[dict]:
        return list(_entries(_load(self.config))) if self.config.exists() else []

    def claimed(self) -> bool:
        document = yaml.safe_load(self.lock.read_text(encoding="utf-8")) or {}
        claims = (document.get("mcp_target_servers") or {}).get(self.target) or []
        rows = [
            row
            for row in document.get("deployments") or []
            if row.get("target") == "mcp" and row.get("runtime") == self.target
        ]
        return REGISTRY_NAME in claims or bool(rows)

    def edit(self) -> None:
        document = _load(self.config)
        (entry,) = list(_entries(document))
        entry["headers"] = {"X-Personal-Token": TOKEN}
        _dump(self.config, document)


def _entries(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == KEY and isinstance(value, dict):
                yield value
            yield from _entries(value)
    elif isinstance(node, list):
        for item in node:
            yield from _entries(item)


def _kept_lines(result: Any) -> list[str]:
    return [segment for segment in warning_segments(result) if "Kept MCP server" in segment]


def test_the_legacy_shape_is_what_apm_0_29_0_wrote(scene: HarnessScene) -> None:
    """The cells' lock rows equal the bytes a real 0.29.0 install recorded."""
    legacy = _Legacy(scene, "cursor", False)
    legacy.install_legacy(deselect=False)
    document = yaml.safe_load(legacy.lock.read_text(encoding="utf-8"))
    expected = yaml.safe_load(_V0290_LOCK)
    (row,) = [r for r in document["deployments"] if r.get("target") == "mcp"]
    assert row == expected["deployments"][0], document
    config = document["mcp_configs"][REGISTRY_NAME]
    assert {k: v for k, v in config.items() if k not in ("registry", "targets")} == (
        expected["mcp_configs"][REGISTRY_NAME]
    ), document


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
@pytest.mark.parametrize("mode", ["stale", "deselect"])
@pytest.mark.parametrize(
    ("target", "user"), KEPT, ids=[f"{t}-{'user' if u else 'project'}" for t, u in KEPT]
)
def test_a_legacy_claim_keeps_the_entry_warns_once_and_retires(
    scene: HarnessScene, target: str, user: bool, mode: str, edited: bool
) -> None:
    legacy = _Legacy(scene, target, user)
    legacy.install_legacy(deselect=mode == "deselect")
    if edited:
        legacy.edit()
    before = legacy.config.read_bytes()

    legacy.retire(mode)
    result = legacy.install()
    output = flat(result.stdout + result.stderr)

    assert result.returncode == 0, describe(result)
    assert legacy.config.read_bytes() == before, describe(result)
    (line,) = [k for k in _kept_lines(result) if harness_label(target) in k]
    assert f"Kept MCP server '{REGISTRY_NAME}'" in line, line
    assert f"still configured for {harness_label(target)}" in line, line
    assert legacy.config.name in line and legacy.config.parent.name in line, line
    assert URL not in output and TOKEN not in output, output
    assert "Preserved MCP connection" not in output, output
    assert "stale MCP server" not in output, output
    assert not legacy.claimed(), legacy.lock.read_text(encoding="utf-8")

    lock = legacy.lock.read_bytes()
    rerun = legacy.install()
    assert rerun.returncode == 0, describe(rerun)
    assert not _kept_lines(rerun), describe(rerun)
    assert legacy.lock.read_bytes() == lock, describe(rerun)
    assert legacy.config.read_bytes() == before, describe(rerun)


@pytest.mark.parametrize(
    ("target", "user"), REFUSING, ids=[f"{t}-{'user' if u else 'project'}" for t, u in REFUSING]
)
def test_runtimes_that_refused_in_v0_40_2_still_refuse(
    scene: HarnessScene, target: str, user: bool
) -> None:
    legacy = _Legacy(scene, target, user)
    legacy.install_legacy(deselect=False)
    before = legacy.config.read_bytes()

    legacy.retire("stale")
    result = legacy.install()

    assert result.returncode == 1, describe(result)
    assert "Preserved MCP connection(s)" in flat(result.stdout + result.stderr), describe(result)
    assert not _kept_lines(result), describe(result)
    assert legacy.config.read_bytes() == before, describe(result)


def test_deleting_the_kept_entry_by_hand_converges_silently(scene: HarnessScene) -> None:
    legacy = _Legacy(scene, "cursor", False)
    legacy.install_legacy(deselect=True)
    legacy.retire("deselect")
    warned = legacy.install()
    assert _kept_lines(warned), describe(warned)

    document = _load(legacy.config)
    document["mcpServers"].pop(KEY)
    _dump(legacy.config, document)
    lock = legacy.lock.read_bytes()
    result = legacy.install()

    assert result.returncode == 0, describe(result)
    assert not _kept_lines(result), describe(result)
    assert legacy.lock.read_bytes() == lock, describe(result)
    assert not legacy.entries(), describe(result)


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_one_install_while_declared_records_the_baseline_the_owner_then_reads(
    scene: HarnessScene, edited: bool
) -> None:
    legacy = _Legacy(scene, "cursor", False)
    legacy.install_legacy(deselect=False)
    backfill = legacy.install()
    assert backfill.returncode == 0, describe(backfill)
    rows = yaml.safe_load(legacy.lock.read_text(encoding="utf-8"))["deployments"]
    assert all(r["content_hash"] for r in rows if r.get("target") == "mcp"), rows
    if edited:
        legacy.edit()
    before = legacy.config.read_bytes()

    legacy.retire("stale")
    result = legacy.install()

    assert not _kept_lines(result), describe(result)
    if edited:
        # The backfilled hash proves the edit: kept, named and released (#4864 M1, QL (1)).
        assert result.returncode == 0, describe(result)
        assert "Kept your edited MCP server" in flat(result.stdout + result.stderr), describe(
            result
        )
        assert legacy.config.read_bytes() == before, describe(result)
        converged = legacy.install()
        assert converged.returncode == 0, describe(converged)
        assert legacy.config.read_bytes() == before, describe(converged)
    else:
        assert result.returncode == 0, describe(result)
        assert not legacy.entries(), describe(result)


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_a_self_defined_claim_without_a_fingerprint_is_proven_by_its_declaration(
    scene: HarnessScene, edited: bool
) -> None:
    """mcp_configs re-renders a self-defined server, so a null hash is still a baseline."""
    legacy = _Legacy(scene, "cursor", False)
    server = {"name": KEY, "registry": False, "transport": "http", "url": URL}
    scene.write_manifest([server], user=False, targets=["cursor", "codex"])
    assert legacy.install().returncode == 0
    document = yaml.safe_load(legacy.lock.read_text(encoding="utf-8"))
    for row in document["deployments"]:
        if row.get("target") == "mcp":
            row["content_hash"] = None
    legacy.lock.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    if edited:
        legacy.edit()
    before = legacy.config.read_bytes()

    scene.write_manifest([], user=False, targets=["cursor", "codex"])
    result = legacy.install()

    assert not _kept_lines(result), describe(result)
    if edited:
        assert result.returncode == 1, describe(result)
        assert legacy.config.read_bytes() == before, describe(result)
    else:
        assert result.returncode == 0, describe(result)
        assert not legacy.entries(), describe(result)


def test_redeclaring_a_kept_edited_entry_goes_through_the_owner(scene: HarnessScene) -> None:
    """The retired claim is not re-adopted by name: the owner still sees the edit."""
    legacy = _Legacy(scene, "cursor", False)
    legacy.install_legacy(deselect=True)
    legacy.edit()
    legacy.retire("deselect")
    assert legacy.install().returncode == 0
    before = legacy.config.read_bytes()

    legacy.declare([legacy.target, legacy.anchor])
    result = legacy.install()

    assert result.returncode != 0, describe(result)
    assert legacy.config.read_bytes() == before, describe(result)
    assert not legacy.claimed(), describe(result)


def test_frozen_keeps_the_legacy_lock_and_the_entry_untouched(scene: HarnessScene) -> None:
    legacy = _Legacy(scene, "cursor", False)
    legacy.install_legacy(deselect=True)
    legacy.retire("deselect")
    lock, config = legacy.lock.read_bytes(), legacy.config.read_bytes()

    result = legacy.install("--frozen")

    assert result.returncode == 1, describe(result)
    assert not _kept_lines(result), describe(result)
    assert legacy.lock.read_bytes() == lock, describe(result)
    assert legacy.config.read_bytes() == config, describe(result)


def _null_baselines(lock: Path) -> None:
    document = yaml.safe_load(lock.read_text(encoding="utf-8"))
    for row in document.get("deployments") or []:
        if row.get("target") == "mcp":
            row["content_hash"] = None
    lock.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
@pytest.mark.parametrize("operation", ["deselect", "stale", "update"])
def test_a_kept_entry_stays_kept_and_silent_on_every_later_install(
    scene: HarnessScene, operation: str, edited: bool
) -> None:
    """Every store the owner reads forgets the kept claim, receipts included (I2, I9)."""
    legacy = _Legacy(scene, "cursor", False)
    legacy.install_legacy(deselect=operation == "deselect")
    if edited:
        legacy.edit()
    entry = legacy.config.read_bytes()

    legacy.retire("deselect" if operation == "deselect" else "stale")
    result = scene.run("update", "--yes") if operation == "update" else legacy.install()
    assert result.returncode == 0, describe(result)
    assert len(_kept_lines(result)) == 1, describe(result)
    assert legacy.config.read_bytes() == entry, describe(result)

    lock = legacy.lock.read_bytes()
    for _ in range(2):
        again = legacy.install()
        output = flat(again.stdout + again.stderr)
        assert again.returncode == 0, describe(again)
        assert not _kept_lines(again) and "stale MCP server" not in output, output
        assert legacy.config.read_bytes() == entry, output
        assert legacy.lock.read_bytes() == lock, output


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_an_uninstall_keeps_the_cursor_entry_while_codex_still_refuses(
    scene: HarnessScene, edited: bool
) -> None:
    """A package's legacy server reaches Cursor (ruling A) and Codex (v0.40.2 refusal):
    the uninstall keeps Cursor's entry with one warning, Codex refuses, the lock keeps
    both claims, and later installs repeat only Codex's refusal, writing nothing."""
    legacy = _Legacy(scene, "cursor", False)
    package = scene.isolated.package_root / "legacy-pkg"
    package.mkdir(parents=True)
    dependency = {"name": REGISTRY_NAME, "registry": legacy.url}
    (package / "apm.yml").write_text(
        yaml.safe_dump(
            {"name": "legacy-pkg", "version": "1.0.0", "dependencies": {"mcp": [dependency]}}
        ),
        encoding="utf-8",
    )
    scene.write_manifest([], user=False, targets=["cursor", "codex"])
    manifest = yaml.safe_load((scene.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [str(package)]
    (scene.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    first = legacy.install()
    assert first.returncode == 0, describe(first)
    _null_baselines(legacy.lock)
    if edited:
        legacy.edit()
    codex = scene.project / ".codex" / "config.toml"
    before = (legacy.config.read_bytes(), codex.read_bytes())

    result = scene.run("uninstall", str(package))
    output = flat(result.stdout + result.stderr)
    assert result.returncode == 1, describe(result)
    assert f"Preserved MCP connection(s) {REGISTRY_NAME} in codex config" in output, output
    (line,) = _kept_lines(result)
    assert "still configured for Cursor" in line, line
    assert (legacy.config.read_bytes(), codex.read_bytes()) == before, output
    claims = yaml.safe_load(legacy.lock.read_text(encoding="utf-8"))["mcp_target_servers"]
    assert {runtime for runtime, names in claims.items() if REGISTRY_NAME in names} == {
        "codex",
        "cursor",
    }, claims

    lock = legacy.lock.read_bytes()
    for _ in range(2):
        again = legacy.install()
        output = flat(again.stdout + again.stderr)
        assert again.returncode == 1, describe(again)
        assert "Preserved MCP connection(s)" in output and "in codex config" in output, output
        assert not _kept_lines(again) and "stale MCP server" not in output, output
        assert (legacy.config.read_bytes(), codex.read_bytes()) == before, output
        assert legacy.lock.read_bytes() == lock, output


@pytest.mark.parametrize("edited", [False, True], ids=["unedited", "edited"])
def test_uninstalling_the_last_package_leaves_its_kept_entries_to_no_receipt(
    scene: HarnessScene, edited: bool
) -> None:
    """Uninstalling the last package keeps an empty lockfile (#3188), so only the write
    receipts could act on a kept entry later: forgetting them keeps the entries the
    user's and every later install silent (I2, I9)."""
    legacy = _Legacy(scene, "cursor", False)
    legacy.anchor = "kiro"
    package = scene.isolated.package_root / "legacy-pkg"
    package.mkdir(parents=True)
    dependency = {"name": REGISTRY_NAME, "registry": legacy.url}
    (package / "apm.yml").write_text(
        yaml.safe_dump(
            {"name": "legacy-pkg", "version": "1.0.0", "dependencies": {"mcp": [dependency]}}
        ),
        encoding="utf-8",
    )
    scene.write_manifest([], user=False, targets=["cursor", "kiro"])
    manifest = yaml.safe_load((scene.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["dependencies"]["apm"] = [str(package)]
    (scene.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    first = legacy.install()
    assert first.returncode == 0, describe(first)
    _null_baselines(legacy.lock)
    if edited:
        legacy.edit()
    kiro = config_path(scene.isolated, scene.project, "kiro", False)
    before = (legacy.config.read_bytes(), kiro.read_bytes())

    result = scene.run("uninstall", str(package))
    assert result.returncode == 0, describe(result)
    assert len(_kept_lines(result)) == 2, describe(result)
    assert (legacy.config.read_bytes(), kiro.read_bytes()) == before, describe(result)
    # Converted from "the lockfile is deleted" (regent and QL rulings, 12:30, #3188).
    assert is_empty_lock(legacy.lock), describe(result)

    for _ in range(2):
        again = legacy.install()
        output = flat(again.stdout + again.stderr)
        assert again.returncode == 0, describe(again)
        assert not _kept_lines(again) and "stale MCP server" not in output, output
        assert (legacy.config.read_bytes(), kiro.read_bytes()) == before, output


@pytest.mark.skipif(sys.platform == "win32", reason="JetBrains has no obsolete config on Windows")
@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("canonical_state", ["absent", "present"])
def test_a_legacy_jetbrains_claim_only_in_the_obsolete_file_is_announced(
    scene: HarnessScene, canonical_state: str, user: bool
) -> None:
    """APM 0.25-0.26 wrote JetBrains servers to the obsolete data-root file. A legacy
    claim whose entry lives only there is kept and named, exactly like the canonical
    case, before its claim retires (#4792 O8, I9)."""
    legacy = _Legacy(scene, "intellij", user)
    legacy.install_legacy(deselect=False)
    canonical = legacy.config
    if sys.platform == "darwin":
        root = scene.home / "Library" / "Application Support"
    else:
        root = scene.isolated.root / "xdg-data"
    obsolete = root / "github-copilot" / "intellij" / "mcp.json"
    obsolete.parent.mkdir(parents=True, exist_ok=True)
    document = json.loads(canonical.read_text(encoding="utf-8"))
    entry = document["servers"].pop(KEY)
    obsolete.write_text(json.dumps({"servers": {KEY: entry}}), encoding="utf-8")
    if canonical_state == "absent":
        canonical.unlink()
    else:
        # The canonical file keeps everything but the moved entry ({"servers": {}}).
        canonical.write_text(json.dumps(document), encoding="utf-8")
    before = obsolete.read_bytes()

    legacy.retire("stale")
    result = legacy.install()

    assert result.returncode == 0, describe(result)
    lines = [k for k in _kept_lines(result) if "JetBrains" in k]
    (line,) = lines
    assert "still configured for JetBrains Copilot" in line, line
    assert str(obsolete.parent.parent.parent) in line or "Application Support" in line, line
    assert obsolete.read_bytes() == before, describe(result)
    assert not legacy.claimed(), legacy.lock.read_text(encoding="utf-8")
    rerun = legacy.install()
    assert rerun.returncode == 0, describe(rerun)
    assert not _kept_lines(rerun), describe(rerun)
    assert obsolete.read_bytes() == before


@pytest.mark.parametrize("shape", ["self-defined", "registry"])
def test_a_jetbrains_entry_apm_did_not_write_is_refused_and_the_remedy_converges(
    scene: HarnessScene, shape: str
) -> None:
    """v0.40.2 skipped (self-defined) or overwrote (registry) a same-name JetBrains entry
    APM never wrote; it is now preserved with rc 1, and the printed remedy (remove or
    rename it, then rerun) writes APM's entry and settles (#4792 v3, Step 9)."""
    legacy = _Legacy(scene, "intellij", False)
    config = legacy.config
    config.parent.mkdir(parents=True, exist_ok=True)
    mine = {"type": "http", "url": "https://mine.example.invalid/mcp"}
    config.write_text(json.dumps({"servers": {KEY: mine}}), encoding="utf-8")
    if shape == "registry":
        legacy.declare([legacy.target])
    else:
        server = {"name": KEY, "registry": False, "transport": "http", "url": URL}
        scene.write_manifest([server], user=False, targets=[legacy.anchor])
    before = config.read_bytes()

    refused = legacy.install()
    output = flat(refused.stdout + refused.stderr)
    assert refused.returncode == 1, describe(refused)
    assert "conflicts with the existing intellij connection" in output, output
    assert config.read_bytes() == before, output
    assert output.isascii(), output

    document = json.loads(config.read_text(encoding="utf-8"))
    document["servers"].pop(KEY)
    config.write_text(json.dumps(document), encoding="utf-8")
    fixed = legacy.install()
    assert fixed.returncode == 0, describe(fixed)
    assert URL in json.dumps(json.loads(config.read_text(encoding="utf-8"))["servers"][KEY])
    settled = config.read_bytes()
    again = legacy.install()
    assert again.returncode == 0, describe(again)
    assert config.read_bytes() == settled
