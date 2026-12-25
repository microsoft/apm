"""Approving a required executable lets the next install deploy it (#7576).

An org policy that requires a package's executables (``executables.require``,
enforcement block) with the project's gate on parks the package's hook. The
install's refusal prints ``apm approve <key>``; run verbatim it records the
approval, and the next ``apm install`` must judge that approval, not the
parked status the previous lockfile recorded. Main refused that install and
audit's ``apm install --no-frozen`` alike, so no printed step converged.
"""

from __future__ import annotations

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

_POLICY = (
    'name: org\nversion: "1.0"\nenforcement: block\n'
    'executables:\n  require:\n    - "git.example.invalid/acme/gitpkg"\n'
)


def _world(tmp_path: Path, apm_binary_path: Path, scope: str):
    """A required hook package and a gated consumer at *scope*: (world, cwd, root, flags)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    source = _hooked_package(world.isolated.work_root / "gitpkg-src", "gitpkg", "Read", "gs")
    world.publish("gitpkg", source)
    source = str(write(world.isolated.root / "org.yml", _POLICY))
    world.env["APM_POLICY_SOURCE"] = source
    deps = [{"git": remote_url("gitpkg")}]
    if scope == "project":
        consumer = world.consumer("required-consumer", targets=("claude",), deps=deps)
        manifest = load_yaml(consumer / "apm.yml")
        manifest["executables"] = {}
        dump_yaml(manifest, consumer / "apm.yml")
        return world, consumer, consumer, ()
    root = world.isolated.config_root
    root.mkdir(parents=True, exist_ok=True)
    (world.isolated.home / ".claude").mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": "user",
        "version": "0.1.0",
        "targets": ["claude"],
        "dependencies": {"apm": deps},
        "executables": {},
    }
    dump_yaml(manifest, root / "apm.yml")
    # User scope reads its policy source from the user config, as `-g` users set it.
    world.apm(world.isolated.work_root, "config", "set", "policy-source", source)
    return world, world.isolated.work_root, root, ("-g",)


def _row(root: Path) -> dict:
    lock = load_yaml(root / "apm.lock.yaml")
    return next(dep for dep in lock["dependencies"] if "gitpkg" in str(dep.get("repo_url")))


@pytest.mark.parametrize("scope", ["project", "user"])
def test_install_after_the_printed_approve_deploys_the_required_hook(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Policy ON, gate ON: the unapproved required hook is refused; the printed
    approve, run verbatim, lets the next install deploy it (main: refused again),
    and install --frozen and audit --ci then exit 0; a rerun changes no byte."""
    world, cwd, root, flags = _world(tmp_path, apm_binary_path, scope)
    world.apm(cwd, "install", *flags, expect=None)
    assert _row(root).get("exec_status") == "gated_pending_approval", _row(root)

    # An unapproved required executable is still refused, and nothing changes.
    before = (root / "apm.lock.yaml").read_bytes()
    refused = world.apm(cwd, "install", *flags, expect=1)
    assert (root / "apm.lock.yaml").read_bytes() == before
    text = output(refused)
    assert not re.search(r"<\w+>", refused.stdout + refused.stderr), text
    printed = re.search(r"trust it with `(apm approve [^`]+)`", text)
    assert printed and "gitpkg" in printed.group(1), text
    assert ("-g" in shlex.split(printed.group(1))) == bool(flags), printed.group(1)

    assert world.apm(cwd, *shlex.split(printed.group(1))[1:]).returncode == 0
    installed = world.apm(cwd, "install", *flags, expect=None)

    assert installed.returncode == 0, output(installed)
    row = _row(root)
    assert row.get("exec_status") == "deployed", row
    hooks = [path for path in row.get("deployed_files", []) if "hook" in path.lower()]
    assert hooks, row
    settings = (root if scope == "project" else world.isolated.home) / ".claude" / "settings.json"
    assert "PreToolUse" in settings.read_text(encoding="utf-8")
    assert world.apm(cwd, "install", *flags, "--frozen").returncode == 0
    audit = world.apm(root, "audit", "--ci", expect=None)
    assert audit.returncode == 0, output(audit)
    converged = (root / "apm.lock.yaml").read_bytes(), settings.read_bytes()
    assert world.apm(cwd, "install", *flags).returncode == 0
    assert ((root / "apm.lock.yaml").read_bytes(), settings.read_bytes()) == converged


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_deny_after_the_required_hook_deployed_retires_it(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Copilot 5055367148 (I4): the required hook is approved and deployed, then denied.
    The next install retires it, as the release before #7576's fix did, and records the
    deny; the install after that refuses the untrusted required package and changes
    nothing. Red on 6d1cbd47: the install refused first, leaving the denied hook
    registered."""
    world, cwd, root, flags = _world(tmp_path, apm_binary_path, scope)
    world.apm(cwd, "install", *flags, expect=None)
    world.apm(cwd, "approve", *flags, "git.example.invalid/acme/gitpkg")
    world.apm(cwd, "install", *flags)
    home = root if scope == "project" else world.isolated.home
    settings = home / ".claude" / "settings.json"
    assert "PreToolUse" in settings.read_text(encoding="utf-8")

    world.apm(cwd, "deny", *flags, "git.example.invalid/acme/gitpkg")
    retired = world.apm(cwd, "install", *flags, expect=None)

    assert retired.returncode == 0, output(retired)
    assert not settings.exists() or "PreToolUse" not in settings.read_text(encoding="utf-8")
    assert _row(root).get("exec_status") == "denied", _row(root)
    before = (root / "apm.lock.yaml").read_bytes()
    refused = world.apm(cwd, "install", *flags, expect=1)
    assert "required executable present but untrusted" in output(refused), output(refused)
    assert (root / "apm.lock.yaml").read_bytes() == before  # I7
