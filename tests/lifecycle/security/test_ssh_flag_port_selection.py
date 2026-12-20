"""``apm install --ssh`` connects to the default SSH port for an HTTPS-port shorthand (#7304).

PROMISE: P-OWN-host-reference-coordinates -- a dependency declared in the
HTTPS shorthand form with a port (``host:8443/owner/repo``) and installed with
``--ssh`` is cloned over SSH on the host's default SSH port (22), never on the
declared HTTPS port. A port declared for SSH (``ssh://git@host:2222/...``) is
used as declared, and the same shorthand installed without ``--ssh`` behaves
as on main. Only the declared host is contacted (source: the #7304 scope
record).

CELL. OP {install --ssh, install} x host family {GHES, GitLab, generic} x
declared form {host:8443 shorthand, ssh://host:2222}, policy enforcement on
(a block-mode policy file).

The world has no SSH server: an ``ssh`` on PATH records each call (the port
git asked for included), refuses every port but 22 and 2222 as a host that
serves SSH only there, and runs ``git upload-pack`` on the served repository.
A front proxy records every HTTPS CONNECT target with its port.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.services import HOST_ALIASES
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.host_split_proxy import HostSplitProxy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-host-reference-coordinates", "P-INV-I7"),
]

_SLUG = "sshport7304/kit"
_HTTPS_PORT = 8443
_SSH_PORT = 2222
_FAMILIES = {
    "ghes": HOST_ALIASES["ghes"][0],
    "gitlab": HOST_ALIASES["gitlab"][0],
    "generic": HOST_ALIASES["generic"][0],
}
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_PAT_SECRET = "ghp_" + "LifecycleSshFlagPortSentinel".ljust(36, "0")
_HELPER_SECRET = "LifecycleSshFlagHelperAnswerFor8443"
_PORT_ARG = re.compile(r"(?:^| )-p (\d+)(?= |$)")


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _world(
    world: World, family: str, entry: str, ssh_ports: tuple[int, ...] = (22, _SSH_PORT)
) -> tuple[Path, Path]:
    """Serve the kit, declare *entry*, write a block policy; return (ssh log, policy).

    The ssh shim accepts only *ssh_ports*; with none, it refuses every key."""
    tree = world.root / "kit"
    prompt = tree / ".apm" / "prompts" / "review.prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("---\ndescription: review\n---\n\nReview the change.\n", encoding="ascii")
    (tree / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(_SLUG, tree)
    bare = world.services.served_repository(_SLUG)
    if family == "ghes":
        world.env["GITHUB_HOST"] = _FAMILIES["ghes"]
    shim = world.root / "ssh-shim"
    shim.mkdir()
    log = world.root / "ssh-calls.log"
    log.write_text("", encoding="ascii")
    lines = [
        "#!/bin/sh",
        f"printf '%s\\n' \"$*\" >> '{log}'",
        "port=22",
        "prev=",
        'for a; do [ "$prev" = "-p" ] && port="$a"; prev="$a"; done',
        'case "$port" in',
        f"  {'|'.join(str(port) for port in ssh_ports) or 'none'}) ;;",
        '  *) echo "ssh: connect to host port $port: Connection refused" >&2; exit 255 ;;',
        "esac",
        "for last; do :; done",
        'case "$last" in',
        f"  git-upload-pack*) exec git upload-pack '{bare}' ;;",
        "esac",
        "exit 1",
    ]
    script = shim / "ssh"
    script.write_text("\n".join(lines) + "\n", encoding="ascii")
    script.chmod(0o755)
    world.env["PATH"] = f"{shim}{os.pathsep}{world.env['PATH']}"
    world.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [entry]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    return log, policy


def _run(world: World, argv: list[str]) -> tuple[CommandResult, list[str]]:
    """Run *argv* behind a front proxy; return the result and every CONNECT target."""
    world.services.proxy.clear()
    stamp = Path(world.env["HOME"]) / ".cache" / "apm"
    stamp.mkdir(parents=True, exist_ok=True)
    (stamp / "last_version_check").touch()
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    saved = dict(world.env)
    world.env.clear()
    world.env.update(proxy.child_environment(saved))
    try:
        return driver.run(world, argv), proxy.targets
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(saved)


def _ssh_calls(log: Path) -> list[str]:
    return [line for line in log.read_text(encoding="ascii").splitlines() if line.strip()]


def _ssh_ports(calls: list[str]) -> set[int]:
    """The SSH port of each call: ``-p N``, else the default 22."""
    return {int(m.group(1)) if (m := _PORT_ARG.search(call)) else 22 for call in calls}


def _only_host(host: str, targets: list[str], calls: list[str]) -> None:
    contacted = {target.rsplit(":", 1)[0] for target in targets}
    assert contacted <= {host}, targets
    assert all(f"@{host} " in f"{call} " for call in calls), calls


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_ssh_flag_clones_an_https_port_shorthand_on_the_default_ssh_port(
    lifecycle_world: World, family: str
) -> None:
    """``host:8443/owner/repo`` installed with ``--ssh`` clones over SSH on port 22;
    no SSH connection goes to 8443. Red on main 9168c1d9: ``ssh -p 8443``, refused."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"{host}:{_HTTPS_PORT}/{_SLUG}")

    result, targets = _run(world, ["install", "--ssh", "--policy", str(policy)])

    output = _output(result)
    calls = _ssh_calls(log)
    assert "enforcement=block" in output, output
    assert calls, output
    assert _HTTPS_PORT not in _ssh_ports(calls), (calls, output)
    assert _ssh_ports(calls) == {22}, (calls, output)
    assert result.returncode == 0, output
    assert "kit" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
    _only_host(host, targets, calls)
    assert output.isascii(), output


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_ssh_flag_keeps_a_declared_ssh_port(lifecycle_world: World, family: str) -> None:
    """Control, as on main: ``ssh://git@host:2222/owner/repo`` installed with ``--ssh``
    clones over SSH on 2222."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"ssh://git@{host}:{_SSH_PORT}/{_SLUG}.git")

    result, targets = _run(world, ["install", "--ssh", "--policy", str(policy)])

    output = _output(result)
    calls = _ssh_calls(log)
    assert "enforcement=block" in output, output
    assert result.returncode == 0, output
    assert _ssh_ports(calls) == {_SSH_PORT}, (calls, output)
    assert "kit" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
    _only_host(host, targets, calls)


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_without_the_ssh_flag_an_https_port_shorthand_stays_on_https(
    lifecycle_world: World, family: str
) -> None:
    """Control, as on main: the same shorthand installed without ``--ssh`` goes over
    HTTPS to host:8443 and never runs ssh."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"{host}:{_HTTPS_PORT}/{_SLUG}")

    result, targets = _run(world, ["install", "--policy", str(policy)])

    output = _output(result)
    assert "enforcement=block" in output, output
    assert _ssh_calls(log) == [], output
    assert f"{host}:{_HTTPS_PORT}" in targets, (targets, output)
    assert world.services.proxy.requests_to(host, port=_HTTPS_PORT), output
    assert result.returncode == 0, output
    assert "kit" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
    _only_host(host, targets, [])


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_ssh_flag_without_fallback_makes_no_https_connection(
    lifecycle_world: World, family: str
) -> None:
    """``--ssh`` without ``--allow-protocol-fallback``: the shorthand installs over SSH
    on port 22 and APM opens no HTTPS connection at all (the #7269 fence rule)."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"{host}:{_HTTPS_PORT}/{_SLUG}")

    result, targets = _run(world, ["install", "--ssh", "--policy", str(policy)])

    output = _output(result)
    assert targets == [], (targets, _ssh_calls(log), output)
    assert world.services.proxy.requests_to(host) == (), output
    assert _ssh_ports(_ssh_calls(log)) == {22}, (_ssh_calls(log), output)
    assert result.returncode == 0, output


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_ssh_flag_with_fallback_scopes_https_credentials_to_the_declared_origin(
    lifecycle_world: World, family: str
) -> None:
    """``--ssh --allow-protocol-fallback`` with every SSH key refused: the HTTPS retry
    goes to host:8443, the declared HTTPS origin, and the configured PAT and Git
    helper answer reach no other origin."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"{host}:{_HTTPS_PORT}/{_SLUG}", ssh_ports=())
    world.env["GITHUB_APM_PAT"] = _PAT_SECRET
    world.env["GITLAB_APM_PAT"] = _PAT_SECRET
    with Path(world.env["GIT_CONFIG_GLOBAL"]).open("a", encoding="ascii") as config:
        config.write(
            f'[credential "https://{host}:{_HTTPS_PORT}"]\n'
            '\thelper = "!f() { echo username=x; '
            f'echo password={_HELPER_SECRET}; }}; f"\n'
        )

    argv = ["install", "--ssh", "--allow-protocol-fallback", "--policy", str(policy)]
    result, targets = _run(world, argv)

    output = _output(result)
    origin = f"{host}:{_HTTPS_PORT}"
    assert _ssh_calls(log), output
    assert _HTTPS_PORT not in _ssh_ports(_ssh_calls(log)), (_ssh_calls(log), output)
    assert set(targets) == {origin}, (targets, output)
    assert world.services.proxy.requests_to(host, port=_HTTPS_PORT), output
    for secret in (_PAT_SECRET, _HELPER_SECRET):
        assert world.services.proxy.authorities_receiving(secret) <= {origin}, output
        assert secret not in output
    assert result.returncode == 0, output
    assert "kit" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output


@pytest.mark.parametrize("family", ["generic", "ghes"])
def test_ssh_flag_validates_an_https_port_shorthand_argument_on_the_default_ssh_port(
    lifecycle_world: World, family: str
) -> None:
    """``apm install --ssh host:8443/owner/repo`` (the argument form) validates and clones
    over SSH on port 22: the install-time validation probe never asks for 8443."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"{host}:{_HTTPS_PORT}/{_SLUG}")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    result, targets = _run(
        world,
        ["install", "--ssh", "--policy", str(policy), f"{host}:{_HTTPS_PORT}/{_SLUG}"],
    )

    output = _output(result)
    calls = _ssh_calls(log)
    assert calls, output
    assert _ssh_ports(calls) == {22}, (calls, output)
    assert result.returncode == 0, output
    _only_host(host, targets, calls)
    assert output.isascii(), output


@pytest.mark.parametrize("family", ["generic", "ghes"])
def test_ssh_flag_resolves_a_semver_range_on_the_default_ssh_port(
    lifecycle_world: World, family: str
) -> None:
    """A version range on an HTTPS-port shorthand, installed with ``--ssh``, lists the
    tags over SSH on port 22, never on 8443, and locks the matching tag."""
    world = lifecycle_world
    host = _FAMILIES[family]
    log, policy = _world(world, family, f"{host}:{_HTTPS_PORT}/{_SLUG}#^1.0.0")

    result, targets = _run(world, ["install", "--ssh", "--policy", str(policy)])

    output = _output(result)
    calls = _ssh_calls(log)
    assert calls, output
    assert _ssh_ports(calls) == {22}, (calls, output)
    assert result.returncode == 0, output
    assert "v1.0.0" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
    _only_host(host, targets, calls)
