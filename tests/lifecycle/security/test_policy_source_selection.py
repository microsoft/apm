"""A selected policy source replaces Git-remote discovery (#5547).

PROMISE: P-OWN-trust-policy-outcome -- with ``APM_POLICY_SOURCE`` set to a
local file or HTTPS URL, project ``apm install``, ``apm update``,
``apm audit --ci`` and ``apm policy status`` enforce that source instead of
the policy discovered from the Git remote, send no policy request to the Git
host, fail closed when the source is unusable, and name it (source:
docs/src/content/docs/enterprise/apm-policy.mdx).

CELL. OP in {install, update, audit --ci, policy status} x SRC in {https, file}
x a checkout whose SSH host is not reachable over HTTPS (``origin`` is
``git@ssh.lifecycle.test:...``; the policy is served by another host). The
proxy records every request, refused hosts included, so "no policy request to
the Git host" is an egress-absence oracle on the SSH host and the GitHub
Contents API. Blocked runs also assert no durable change (I4, I7).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml

from apm_cli.policy._policy_http import POLICY_FETCH_TIMEOUT
from tests.lifecycle import driver, oracles
from tests.lifecycle.security.test_policy_outcomes import _replay
from tests.lifecycle.world import World, routes, use_policy
from tests.lifecycle.world.clone import clone
from tests.lifecycle.world.services import (
    API_HOST,
    DENIED_PACKAGE,
    MALFORMED_POLICY,
    policy_documents,
)
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.counting_dead_proxy import CountingDeadProxy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OWN-trust-policy-outcome",
        "P-OWN-policy-outcome-routing",
        "P-OWN-policy-content-hash",
        "P-OWN-credential-origin-scope",
    ),
]

SSH_HOST = "ssh.lifecycle.test"
SOURCE_HOST = routes.MIRROR_HOSTS[0]
NETRC_SECRET = "netrc-sentinel-5547"
_EXPLICIT_USER = "alice"
_EXPLICIT_SECRET = "explicit-sentinel-5793"
_ALLOW = {"name": "selected-allow", "version": "1.0", "enforcement": "block"}


def _document(name: str) -> bytes:
    return yaml.safe_dump(policy_documents()[name]).encode()


def _split_host(world: World) -> None:
    """Clone over SSH from a host that serves no HTTPS, as in the issue."""
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remote = f"git@{SSH_HOST}:policy-allow/consumer.git"
    subprocess.run((*git, "remote", "add", "origin", remote), env=world.env, check=True)


def _serve(world: World, name: str, body: bytes, status: int = 200) -> str:
    path = f"/policies/{name}"
    world.services.script(SOURCE_HOST, path, status, {"Content-Type": "text/yaml"}, body)
    return f"https://{SOURCE_HOST}{path}"


def _select(world: World, ref: str) -> None:
    world.env["APM_POLICY_SOURCE"] = ref


def _git_host_policy_requests(world: World) -> list[dict]:
    return [
        entry
        for entry in world.services.egress_log()
        if entry["host"] == SSH_HOST
        or (entry["host"] == API_HOST and "/contents/" in entry["path"])
    ]


def _source_requests(world: World) -> list[dict]:
    return [entry for entry in world.services.egress_log() if entry["host"] == SOURCE_HOST]


def _run(world: World, argv: list[str]) -> CommandResult:
    return driver.run(world, argv)


def _install_exec(world: World) -> CommandResult:
    return _run(world, ["install", world.packages[DENIED_PACKAGE].spec])


def _installed_without_policy(world: World) -> None:
    world.env["APM_POLICY_DISABLE"] = "1"
    result = _install_exec(world)
    del world.env["APM_POLICY_DISABLE"]
    assert result.returncode == 0, result.stdout + result.stderr
    world.services.proxy.clear()


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


OPS = ["install", "update", "audit", "status", "lock"]
MUTATING = ("install", "update", "lock")


def _prepare(world: World, op: str) -> None:
    """Split-host checkout; update and audit start from an installed package."""
    _split_host(world)
    if op in ("update", "audit", "lock"):
        _installed_without_policy(world)


def _argv(world: World, op: str) -> list[str]:
    return {
        "install": ["install", world.packages[DENIED_PACKAGE].spec],
        "update": ["update"],
        "audit": ["audit", "--ci"],
        "status": ["policy", "status"],
        "lock": ["lock"],
    }[op]


@pytest.mark.parametrize("op", OPS)
def test_selected_source_replaces_discovery(lifecycle_world: World, op: str) -> None:
    world = lifecycle_world
    _prepare(world, op)
    url = _serve(world, "deny.yml", _document("deny-pkg"))
    _select(world, url)
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, _argv(world, op))

    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert _source_requests(world), "the selected source was never fetched"
    assert SOURCE_HOST in _output(result), _output(result)
    if op == "status":
        assert result.returncode == 0, _output(result)
        return
    assert result.returncode == 1, _output(result)
    if op in MUTATING:
        assert not oracles.durable_changes(before, replay.observe())


def test_selected_file_source_sends_no_policy_request(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    policy = world.root / "selected-policy.yml"
    policy.write_bytes(_document("deny-pkg"))
    _select(world, str(policy))
    replay = _replay(world)
    before = replay.observe()

    result = _install_exec(world)

    assert result.returncode == 1, _output(result)
    assert "selected-policy.yml" in _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


def test_unset_source_keeps_discovery(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)

    result = _install_exec(world)

    assert result.returncode == 0, _output(result)
    assert any(entry["host"] == SSH_HOST for entry in world.services.egress_log())


@pytest.mark.parametrize("op", OPS)
def test_warm_cache_sends_no_request_to_the_git_host(lifecycle_world: World, op: str) -> None:
    world = lifecycle_world
    _prepare(world, op)
    warn = {**_ALLOW, "enforcement": "warn", "dependencies": {"deny": ["nobody/*"]}}
    _select(world, _serve(world, "warn.yml", yaml.safe_dump(warn).encode()))
    assert _run(world, ["policy", "status"]).returncode == 0
    world.services.proxy.clear()

    result = _run(world, _argv(world, op))

    assert result.returncode == 0, _output(result)
    assert SOURCE_HOST in _output(result), "the command did not name the active source"
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert _source_requests(world) == [], "a fresh cached copy was fetched again"


def _pin(world: World, value: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["policy"] = {"hash": value}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize("case", ["match", "mismatch", "mismatch-after-cache"])
def test_pin_checks_the_selected_source(lifecycle_world: World, case: str) -> None:
    world = lifecycle_world
    _split_host(world)
    body = yaml.safe_dump(_ALLOW).encode()
    _select(world, _serve(world, "allow.yml", body))
    if case == "mismatch-after-cache":
        assert _run(world, ["policy", "status"]).returncode == 0
    digest = hashlib.sha256(body).hexdigest() if case == "match" else "0" * 64
    _pin(world, f"sha256:{digest}")
    replay = _replay(world)
    before = replay.observe()

    result = _install_exec(world)

    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    if case == "match":
        assert result.returncode == 0, _output(result)
        return
    assert result.returncode == 1, _output(result)
    assert "hash" in _output(result).lower()
    assert not oracles.durable_changes(before, replay.observe())


def _age_policy_cache(world: World) -> None:
    assert world.cache_root is not None
    metas = sorted(world.cache_root.rglob("*.meta.json"))
    assert metas, "nothing was cached"
    for meta_file in metas:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta["cached_at"] = time.time() - 2 * 24 * 3600
        meta_file.write_text(json.dumps(meta), encoding="utf-8")


@pytest.mark.parametrize("op", ["install", "update", "audit", "lock"])
@pytest.mark.parametrize("failure", ["missing", "malformed", "unreachable", "stale-cache"])
def test_unusable_selected_source_stops_the_command(
    lifecycle_world: World, failure: str, op: str
) -> None:
    world = lifecycle_world
    _prepare(world, op)
    if failure == "missing":
        _select(world, str(world.root / "no-such-policy.yml"))
    elif failure == "malformed":
        _select(world, _serve(world, "broken.yml", MALFORMED_POLICY.encode()))
    elif failure == "unreachable":
        _select(world, _serve(world, "down.yml", b"", status=503))
    else:
        url = _serve(world, "allow.yml", yaml.safe_dump(_ALLOW).encode())
        _select(world, url)
        assert _run(world, ["policy", "status"]).returncode == 0
        _age_policy_cache(world)
        world.services.reset()
        _serve(world, "allow.yml", b"", status=503)
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, _argv(world, op))

    assert result.returncode == 1, _output(result)
    assert "APM_POLICY_SOURCE" in _output(result), _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    if op in MUTATING:
        assert not oracles.durable_changes(before, replay.observe())


@pytest.mark.parametrize("chosen_by", ["--policy", "APM_POLICY_SOURCE"])
@pytest.mark.parametrize(
    "failure", ["missing", "unreachable", "credential", "unsupported", "newer-schema"]
)
def test_the_refusal_names_how_the_source_was_chosen(
    lifecycle_world: World, failure: str, chosen_by: str
) -> None:
    """#7586: a selection by variable never blames a ``--policy`` the user did not pass."""
    world = lifecycle_world
    _split_host(world)
    # The one reason here that ends with a period of its own.
    newer = yaml.safe_dump(
        {
            **_ALLOW,
            "$schema": "https://microsoft.github.io/apm/specs/schemas/policy-v0.99.schema.json",
            "schema_required": True,
        }
    )
    down = _serve(world, "down.yml", b"", status=503)
    ref = {
        "newer-schema": _serve(world, "newer.yml", newer.encode()),
        "missing": str(world.root / "no-such-policy.yml"),
        "unreachable": down,
        "credential": down.replace("https://", "https://apm:s3cret-7586@", 1),
        "unsupported": "http://policies.example.com/apm-policy.yml",
    }[failure]
    argv = _argv(world, "install")
    if chosen_by == "--policy":
        argv += ["--policy", ref]
    else:
        _select(world, ref)
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, argv)

    said = " ".join(_output(result).split())
    assert result.returncode == 1, said
    named = {
        "--policy": "a named --policy source",
        "APM_POLICY_SOURCE": "a source set by APM_POLICY_SOURCE",
    }
    assert f"); {named[chosen_by]} must load whatever policy.fetch_failure_default says" in said
    assert ".); a " not in said, said
    if chosen_by != "--policy":
        assert "--policy source" not in said, said
    if failure == "credential":
        assert down in said, said
        assert "s3cret-7586" not in result.stdout + result.stderr
    assert not oracles.durable_changes(before, replay.observe())


def test_audit_policy_replaces_the_selected_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    selected = _serve(world, "deny.yml", _document("deny-pkg"))
    _select(world, selected)
    allow = world.project / "allow.yml"
    allow.write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")

    result = _run(world, ["audit", "--ci", "--policy", "./allow.yml"])

    assert result.returncode == 0, _output(result)
    assert "allow.yml" in result.stderr and SOURCE_HOST in result.stderr, result.stderr
    assert "replace" in result.stderr.lower(), result.stderr
    assert _git_host_policy_requests(world) == [], world.services.egress_log()


@pytest.mark.parametrize("op", ["install", "lock"])
def test_no_policy_with_a_selected_source_is_a_usage_error(lifecycle_world: World, op: str) -> None:
    world = lifecycle_world
    _split_host(world)
    _select(world, _serve(world, "deny.yml", _document("deny-pkg")))
    replay = _replay(world)
    before = replay.observe()

    argv = ["install", "--no-policy", world.packages[DENIED_PACKAGE].spec]
    result = _run(world, argv if op == "install" else ["lock", "--no-policy"])

    assert result.returncode == 2, _output(result)
    assert "APM_POLICY_DISABLE" in result.stderr, result.stderr
    assert world.services.egress_log() == []
    assert not oracles.durable_changes(before, replay.observe())


def test_disable_wins_over_a_selected_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    _select(world, _serve(world, "deny.yml", _document("deny-pkg")))
    world.env["APM_POLICY_DISABLE"] = "1"

    result = _install_exec(world)

    assert result.returncode == 0, _output(result)
    assert "APM_POLICY_DISABLE" in _output(result)
    assert _git_host_policy_requests(world) == [] and _source_requests(world) == []


@pytest.mark.parametrize("op", OPS)
def test_extends_parent_on_the_source_host(lifecycle_world: World, op: str) -> None:
    world = lifecycle_world
    _prepare(world, op)
    parent = _serve(world, "base.yml", _document("deny-pkg"))
    leaf = {**_ALLOW, "name": "selected-leaf", "extends": parent}
    _select(world, _serve(world, "leaf.yml", yaml.safe_dump(leaf).encode()))

    result = _run(world, _argv(world, op))

    assert result.returncode == (0 if op == "status" else 1), _output(result)
    paths = {entry["path"] for entry in _source_requests(world)}
    assert {"/policies/leaf.yml", "/policies/base.yml"} <= paths, paths
    assert _git_host_policy_requests(world) == [], world.services.egress_log()


@pytest.mark.parametrize(
    "parent", ["relative", "absolute", "missing", "two-level", "through-link", "policy-flag"]
)
@pytest.mark.parametrize("op", ["install", "audit"])
def test_a_relative_extends_resolves_next_to_the_selected_file(
    lifecycle_world: World, op: str, parent: str
) -> None:
    """#7087: a selected policy file's ``extends: ./org.yml`` resolves against the
    folder of the file that declares it, never the working directory, as the admin
    file's does; the parent's deny then applies. An absolute parent behaves as before,
    and a relative parent that does not exist fails closed, naming the resolved path.
    [two-level]: the parent's own ``./`` parent resolves next to the parent, and only
    that grandparent denies. [through-link]: ``./alias/../org.yml`` climbs from the
    link's real target, as the OS does; a lexical collapse would read the allow-only
    ``org.yml`` beside the child and drop the deny (#7179 review). [policy-flag]: the
    same file passed as ``--policy <file>`` (not APM_POLICY_SOURCE) resolves the same."""
    if parent == "through-link" and os.name == "nt":
        pytest.skip("POSIX directory links; Windows resolves '..' lexically")
    world = lifecycle_world
    _prepare(world, op)
    policies = world.root / "selected-policies"
    policies.mkdir()
    deny = _document("deny-pkg")
    if parent == "two-level":
        org = {**_ALLOW, "name": "org", "extends": "./enterprise.yml"}
        (policies / "org.yml").write_text(yaml.safe_dump(org))
        (policies / "enterprise.yml").write_bytes(deny)
    elif parent == "through-link":
        inner = policies / "target" / "inner"
        inner.mkdir(parents=True)
        (policies / "alias").symlink_to(inner, target_is_directory=True)
        (policies / "target" / "org.yml").write_bytes(deny)
        (policies / "org.yml").write_text(yaml.safe_dump({**_ALLOW, "name": "lexical"}))
    else:
        (policies / "org.yml").write_bytes(deny)
    extends = {
        "relative": "./org.yml",
        "absolute": str(policies / "org.yml"),
        "missing": "./no-such-org.yml",
        "two-level": "./org.yml",
        "through-link": "./alias/../org.yml",
        "policy-flag": "./org.yml",
    }[parent]
    child = policies / "child.yml"
    child.write_text(yaml.safe_dump({**_ALLOW, "name": "child", "extends": extends}))
    argv = _argv(world, op)
    if parent == "policy-flag":
        argv = [*argv, "--policy", str(child)]
    else:
        _select(world, str(child))
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, argv)

    output = _output(result)
    assert result.returncode == 1, output
    if parent == "missing":
        assert f"Policy chain incomplete: {policies / 'no-such-org.yml'} unreachable" in output
    else:
        assert "Policy chain incomplete" not in output, output
        assert ("denied by pattern" if op == "install" else "dependency-denylist") in output
    if parent != "policy-flag" or op == "audit":
        # APM_POLICY_SOURCE and audit --policy replace discovery for every reader of
        # the command (#7192); install --policy combines with the org policy, so it
        # still asks the git host.
        assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


def test_unknown_policy_keys_warn_and_do_not_block(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    document = {**_ALLOW, "future_section": {"enabled": True}}
    _select(world, _serve(world, "future.yml", yaml.safe_dump(document).encode()))

    result = _install_exec(world)
    status = _run(world, ["policy", "status"])

    assert result.returncode == 0, _output(result)
    assert status.returncode == 0, _output(status)
    assert "future_section" in _output(status), _output(status)
    assert _git_host_policy_requests(world) == []


def test_selected_url_receives_no_ambient_credentials(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    netrc = world.home / ".netrc"
    netrc.write_text(f"machine {SOURCE_HOST} login apm password {NETRC_SECRET}\n")
    netrc.chmod(0o600)
    _select(world, _serve(world, "allow.yml", yaml.safe_dump(_ALLOW).encode()))

    result = _install_exec(world)

    assert result.returncode == 0, _output(result)
    requests = [r for r in world.services.proxy.observations if r.host == SOURCE_HOST]
    assert requests, "the selected source was never fetched"
    for request in requests:
        names = {name.lower() for name, _ in request.headers}
        assert "authorization" not in names, request.headers


def _netrc_for_source(world: World) -> None:
    netrc = world.home / ".netrc"
    netrc.write_text(f"machine {SOURCE_HOST} login apm password {NETRC_SECRET}\n")
    netrc.chmod(0o600)


def _secret_forms() -> tuple[str, ...]:
    forms = [NETRC_SECRET, _EXPLICIT_SECRET]
    for user, secret in (("apm", NETRC_SECRET), (_EXPLICIT_USER, _EXPLICIT_SECRET)):
        forms.append(base64.b64encode(f"{user}:{secret}".encode()).decode("ascii"))
        forms.append(base64.b64encode(secret.encode()).decode("ascii"))
    return tuple(forms)


def _assert_no_secret_in_cache(world: World) -> list[Path]:
    assert world.cache_root is not None
    files = [path for path in world.cache_root.rglob("*") if path.is_file()]
    text = "\n".join(path.read_text(encoding="utf-8", errors="ignore") for path in files)
    for form in _secret_forms():
        assert form not in text, f"secret form written to the policy cache: {form!r}"
    return files


@pytest.mark.parametrize("status", [401, 403])
def test_private_raw_policy_source_names_refusal_and_remedies(
    lifecycle_world: World, status: int
) -> None:
    world = lifecycle_world
    _split_host(world)
    _netrc_for_source(world)
    _select(world, _serve(world, "private.yml", b"", status=status))

    result = _install_exec(world)

    output = " ".join(_output(result).split())
    assert result.returncode == 1, _output(result)
    assert f"HTTP {status}" in output, output
    parsed_urls = [
        urlparse(match.group(0).rstrip(":")) for match in re.finditer(r"https://[^\s]+", output)
    ]
    assert any(parsed.hostname == SOURCE_HOST for parsed in parsed_urls), output
    assert "private raw policy URL with no explicit credential" in output, output
    assert "explicit credential in this URL" in output, output
    assert "rerun this command" not in output, output
    assert "forge source (owner/repo)" not in output, output
    assert "with the --policy option" not in output, output
    assert world.services.proxy.requests_to(SOURCE_HOST), "the refusal left no recorded egress"
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(result)
    _assert_no_secret_in_cache(world)


def test_explicit_credential_remedy_succeeds_for_private_raw_policy_source(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _split_host(world)
    _netrc_for_source(world)
    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    path = "/policies/private.yml"
    world.services.script(SOURCE_HOST, path, 401, {"Content-Type": "text/plain"}, b"private")
    world.services.script(
        SOURCE_HOST,
        path,
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    _select(world, f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}{path}")

    result = _install_exec(world)

    assert result.returncode == 0, _output(result)
    fetched = [
        request for request in world.services.proxy.requests_to(SOURCE_HOST) if request.path == path
    ]
    assert fetched, "the remedy fetch was never recorded"
    assert any(request.header("Authorization") == f"Basic {explicit_basic}" for request in fetched)
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(result)
    assert _assert_no_secret_in_cache(world), "the successful fetch wrote no cache to scan"


def test_printed_explicit_credential_remedy_loads_after_the_refusal(
    lifecycle_world: World,
) -> None:
    """Run the printed remedy as written: same URL, explicit credential added (#5793)."""
    world = lifecycle_world
    _split_host(world)
    _netrc_for_source(world)
    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    path = "/policies/private.yml"
    world.services.script(SOURCE_HOST, path, 401, {"Content-Type": "text/plain"}, b"private")
    world.services.script(
        SOURCE_HOST,
        path,
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    _select(world, f"https://{SOURCE_HOST}{path}")

    refused = _install_exec(world)

    output = " ".join(_output(refused).split())
    assert refused.returncode == 1, _output(refused)
    assert "private raw policy URL with no explicit credential" in output, output
    assert "explicit credential in this URL" in output, output

    _select(world, f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}{path}")
    loaded = _install_exec(world)

    assert loaded.returncode == 0, _output(loaded)
    fetched = [
        request for request in world.services.proxy.requests_to(SOURCE_HOST) if request.path == path
    ]
    assert fetched, "the remedy fetch was never recorded"
    assert any(request.header("Authorization") == f"Basic {explicit_basic}" for request in fetched)
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)
    assert _assert_no_secret_in_cache(world), "the successful fetch wrote no cache to scan"


def _publish_forge_policy(world: World, slug: str) -> None:
    tree = world.root / "forge-policy-src"
    tree.mkdir(parents=True, exist_ok=True)
    (tree / "apm-policy.yml").write_bytes(yaml.safe_dump(_ALLOW).encode())
    bare = world.root / "forge-policy.git"
    git = ("git", "-c", "user.name=lifecycle", "-c", "user.email=lifecycle@example.invalid")
    for args in (
        ("-C", str(tree), "init", "-q", "--initial-branch=main"),
        ("-C", str(tree), "add", "-A"),
        ("-C", str(tree), "commit", "-qm", "policy"),
        ("clone", "-q", "--bare", str(tree), str(bare)),
    ):
        subprocess.run((*git, *args), env=world.env, check=True, capture_output=True)
    world.services.serve(slug, bare)


def test_printed_env_credential_remedy_loads_after_the_refusal(
    lifecycle_world: World,
) -> None:
    """Run the printed remedy as written: same selected URL, explicit credential added."""
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    _netrc_for_source(world)
    _select(world, _serve(world, "private.yml", b"", status=401))

    refused = _install_exec(world)

    output = " ".join(_output(refused).split())
    assert refused.returncode == 1, _output(refused)
    assert "private raw policy URL with no explicit credential" in output, output
    assert "rerun this command" not in output, output
    assert "forge source (owner/repo)" not in output, output
    assert "with the --policy option" not in output, output

    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    world.services.script(
        SOURCE_HOST,
        "/policies/private.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    world.services.proxy.clear()
    _select(
        world, f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}/policies/private.yml"
    )
    loaded = _install_exec(world)

    assert loaded.returncode == 0, _output(loaded)
    fetched = [
        request
        for request in world.services.proxy.requests_to(SOURCE_HOST)
        if request.path == "/policies/private.yml"
    ]
    assert fetched, "the remedy fetch was never recorded"
    assert any(request.header("Authorization") == f"Basic {explicit_basic}" for request in fetched)
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)


def test_printed_user_scope_credential_remedy_loads_and_still_blocks(
    lifecycle_world: World,
) -> None:
    """Credentialed config selection loads, and a deny policy still blocks (#5793 review)."""
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    _netrc_for_source(world)
    url = _serve(world, "private.yml", b"", status=401)
    configured = _run(world, ["config", "set", "policy-source", url])
    assert configured.returncode == 0, _output(configured)

    refused = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec], scope="user")

    output = " ".join(_output(refused).split())
    assert refused.returncode == 1, _output(refused)
    assert "HTTP 401" in output, output
    parsed_urls = [
        urlparse(match.group(0).rstrip(":")) for match in re.finditer(r"https://[^\s]+", output)
    ]
    assert any(
        parsed.hostname == SOURCE_HOST and parsed.path == "/policies/private.yml"
        for parsed in parsed_urls
    ), output
    assert "private raw policy URL with no explicit credential" in output, output
    assert "explicit credential in this URL" in output, output
    assert "unset APM_POLICY_SOURCE" not in output, output
    assert "rerun this command" not in output, output
    assert "forge source (owner/repo)" not in output, output
    assert "with the --policy option" not in output, output
    assert world.services.proxy.requests_to(SOURCE_HOST), "the refusal left no recorded egress"
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(refused)
    _assert_no_secret_in_cache(world)

    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    world.services.script(
        SOURCE_HOST,
        "/policies/private.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    configured = _run(
        world,
        [
            "config",
            "set",
            "policy-source",
            f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}/policies/private.yml",
        ],
    )
    assert configured.returncode == 0, _output(configured)

    world.services.proxy.clear()
    loaded = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec], scope="user")

    assert loaded.returncode == 0, _output(loaded)
    fetched = [
        request
        for request in world.services.proxy.requests_to(SOURCE_HOST)
        if request.path == "/policies/private.yml"
    ]
    assert fetched, "the remedy fetch was never recorded"
    assert any(request.header("Authorization") == f"Basic {explicit_basic}" for request in fetched)
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)
    assert _assert_no_secret_in_cache(world), "the successful fetch wrote no cache to scan"

    world.services.script(
        SOURCE_HOST,
        "/policies/deny.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_DENY_EVERYTHING).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    configured = _run(
        world,
        [
            "config",
            "set",
            "policy-source",
            f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}/policies/deny.yml",
        ],
    )
    assert configured.returncode == 0, _output(configured)
    blocked = driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec], scope="user")
    assert blocked.returncode == 1, _output(blocked)
    assert "denied by pattern" in _output(blocked), _output(blocked)
    for form in _secret_forms():
        assert form not in _output(blocked)


def test_policy_status_printed_remedy_loads_after_flag_form_refusal(
    lifecycle_world: World,
) -> None:
    """Policy status prints its own flag in the remedy, and running it loads (#7402 review)."""
    world = lifecycle_world
    _split_host(world)
    use_policy(world, "allow")
    _netrc_for_source(world)
    url = _serve(world, "private.yml", b"", status=401)

    refused = _run(world, ["policy", "status", "--policy-source", url])

    output = " ".join(_output(refused).split())
    assert "private raw policy URL with no explicit credential" in output, output
    assert "explicit credential in this URL" in output, output
    assert "forge source (owner/repo) with the --policy-source option" in output, output
    assert "with the --policy option" not in output, output
    parsed_urls = [
        urlparse(match.group(0).rstrip(":")) for match in re.finditer(r"https://[^\s]+", output)
    ]
    assert any(
        parsed.hostname == SOURCE_HOST and parsed.path == "/policies/private.yml"
        for parsed in parsed_urls
    ), output
    assert world.services.proxy.requests_to(SOURCE_HOST), "the refusal left no recorded egress"
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(refused)
    _assert_no_secret_in_cache(world)

    world.services.proxy.clear()
    _publish_forge_policy(world, "testorg/forge-policy")
    loaded = _run(world, ["policy", "status", "--policy-source", "testorg/forge-policy"])

    assert loaded.returncode == 0, _output(loaded)
    contents = [
        entry
        for entry in world.services.egress_log()
        if entry["host"] == API_HOST and entry["path"].endswith("/contents/apm-policy.yml")
    ]
    assert contents, world.services.egress_log()
    assert _source_requests(world) == [], world.services.egress_log()
    for form in _secret_forms():
        assert form not in _output(loaded)


def test_policy_status_under_env_selection_printed_remedy_loads(
    lifecycle_world: World,
) -> None:
    """Status under APM_POLICY_SOURCE names the variable, and setting it loads (#7402 review)."""
    world = lifecycle_world
    _split_host(world)
    use_policy(world, "allow")
    _netrc_for_source(world)
    _select(world, _serve(world, "private.yml", b"", status=401))

    refused = _run(world, ["policy", "status"])

    output = " ".join(_output(refused).split())
    assert "private raw policy URL with no explicit credential" in output, output
    assert "rerun this command" not in output, output
    assert "forge source (owner/repo)" not in output, output
    assert "with the --policy option" not in output, output
    assert "--policy-source option" not in output, output
    assert world.services.proxy.requests_to(SOURCE_HOST), "the refusal left no recorded egress"
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(refused)
    _assert_no_secret_in_cache(world)

    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    world.services.script(
        SOURCE_HOST,
        "/policies/private.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    world.services.proxy.clear()
    _select(
        world, f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}/policies/private.yml"
    )
    loaded = _run(world, ["policy", "status"])

    assert loaded.returncode == 0, _output(loaded)
    assert "cache_miss_fetch_fail" not in _output(loaded), _output(loaded)
    assert "private raw policy URL" not in _output(loaded), _output(loaded)
    fetched = [
        request
        for request in world.services.proxy.requests_to(SOURCE_HOST)
        if request.path == "/policies/private.yml"
    ]
    assert fetched, "the remedy fetch was never recorded"
    assert any(request.header("Authorization") == f"Basic {explicit_basic}" for request in fetched)
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)


def test_compile_under_env_selection_names_variable_without_flag(
    lifecycle_world: World,
) -> None:
    """A command with no policy flag prints no flag it does not have (#7402 review)."""
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    _netrc_for_source(world)
    _select(world, _serve(world, "private.yml", b"", status=401))

    refused = _run(world, ["compile"])

    output = " ".join(_output(refused).split())
    assert refused.returncode == 1, _output(refused)
    assert "private raw policy URL with no explicit credential" in output, output
    assert "rerun this command" not in output, output
    assert "forge source (owner/repo)" not in output, output
    assert "with the --policy option" not in output, output
    assert "--policy-source option" not in output, output
    assert world.services.proxy.requests_to(SOURCE_HOST), "the refusal left no recorded egress"
    assert re.search(r"put an explicit credential in this URL\.(?:\s|\)|;|$)", output), output
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(refused)
    _assert_no_secret_in_cache(world)

    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    world.services.script(
        SOURCE_HOST,
        "/policies/private.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    world.services.proxy.clear()
    _select(
        world, f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}/policies/private.yml"
    )
    loaded = _run(world, ["compile"])

    assert loaded.returncode == 0, _output(loaded)
    fetched = [
        request
        for request in world.services.proxy.requests_to(SOURCE_HOST)
        if request.path == "/policies/private.yml"
    ]
    assert fetched, "the remedy fetch was never recorded"
    assert any(request.header("Authorization") == f"Basic {explicit_basic}" for request in fetched)
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)
    assert _assert_no_secret_in_cache(world), "the successful fetch wrote no cache to scan"

    world.services.script(
        SOURCE_HOST,
        "/policies/deny.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_DENY_EVERYTHING).encode(),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    _select(world, f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}/policies/deny.yml")
    before = _replay(world).observe()
    blocked = _run(world, ["compile"])

    assert blocked.returncode == 1, _output(blocked)
    assert "Compile blocked by org policy -- nothing was written." in _output(blocked), _output(
        blocked
    )
    assert not oracles.durable_changes(before, _replay(world).observe())
    for form in _secret_forms():
        assert form not in _output(blocked)


@pytest.mark.parametrize(
    "host,port",
    [(routes.MIRROR_HOSTS[1], None), (SOURCE_HOST, 8443)],
    ids=["other-host", "other-port"],
)
def test_raw_policy_url_sends_no_netrc_secret_to_other_origins(
    lifecycle_world: World, host: str, port: int | None
) -> None:
    world = lifecycle_world
    _split_host(world)
    _netrc_for_source(world)
    world.services.script(
        host,
        "/policies/allow.yml",
        200,
        {"Content-Type": "text/yaml"},
        yaml.safe_dump(_ALLOW).encode(),
    )
    authority_port = f":{port}" if port is not None else ""
    _select(world, f"https://{host}{authority_port}/policies/allow.yml")

    result = _install_exec(world)

    assert result.returncode == 0, _output(result)
    assert world.services.proxy.requests_to(host, port), "the fetch was never recorded"
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(result)


@pytest.mark.parametrize("op", ["install", "update", "lock"])
def test_selected_source_is_checked_without_dependencies(lifecycle_world: World, op: str) -> None:
    world = lifecycle_world
    _split_host(world)
    _select(world, str(world.root / "no-such-policy.yml"))
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, [op])

    assert result.returncode == 1, _output(result)
    assert "APM_POLICY_SOURCE" in _output(result), _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


def test_extends_org_is_refused_for_a_selected_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    leaf = {**_ALLOW, "name": "selected-leaf", "extends": "org"}
    _select(world, _serve(world, "leaf.yml", yaml.safe_dump(leaf).encode()))
    replay = _replay(world)
    before = replay.observe()

    result = _install_exec(world)

    assert result.returncode == 1, _output(result)
    assert "Policy chain incomplete: org" in _output(result), _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


def test_policy_add_layers_on_the_selected_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    _select(world, _serve(world, "deny.yml", _document("deny-pkg")))
    allow = world.project / "allow.yml"
    allow.write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")

    result = _run(world, ["audit", "--ci", "--policy-add", "./allow.yml", "-f", "json"])

    assert result.returncode == 1, _output(result)
    report = json.loads(result.stdout)
    selected, added = report["policy"]["chain"]
    parsed_selected = urlparse(selected.removeprefix("url:"))
    parsed_added = urlparse(added)
    assert (
        parsed_selected.hostname == SOURCE_HOST
        and parsed_selected.path == "/policies/deny.yml"
        and parsed_added.scheme == "file"
        and parsed_added.path == "allow.yml"
    ), report["policy"]
    (check,) = [c for c in report["checks"] if c["name"] == "dependency-denylist"]
    assert not check["passed"] and any(DENIED_PACKAGE in d for d in check["details"])
    assert _git_host_policy_requests(world) == [], world.services.egress_log()


def test_printed_policy_add_remedy_names_policy_add_and_loads_after_refusal(
    lifecycle_world: World,
) -> None:
    """The additive refusal names --policy-add, and following it loads the layer (#7402 review)."""
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    _netrc_for_source(world)
    path = "/policies/private-add.yml"
    world.services.script(SOURCE_HOST, path, 401, {"Content-Type": "text/plain"}, b"private")

    refused = _run(world, ["audit", "--ci", "--policy-add", f"https://{SOURCE_HOST}{path}"])

    output = " ".join(_output(refused).split())
    assert refused.returncode == 1, _output(refused)
    assert "private raw policy URL with no explicit credential" in output, output
    assert "with the --policy-add option" in output, output
    assert "with the --policy option" not in output, output

    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    world.services.script(
        SOURCE_HOST,
        path,
        200,
        {"Content-Type": "text/yaml"},
        _document("deny-pkg"),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    loaded = _run(
        world,
        [
            "audit",
            "--ci",
            "--policy-add",
            f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}{path}",
            "-f",
            "json",
        ],
    )

    assert loaded.returncode == 1, _output(loaded)
    report = json.loads(loaded.stdout)
    added = report["policy"]["chain"][-1]
    parsed_added = urlparse(added.removeprefix("url:"))
    assert parsed_added.hostname == SOURCE_HOST and parsed_added.path == path, report["policy"]
    (check,) = [c for c in report["checks"] if c["name"] == "dependency-denylist"]
    assert not check["passed"] and any(DENIED_PACKAGE in d for d in check["details"])
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)


def test_refused_policy_add_over_selected_base_names_forge_remedy(
    lifecycle_world: World,
) -> None:
    """An explicit additive layer over a selected base keeps the forge remedy (#7402 review)."""
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    _netrc_for_source(world)
    base_path = "/policies/base-allow.yml"
    _select(world, _serve(world, "base-allow.yml", yaml.safe_dump(_ALLOW).encode()))
    path = "/policies/private-layer.yml"
    world.services.script(SOURCE_HOST, path, 401, {"Content-Type": "text/plain"}, b"private")

    refused = _run(world, ["audit", "--ci", "--policy-add", f"https://{SOURCE_HOST}{path}"])

    output = " ".join(_output(refused).split())
    assert refused.returncode == 1, _output(refused)
    assert "private raw policy URL with no explicit credential" in output, output
    assert "forge source (owner/repo)" in output, output
    assert "with the --policy-add option" in output, output
    assert "with the --policy option" not in output, output

    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_SECRET}".encode()).decode(
        "ascii"
    )
    world.services.script(
        SOURCE_HOST,
        path,
        200,
        {"Content-Type": "text/yaml"},
        _document("deny-pkg"),
        when=lambda request: explicit_basic in (request.header("Authorization") or ""),
    )
    loaded = _run(
        world,
        [
            "audit",
            "--ci",
            "--policy-add",
            f"https://{_EXPLICIT_USER}:{_EXPLICIT_SECRET}@{SOURCE_HOST}{path}",
            "-f",
            "json",
        ],
    )

    assert loaded.returncode == 1, _output(loaded)
    report = json.loads(loaded.stdout)
    layers = {
        (parsed.hostname, parsed.path)
        for parsed in (urlparse(entry.removeprefix("url:")) for entry in report["policy"]["chain"])
    }
    assert (SOURCE_HOST, base_path) in layers, report["policy"]
    assert (SOURCE_HOST, path) in layers, report["policy"]
    (check,) = [c for c in report["checks"] if c["name"] == "dependency-denylist"]
    assert not check["passed"] and any(DENIED_PACKAGE in d for d in check["details"])
    assert world.services.proxy.authorities_receiving(_EXPLICIT_SECRET) == {f"{SOURCE_HOST}:443"}
    assert world.services.proxy.authorities_receiving(NETRC_SECRET) == set()
    for form in _secret_forms():
        assert form not in _output(loaded)


def test_replacing_policy_keeps_its_own_extends_org(lifecycle_world: World) -> None:
    """Only the selected source's chain refuses discovery; a replacing --policy inherits."""
    world = lifecycle_world
    use_policy(world, "allow")
    _installed_without_policy(world)
    _select(world, _serve(world, "deny.yml", _document("deny-pkg")))
    child = {**_ALLOW, "name": "audit-child", "extends": "org"}
    (world.project / "child.yml").write_text(yaml.safe_dump(child), encoding="utf-8")

    result = _run(world, ["audit", "--ci", "--policy", "./child.yml"])

    assert result.returncode == 0, _output(result)
    assert "child.yml" in result.stderr and SOURCE_HOST in result.stderr, result.stderr


def test_relative_selected_file_is_bound_before_install_root(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    (world.project / "selected.yml").write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")
    deploy_root = world.root / "deploy-root"
    deploy_root.mkdir()
    (deploy_root / "selected.yml").write_bytes(_document("deny-pkg"))
    _select(world, "./selected.yml")

    argv = ["install", "--root", str(deploy_root), world.packages[DENIED_PACKAGE].spec]
    result = _run(world, argv)

    assert result.returncode == 0, _output(result)
    assert "denied by pattern" not in _output(result), _output(result)


def test_additions_on_a_selected_source_never_use_discovery(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    _select(world, _serve(world, "allow.yml", yaml.safe_dump(_ALLOW).encode()))
    child = {**_ALLOW, "name": "added-child", "extends": "org"}
    (world.project / "child.yml").write_text(yaml.safe_dump(child), encoding="utf-8")
    replay = _replay(world)
    before = replay.observe()

    argv = ["install", "--policy", "./child.yml", world.packages[DENIED_PACKAGE].spec]
    result = _run(world, argv)

    assert result.returncode == 1, _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


def test_lock_binds_a_relative_selection_before_changing_directory(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    (world.project / "selected.yml").write_bytes(_document("deny-pkg"))
    subdir = world.project / "sub"
    subdir.mkdir()
    (subdir / "selected.yml").write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")
    _select(world, "./selected.yml")

    result = _run(replace(world, project=subdir), ["lock"])

    assert result.returncode == 0, _output(result)
    assert "denied by pattern" not in _output(result), _output(result)


def test_selection_never_reuses_a_cache_entry_resolved_through_discovery(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    leaf = {**_ALLOW, "name": "url-leaf", "extends": "org"}
    url = _serve(world, "leaf.yml", yaml.safe_dump(leaf).encode())
    warmed = _run(world, ["policy", "status", "--policy-source", url])
    assert warmed.returncode == 0, _output(warmed)
    world.services.proxy.clear()
    _select(world, url)
    replay = _replay(world)
    before = replay.observe()

    result = _install_exec(world)

    assert result.returncode == 1, _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


def test_selection_never_reuses_a_cached_repository_parent(lifecycle_world: World) -> None:
    """A parent an inspection resolved through extends: org is refused cold and warm alike."""
    world = lifecycle_world
    use_policy(world, "allow")
    parent_dir = world.root / "parent-policy"
    parent_dir.mkdir()
    parent = {**_ALLOW, "name": "repo-parent", "extends": "org"}
    (parent_dir / "apm-policy.yml").write_text(yaml.safe_dump(parent), encoding="utf-8")
    world.services.publish("lifecycle/parent-policy", parent_dir)
    warmed = _run(world, ["policy", "status", "--policy-source", "lifecycle/parent-policy"])
    assert warmed.returncode == 0, _output(warmed)
    leaf = {**_ALLOW, "name": "github-leaf", "extends": "lifecycle/parent-policy"}
    body = yaml.safe_dump(leaf).encode()
    world.services.script(
        "github.com", "/policies/leaf.yml", 200, {"Content-Type": "text/yaml"}, body
    )
    _select(world, "https://github.com/policies/leaf.yml")
    replay = _replay(world)
    before = replay.observe()

    result = _install_exec(world)

    assert result.returncode == 1, _output(result)
    assert not oracles.durable_changes(before, replay.observe())


def test_a_fragment_url_inspection_never_satisfies_a_selection(lifecycle_world: World) -> None:
    world = lifecycle_world
    use_policy(world, "allow")
    leaf = {**_ALLOW, "name": "url-leaf", "extends": "org"}
    url = _serve(world, "leaf.yml", yaml.safe_dump(leaf).encode())
    warmed = _run(world, ["policy", "status", "--policy-source", f"{url}#apm-selected-source"])
    assert warmed.returncode == 0, _output(warmed)
    _select(world, url)
    replay = _replay(world)
    before = replay.observe()

    result = _install_exec(world)

    assert result.returncode == 1, _output(result)
    assert not oracles.durable_changes(before, replay.observe())


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions")
def test_unreadable_selection_is_ignored_when_policy_is_disabled(lifecycle_world: World) -> None:
    world = lifecycle_world
    _split_host(world)
    locked = world.project / "locked"
    locked.mkdir()
    (locked / "policy.yml").write_bytes(_document("deny-pkg"))
    locked.chmod(0)
    _select(world, "locked/policy.yml")
    world.env["APM_POLICY_DISABLE"] = "1"
    try:
        result = _install_exec(world)
    finally:
        locked.chmod(0o700)

    assert result.returncode == 0, _output(result)
    assert "APM_POLICY_DISABLE" in _output(result)


@pytest.mark.parametrize("op", ["lock", "install-root"])
def test_a_missing_relative_selection_never_binds_to_another_directory(
    lifecycle_world: World, op: str
) -> None:
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    caller, target = world.project / "sub", world.project
    argv = ["lock"]
    if op == "install-root":
        caller, target = world.project, world.root / "deploy-root"
        argv = ["install", "--root", str(target), world.packages[DENIED_PACKAGE].spec]
    caller.mkdir(exist_ok=True)
    (target / "policies").mkdir(parents=True)
    (target / "policies" / "team.yml").write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")
    _select(world, "policies/team.yml")
    replay = _replay(world)
    before = replay.observe()

    result = _run(replace(world, project=caller), argv)

    assert result.returncode == 1, _output(result)
    assert "APM_POLICY_SOURCE" in _output(result), _output(result)
    assert "selected-allow" not in _output(result), _output(result)
    assert not oracles.durable_changes(before, replay.observe())


@pytest.mark.parametrize(
    "ref", ["contoso/.github", "git@ssh.lifecycle.test:policy-allow/policy.yml", "ssh://h/p.yml"]
)
def test_a_git_ish_or_uri_selection_is_rejected_never_a_path(
    lifecycle_world: World, ref: str
) -> None:
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    (world.project / "sub").mkdir()
    if ref == "contoso/.github":
        (world.project / "contoso").mkdir()
        (world.project / ref).write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")
    _select(world, ref)
    replay = _replay(world)
    before = replay.observe()

    result = _run(replace(world, project=world.project / "sub"), ["lock"])

    assert result.returncode == 1, _output(result)
    assert "accepts a local policy file or an https:// URL" in _output(result), _output(result)
    assert _git_host_policy_requests(world) == [], world.services.egress_log()
    assert not oracles.durable_changes(before, replay.observe())


# -- user scope ignores the selection ---------------------------------------------
# Documented: "User scope (-g) ignores it" (reference/environment-variables.md,
# APM_POLICY_SOURCE). A deny-everything selection must not change what a user-scope
# install decides, deploys or prints; at project scope it blocks (negative control).

_DENY_EVERYTHING = {
    "name": "deny-everything",
    "version": "1.0",
    "enforcement": "block",
    "dependencies": {"deny": ["**"]},
}
_USER_PACKAGE = "p-skill"
# Per-root bookkeeping that differs between twin worlds by design: caches, and
# the deployment ledger's random installation identity and receipts keyed by it
# (core/deployment_ledger.py). Receipts are counted instead.
_VOLATILE_PARTS = ("cache", "logs", "tmp", ".apm-local", "deployment-receipts")


def _deny_everything_file(world: World) -> str:
    policy = world.root / "deny-everything.yml"
    policy.write_text(yaml.safe_dump(_DENY_EVERYTHING), encoding="utf-8")
    return str(policy)


def _user_tree(world: World) -> dict[str, str]:
    """Every durable file under HOME and APM_HOME, by path, with its content digest.

    The world's own root is masked so twin worlds compare byte for byte.
    """
    tree: dict[str, str] = {}
    root_text = str(world.root).encode()
    for root, label in ((world.home, "home"), (world.apm_home, "apm_home")):
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if not path.is_file() or path.is_symlink():
                continue
            if any(part in _VOLATILE_PARTS for part in rel.parts):
                continue
            body = path.read_bytes().replace(root_text, b"<world>")
            tree[f"{label}:{rel.as_posix()}"] = hashlib.sha256(body).hexdigest()
    return tree


def _normalized_lines(world: World, result: CommandResult) -> list[str]:
    """Output lines with the world root and elapsed times masked."""
    text = _output(result).replace(str(world.root), "<world>")
    text = re.sub(r"\b\d+(\.\d+)?s\b", "<t>s", text)
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


_USER_SCOPE_NOTICE = (
    "[i] APM_POLICY_SOURCE does not apply to user-scope (-g) commands; run "
    "'apm config set policy-source <file-or-https-url>' to enforce an org policy on "
    "user-scope (-g) commands."
)


def _user_install(world: World) -> CommandResult:
    return driver.run(world, ["install", world.packages[_USER_PACKAGE].spec], scope="user")


def test_user_scope_install_ignores_a_selected_source(
    lifecycle_world: World, lifecycle_template: World, tmp_path
) -> None:
    """``apm install -g`` with a deny-everything APM_POLICY_SOURCE == its twin run unset."""
    unset = lifecycle_world
    unset.env.pop("APM_POLICY_SOURCE", None)
    before = _user_tree(unset)
    control = _user_install(unset)
    assert control.returncode == 0, _output(control)
    assert _user_tree(unset) != before, "the control install deployed nothing"
    assert "APM_POLICY_SOURCE" not in _output(control), _output(control)

    selected = clone(lifecycle_template, tmp_path / "twin")
    selected.services.reset()
    source = _deny_everything_file(selected)
    _select(selected, source)
    assert _user_tree(selected) == before
    result = _user_install(selected)

    assert result.returncode == control.returncode, _output(result)
    assert _user_tree(selected) == _user_tree(unset)
    assert len(list(selected.apm_home.glob("deployment-receipts/*.json"))) == len(
        list(unset.apm_home.glob("deployment-receipts/*.json"))
    )
    # #3703: only the notice naming the ignored variable is new (QL rule (e)).
    expected = [_USER_SCOPE_NOTICE, *_normalized_lines(unset, control)]
    assert _normalized_lines(selected, result) == expected
    for marker in ("deny-everything", "Policy:", str(source)):
        assert marker not in _output(result), _output(result)


def test_project_scope_install_enforces_the_same_selected_source(lifecycle_world: World) -> None:
    """Negative control: the same selection blocks the same package at project scope."""
    world = lifecycle_world
    _select(world, _deny_everything_file(world))
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, ["install", world.packages[_USER_PACKAGE].spec])

    assert result.returncode == 1, _output(result)
    assert "deny-everything" in _output(result), _output(result)
    assert not oracles.durable_changes(before, replay.observe())


def test_a_policy_add_chain_over_discovery_reports_as_before(lifecycle_world: World) -> None:
    """#7091 control: a --policy-add file with an extends chain, over the discovered
    policy, keeps audit's header, policy.source ("<discovered> + <file>"), policy.chain
    and policy_attribution as on main."""
    world = lifecycle_world
    use_policy(world, "allow")
    org = world.root / "org.yml"
    rule = {"action": "deny", "directories": ["secrets"]}
    org.write_text(yaml.safe_dump({**_ALLOW, "name": "org-file", "unmanaged_files": rule}))
    child = world.root / "child.yml"
    child.write_text(yaml.safe_dump({**_ALLOW, "name": "child", "extends": str(org)}))
    secret = world.project / "secrets" / "key.txt"
    secret.parent.mkdir(parents=True)
    secret.write_text("x\n", encoding="utf-8")
    argv = ["audit", "--ci", "--no-drift", "--policy-add", str(child)]

    text = _run(world, argv)
    data = _run(world, [*argv, "-f", "json"])

    assert data.returncode == 1, _output(data)
    policy = json.loads(data.stdout)["policy"]
    assert " + " in policy["source"] and policy["source"].endswith("child.yml"), policy
    assert "org.yml" not in policy["source"], policy
    assert [Path(ref).name for ref in policy["chain"]][1:] == ["child.yml"], policy
    header = next(line for line in text.stderr.splitlines() if " Policy: " in line)
    assert header == f"[i] Policy: {policy['source']} -- enforcement=block", header
    check = next(c for c in json.loads(data.stdout)["checks"] if c["name"] == "unmanaged-files")
    rows = check["policy_attribution"]
    assert rows and all(row["basis"] == "unknown" for row in rows), rows


def _local_chain(world: World) -> Path:
    """A local ``child.yml`` whose ``extends: ./org.yml`` denies the world's package."""
    policies = world.root / "local-policies"
    policies.mkdir(exist_ok=True)
    (policies / "org.yml").write_bytes(_document("deny-pkg"))
    child = policies / "child.yml"
    child.write_text(yaml.safe_dump({**_ALLOW, "name": "child", "extends": "./org.yml"}))
    return child


def _route_through(world: World, proxy: CountingDeadProxy) -> None:
    """Send every connection of the next command to *proxy*, the update check excluded.

    The daily update check is a CLI request, not a policy one: a fresh stamp skips it.
    """
    home = Path(world.env["HOME"])
    for stamp in (home / ".cache/apm", home / "AppData/Local/apm/cache"):
        stamp.mkdir(parents=True, exist_ok=True)
        (stamp / "last_version_check").touch()
    routed = proxy.child_environment(world.env)
    world.env.clear()
    world.env.update(routed)


def _deps_world(world: World, op: str, remote: str) -> None:
    if remote == "ssh":
        _prepare(world, op)
        return
    use_policy(world, "allow")
    if op in ("update", "audit"):
        _installed_without_policy(world)


@pytest.mark.parametrize("remote", ["ssh", "github"])
@pytest.mark.parametrize("route", ["policy-flag", "env", "discovery"])
@pytest.mark.parametrize("op", ["audit", "install", "update"])
def test_a_local_policy_chain_bounds_the_policy_network_contacts(
    lifecycle_world: World, op: str, route: str, remote: str
) -> None:
    """#7192: with no network (every connection goes to a counting dead proxy), a
    local policy chain is enforced with no policy contact on ``audit --ci --policy``
    (8 on 970ee2ed: its MCP and executable trust readers discovered the org policy)
    and on ``APM_POLICY_SOURCE`` (control), and at most one discovery attempt on
    ``install``/``update --policy``, which still combine with the org policy. The
    deny verdict and exit code are unchanged. [discovery] is the non-vacuous control:
    the same command without a local source does contact the network."""
    world = lifecycle_world
    _deps_world(world, op, remote)
    child = _local_chain(world)
    argv = _argv(world, op)
    if route == "policy-flag":
        argv = [*argv, "--policy", str(child)]
    elif route == "env":
        _select(world, str(child))
    proxy = CountingDeadProxy("closed")
    _route_through(world, proxy)
    try:
        result = _run(world, argv)
    finally:
        proxy.close()

    output = _output(result)
    if route == "discovery":
        assert result.returncode == 0, output
        assert proxy.connections >= 1, "the control made no network attempt"
        return
    assert result.returncode == 1, output
    assert ("denied by pattern" if op != "audit" else "dependency-denylist") in output, output
    bound = 0 if op == "audit" or route == "env" else 1
    assert proxy.connections <= bound, (proxy.connections, output)


@pytest.mark.parametrize("mode", ["closed", "silent"])
@pytest.mark.parametrize("op", ["install", "update"])
def test_an_unreachable_org_host_keeps_the_local_policy_verdict(
    lifecycle_world: World, op: str, mode: str
) -> None:
    """#7192: ``install``/``update --policy <local chain>`` with the org host refusing
    or never answering makes one discovery attempt, within twice the policy fetch
    timeout plus slack, and keeps the same deny verdict."""
    world = lifecycle_world
    _prepare(world, op)
    child = _local_chain(world)
    proxy = CountingDeadProxy(mode)
    _route_through(world, proxy)
    started = time.monotonic()
    try:
        result = _run(world, [*_argv(world, op), "--policy", str(child)])
    finally:
        proxy.close()
    elapsed = time.monotonic() - started

    output = _output(result)
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    assert proxy.connections <= 1, proxy.connections
    assert elapsed < 2 * POLICY_FETCH_TIMEOUT + 5, elapsed


def test_a_local_policy_never_relaxes_the_org_policy(lifecycle_world: World) -> None:
    """#7192 no-bypass: ``install --policy`` still combines with the discovered org
    policy, so a permissive local file cannot re-allow what the org denies; discovery
    asks each policy repository at most once."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    permissive = world.root / "permissive.yml"
    permissive.write_text(yaml.safe_dump({**_ALLOW, "name": "permissive"}))
    replay = _replay(world)
    before = replay.observe()

    result = _run(world, [*_argv(world, "install"), "--policy", str(permissive)])

    output = _output(result)
    assert result.returncode == 1, output
    assert "denied by pattern" in output, output
    assert not oracles.durable_changes(before, replay.observe())
    paths = [e["path"] for e in world.services.egress_log() if "/contents/" in e["path"]]
    assert paths and len(paths) == len(set(paths)), paths


def test_an_audit_policy_selection_ends_with_its_command(lifecycle_world: World) -> None:
    """#7192: ``audit --ci --policy`` binds its policy for that command only. The next
    command in the same checkout discovers the org policy again."""
    world = lifecycle_world
    _split_host(world)
    _installed_without_policy(world)
    child = _local_chain(world)

    audited = _run(world, ["audit", "--ci", "--policy", str(child)])
    installed = _run(world, ["install"])

    assert audited.returncode == 1, _output(audited)
    assert installed.returncode == 0, _output(installed)
    assert any(entry["host"] == SSH_HOST for entry in world.services.egress_log())


@pytest.mark.parametrize(("org", "local"), [("mcp-deny", "allow"), ("allow", "mcp-deny")])
def test_audit_policy_judges_like_the_selected_source_whatever_the_org_says(
    lifecycle_world: World, org: str, local: str
) -> None:
    """#7192: the org policy and the local ``--policy`` file disagree on MCP servers;
    ``audit --ci --policy`` reports exactly what ``APM_POLICY_SOURCE`` set to the same
    file reports (it replaces discovery), checks and exit code alike."""
    world = lifecycle_world
    use_policy(world, org)
    world.env["APM_POLICY_DISABLE"] = "1"
    seeded = _run(world, ["install", world.packages[DENIED_PACKAGE].spec, "--trust-bin"])
    del world.env["APM_POLICY_DISABLE"]
    assert seeded.returncode == 0, _output(seeded)
    # A rule keeps the file non-empty: an empty selected policy is skipped.
    document = {**_ALLOW, "name": "local", "dependencies": {"deny": ["nobody/*"]}}
    if local == "mcp-deny":
        document["mcp"] = {"deny": ["*"]}
    selected = world.root / "local.yml"
    selected.write_text(yaml.safe_dump(document))

    flagged = _run(world, ["audit", "--ci", "--policy", str(selected), "-f", "json"])
    _select(world, str(selected))
    chosen = _run(world, ["audit", "--ci", "-f", "json"])

    assert flagged.returncode == chosen.returncode, (_output(flagged), _output(chosen))
    assert json.loads(flagged.stdout)["checks"] == json.loads(chosen.stdout)["checks"]
