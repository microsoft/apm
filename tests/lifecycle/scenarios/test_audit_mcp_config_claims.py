"""apm audit --ci never claims an MCP config check it did not run (#7358).

``config-consistency`` compares the MCP servers ``apm.yml`` declares with
``apm.lock.yaml``; it never reads the config files the servers were written to.
Its passing line says only that, and the deployed-config comparison is reported
as not run, in text and in ``-f json``, never as passed. A deployed config the
user changed by hand therefore cannot produce a "configs match" claim, and audit
and ``install --frozen`` still reach one verdict.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3", "P-INV-I7", "P-INV-I8"),
]

SERVER = {
    "name": "lit",
    "registry": False,
    "transport": "stdio",
    "command": "/bin/true",
    "env": {"LOG_LEVEL": "debug"},
}
CONFIG = ".mcp.json"
# The claim main printed without reading any deployed config (#7358).
_FALSE_CLAIM = "MCP configs match lockfile baseline"
_NOT_RUN = "config-consistency: not run -- deployed MCP config files"


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under *root* with its bytes (links by their target text)."""
    tree = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            tree[rel] = b"symlink:" + str(path.readlink()).encode()
        elif path.is_file():
            tree[rel] = path.read_bytes()
    return tree


def _said(result) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _installed(world: World) -> Path:
    use_policy(world, "allow")
    (world.project / ".claude").mkdir(parents=True, exist_ok=True)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    data = data or {"name": "hc-consumer", "version": "1.0.0"}
    data["targets"] = ["claude"]
    data.setdefault("dependencies", {})["mcp"] = [SERVER]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    installed = driver.run(world, ("install",), scope="project")
    assert installed.returncode == 0, _said(installed)
    config = world.project / CONFIG
    assert "lit" in json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    return config


def _tamper(config: Path, change: str) -> None:
    data = json.loads(config.read_text(encoding="utf-8"))
    if change == "removed-entry":
        del data["mcpServers"]["lit"]
    elif change == "edited-entry":
        data["mcpServers"]["lit"]["env"]["LOG_LEVEL"] = "trace"
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("change", ("clean", "removed-entry", "edited-entry"))
def test_audit_never_claims_the_deployed_mcp_configs_match(
    lifecycle_world: World, change: str
) -> None:
    """A project declares one MCP server for Claude and installs it; then the deployed
    .mcp.json is left alone, has the entry removed by hand, or has it edited by hand.
    audit --ci prints no "configs match" claim, names the deployed-config comparison as
    not run (text, JSON and a SARIF notification, never passed or alerted: the JSON
    report is incomplete),
    writes nothing anywhere in the project, and agrees with install --frozen."""
    world = lifecycle_world
    config = _installed(world)
    if change != "clean":
        _tamper(config, change)
    before = _tree(world.project)

    audited = driver.run(world, ("audit", "--ci"), scope="project")
    reported = driver.run(world, ("audit", "--ci", "-f", "json"), scope="project")
    sarif = driver.run(world, ("audit", "--ci", "-f", "sarif"), scope="project")

    said = _said(audited)
    assert _FALSE_CLAIM not in said, said
    assert _NOT_RUN in said, said
    assert _tree(world.project) == before
    report = json.loads(reported.stdout)
    assert report["complete"] is False, report
    # A failing audit also stops under the default fail-fast and names that once (#7358).
    stops = report.get("not_run", [])
    assert len(stops) == (1 if audited.returncode else 0), report
    assert report["summary"]["not_run"] == 1 + len(stops), report["summary"]
    checks = {check["name"]: check for check in report["checks"]}
    consistency = checks["config-consistency"]
    assert _FALSE_CLAIM not in consistency["message"], consistency
    assert [gap["subject"] for gap in consistency["not_run"]] == ["deployed MCP config files"]
    assert all(set(gap) == {"subject", "reason"} for gap in consistency["not_run"])
    assert reported.returncode == audited.returncode == sarif.returncode, (said, reported.stdout)
    run = json.loads(sarif.stdout)["runs"][0]
    notified = run["invocations"][0]["toolExecutionNotifications"]
    assert [(n["level"], n["descriptor"]["id"]) for n in notified] == [
        ("note", "audit") for _ in stops
    ] + [("note", "config-consistency")], notified
    assert notified[-1]["message"]["text"].startswith(_NOT_RUN), notified
    # A part that never runs is no alert: SARIF results hold no not-run entry.
    assert not any("not run" in r["message"]["text"] for r in run["results"]), run["results"]
    if change == "clean":
        assert run["results"] == [], run["results"]
    if change == "clean":
        assert audited.returncode == 0, said

    frozen = driver.run(world, ("install", "--frozen"), scope="project")
    assert frozen.returncode == audited.returncode, (_said(frozen), said)
