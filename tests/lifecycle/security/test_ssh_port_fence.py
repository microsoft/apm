"""Without the fallback flag nothing HTTPS reaches an SSH port, and with it the retry is anonymous (#7269).

An ``ssh://HOST:2222`` dependency names an SSH port. Only the opt-in
``--allow-protocol-fallback`` retry may use HTTPS on that port, and it is anonymous:
no value configured for the host (environment, Azure CLI sign-in, Git helper answer
or ``~/.netrc`` entry) reaches ``HOST:2222``.

CELL. {Azure DevOps (env), Azure DevOps (az), GitLab, GHES, generic} x
{apm.yml install, install --update, install <ssh-url>} x {fallback on, off} x
{key refused, accepted}. The world serves HOST:2222, so every header is visible
(nothing here refuses that port). Each configured source carries its own value,
so a failure names the source that reached the port.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.security.test_policy_discovery_remote_port import (
    _SENTINEL,
    _output,
    _route_through,
)
from tests.lifecycle.security.test_ported_origin_requests import (
    _ADO_KIT,
    _ADO_ORG,
    _BUNDLE,
    _BUNDLE_SKILL,
    _GHES,
    _KIT,
    _PROMPT,
    _ado_ssh_world,
    _publish_kit,
    _refuse_ssh,
    _serve_over_ssh,
)
from tests.lifecycle.world import World
from tests.lifecycle.world.scopes import login_azure
from tests.lifecycle.world.services import ADO_BEARER, ADO_HOST, HOST_ALIASES
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.host_split_proxy import HostSplitProxy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-host-reference-coordinates", "P-INV-I7"),
]

_SSH_PORT = 2222
_HELPER_VALUE = "LifecycleFenceHelperAnswerFor2222"
_NETRC_VALUE = "LifecycleFenceNetrcValueFor2222"

# family -> (host, repository path after the port)
_FAMILIES = {
    "ado-env": (ADO_HOST, f"{_ADO_ORG}/lifecycle/adokit"),
    "ado-az": (ADO_HOST, f"{_ADO_ORG}/lifecycle/adokit"),
    "ghes": (_GHES, _ADO_KIT),
    "gitlab": (HOST_ALIASES["gitlab"][0], _ADO_KIT),
    "generic": (HOST_ALIASES["generic"][0], _ADO_KIT),
}


def _remote(family: str) -> str:
    host, path = _FAMILIES[family]
    return f"ssh://git@{host}:{_SSH_PORT}/{path}"


def _arm_sources(world: World, family: str) -> dict[str, str]:
    """Configure every source for the family's host; return name -> configured value."""
    host, _ = _FAMILIES[family]
    world.env["GITHUB_APM_PAT"] = _SENTINEL
    world.env["GITLAB_APM_PAT"] = _SENTINEL
    world.env["ADO_APM_PAT"] = _SENTINEL
    configured = {"env": _SENTINEL, "helper": _HELPER_VALUE, "netrc": _NETRC_VALUE}
    if family == "ghes":
        world.env["GITHUB_HOST"] = _GHES
    if family == "ado-az":
        del world.env["ADO_APM_PAT"]
        login_azure(world)
        configured["az-bearer"] = ADO_BEARER
    with Path(world.env["GIT_CONFIG_GLOBAL"]).open("a", encoding="ascii") as config:
        config.write(
            f'[credential "https://{host}:{_SSH_PORT}"]\n'
            '\thelper = "!f() { echo username=x; '
            f'echo password={_HELPER_VALUE}; }}; f"\n'
        )
    netrc = Path(world.env["HOME"]) / ".netrc"
    netrc.write_text(f"machine {host} login x password {_NETRC_VALUE}\n", encoding="ascii")
    netrc.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return configured


def _used_ssh_port(calls: str, host: str) -> bool:
    """The SSH calls name the declared port. Azure DevOps' SSH URL carries no port
    until #7302 lands, so for it the calls only have to exist."""
    if host == ADO_HOST:
        return bool(calls.strip())
    return f" -p {_SSH_PORT} " in f" {calls} "


def _challenge_ssh_port(world: World, host: str) -> None:
    """HTTPS on HOST:2222 answers 401 with a Basic challenge, so any helper, netrc
    entry or sign-in that is not fenced would answer it (W2)."""
    world.services.script(
        host,
        "/",
        401,
        {"Content-Type": "text/plain", "WWW-Authenticate": 'Basic realm="lifecycle"'},
        b"",
        when=lambda request: request.port == _SSH_PORT,
    )


def _declare(world: World, entries: list[object]) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = entries
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _state(world: World) -> dict[str, bytes | None]:
    """The project's top-level entries, with the bytes of each file."""
    return {
        path.name: path.read_bytes() if path.is_file() else None
        for path in sorted(world.project.iterdir())
    }


def _run(world: World, argv: list[str]) -> tuple[CommandResult, list[str]]:
    """Run *argv* behind a front proxy; return the result and every CONNECT target."""
    world.services.proxy.clear()
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    saved = dict(world.env)
    _route_through(world, proxy)
    try:
        return driver.run(world, argv), proxy.targets
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(saved)


def _at_ssh_port(world: World, host: str) -> list[str]:
    """Each request answered on HOST:2222, with its header names (evidence)."""
    return [
        f"{request.method} {unquote(request.path)} {sorted(k for k, _ in request.headers)}"
        for request in world.services.proxy.requests_to(host, port=_SSH_PORT)
    ]


def _reached(world: World, host: str, configured: dict[str, str]) -> set[str]:
    """Names of the sources whose value reached HOST:2222."""
    authority = f"{host}:{_SSH_PORT}"
    return {
        name
        for name, value in configured.items()
        if authority in world.services.proxy.authorities_receiving(value)
    }


def _verb_argv(world: World, family: str, verb: str) -> list[str]:
    """Declare the family's dependency for *verb*; return the command's argv."""
    if verb == "argument":
        _declare(world, [])
        return ["install", _remote(family)]
    _declare(world, [_remote(family)])
    return ["install", "--update"] if verb == "update" else ["install"]


_VERBS = ("install", "update", "argument")


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_a_fallback_retry_on_an_ssh_port_is_anonymous(
    lifecycle_world: World, family: str, verb: str
) -> None:
    """F1 / N1: the SSH key is refused and ``--allow-protocol-fallback`` is given, so
    APM may retry over HTTPS on HOST:2222. No environment value, ``az`` sign-in, helper
    answer or netrc entry reaches HOST:2222, for the manifest install, ``--update`` and the
    ``apm install <ssh url>`` argument path (its validation runs first)."""
    world = lifecycle_world
    host, _ = _FAMILIES[family]
    ssh_log = _ado_ssh_world(world, _remote(family))
    configured = _arm_sources(world, family)
    _challenge_ssh_port(world, host)
    refused_log = _refuse_ssh(world)
    argv = _verb_argv(world, family, verb)
    before = _state(world)

    result, _targets = _run(world, [*argv, "--allow-protocol-fallback"])

    output = _output(result)
    evidence = (_at_ssh_port(world, host), output)
    assert _at_ssh_port(world, host), output  # the fallback did reach HOST:2222
    assert _reached(world, host, configured) == set(), evidence
    assert all(value not in output for value in configured.values()), output
    assert output.count("Protocol fallback:") <= 1, output
    refused = refused_log.read_text(encoding="ascii")
    assert _used_ssh_port(refused, host), (refused, output)
    assert not ssh_log.read_text(encoding="ascii").strip(), output
    if result.returncode != 0:
        assert _state(world) == before, output


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_an_argument_fallback_to_an_open_ssh_port_sends_nothing_configured(
    lifecycle_world: World, family: str
) -> None:
    """B3: ``apm install <ssh url> --allow-protocol-fallback`` with the key refused and
    HOST:2222 answering HTTPS WITHOUT a challenge: nothing configured is sent
    proactively on any request that reaches HOST:2222."""
    world = lifecycle_world
    host, _ = _FAMILIES[family]
    _ado_ssh_world(world, _remote(family))
    configured = _arm_sources(world, family)
    refused_log = _refuse_ssh(world)
    argv = _verb_argv(world, family, "argument")

    result, _targets = _run(world, [*argv, "--allow-protocol-fallback", "--verbose"])

    output = _output(result)
    assert _reached(world, host, configured) == set(), (_at_ssh_port(world, host), output)
    assert all(value not in output for value in configured.values()), output
    assert refused_log.read_text(encoding="ascii").strip(), output


@pytest.mark.parametrize("verb", ("install", "argument"))
@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_without_the_fallback_flag_a_refused_key_sends_nothing_to_the_ssh_port(
    lifecycle_world: World, family: str, verb: str
) -> None:
    """N2: the SSH key is refused and no fallback flag is given. The command fails
    with the project unchanged, and no request at all goes to https://HOST:2222."""
    world = lifecycle_world
    host, _ = _FAMILIES[family]
    _ado_ssh_world(world, _remote(family))
    configured = _arm_sources(world, family)
    _refuse_ssh(world)
    argv = _verb_argv(world, family, verb)
    before = _state(world)

    result, targets = _run(world, argv)

    output = _output(result)
    authority = f"{host}:{_SSH_PORT}"
    assert authority not in targets, (targets, _at_ssh_port(world, host), output)
    assert _at_ssh_port(world, host) == [], output
    assert _reached(world, host, configured) == set(), output
    assert result.returncode != 0, output
    assert _state(world) == before, output
    assert all(value not in output for value in configured.values()), output


@pytest.mark.parametrize("family", ("generic", "ghes", "gitlab"))
def test_an_https_dependency_on_an_ssh_declared_port_is_anonymous(
    lifecycle_world: World, family: str
) -> None:
    """G7: ``ssh://HOST:2222`` and an ``https://HOST:2222`` dependency in one manifest.
    The https one names a port an ssh:// source declared, so every request to HOST:2222
    is anonymous: nothing configured for the host reaches it (fail closed)."""
    world = lifecycle_world
    host, path = _FAMILIES[family]
    _ado_ssh_world(world, _remote(family))
    configured = _arm_sources(world, family)
    sibling = f"{path.rsplit('/', 1)[0]}/fencekit"
    _declare(world, [_remote(family), f"https://{host}:{_SSH_PORT}/{sibling}"])
    before = _state(world)

    result, _targets = _run(world, ["install"])

    output = _output(result)
    assert _reached(world, host, configured) == set(), (_at_ssh_port(world, host), output)
    for value in configured.values():
        assert value not in result.stdout and value not in result.stderr, output
    if result.returncode != 0:
        assert _state(world) == before, output


@pytest.mark.parametrize("family", ("ado-env", "ghes", "gitlab", "generic"))
def test_an_accepted_key_installs_over_ssh_alone(lifecycle_world: World, family: str) -> None:
    """N2: the SSH key is accepted and no fallback flag is given. A whole-repository
    ``ssh://HOST:2222`` dependency installs over SSH with no request to
    https://HOST:2222."""
    world = lifecycle_world
    host, _ = _FAMILIES[family]
    ssh_log = _ado_ssh_world(world, _remote(family))
    configured = _arm_sources(world, family)

    result, targets = _run(world, ["install"])

    output = _output(result)
    assert result.returncode == 0, output
    assert "adokit" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
    assert f"{host}:{_SSH_PORT}" not in targets, (targets, _at_ssh_port(world, host), output)
    assert _at_ssh_port(world, host) == [], output
    assert _reached(world, host, configured) == set(), output
    assert _used_ssh_port(ssh_log.read_text(encoding="ascii"), host), output


def test_an_accepted_key_virtual_subdirectory_installs_with_no_https_on_its_ssh_port(
    lifecycle_world: World,
) -> None:
    """N2 (a): a GHES virtual subdirectory declared from ``ssh://HOST:2222`` with
    ``path:`` installs over SSH; its API reads go to HOST:443, and nothing (the
    persistent cache's remote included) goes to https://HOST:2222. Red on 3cb2c62d:
    one CONNECT to HOST:2222."""
    world = lifecycle_world
    _publish_kit(world)
    listing = [{"type": "dir", "name": "skills", "path": f"{_BUNDLE}/skills"}]
    world.services.script(
        _GHES,
        f"/api/v3/repos/{_KIT}/contents/{_BUNDLE}",
        200,
        {"Content-Type": "application/json"},
        json.dumps(listing).encode("ascii"),
        when=lambda request: unquote(request.path).endswith(f"/contents/{_BUNDLE}"),
    )
    configured = _arm_sources(world, "ghes")
    ssh_log = _serve_over_ssh(world, world.services.served_repository(_KIT))
    entry = {"git": f"ssh://git@{_GHES}:{_SSH_PORT}/{_KIT}.git", "path": _BUNDLE}
    _declare(world, [entry])

    result, targets = _run(world, ["install"])

    output = _output(result)
    assert result.returncode == 0, output
    assert (world.project / ".agents" / "skills" / _BUNDLE_SKILL / "SKILL.md").is_file(), output
    assert f"{_GHES}:{_SSH_PORT}" not in targets, (targets, _at_ssh_port(world, _GHES), output)
    assert _at_ssh_port(world, _GHES) == [], output
    assert _reached(world, _GHES, configured) == set(), output
    ssh_calls = ssh_log.read_text(encoding="ascii").splitlines()
    assert ssh_calls, output
    assert all(f" -p {_SSH_PORT} " in f" {call} " for call in ssh_calls), ssh_calls


@pytest.mark.parametrize(
    ("status", "headers"),
    [(404, {}), (401, {"WWW-Authenticate": 'Basic realm="lifecycle"'})],
    ids=["404", "401"],
)
def test_an_update_of_an_ado_ssh_dependency_sends_nothing_to_its_ssh_port(
    lifecycle_world: World, status: int, headers: dict[str, str]
) -> None:
    """N2 (b): ``apm install --update`` of an Azure DevOps ``ssh://HOST:2222``
    dependency with the key accepted validates over SSH: no request (anonymous or
    not) goes to https://HOST:2222, whatever that port would answer. Red on 3cb2c62d:
    two GETs of info/refs on HOST:2222."""
    world = lifecycle_world
    ssh_log = _ado_ssh_world(world, _remote("ado-env"))
    configured = _arm_sources(world, "ado-env")
    world.services.script(
        ADO_HOST,
        "/",
        status,
        {"Content-Type": "text/plain", **headers},
        b"",
        when=lambda request: request.port == _SSH_PORT,
    )

    result, targets = _run(world, ["install", "--update"])

    output = _output(result)
    assert result.returncode == 0, output
    assert "adokit" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), output
    assert f"{ADO_HOST}:{_SSH_PORT}" not in targets, (
        targets,
        _at_ssh_port(world, ADO_HOST),
        output,
    )
    assert _at_ssh_port(world, ADO_HOST) == [], output
    assert _reached(world, ADO_HOST, configured) == set(), output
    assert _used_ssh_port(ssh_log.read_text(encoding="ascii"), ADO_HOST), output


@pytest.mark.parametrize("verb", ("install", "update"))
def test_an_ado_ssh_virtual_path_fallback_sends_nothing_configured_to_its_ssh_port(
    lifecycle_world: World, verb: str
) -> None:
    """C1: an Azure DevOps virtual path declared from ``ssh://HOST:2222``, key refused,
    ``--allow-protocol-fallback`` given, HOST:2222 challenging with 401. No request, and
    so no environment value, helper answer or netrc entry, reaches HOST:2222; the
    fallback notice prints at most once and a failed install changes nothing."""
    world = lifecycle_world
    remote = f"ssh://git@{ADO_HOST}:{_SSH_PORT}/{_ADO_ORG}/lifecycle/adokit"
    _ado_ssh_world(world, {"git": remote, "path": _PROMPT})
    configured = _arm_sources(world, "ado-env")
    _challenge_ssh_port(world, ADO_HOST)
    refused_log = _refuse_ssh(world)
    before = _state(world)
    argv = ["install", "--update"] if verb == "update" else ["install"]

    result, _targets = _run(world, [*argv, "--allow-protocol-fallback"])

    output = _output(result)
    # The ref listing is strict: after the refused SSH call nothing goes to HOST:2222.
    assert _at_ssh_port(world, ADO_HOST) == [], output
    assert _reached(world, ADO_HOST, configured) == set(), output
    assert all(value not in output for value in configured.values()), output
    assert output.count("Protocol fallback:") <= 1, output
    assert refused_log.read_text(encoding="ascii").strip(), output
    if result.returncode != 0:
        assert _state(world) == before, output
