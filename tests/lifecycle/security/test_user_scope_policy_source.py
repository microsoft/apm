"""A user-scope policy source governs ``-g`` installs (#3703, slice 1).

PROMISE: org policy can govern user-scope installs -- with
``apm config set policy-source <file|https-url>``, ``apm install -g``
enforces that source, fails closed when it cannot load, and names it; with
no key set, ``-g`` behaves as before, and ``APM_POLICY_SOURCE`` alone (a
project-scope selection) never blocks ``-g`` but says so once (source:
docs/src/content/docs/enterprise/apm-policy.mdx).

CELL. OP=install SCOPE=user x SRC in {file, https, unreachable https, unset,
APM_POLICY_SOURCE only} x NET in {online, offline with a cached copy}. Blocked
runs assert APM_HOME is byte-unchanged (I4, I7).
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, routes
from tests.lifecycle.world.services import DENIED_PACKAGE, policy_documents
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-OWN-policy-outcome-routing"),
]

SOURCE_HOST = routes.MIRROR_HOSTS[0]
_NOTICE = "APM_POLICY_SOURCE does not apply to user-scope (-g) commands"
_ALLOW = {"name": "user-allow", "version": "1.0", "enforcement": "block"}


def _document(name: str) -> bytes:
    return yaml.safe_dump(policy_documents()[name]).encode()


def _serve(world: World, name: str, body: bytes, status: int = 200) -> str:
    path = f"/policies/{name}"
    world.services.script(SOURCE_HOST, path, status, {"Content-Type": "text/yaml"}, body)
    return f"https://{SOURCE_HOST}{path}"


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _set_source(world: World, ref: str) -> None:
    result = driver.run(world, ["config", "set", "policy-source", ref])
    assert result.returncode == 0, _output(result)


def _install_g(world: World) -> CommandResult:
    return driver.run(world, ["install", world.packages[DENIED_PACKAGE].spec], scope="user")


def _apm_home_bytes(world: World) -> dict[str, bytes]:
    root = world.apm_home
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and "cache" not in path.parts
    }


def _deployed(world: World) -> bool:
    lock = world.apm_home / "apm.lock.yaml"
    return lock.is_file() and DENIED_PACKAGE in lock.read_text(encoding="utf-8")


@pytest.mark.parametrize("form", ["file", "https"])
def test_a_user_source_that_denies_the_package_refuses_install_g(
    lifecycle_world: World, form: str
) -> None:
    world = lifecycle_world
    if form == "file":
        policy = world.root / "user-policy.yml"
        policy.write_bytes(_document("deny-pkg"))
        ref, named = str(policy), "user-policy.yml"
    else:
        ref, named = _serve(world, "deny.yml", _document("deny-pkg")), SOURCE_HOST
    _set_source(world, ref)
    before = _apm_home_bytes(world)

    result = _install_g(world)

    assert result.returncode == 1, _output(result)
    assert named in _output(result), _output(result)
    assert "APM_POLICY_SOURCE" not in _output(result), _output(result)
    assert not _deployed(world)
    assert _apm_home_bytes(world) == before


def test_an_unreachable_user_source_fails_closed(lifecycle_world: World) -> None:
    world = lifecycle_world
    _set_source(world, _serve(world, "gone.yml", b"unavailable", status=503))
    before = _apm_home_bytes(world)

    result = _install_g(world)

    assert result.returncode == 1, _output(result)
    assert f"config policy-source https://{SOURCE_HOST}" in _output(result), _output(result)
    # #7586: the refusal names the key, not a --policy flag nobody passed.
    said = " ".join(_output(result).split())
    assert "; a source set by the policy-source config key must load whatever" in said, said
    assert "--policy source" not in said and ".); a " not in said, said
    assert not _deployed(world)
    assert _apm_home_bytes(world) == before


def test_no_user_source_keeps_install_g_unchanged(lifecycle_world: World) -> None:
    world = lifecycle_world

    result = _install_g(world)

    assert result.returncode == 0, _output(result)
    assert _deployed(world)
    assert _NOTICE not in _output(result)
    assert not any(entry["host"] == SOURCE_HOST for entry in world.services.egress_log())


def test_apm_policy_source_alone_never_blocks_install_g_and_says_so_once(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    world.env["APM_POLICY_SOURCE"] = _serve(world, "deny.yml", _document("deny-pkg"))

    result = _install_g(world)

    assert result.returncode == 0, _output(result)
    assert _deployed(world)
    assert _output(result).count(_NOTICE) == 1, _output(result)
    assert "apm config set policy-source" in _output(result), _output(result)
    assert not any(entry["host"] == SOURCE_HOST for entry in world.services.egress_log())


def test_policy_status_g_names_the_user_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    _set_source(world, _serve(world, "allow.yml", yaml.safe_dump(_ALLOW).encode()))

    result = driver.run(world, ["policy", "status", "-g"])

    assert result.returncode == 0, _output(result)
    assert SOURCE_HOST in _output(result), _output(result)


def test_offline_install_g_uses_the_cached_user_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    deny = _serve(world, "deny.yml", _document("deny-pkg"))
    _set_source(world, deny)
    assert driver.run(world, ["policy", "status", "-g"]).returncode == 0
    _serve(world, "deny.yml", b"unavailable", status=503)
    world.services.proxy.clear()

    result = _install_g(world)

    assert result.returncode == 1, _output(result)
    # The deny reason comes from the cached policy: the host answered nothing.
    assert "(cached, fetched" in _output(result), _output(result)
    assert f"denied by pattern: **/{DENIED_PACKAGE}" in _output(result), _output(result)
    assert "(dependency-denylist)" in _output(result), _output(result)
    assert not any(entry["host"] == SOURCE_HOST for entry in world.services.egress_log())
    assert not _deployed(world)


def test_the_key_is_stored_and_unset(lifecycle_world: World) -> None:
    world = lifecycle_world
    policy = Path(world.root) / "user-policy.yml"
    policy.write_bytes(yaml.safe_dump(_ALLOW).encode())
    _set_source(world, str(policy))

    shown = driver.run(world, ["config", "get", "policy-source"])
    assert str(policy) in _output(shown), _output(shown)
    unset = driver.run(world, ["config", "unset", "policy-source"])
    assert unset.returncode == 0, _output(unset)
    assert str(policy) not in _output(driver.run(world, ["config", "get", "policy-source"]))


_SIGNATURE = "c2lnbmVkLXBvbGljeS11cmwtc2VjcmV0"
_FRAGMENT_TOKEN = "fragmenttokenvalue42"
_SIGNED_PATH = "/policies/signed.yml"


def _config_surface(world: World, surface: str, ref: str) -> CommandResult:
    """Run the config surface that echoes the policy-source value."""
    if surface == "set":
        return driver.run(world, ["config", "set", "policy-source", ref])
    _set_source(world, ref)
    argv = ["config", "get", "policy-source"] if surface == "get" else ["config", "list"]
    return driver.run(world, argv)


def _shown_source_urls(text: str) -> list[tuple[str | None, str, str, str]]:
    """``(hostname, path, query, fragment)`` of each printed URL on SOURCE_HOST."""
    urls = [tok.strip("'\".,;()") for tok in text.split() if "://" in tok]
    parsed = [urlsplit(url) for url in urls]
    return [(p.hostname, p.path, p.query, p.fragment) for p in parsed if p.hostname == SOURCE_HOST]


@pytest.mark.parametrize("surface", ["set", "get", "list"])
def test_a_signed_policy_source_url_is_never_printed(lifecycle_world: World, surface: str) -> None:
    """#6826 review FiEr6: a signed (SAS-style) policy-source URL keeps its query and
    fragment out of ``config set``, ``config get`` and the ``apm config`` listing, on
    stdout and stderr; the source still prints, as ``apm policy status`` shows it."""
    world = lifecycle_world
    signed = f"https://{SOURCE_HOST}{_SIGNED_PATH}?sv=2025-01-01&sig={_SIGNATURE}#{_FRAGMENT_TOKEN}"

    result = _config_surface(world, surface, signed)

    assert result.returncode == 0, _output(result)
    for stream in (result.stdout, result.stderr):
        for secret in (_SIGNATURE, _FRAGMENT_TOKEN):
            assert secret not in stream, stream
    assert _shown_source_urls(result.stdout) == [(SOURCE_HOST, _SIGNED_PATH, "", "")], result.stdout


@pytest.mark.parametrize("surface", ["set", "get", "list"])
def test_a_plain_policy_source_url_prints_as_before(lifecycle_world: World, surface: str) -> None:
    """Control: a policy-source URL without query or fragment prints whole."""
    world = lifecycle_world

    result = _config_surface(world, surface, f"https://{SOURCE_HOST}{_SIGNED_PATH}")

    assert result.returncode == 0, _output(result)
    assert _shown_source_urls(result.stdout) == [(SOURCE_HOST, _SIGNED_PATH, "", "")], result.stdout


def test_no_policy_still_skips_the_user_source(lifecycle_world: World) -> None:
    world = lifecycle_world
    _set_source(world, _serve(world, "deny.yml", _document("deny-pkg")))

    result = driver.run(
        world, ["install", world.packages[DENIED_PACKAGE].spec, "--no-policy"], scope="user"
    )

    assert result.returncode == 0, _output(result)
    assert _deployed(world)


def test_uninstall_g_refuses_before_any_change_when_the_user_source_cannot_load(
    lifecycle_world: World,
) -> None:
    """L1 #6659: the last package is not removed while the selected source is unusable."""
    world = lifecycle_world
    installed = _install_g(world)
    assert installed.returncode == 0, _output(installed)
    _set_source(world, str(world.root / "missing-policy.yml"))
    before = _apm_home_bytes(world)

    result = driver.run(world, ["uninstall", world.packages[DENIED_PACKAGE].spec], scope="user")

    assert result.returncode == 1, _output(result)
    assert "missing-policy.yml" in _output(result), _output(result)
    assert _apm_home_bytes(world) == before


def test_update_g_without_dependencies_fails_closed_on_a_missing_user_source(
    lifecycle_world: World,
) -> None:
    """L1 #6659: a user manifest with no APM dependencies still checks the source."""
    world = lifecycle_world
    _set_source(world, str(world.root / "missing-policy.yml"))

    result = driver.run(world, ["update"], scope="user")

    assert result.returncode == 1, _output(result)
    assert "missing-policy.yml" in _output(result), _output(result)


def _home_bytes(world: World) -> dict[str, bytes]:
    """Every regular file under HOME (APM_HOME and the harness hook configs), caches aside."""
    root = world.home
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and "cache" not in path.parts
    }


def _bundle_hooks_g(world: World) -> str:
    """Install the p-exec local bundle at user scope with its hooks deployed; its spec."""
    spec = world.packages["p-exec:bundle"].spec
    first = driver.run(world, ["install", spec], scope="user")
    assert first.returncode == 0, _output(first)
    if "Skipped 1 bundle hook file(s)" in _output(first):
        # The bundle's approval key binds its content; the CLI prints it.
        named = driver.run(world, ["approve", "p-exec"], scope="user")
        key = re.search(r"'(p-exec#[^']+)'", _output(named))
        assert key, _output(named)
        approved = driver.run(world, ["approve", key.group(1)], scope="user")
        assert approved.returncode == 0, _output(approved)
        again = driver.run(world, ["install", spec], scope="user")
        assert again.returncode == 0, _output(again)
    return spec


@pytest.mark.parametrize("source", ["missing-file", "unreachable-https"])
def test_uninstall_g_of_a_local_bundle_refuses_like_the_plain_uninstall(
    lifecycle_world: World, source: str
) -> None:
    """#6659 review: the local-bundle path runs the same -g policy-source preflight
    as a plain uninstall, so an unusable source removes no hook and changes no byte."""
    world = lifecycle_world
    spec = _bundle_hooks_g(world)
    if source == "missing-file":
        ref = str(world.root / "missing-policy.yml")
        named = "missing-policy.yml"
    else:
        ref, named = _serve(world, "gone.yml", b"unavailable", status=503), SOURCE_HOST
    _set_source(world, ref)
    before = _home_bytes(world)

    result = driver.run(world, ["uninstall", spec], scope="user")

    assert result.returncode == 1, _output(result)
    assert named in _output(result), _output(result)
    assert "Resolve the org policy issue above and retry" in _output(result), _output(result)
    assert "Removed hooks from local bundle" not in _output(result), _output(result)
    assert _home_bytes(world) == before


def test_uninstall_g_of_a_local_bundle_still_runs_with_no_user_source(
    lifecycle_world: World,
) -> None:
    """Negative control: with no policy-source key the bundle's hooks are removed."""
    world = lifecycle_world
    spec = _bundle_hooks_g(world)

    result = driver.run(world, ["uninstall", spec], scope="user")

    assert result.returncode == 0, _output(result)
    assert "Removed hooks from local bundle" in _output(result), _output(result)


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and "cache" not in path.parts
    }


@pytest.mark.parametrize("source", ["missing", "unset"])
def test_a_dependency_free_install_g_with_apm_home_apart_reads_the_user_source(
    lifecycle_world: World, source: str
) -> None:
    """#6659 review: -g roots its policy check at APM_HOME (the manifest_root owner), not
    HOME, so with APM_HOME apart a missing source refuses before any write; unset, the
    same install runs (negative control). HOME itself is never written."""
    world = lifecycle_world
    apart = world.root / "apart-apm-home"
    apart.mkdir()
    (apart / "apm.yml").write_text("name: me\nversion: 1.0.0\n", encoding="utf-8")
    world.env["APM_HOME"] = str(apart)
    if source == "missing":
        _set_source(world, str(world.root / "missing-policy.yml"))
    home_before, apart_before = _tree_bytes(world.home), _tree_bytes(apart)

    result = driver.run(world, ["install", "--only=mcp"], scope="user")

    assert _tree_bytes(world.home) == home_before, _output(result)
    if source == "unset":
        assert result.returncode == 0, _output(result)
        return
    assert result.returncode == 1, _output(result)
    assert "missing-policy.yml" in _output(result), _output(result)
    assert _tree_bytes(apart) == apart_before, _output(result)


def test_a_dry_run_install_g_previews_the_user_source_the_real_run_enforces(
    lifecycle_world: World,
) -> None:
    """#6659 review: with APM_HOME apart and an empty user manifest, `install -g --dry-run`
    roots policy at the same manifest_root as the real -g run. It previews the user
    source, never the project-only APM_POLICY_SOURCE, whichever is set."""
    world = lifecycle_world
    apart = world.root / "apart-apm-home"
    apart.mkdir()
    (apart / "apm.yml").write_text("name: me\nversion: 1.0.0\n", encoding="utf-8")
    world.env["APM_HOME"] = str(apart)
    user = world.root / "user-policy.yml"
    user.write_text(yaml.safe_dump(_ALLOW), encoding="utf-8")
    project = world.root / "project-only-policy.yml"
    project.write_text(yaml.safe_dump({**_ALLOW, "name": "project-only"}), encoding="utf-8")
    _set_source(world, str(user))
    world.env["APM_POLICY_SOURCE"] = str(project)

    preview = driver.run(world, ["install", "--only=mcp", "--dry-run"], scope="user")
    real = driver.run(world, ["install", "--only=mcp"], scope="user")

    for result in (preview, real):
        assert result.returncode == 0, _output(result)
        assert "user-policy.yml" in _output(result), _output(result)
        assert "project-only-policy.yml" not in _output(result), _output(result)
