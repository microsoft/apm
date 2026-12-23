"""APMLifecycle: every printed approve remedy with known keys names them (#7541).

PROMISE: P-LAW-outcome.printed_remedy_converges -- where APM knows the package keys,
the approve step it prints is the concrete command (shell-quoted keys, -g at user
scope, a deny approving cannot lift left out), not an 'apm approve <package>'
template: run verbatim it pins (rc 0) and a rerun changes no byte (source: record
https://github.com/microsoft/apm/issues/7541#issuecomment-7918177671).
CELL: OP=install, audit --ci, approve SRC=git PRIM=hooks SCOPE=project GATE=on,
policy enforcement on.
OWNER: security/approve_remedy.approve_keys_command (shared with apm approve's _approve_line).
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
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _hook_entries,
    _hooked_package,
    _packed_bundle,
    _run_hook,
)
from tests.lifecycle.known import KnownFailure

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


def _run_twice(world, consumer: Path, command: str, manifest: Path | None = None) -> None:
    """The printed command, run verbatim, pins (rc 0); the rerun changes no byte (I2)."""
    manifest = manifest or consumer / "apm.yml"
    argv = shlex.split(command)
    assert argv[:2] == ["apm", "approve"], argv
    assert world.apm(consumer, *argv[1:]).returncode == 0
    pinned = manifest.read_bytes()
    assert world.apm(consumer, *argv[1:]).returncode == 0
    assert manifest.read_bytes() == pinned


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
    # All-pinned control: no grant left to pin, so no approve line at all (== main).
    assert "not pinned to content" not in output(after), output(after)
    assert "apm approve" not in output(after), output(after)


def test_control_a_pinned_grant_install_prints_no_approve_remedy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control (green on main and here): the user approves the package by its concrete
    key, so every grant is pinned to content; the next install prints no approve
    remedy and no placeholder, and a second install changes no apm.yml byte."""
    world, consumer = _world(tmp_path, apm_binary_path, {}, _POLICY)
    world.apm(consumer, "install", expect=None)
    _run_twice(world, consumer, "apm approve git.example.invalid/acme/gitpkg")

    installed = world.apm(consumer, "install")

    text = output(installed)
    assert not re.search(r"<\w+>", installed.stdout + installed.stderr), text
    assert "not pinned to content" not in text, text
    assert "apm approve" not in text, text
    pinned = (consumer / "apm.yml").read_bytes()
    world.apm(consumer, "install")
    assert (consumer / "apm.yml").read_bytes() == pinned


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
    # The parking install, the refused install, install --frozen and audit name one
    # command for the same parked package (I3).
    trust_one = re.search(r"Trust one: (apm approve \S+)", output(installed))
    assert trust_one and trust_one.group(1) == trust.group(1), output(installed)
    refused = world.apm(consumer, "install", expect=1)
    frozen = world.apm(consumer, "install", "--frozen", expect=None)
    for result in (refused, frozen):
        assert not re.search(r"<\w+>", result.stdout + result.stderr), output(result)
        named = re.search(r"trust it with `(apm approve [^`]+)`", output(result))
        assert named and named.group(1) == trust.group(1), output(result)
    _run_twice(world, consumer, trust.group(1))
    allow = load_yaml(consumer / "apm.yml")["executables"]["allow"]
    grant = next(value for name, value in allow.items() if "gitpkg" in name)
    assert isinstance(grant.get("hooks"), dict), grant  # pinned to content, not a bare true


_TWO = 'executables:\n  require:\n    - "git.example.invalid/acme/gitpkg"\n'
_TWO += '    - "git.example.invalid/acme/otherpkg"\n'


@pytest.mark.parametrize("layer", ["org", "user", "project"])
def test_audit_names_only_the_keys_approving_can_lift(
    tmp_path: Path, apm_binary_path: Path, layer: str
) -> None:
    """Two required packages, gitpkg denied in one layer. The trust remedy names only
    what an approve can pin, through the one predicate approve uses: an org deny or the
    other store's (--user) deny is never named; a deny in the project store is the one
    naming it clears (approve.md), so it is named. Run verbatim the command exits 0."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = []
    for name, matcher in (("gitpkg", "Read"), ("otherpkg", "Write")):
        source = _hooked_package(world.isolated.work_root / f"{name}-src", name, matcher, name)
        world.publish(name, source)
        deps.append({"git": remote_url(name)})
    consumer = world.consumer("remedy-deny-consumer", targets=("claude",), deps=deps)
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    policy = _POLICY + _TWO
    if layer == "org":
        policy += '  deny:\n    - "*gitpkg"\n'
    world.env["APM_POLICY_SOURCE"] = str(write(world.isolated.root / "org.yml", policy))
    world.apm(consumer, "install", expect=None)
    if layer != "org":
        flag = ("--user",) if layer == "user" else ()
        world.apm(consumer, "deny", *flag, "git.example.invalid/acme/gitpkg")

    audit = world.apm(consumer, "audit", "--ci", "--no-fail-fast", "-f", "json", expect=None)

    checks = {c.get("name"): c for c in json.loads(audit.stdout).get("checks", [])}
    assert "required-executable-untrusted" in checks, audit.stdout
    message = json.dumps(checks["required-executable-untrusted"])
    assert not re.search(r"<\w+>", message), message
    trust = re.search(r"Trust them to deploy: `(apm approve [^`]+)`", message)
    assert trust, message
    named = {a.rsplit("/", 1)[-1] for a in shlex.split(trust.group(1))[2:]}
    expected = {"gitpkg", "otherpkg"} if layer == "project" else {"otherpkg"}
    assert named == expected, trust.group(1)
    _run_twice(world, consumer, trust.group(1))


def _user_world(tmp_path: Path, apm_binary_path: Path, executables: dict, policy: str):
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    source = _hooked_package(world.isolated.work_root / "gitpkg-src", "gitpkg", "Read", "gs")
    world.publish("gitpkg", source)
    home = world.isolated.config_root
    home.mkdir(parents=True, exist_ok=True)
    (world.isolated.home / ".claude").mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": "user",
        "version": "0.1.0",
        "targets": ["claude"],
        "dependencies": {"apm": [{"git": remote_url("gitpkg")}]},
        "executables": executables,
    }
    dump_yaml(manifest, home / "apm.yml")
    source = str(write(world.isolated.root / "org.yml", policy))
    world.env["APM_POLICY_SOURCE"] = source
    # User scope reads its policy source from the user config, as `-g` users set it.
    world.apm(world.isolated.work_root, "config", "set", "policy-source", source)
    return world, home


def test_user_scope_install_names_the_g_command(tmp_path: Path, apm_binary_path: Path) -> None:
    """At user scope the pin hint is 'apm approve -g <key>': run verbatim from anywhere
    it pins the user manifest's grant (rc 0), and the rerun changes no byte."""
    world, home = _user_world(tmp_path, apm_binary_path, {}, _POLICY)
    world.apm(home, "install", "-g")
    data = load_yaml(home / "apm.yml")
    data["executables"] = {"allow": {"git.example.invalid/acme/gitpkg": {"hooks": True}}}
    dump_yaml(data, home / "apm.yml")

    installed = world.apm(home, "install", "-g")

    text = output(installed)
    assert not re.search(r"<\w+>", installed.stdout + installed.stderr), text
    pin = re.search(r"Pin: (apm approve -g \S+)", text)
    assert pin and "gitpkg" in pin.group(1), text
    _run_twice(world, world.isolated.work_root, pin.group(1), home / "apm.yml")


def test_user_scope_audit_names_the_g_command(tmp_path: Path, apm_binary_path: Path) -> None:
    """A user-scope audit (run in $APM_HOME) names 'apm approve -g <key>' for a parked
    required package: run verbatim it pins the user manifest's grant (rc 0)."""
    policy = _POLICY + 'executables:\n  require:\n    - "git.example.invalid/acme/gitpkg"\n'
    world, home = _user_world(tmp_path, apm_binary_path, {}, policy)
    world.apm(home, "install", "-g", expect=None)

    audit = world.apm(home, "audit", "--ci", "--no-fail-fast", "-f", "json", expect=None)

    checks = {c.get("name"): c for c in json.loads(audit.stdout).get("checks", [])}
    assert "required-executable-untrusted" in checks, audit.stdout
    message = json.dumps(checks["required-executable-untrusted"])
    assert not re.search(r"<\w+>", message), message
    trust = re.search(r"Trust them to deploy: `(apm approve -g [^`]+)`", message)
    assert trust and "gitpkg" in trust.group(1), message
    _run_twice(world, world.isolated.work_root, trust.group(1), home / "apm.yml")


@pytest.mark.parametrize(
    ("scope", "layer", "cause"),
    [
        ("project", "user", "your --user executables.deny denies it"),
        ("user", "user", "your --user executables.deny denies it"),
        ("project", "org", "org policy denies it"),
    ],
)
def test_audit_names_the_layer_that_denies_an_unliftable_key(
    tmp_path: Path, apm_binary_path: Path, scope: str, layer: str, cause: str
) -> None:
    """The only required key is denied where approving cannot lift it: audit names no
    approve command and states the layer that denies it, never an org policy that
    does not (QL 20:44). The other store's (--user) deny is named as such at both scopes."""
    policy = _POLICY + 'executables:\n  require:\n    - "git.example.invalid/acme/gitpkg"\n'
    if layer == "org":
        policy += '  deny:\n    - "*gitpkg"\n'
    if scope == "user":
        world, root = _user_world(tmp_path, apm_binary_path, {}, policy)
        world.apm(root, "install", "-g", expect=None)
    else:
        world, root = _world(tmp_path, apm_binary_path, {}, policy)
        world.apm(root, "install", expect=None)
    if layer == "user":
        world.apm(root, "deny", "--user", "git.example.invalid/acme/gitpkg")

    audit = world.apm(root, "audit", "--ci", "--no-fail-fast", "-f", "json", expect=None)

    assert audit.returncode == 1, audit.stdout
    checks = {c.get("name"): c for c in json.loads(audit.stdout).get("checks", [])}
    assert "required-executable-untrusted" in checks, audit.stdout
    message = json.dumps(checks["required-executable-untrusted"])
    assert "apm approve" not in message, message
    assert cause in message, message
    if layer != "org":
        assert "org policy" not in message.lower(), message


def _printed_approve(text: str, owner: str) -> str:
    """The one approve command an install printed for its parked hooks."""
    if owner == "bundle":
        found = re.findall(r"run: (apm approve (?:-g )?'[^']+')", text)
    else:
        found = re.findall(r"Run '(apm approve [^']+)'", text)
        found += re.findall(r"Trust one: (apm approve (?:-g )?\S+)", text)
    assert found and len(set(found)) == 1, text
    return found[0]


_RUN_WITHOUT_LOCK = KnownFailure(
    "#7756",
    "with apm.lock.yaml gone, approve finds no installed git package that apm_modules holds",
    r"not found in installed packages",
)


@pytest.mark.parametrize("lock", ["present", "missing-at-print", "missing-at-run"])
@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("owner", ["package", "bundle"])
def test_the_printed_approve_runs_as_printed_and_the_next_install_deploys(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    apm_binary_path: Path,
    owner: str,
    scope: str,
    lock: str,
) -> None:
    """QL rows (#7566): per owner kind (git package, local bundle) x scope (project,
    -g user) x lock state (apm.lock.yaml present; missing when the remedy is printed;
    missing again when it runs), the approve command install prints for parked hooks is
    concrete; run as printed it exits 0 and a rerun changes no byte; the next install
    (the same command) exits 0, deploys the hooks, keeps the skill on disk, prints no
    approve remedy, and a further install changes no manifest or settings byte. A git
    package approved with no lock left is a known failure (#7756)."""
    if owner == "package" and lock == "missing-at-run":
        request.applymarker(_RUN_WITHOUT_LOCK.mark())
    if scope == "user":
        world, root = _user_world(tmp_path, apm_binary_path, {}, _POLICY)
        cwd, flag, deploy = world.isolated.work_root, ("-g",), world.isolated.home
    else:
        world, root = _world(tmp_path, apm_binary_path, {}, _POLICY)
        cwd, flag, deploy = root, (), root
    target: tuple[str, ...] = ()
    matcher, skill, echoed = "Read", "gs", "gitpkg\n"
    if owner == "bundle":
        policy = world.env.pop("APM_POLICY_SOURCE")
        _producer, bundle, _key = _packed_bundle(world, tmp_path)
        world.env["APM_POLICY_SOURCE"] = policy
        manifest = load_yaml(root / "apm.yml")
        manifest["dependencies"] = {"apm": []}
        dump_yaml(manifest, root / "apm.yml")
        target, matcher, skill, echoed = (str(bundle),), "Bash", "hs", "hookpkg\n"
    lockfile = root / "apm.lock.yaml"
    world.apm(cwd, "install", *flag, *target)
    if lock != "present":
        lockfile.unlink()

    printed = world.apm(cwd, "install", *flag, *target)

    text = output(printed)
    assert _hook_entries(deploy) == {}, text  # parked, not deployed
    command = _printed_approve(text, owner)
    assert ("-g" in shlex.split(command)) == (scope == "user"), command
    assert not re.search(r"<\w+>", command), command
    if lock == "missing-at-run":
        lockfile.unlink()
    _run_twice(world, cwd, command, root / "apm.yml")
    installed = world.apm(cwd, "install", *flag, *target)
    assert "apm approve" not in output(installed), output(installed)
    assert _hook_entries(deploy) == {"PreToolUse": [matcher]}, output(installed)
    assert _run_hook(world, deploy, matcher) == echoed
    assert (deploy / ".claude" / "skills" / skill / "SKILL.md").is_file()
    assert lockfile.is_file()
    pinned = (root / "apm.yml").read_bytes(), (deploy / ".claude" / "settings.json").read_bytes()
    world.apm(cwd, "install", *flag, *target)
    after = (root / "apm.yml").read_bytes(), (deploy / ".claude" / "settings.json").read_bytes()
    assert after == pinned  # I2: the converged install changes no byte
