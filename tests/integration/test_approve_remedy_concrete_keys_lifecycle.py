"""APMLifecycle: every printed approve remedy with known keys names them (#7541).

PROMISE: P-LAW-outcome.printed_remedy_converges -- where APM knows the package keys,
the approve step it prints is the concrete command (shell-quoted keys, -g at user
scope, a deny approving cannot lift left out), not an 'apm approve <package>'
template: run verbatim it pins (rc 0) and a rerun changes no byte (source: record
https://github.com/microsoft/apm/issues/7541#issuecomment-7918177671).
CELL: OP=install, audit --ci, approve SRC=git PRIM=hooks SCOPE=project GATE=on,
policy enforcement on.
OWNER: security/trust.approve_keys_command (shared with apm approve's _approve_line).
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    write,
)
from tests.integration.test_local_bundle_hooks_lifecycle import _hooked_package

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
]

_POLICY = 'name: org\nversion: "1.0"\nenforcement: block\n'


def _world(tmp_path: Path, apm_binary_path: Path, executables: dict, policy: str):
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    source = _hooked_package(world.isolated.work_root / "gitpkg-src", "gitpkg", "Read", "gs")
    world.publish("gitpkg", source)
    consumer = world.consumer(
        "remedy-consumer", targets=("claude",), deps=[{"git": remote_url("gitpkg")}]
    )
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = executables
    dump_yaml(manifest, consumer / "apm.yml")
    world.env["APM_POLICY_SOURCE"] = str(write(world.isolated.root / "org.yml", policy))
    return world, consumer


def _run_twice(world, consumer: Path, command: str) -> None:
    """The printed command, run verbatim, pins (rc 0); the rerun changes no byte (I2)."""
    argv = shlex.split(command)
    assert argv[:2] == ["apm", "approve"], argv
    assert world.apm(consumer, *argv[1:]).returncode == 0
    pinned = (consumer / "apm.yml").read_bytes()
    assert world.apm(consumer, *argv[1:]).returncode == 0
    assert (consumer / "apm.yml").read_bytes() == pinned


def test_install_names_the_command_that_pins_a_content_blind_grant(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A content-blind grant (hooks: true) deploys unreviewed: install's warning names
    'Pin: apm approve <key>' concretely (main: the '<package>' template); run verbatim
    it pins, and the next install no longer warns."""
    world, consumer = _world(tmp_path, apm_binary_path, {}, _POLICY)
    world.apm(consumer, "install")
    manifest = load_yaml(consumer / "apm.yml")
    key = next(iter(manifest["executables"].get("allow") or {}), None)
    key = key or "git.example.invalid/acme/gitpkg"
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")

    installed = world.apm(consumer, "install")

    text = output(installed)
    assert not re.search(r"<\w+>", installed.stdout + installed.stderr), text
    pin = re.search(r"Pin: (apm approve \S+)", text)
    assert pin and "gitpkg" in pin.group(1), text
    _run_twice(world, consumer, pin.group(1))
    after = world.apm(consumer, "install")
    assert "not pinned to content" not in output(after), output(after)


def test_audit_names_the_command_that_trusts_a_required_executable(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """executables.require names a parked package: audit --ci's remedy is the concrete
    'apm approve <key>' (main: '<package>' per package), the same command install's
    refusal names; run verbatim it pins the package's hooks to content."""
    policy = _POLICY + 'executables:\n  require:\n    - "git.example.invalid/acme/gitpkg"\n'
    world, consumer = _world(tmp_path, apm_binary_path, {}, policy)
    installed = world.apm(consumer, "install", expect=None)
    audit = world.apm(consumer, "audit", "--ci", "-f", "json", expect=None)

    text = audit.stdout
    assert not re.search(r"<\w+>", text), text
    checks = {c.get("name"): c for c in json.loads(text).get("checks", [])}
    message = json.dumps(checks["required-executable-untrusted"])
    trust = re.search(r"Trust them to deploy: `(apm approve [^`]+)`", message)
    assert trust and "gitpkg" in trust.group(1), message
    # Install and audit name one command for the same parked package.
    assert trust.group(1) in output(installed), output(installed)
    _run_twice(world, consumer, trust.group(1))
    allow = load_yaml(consumer / "apm.yml")["executables"]["allow"]
    grant = next(value for name, value in allow.items() if "gitpkg" in name)
    assert isinstance(grant.get("hooks"), dict), grant  # pinned to content, not a bare true
