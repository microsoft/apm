"""Requests for a resource on a non-default port stay on that port (#7236).

PROMISE: P-OWN-host-reference-coordinates -- a dependency on a GitHub
Enterprise Server origin with a non-default HTTPS port is validated and fetched
on that exact origin: the Contents API directory probe of a virtual
subdirectory (``apm install https://host:8443/owner/repo/tree/main/<dir>``)
and the Contents API read of a virtual file (``git: https://host:8443/...``
plus ``path:`` in apm.yml) go to ``host:8443``, never to ``host:443``
(source: the #7236 scope record).
PROMISE: P-OWN-marketplace-catalog-origin -- a marketplace registered from
``https://host:8443/owner/repo`` is read on ``host:8443``: its catalog
(``marketplace add``) and, in ``marketplace audit``, every plugin ``apm.yml`` it
lists on its own host.
PROMISE: P-OWN-policy-outcome-routing -- an Azure DevOps leaf policy on a
non-default port reads its ``extends:`` parent on the leaf's port, so the
parent's deny is enforced.

CELL. OP {install virtual-subdirectory, install virtual-file, marketplace add,
marketplace audit, install under an extended ADO policy} x origin port 8443.
Every connection goes through a local front proxy that records each CONNECT
target with its port and refuses ``host:443``, as a server that serves only
8443 does. Each request APM builds for the host carries the configured
``_SENTINEL`` header value and arrives on ``host:8443``; no other host sees it.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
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
from tests.lifecycle.world import World
from tests.lifecycle.world.services import ADO_HOST, DENIED_PACKAGE, HOST_ALIASES, ORG
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.host_split_proxy import HostSplitProxy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OWN-host-reference-coordinates",
        "P-OWN-marketplace-catalog-origin",
        "P-OWN-policy-outcome-routing",
    ),
]

_GHES = HOST_ALIASES["ghes"][0]
_PORT = 8443
_KIT = "ported7236/kit"
_MARKET = "ported7236/market"
_MARKET_NAME = "ported-market"
_PROMPT = "prompts/review.prompt.md"
_BUNDLE = "bundle"
_BUNDLE_SKILL = "ported-skill"
_ADO_ORG = "ported7236-ado"


def _publish_kit(world: World) -> None:
    """Serve one repository holding a prompt file and a marker-less skill bundle."""
    tree = world.root / "ported-kit"
    prompt = tree / _PROMPT
    prompt.parent.mkdir(parents=True)
    prompt.write_text("---\ndescription: review\n---\n\nReview the change.\n", encoding="ascii")
    skill = tree / _BUNDLE / "skills" / _BUNDLE_SKILL / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        f"---\nname: {_BUNDLE_SKILL}\ndescription: Ported skill.\n---\n\nUse it.\n",
        encoding="ascii",
    )
    world.services.publish(_KIT, tree)


def _publish_market(world: World) -> None:
    tree = world.root / "ported-market"
    catalog = tree / ".claude-plugin" / "marketplace.json"
    catalog.parent.mkdir(parents=True)
    document = {
        "name": _MARKET_NAME,
        "owner": {"name": "Ported"},
        "plugins": [
            {
                "name": "p-skill",
                "description": "Ported plugin",
                "source": {"source": "github", "repo": f"{ORG}/p-skill", "ref": "v1.0.0"},
            }
        ],
    }
    catalog.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
    world.services.publish(_MARKET, tree)


def _on_ghes(world: World) -> None:
    world.env["GITHUB_APM_PAT"] = _SENTINEL
    world.env["GITHUB_HOST"] = _GHES


def _declare(world: World, path: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    entry = {"git": f"https://{_GHES}:{_PORT}/{_KIT}.git", "path": path}
    data["dependencies"]["apm"] = [entry]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _serve_over_ssh(world: World, bare: Path) -> Path:
    """Answer ``ssh`` for the world's git host from *bare*; return the call log.

    The world has no SSH server: an ``ssh`` on PATH records its arguments (the
    port git asked for included) and runs ``git upload-pack`` on *bare*.
    """
    shim = world.root / "ssh-shim"
    shim.mkdir()
    log = world.root / "ssh-calls.log"
    log.write_text("", encoding="ascii")
    script = shim / "ssh"
    lines = [
        "#!/bin/sh",
        f"printf '%s\\n' \"$*\" >> '{log}'",
        "for last; do :; done",
        'case "$last" in',
        f"  git-upload-pack*) exec git upload-pack '{bare}' ;;",
        "esac",
        "exit 1",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="ascii")
    script.chmod(0o755)
    world.env["PATH"] = f"{shim}{os.pathsep}{world.env['PATH']}"
    world.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    return log


@contextmanager
def _refusing_443(world: World, host: str) -> Iterator[HostSplitProxy]:
    """Route the commands run inside through a proxy that refuses *host*:443."""
    before = dict(world.env)
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=(f"{host}:443",))
    _route_through(world, proxy)
    try:
        yield proxy
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(before)


def _run_refusing_443(
    world: World, host: str, argv: list[str]
) -> tuple[CommandResult, HostSplitProxy]:
    with _refusing_443(world, host) as proxy:
        return driver.run(world, argv), proxy


def _ports(proxy: HostSplitProxy, host: str) -> set[str]:
    return {target for target in proxy.targets if target.startswith(f"{host}:")}


def _carrying(world: World, host: str, path_suffix: str) -> list[str]:
    """Paths of requests to *host* ending in *path_suffix* that carry the sentinel."""
    return [
        unquote(request.path)
        for request in world.services.proxy.requests_to(host)
        if unquote(request.path).endswith(path_suffix)
        and any(_SENTINEL in value for value in request.header_values())
    ]


def test_a_ported_virtual_subdirectory_is_probed_on_its_port(lifecycle_world: World) -> None:
    """Red on main: the Contents API directory probe of the marker-less subdirectory
    went to host:443, so the dependency was never confirmed. Here the probe reaches
    host:8443 and the bundle's skill deploys."""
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
    _on_ghes(world)
    page = f"https://{_GHES}:{_PORT}/{_KIT}/tree/main/{_BUNDLE}"
    result, proxy = _run_refusing_443(world, _GHES, ["install", page])

    output = _output(result)
    assert _ports(proxy, _GHES) == {f"{_GHES}:{_PORT}"}, (proxy.targets, output)
    assert result.returncode == 0, output
    assert (world.project / ".agents" / "skills" / _BUNDLE_SKILL / "SKILL.md").is_file(), output
    assert _carrying(world, _GHES, f"/contents/{_BUNDLE}"), world.services.egress_log()
    assert world.services.proxy.hosts_receiving(_SENTINEL) == {_GHES}
    assert _SENTINEL not in output


def test_a_ported_virtual_file_is_read_on_its_port(lifecycle_world: World) -> None:
    """Red on main: the Contents API read of the prompt file went to host:443. Here it
    reaches host:8443 and the prompt deploys."""
    world = lifecycle_world
    _publish_kit(world)
    _on_ghes(world)
    _declare(world, _PROMPT)
    result, proxy = _run_refusing_443(world, _GHES, ["install"])

    output = _output(result)
    assert _ports(proxy, _GHES) == {f"{_GHES}:{_PORT}"}, proxy.targets
    assert result.returncode == 0, output
    assert (world.project / ".github" / "prompts" / "review.prompt.md").is_file(), output
    assert _carrying(world, _GHES, f"/contents/{_PROMPT}"), world.services.egress_log()
    assert world.services.proxy.hosts_receiving(_SENTINEL) == {_GHES}
    assert _SENTINEL not in output


def test_a_ported_marketplace_catalog_is_read_on_its_port(lifecycle_world: World) -> None:
    """Red on main: ``marketplace add`` read the catalog through the API on host:443.
    Here the catalog is read on host:8443 and its plugin is listed."""
    world = lifecycle_world
    _publish_market(world)
    _on_ghes(world)
    url = f"https://{_GHES}:{_PORT}/{_MARKET}"
    with _refusing_443(world, _GHES) as proxy:
        result = driver.run(world, ["marketplace", "add", url])
        browsed = driver.run(world, ["marketplace", "browse", _MARKET_NAME])

    output = _output(result) + _output(browsed)
    assert _ports(proxy, _GHES) == {f"{_GHES}:{_PORT}"}, proxy.targets
    assert result.returncode == 0, output
    assert browsed.returncode == 0, output
    assert "p-skill" in _output(browsed), output
    assert _carrying(world, _GHES, "/marketplace.json"), world.services.egress_log()
    assert world.services.proxy.hosts_receiving(_SENTINEL) == {_GHES}
    assert _SENTINEL not in output


def test_a_ported_marketplace_audit_reads_plugins_on_its_port(lifecycle_world: World) -> None:
    """Red on main: ``marketplace audit`` read each plugin ``apm.yml`` on host:443. Here
    the plugin manifest on the marketplace's own host is read on host:8443."""
    world = lifecycle_world
    _publish_market(world)
    _on_ghes(world)
    added = driver.run(world, ["marketplace", "add", f"https://{_GHES}:{_PORT}/{_MARKET}"])
    assert added.returncode == 0, _output(added)
    world.services.proxy.clear()
    result, proxy = _run_refusing_443(world, _GHES, ["marketplace", "audit", _MARKET_NAME])

    output = _output(result)
    assert _ports(proxy, _GHES) == {f"{_GHES}:{_PORT}"}, proxy.targets
    assert result.returncode == 0, output
    assert _carrying(world, _GHES, "/contents/apm.yml"), world.services.egress_log()
    assert world.services.proxy.hosts_receiving(_SENTINEL) == {_GHES}
    assert _SENTINEL not in output


def _publish_ado_chain(world: World) -> None:
    """An ADO org policy that extends ``apm/parent-policy``, whose deny names p-exec."""
    trees = world.root / "ported-ado"
    leaf = {"name": "ported-leaf", "version": "1.0", "enforcement": "block"}
    leaf["extends"] = "apm/parent-policy"
    parent = {
        "name": "ported-parent",
        "version": "1.0",
        "enforcement": "block",
        "dependencies": {"deny": [f"**/{DENIED_PACKAGE}", f"{ORG}/{DENIED_PACKAGE}"]},
    }
    for repo, document in ((".github", leaf), ("parent-policy", parent)):
        tree = trees / repo.lstrip(".")
        tree.mkdir(parents=True)
        (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
        world.services.publish(f"{_ADO_ORG}/{repo}", tree)


def test_a_ported_ado_leaf_reads_its_extends_parent_on_its_port(lifecycle_world: World) -> None:
    """Red on main: the leaf's ``extends:`` parent was read on dev.azure.com:443. Here it
    is read on the leaf's port, its deny applies, and nothing reaches 443."""
    world = lifecycle_world
    _publish_ado_chain(world)
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remote = f"https://{ADO_HOST}:{_PORT}/{_ADO_ORG}/lifecycle/_git/consumer"
    subprocess.run((*git, "remote", "remove", "origin"), env=world.env, check=False)
    subprocess.run((*git, "remote", "add", "origin", remote), env=world.env, check=True)
    world.env["ADO_APM_PAT"] = _SENTINEL
    spec = world.packages[DENIED_PACKAGE].spec
    result, proxy = _run_refusing_443(world, ADO_HOST, ["install", spec])

    output = _output(result)
    assert _ports(proxy, ADO_HOST) == {f"{ADO_HOST}:{_PORT}"}, proxy.targets
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    assert _carrying(world, ADO_HOST, "/parent-policy/items"), world.services.egress_log()
    assert world.services.proxy.hosts_receiving(_SENTINEL) == {ADO_HOST}
    assert _SENTINEL not in output


@pytest.mark.parametrize(
    ("path", "deployed", "read"),
    [
        (_PROMPT, ".github/prompts/review.prompt.md", f"/contents/{_PROMPT}"),
        (_BUNDLE, f".agents/skills/{_BUNDLE_SKILL}/SKILL.md", f"/{_KIT}/git-upload-pack"),
    ],
    ids=["virtual-file", "virtual-subdirectory"],
)
def test_an_ssh_dependency_reads_its_api_on_the_https_port(
    lifecycle_world: World, path: str, deployed: str, read: str
) -> None:
    """#7253: a dependency declared from ``ssh://host:2222`` with ``path:`` clones over
    SSH on port 2222, and its API reads (the Contents API, the directory probe) go to
    the default HTTPS port. The virtual-subdirectory case is red on main (the install
    took the SSH port for its HTTPS origin); the virtual-file case is red on the
    port-aware send sites without the SSH rule."""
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
    _on_ghes(world)
    ssh_log = _serve_over_ssh(world, world.services.served_repository(_KIT))
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [{"git": f"ssh://git@{_GHES}:2222/{_KIT}.git", "path": path}]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=(f"{_GHES}:2222",))
    before = dict(world.env)
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install"])
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(before)

    output = _output(result)
    # API reads use the HTTPS origin; Git over HTTPS may try the refused SSH port.
    assert f"{_GHES}:443" in _ports(proxy, _GHES), (proxy.targets, output)
    assert _ports(proxy, _GHES) <= {f"{_GHES}:443", f"{_GHES}:2222"}, proxy.targets
    assert result.returncode == 0, output
    assert (world.project / deployed).is_file(), output
    reads = [unquote(request.path) for request in world.services.proxy.requests_to(_GHES)]
    assert any(path.endswith(read) for path in reads), reads
    ssh_calls = ssh_log.read_text(encoding="ascii").splitlines()
    assert ssh_calls, output
    assert all(" -p 2222 " in f" {call} " for call in ssh_calls), ssh_calls


def test_an_ssh_marketplace_audit_reads_plugins_on_the_https_port(
    lifecycle_world: World,
) -> None:
    """A marketplace added from ``ssh://host:2222`` is cloned over SSH on 2222, and
    ``marketplace audit`` reads its plugins' manifests on the default HTTPS port:
    nothing opens https://host:2222. Red on 362045b4 (the audit read took the
    marketplace's SSH port)."""
    world = lifecycle_world
    _publish_market(world)
    _on_ghes(world)
    ssh_log = _serve_over_ssh(world, world.services.served_repository(_MARKET))
    added = driver.run(world, ["marketplace", "add", f"ssh://git@{_GHES}:2222/{_MARKET}.git"])
    assert added.returncode == 0, _output(added)
    world.services.proxy.clear()
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=(f"{_GHES}:2222",))
    before = dict(world.env)
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["marketplace", "audit", _MARKET_NAME])
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(before)

    output = _output(result)
    assert f"{_GHES}:2222" not in proxy.targets, (proxy.targets, output)
    assert result.returncode == 0, output
    reads = [unquote(request.path) for request in world.services.proxy.requests_to(_GHES)]
    assert any(path.endswith("/contents/apm.yml") for path in reads), reads
    assert all(" -p 2222 " in f" {call} " for call in ssh_log.read_text().splitlines())


_HELPER_ANSWER = "LifecycleHelperAnswerForPort2222"


def test_an_ssh_dependency_cache_fetch_uses_its_https_origin_answer(
    lifecycle_world: World,
) -> None:
    """The persistent cache of an ``ssh://host:2222`` dependency may fetch
    https://host:2222 (the canonical URL keeps the declared port), and that request
    is anonymous: the answer configured for https://host:2222 reaches no
    host. Red on 362045b4."""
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
    world.env["GITHUB_HOST"] = _GHES
    world.env.pop("GITHUB_APM_PAT", None)
    with Path(world.env["GIT_CONFIG_GLOBAL"]).open("a", encoding="ascii") as config:
        config.write(
            f'[credential "https://{_GHES}:2222"]\n'
            '\thelper = "!f() { echo username=x; '
            f'echo password={_HELPER_ANSWER}; }}; f"\n'
        )
    _serve_over_ssh(world, world.services.served_repository(_KIT))
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [{"git": f"ssh://git@{_GHES}:2222/{_KIT}.git", "path": _BUNDLE}]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    before = dict(world.env)
    _route_through(world, proxy)
    try:
        result = driver.run(world, ["install"])
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(before)

    output = _output(result)
    assert result.returncode == 0, output
    assert (world.project / ".agents" / "skills" / _BUNDLE_SKILL / "SKILL.md").is_file(), output
    assert world.services.proxy.hosts_receiving(_HELPER_ANSWER) == set()
    assert _HELPER_ANSWER not in output


_ADO_KIT = f"{_ADO_ORG}/adokit"


def _ado_ssh_world(world: World, entry: object) -> Path:
    """Serve ``_ADO_KIT`` over the SSH shim and declare *entry*; return the ssh call log."""
    tree = world.root / "ado-kit"
    prompt = tree / _PROMPT
    prompt.parent.mkdir(parents=True)
    prompt.write_text("---\ndescription: review\n---\n\nReview the change.\n", encoding="ascii")
    (tree / "apm.yml").write_text("name: adokit\nversion: 1.0.0\n", encoding="ascii")
    packaged = tree / ".apm" / "prompts" / "review.prompt.md"
    packaged.parent.mkdir(parents=True)
    packaged.write_text(prompt.read_text(encoding="ascii"), encoding="ascii")
    world.services.publish(_ADO_KIT, tree)
    world.env["ADO_APM_PAT"] = _SENTINEL
    log = _serve_over_ssh(world, world.services.served_repository(_ADO_KIT))
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [entry]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return log


def _run_refusing_2222(world: World, argv: list[str]) -> tuple[CommandResult, HostSplitProxy]:
    refused = (f"{ADO_HOST}:2222", f"ssh.{ADO_HOST}:2222")
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "", refused=refused)
    before = dict(world.env)
    _route_through(world, proxy)
    try:
        return driver.run(world, argv), proxy
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(before)


def test_an_ado_ssh_virtual_file_is_read_on_the_https_port(lifecycle_world: World) -> None:
    """An Azure DevOps virtual file declared from ``ssh://dev.azure.com:2222`` is
    read through the Items API on the default HTTPS port: nothing opens host:2222
    over HTTPS and the configured value reaches only dev.azure.com. Red on
    1a314132 (the Items API read took the SSH port)."""
    world = lifecycle_world
    remote = f"ssh://git@{ADO_HOST}:2222/{_ADO_ORG}/lifecycle/adokit"
    _ado_ssh_world(world, {"git": remote, "path": _PROMPT})
    result, proxy = _run_refusing_2222(world, ["install"])

    output = _output(result)
    assert f"{ADO_HOST}:443" in proxy.targets, proxy.targets
    assert result.returncode == 0, output
    assert (world.project / ".github" / "prompts" / "review.prompt.md").is_file(), output
    assert world.services.proxy.hosts_receiving(_SENTINEL) <= {ADO_HOST}
    assert _SENTINEL not in output


def test_an_update_probes_an_ado_ssh_dependency_over_ssh(lifecycle_world: World) -> None:
    """``apm install --update`` probes an explicit ``ssh://`` Azure DevOps dependency over
    SSH, as its install does: no HTTPS request goes to its SSH port. Red on 1a314132
    (the pre-flight probed https://host:2222)."""
    world = lifecycle_world
    remote = f"ssh://git@{ADO_HOST}:2222/{_ADO_ORG}/lifecycle/adokit"
    ssh_log = _ado_ssh_world(world, remote)
    result, proxy = _run_refusing_2222(world, ["install", "--update"])

    output = _output(result)
    assert f"{ADO_HOST}:443" not in proxy.targets, proxy.targets
    assert result.returncode == 0, output
    assert ssh_log.read_text(encoding="ascii").strip(), output
    assert world.services.proxy.hosts_receiving(_SENTINEL) <= {ADO_HOST}
    assert _SENTINEL not in output


def _refuse_ssh(world: World) -> Path:
    """An ``ssh`` on PATH that records its arguments and refuses every key."""
    shim = world.root / "ssh-refusing"
    shim.mkdir()
    log = world.root / "ssh-refused.log"
    log.write_text("", encoding="ascii")
    script = shim / "ssh"
    lines = [
        "#!/bin/sh",
        f"printf '%s\\n' \"$*\" >> '{log}'",
        "echo 'git@host: Permission denied (publickey).' >&2",
        "exit 255",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="ascii")
    script.chmod(0o755)
    world.env["PATH"] = f"{shim}{os.pathsep}{world.env['PATH']}"
    world.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    return log


_FALLBACK_HOSTS = {
    "azure-devops": (ADO_HOST, f"{_ADO_ORG}/lifecycle/adokit"),
    "ghes": (_GHES, f"{_ADO_ORG}/adokit"),
    "gitlab": (HOST_ALIASES["gitlab"][0], f"{_ADO_ORG}/adokit"),
    "generic": (HOST_ALIASES["generic"][0], f"{_ADO_ORG}/adokit"),
}


@pytest.mark.parametrize("argv", [["install"], ["install", "--update"]], ids=["install", "update"])
@pytest.mark.parametrize("family", sorted(_FALLBACK_HOSTS))
def test_a_protocol_fallback_on_an_ssh_port_is_anonymous(
    lifecycle_world: World, family: str, argv: list[str]
) -> None:
    """An ``ssh://host:2222`` dependency whose SSH key is refused, installed with
    ``--allow-protocol-fallback``, retries over HTTPS on the declared port (the
    documented fallback) and that request is anonymous: nothing configured for the
    host, from the environment or a Git helper, reaches it. Red on ecf055db for the
    Azure DevOps, GitLab and GHES cases (the configured value reached host:2222)."""
    world = lifecycle_world
    host, path = _FALLBACK_HOSTS[family]
    _ado_ssh_world(world, f"ssh://git@{host}:2222/{path}")
    world.services.proxy.clear()
    world.env["GITHUB_APM_PAT"] = _SENTINEL
    world.env["GITLAB_APM_PAT"] = _SENTINEL
    world.env["ADO_APM_PAT"] = _SENTINEL
    if family == "ghes":
        world.env["GITHUB_HOST"] = _GHES
    with Path(world.env["GIT_CONFIG_GLOBAL"]).open("a", encoding="ascii") as config:
        config.write(
            f'[credential "https://{host}:2222"]\n'
            '\thelper = "!f() { echo username=x; '
            f'echo password={_SENTINEL}; }}; f"\n'
        )
    ssh_log = _refuse_ssh(world)
    before = sorted(p.name for p in world.project.iterdir())
    proxy = HostSplitProxy(world.env["HTTPS_PROXY"], "")
    saved = dict(world.env)
    _route_through(world, proxy)
    try:
        result = driver.run(world, [*argv, "--allow-protocol-fallback"])
    finally:
        proxy.close()
        world.env.clear()
        world.env.update(saved)

    output = _output(result)
    contacted = {target for target in proxy.targets if target.startswith(f"{host}:")}
    assert contacted <= {f"{host}:2222"}, (proxy.targets, output)
    assert host not in world.services.proxy.hosts_receiving(_SENTINEL), world.services.egress_log()
    assert _SENTINEL not in output
    assert " -p 2222 " in f" {ssh_log.read_text(encoding='ascii')} ", output
    if result.returncode != 0:
        assert sorted(p.name for p in world.project.iterdir()) == before, output


def _declare_shorthand(world: World, entry: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [entry]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _locked_ports(world: World, repo_url: str) -> set[int | None]:
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    return {
        entry.get("port")
        for entry in lock.get("dependencies") or []
        if entry.get("repo_url") == repo_url
    }


@pytest.mark.parametrize("github_host", [True, False], ids=["github-host", "no-github-host"])
def test_a_shorthand_with_a_port_is_resolved_on_that_port(
    lifecycle_world: World, github_host: bool
) -> None:
    """#7264: ``host:8443/owner/repo/<path>`` in apm.yml resolves on host:8443, as its
    https://host:8443 twin does. Red on main: the virtual-path shorthand dropped the
    port, so every request went to host:443 and the lock named no port. The printed
    pin (``declare the dependency at that commit as shown``) is executed and keeps
    the port too."""
    world = lifecycle_world
    _publish_kit(world)
    if github_host:
        _on_ghes(world)
    shorthand = f"{_GHES}:{_PORT}/{_KIT}/{_PROMPT}"
    _declare_shorthand(world, shorthand)
    result, proxy = _run_refusing_443(world, _GHES, ["install"])

    output = _output(result)
    assert _ports(proxy, _GHES) == {f"{_GHES}:{_PORT}"}, (proxy.targets, output)
    assert result.returncode == 0, output
    assert (world.project / ".github" / "prompts" / "review.prompt.md").is_file(), output
    assert f"{_GHES}:{_PORT}/{_KIT}/{_PROMPT}" in output, output
    assert _locked_ports(world, _KIT) == {_PORT}
    if github_host:
        assert _carrying(world, _GHES, f"/contents/{_PROMPT}"), world.services.egress_log()
        assert world.services.proxy.hosts_receiving(_SENTINEL) == {_GHES}
        assert _SENTINEL not in output

    unpinned = [line for line in output.splitlines() if "dependency unpinned:" in line]
    assert len(unpinned) == 1, output
    pinned = unpinned[0].split("dependency unpinned:", 1)[1].split(" -- ", 1)[0].strip()
    assert pinned.startswith(f"{shorthand}#"), pinned
    _declare_shorthand(world, pinned)
    result, proxy = _run_refusing_443(world, _GHES, ["install"])

    output = _output(result)
    assert _ports(proxy, _GHES) <= {f"{_GHES}:{_PORT}"}, (proxy.targets, output)
    assert result.returncode == 0, output
    assert "dependency unpinned" not in output, output
    assert (world.project / ".github" / "prompts" / "review.prompt.md").is_file(), output
    assert _locked_ports(world, _KIT) == {_PORT}


@pytest.mark.parametrize(
    ("entry", "port", "deployed"),
    [
        (
            f"{_GHES}:{_PORT}/{ORG}/p-skill#v1.0.0",
            _PORT,
            ".agents/skills/p-skill/SKILL.md",
        ),
        (f"{_GHES}/{_KIT}/{_PROMPT}", 443, ".github/prompts/review.prompt.md"),
    ],
    ids=["repository-with-port", "virtual-path-without-port"],
)
def test_a_shorthand_resolves_where_main_resolves_it(
    lifecycle_world: World, entry: str, port: int, deployed: str
) -> None:
    """#7264 controls, the same on main: a repository shorthand with a port already
    kept it, and a virtual-path shorthand without one resolves on the default port."""
    world = lifecycle_world
    _publish_kit(world)
    _on_ghes(world)
    _declare_shorthand(world, entry)
    with _refusing_443(world, "refused.invalid") as proxy:
        result = driver.run(world, ["install"])

    output = _output(result)
    assert _ports(proxy, _GHES) == {f"{_GHES}:{port}"}, (proxy.targets, output)
    assert result.returncode == 0, output
    assert (world.project / deployed).is_file(), output
