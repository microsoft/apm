"""Installed-CLI proof that explicit refresh revalidates marketplace catalogs (#3279).

A loopback HTTPS server signed by a private CA hosts ``url`` catalogs whose
plugins live in a local Git repository reached through a URL rewrite. The
catalog changes while the consumer's cached copy is still inside its TTL.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackage, LocalPackageFactory

from .test_tls_custom_ca import _OPENSSL_EXECUTABLE, private_ca_https_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.skipif(_OPENSSL_EXECUTABLE is None, reason="openssl CLI not available"),
]

_REMOTE = "https://gitlab.example.invalid/team/skills"
_INSTALL = ("--target", "codex", "--no-policy", "--parallel-downloads", "0")
_NOT_CURRENT = "Could not verify that marketplace"


def _skill(name: str, release: str) -> str:
    return f"---\nname: {name}\ndescription: {name} fixture\n---\n# {name} {release}\n"


def _entry(name: str, ref: str) -> dict[str, object]:
    return {
        "name": name,
        "source": {"source": "git-subdir", "url": _REMOTE, "path": f"plugins/{name}", "ref": ref},
    }


@dataclass
class _Catalogs:
    """Mutable hosted catalogs with conditional-request support and request counts."""

    bodies: dict[str, object] = field(default_factory=dict)
    modes: dict[str, str] = field(default_factory=dict)
    requests: dict[str, list[int]] = field(default_factory=dict)

    def publish(self, name: str, plugins: list[dict[str, object]]) -> None:
        self.bodies[name] = {"name": name, "owner": {"name": "APM Test"}, "plugins": plugins}

    def count(self, name: str) -> int:
        return len(self.requests.get(name, []))

    def statuses(self, name: str) -> list[int]:
        return list(self.requests.get(name, []))

    def handler(self) -> type[BaseHTTPRequestHandler]:
        catalogs = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                name = urlparse(self.path).path.strip("/").split("/")[0]
                mode = catalogs.modes.get(name, "ok")
                if mode == "unavailable":
                    self._reply(name, 503, b"unavailable")
                    return
                if mode == "invalid":
                    self._reply(name, 200, b"<html>not a catalog</html>")
                    return
                catalog = catalogs.bodies[name]
                if mode == "malformed-entry":
                    catalog = {**catalog, "plugins": [None, *catalog["plugins"]]}
                if mode == "missing-repo":
                    broken = {"name": "broken", "source": {"source": "github"}}
                    catalog = {**catalog, "plugins": [*catalog["plugins"], broken]}
                body = json.dumps(catalog).encode()
                etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
                if self.headers.get("If-None-Match") == etag:
                    self._reply(name, 304, b"", etag=etag)
                    return
                self._reply(name, 200, body, etag=etag)

            def _reply(self, name: str, status: int, body: bytes, *, etag: str = "") -> None:
                catalogs.requests.setdefault(name, []).append(status)
                self.send_response(status)
                if etag:
                    self.send_header("ETag", etag)
                if status != 304:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if status != 304:
                    self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                pass

        return Handler


@dataclass
class _World:
    catalogs: _Catalogs
    server: SimpleNamespace
    isolated: IsolatedApmEnvironment
    consumer: LocalPackage
    env: dict[str, str]
    runner: ApmLifecycleRunner

    def run(self, *args: str, scenario: str) -> CommandResult:
        return self.runner.run(args, scenario_id=scenario, cwd=self.consumer.root, env=self.env)

    def catalog_url(self, name: str) -> str:
        return f"https://127.0.0.1:{self.server.port}/{name}/marketplace.json"

    def deployed(self, name: str) -> str:
        return (self.consumer.root / ".agents/skills" / name / "SKILL.md").read_text("utf-8")

    def state(self) -> dict[Path, bytes]:
        """Bytes of the manifest, lockfile, deployed skills and catalog caches."""
        roots = (
            self.consumer.root / "apm.yml",
            self.consumer.root / "apm.lock.yaml",
            self.consumer.root / ".agents",
            self.isolated.config_root / "cache" / "marketplace",
        )
        snapshot: dict[Path, bytes] = {}
        for root in roots:
            files = [root] if root.is_file() else sorted(root.rglob("*"))
            for path in files:
                if path.is_file() and not path.name.endswith(".meta.json"):
                    snapshot[path] = path.read_bytes()
        return snapshot


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nrc={result.returncode}\n{result.stdout}\n{result.stderr}"


def _output(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.fixture
def world(tmp_path: Path, apm_binary_path: Path) -> Iterator[_World]:
    catalogs = _Catalogs()
    with private_ca_https_server(tmp_path / "ca", handler=catalogs.handler()) as server:
        isolated = IsolatedApmEnvironment.create(
            tmp_path.resolve() / "isolated", base_env=dict(os.environ)
        )
        repositories = LocalGitRepositoryFactory(
            isolated.repository_root, env=isolated.subprocess_env()
        )
        repository = repositories.create("skills")
        packages = LocalPackageFactory(repository.worktree / "plugins")
        plugins = {name: packages.create(name, targets=("codex",)) for name in ("foo", "bar")}
        for release in ("v1", "v2"):
            for name, package in plugins.items():
                packages.add_skill(package, name, _skill(name, release))
            commit = repositories.commit(repository, message=f"release {release}")
            repositories.tag(repository, release, commit)
        env = repositories.url_rewrite_subprocess_env(repository, _REMOTE)
        env["APM_EXTRA_CA_BUNDLE"] = server.ca_path
        env["APM_TEST_LOOPBACK_PORTS"] = str(server.port)
        consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("codex",))
        runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        yield _World(catalogs, server, isolated, consumer, env, runner)


def _register(world: _World, *names: str) -> None:
    for name in names:
        world.catalogs.publish(name, [_entry("foo", "v1"), _entry("bar", "v1")])
        added = world.run(
            "marketplace",
            "add",
            world.catalog_url(name),
            "--name",
            name,
            scenario=f"register-{name}",
        )
        assert added.returncode == 0, _evidence(added)


def _declare_from_catalog(world: _World, *names: str) -> None:
    """Declare object-form ``name`` + ``marketplace`` dependencies in apm.yml."""
    manifest = world.consumer.manifest_path
    entries = "".join(f"    - name: {name}\n      marketplace: acme\n" for name in names)
    manifest.write_text(
        manifest.read_text("utf-8").rstrip("\n") + "\ndependencies:\n  apm:\n" + entries,
        encoding="utf-8",
    )


def test_refresh_rejects_removed_entry_that_the_cache_still_lists(world: _World) -> None:
    """Positional route: a fresh-but-outdated cache no longer answers --refresh."""
    _register(world, "acme")
    seeded = world.run("install", "foo@acme", "bar@acme", *_INSTALL, scenario="seed")
    assert seeded.returncode == 0, _evidence(seeded)
    assert world.catalogs.count("acme") == 1

    world.catalogs.publish("acme", [_entry("bar", "v1")])
    cached = world.run("install", "foo@acme", *_INSTALL, scenario="ordinary-cached")
    assert cached.returncode == 0, _evidence(cached)
    assert world.catalogs.count("acme") == 1, "ordinary install must keep the cached catalog"

    # Two selections from one source share one revalidated answer.
    both = world.run(
        "install", "--refresh", "foo@acme", "bar@acme", *_INSTALL, scenario="refresh-both"
    )
    assert "Plugin 'foo' not found in marketplace 'acme'" in _output(both), _evidence(both)
    assert "bar#v1 (already in apm.yml)" in _output(both)
    assert world.catalogs.statuses("acme") == [200, 200]

    before = world.state()
    alone = world.run("install", "--refresh", "foo@acme", *_INSTALL, scenario="refresh-removed")
    assert alone.returncode == 1, _evidence(alone)
    assert "Plugin 'foo' not found in marketplace 'acme'" in _output(alone)
    assert world.state() == before
    assert world.catalogs.statuses("acme") == [200, 200, 304]


def test_update_follows_changed_pins_and_respects_selection(world: _World) -> None:
    """Object-form route: apm update resolves a re-pinned entry; selection limits scope."""
    _register(world, "acme")
    _declare_from_catalog(world, "foo", "bar")
    seeded = world.run("install", *_INSTALL, scenario="object-seed")
    assert seeded.returncode == 0, _evidence(seeded)
    assert world.deployed("foo") == _skill("foo", "v1")
    assert world.catalogs.statuses("acme") == [200], "registration already cached the catalog"

    world.catalogs.publish("acme", [_entry("foo", "v2"), _entry("bar", "v2")])
    plain = world.run("install", *_INSTALL, scenario="object-plain")
    assert plain.returncode == 0, _evidence(plain)
    assert world.catalogs.statuses("acme") == [200]
    assert world.deployed("foo") == _skill("foo", "v1")

    selected = world.run("update", "foo@acme", "--yes", "--target", "codex", scenario="update-foo")
    assert selected.returncode == 0, _evidence(selected)
    assert world.catalogs.statuses("acme") == [200, 200]
    assert world.deployed("foo") == _skill("foo", "v2")
    assert world.deployed("bar") == _skill("bar", "v1")

    everything = world.run("update", "--yes", "--target", "codex", scenario="update-all")
    assert everything.returncode == 0, _evidence(everything)
    assert world.catalogs.statuses("acme") == [200, 200, 304]
    assert world.deployed("bar") == _skill("bar", "v2")


def test_deprecated_deps_update_follows_a_repinned_catalog(world: _World) -> None:
    """`apm deps update` revalidates the catalog like `apm update` (#3961)."""
    _register(world, "acme")
    _declare_from_catalog(world, "foo")
    seeded = world.run("install", *_INSTALL, scenario="deps-update-seed")
    assert seeded.returncode == 0, _evidence(seeded)
    world.catalogs.publish("acme", [_entry("foo", "v2")])

    updated = world.run("deps", "update", "--target", "codex", scenario="deps-update")
    assert updated.returncode == 0, _evidence(updated)
    assert world.catalogs.statuses("acme") == [200, 200]
    assert world.deployed("foo") == _skill("foo", "v2")


@pytest.mark.parametrize("mode", ["unavailable", "invalid", "malformed-entry", "missing-repo"])
def test_refresh_fails_closed_and_preserves_state(world: _World, mode: str) -> None:
    """An unverifiable catalog fails --refresh and update without touching any bytes."""
    _register(world, "acme")
    _declare_from_catalog(world, "foo")
    seeded = world.run("install", *_INSTALL, scenario="seed")
    assert seeded.returncode == 0, _evidence(seeded)
    world.catalogs.modes["acme"] = mode
    before = world.state()

    results = world.runner.run_sequence(
        (
            ("install", "--refresh", *_INSTALL),
            ("install", "--refresh", "bar@acme", *_INSTALL),
            ("update", "--yes", "--target", "codex"),
            # Every update-intent entry point revalidates (#3961).
            ("deps", "update", "--target", "codex"),
            ("lock", "--update"),
        ),
        expected_returncodes=(1, 1, 1, 1, 1),
        scenario_id=f"refresh-{mode}",
        cwd=world.consumer.root,
        env=world.env,
    )
    for result in results:
        assert _NOT_CURRENT in _output(result), _evidence(result)
        assert "not found in marketplace" not in _output(result)
    assert world.state() == before

    # The retained cache still serves ordinary installs.
    ordinary = world.run("install", *_INSTALL, scenario="ordinary-after-failure")
    assert ordinary.returncode == 0, _evidence(ordinary)
    assert world.deployed("foo") == _skill("foo", "v1")


def _expire_caches(world: _World) -> None:
    for meta in (world.isolated.config_root / "cache" / "marketplace").glob("*.meta.json"):
        data = json.loads(meta.read_text("utf-8"))
        data["fetched_at"] = 0
        meta.write_text(json.dumps(data), encoding="utf-8")


def test_mixed_batch_fails_whole_and_skips_unrelated_catalogs(world: _World) -> None:
    """One unverifiable catalog fails the batch; shadow checks never spend requests."""
    _register(world, "acme", "beta")
    seeded = world.run("install", "foo@acme", *_INSTALL, scenario="seed")
    assert seeded.returncode == 0, _evidence(seeded)
    _expire_caches(world)
    baseline = (world.catalogs.count("acme"), world.catalogs.count("beta"))

    # Expired caches would otherwise make shadow detection fetch the other catalog.
    both = world.run(
        "install", "--refresh", "bar@acme", "foo@beta", *_INSTALL, scenario="refresh-two-sources"
    )
    assert both.returncode == 0, _evidence(both)
    assert (world.catalogs.count("acme"), world.catalogs.count("beta")) == (
        baseline[0] + 1,
        baseline[1] + 1,
    )

    world.catalogs.modes["beta"] = "unavailable"
    before = world.state()
    mixed = world.run(
        "install", "--refresh", "foo@acme", "bar@beta", *_INSTALL, scenario="refresh-mixed"
    )
    assert mixed.returncode == 1, _evidence(mixed)
    assert _NOT_CURRENT in _output(mixed)
    assert world.state() == before


def test_frozen_replay_needs_no_live_catalog(world: _World) -> None:
    """A locked restore never acquires a catalog request, even with --refresh."""
    _register(world, "acme")
    _declare_from_catalog(world, "foo")
    seeded = world.run("install", *_INSTALL, scenario="seed")
    assert seeded.returncode == 0, _evidence(seeded)
    world.catalogs.modes["acme"] = "unavailable"
    requests = world.catalogs.count("acme")
    before = world.state()

    for args in (("install", "--frozen"), ("install", "--frozen", "--refresh")):
        frozen = world.run(*args, *_INSTALL, scenario=" ".join(args))
        assert frozen.returncode == 0, _evidence(frozen)
        assert world.catalogs.count("acme") == requests
        assert world.state() == before


def test_local_catalog_stays_a_local_read_under_refresh(world: _World) -> None:
    """Explicit refresh reads a local catalog directly, never as an unverifiable remote."""
    catalog_dir = world.isolated.work_root / "local-catalog"
    catalog_dir.mkdir()
    catalog = catalog_dir / "marketplace.json"
    catalog.write_text(
        json.dumps(
            {"name": "loc", "owner": {"name": "APM Test"}, "plugins": [_entry("foo", "v1")]}
        ),
        encoding="utf-8",
    )
    added = world.run("marketplace", "add", str(catalog_dir), "--name", "loc", scenario="add-local")
    assert added.returncode == 0, _evidence(added)

    refreshed = world.run("install", "--refresh", "foo@loc", *_INSTALL, scenario="local-refresh")
    assert refreshed.returncode == 0, _evidence(refreshed)
    assert world.deployed("foo") == _skill("foo", "v1")

    catalog.write_text(
        json.dumps(
            {"name": "loc", "owner": {"name": "APM Test"}, "plugins": [_entry("bar", "v1")]}
        ),
        encoding="utf-8",
    )
    removed = world.run("install", "--refresh", "foo@loc", *_INSTALL, scenario="local-removed")
    assert removed.returncode == 1, _evidence(removed)
    assert "Plugin 'foo' not found in marketplace 'loc'" in _output(removed)
    assert _NOT_CURRENT not in _output(removed)
    assert world.catalogs.requests == {}


def test_marketplace_update_reports_partial_failure(world: _World) -> None:
    """Named and all-catalog refreshes revalidate, keep the last valid cache and exit nonzero."""
    _register(world, "acme", "beta")
    cache_root = world.isolated.config_root / "cache" / "marketplace"

    named = world.run("marketplace", "update", "acme", scenario="named-304")
    assert named.returncode == 0, _evidence(named)
    assert world.catalogs.statuses("acme") == [200, 304]

    world.catalogs.publish("acme", [_entry("bar", "v1")])
    world.catalogs.modes["beta"] = "unavailable"
    beta_cache = {p: p.read_bytes() for p in cache_root.glob("*.json") if "meta" not in p.name}
    batch = world.run("marketplace", "update", scenario="all-partial")
    assert batch.returncode == 1, _evidence(batch)
    output = _output(batch)
    assert "acme (1 plugin)" in output
    assert "failed: beta" in output
    assert "Marketplace cache refreshed" not in output

    failed_named = world.run("marketplace", "update", "beta", scenario="named-failure")
    assert failed_named.returncode == 1, _evidence(failed_named)
    assert _NOT_CURRENT in _output(failed_named)
    acme_cache = [p for p in beta_cache if json.loads(p.read_text("utf-8"))["name"] == "acme"]
    assert len(acme_cache) == 1
    assert json.loads(acme_cache[0].read_text("utf-8"))["plugins"] == [_entry("bar", "v1")]
    for path, data in beta_cache.items():
        if path not in acme_cache:
            assert path.read_bytes() == data

    browse = world.run("marketplace", "browse", "beta", scenario="browse-fallback")
    assert browse.returncode == 0, _evidence(browse)
    assert "foo@beta" in browse.stdout


# Shape of Anthropic's official catalog entry that blocked every refresh (#5886).
_COMMAND_ENTRY = {
    "name": "xcode",
    "source": {
        "source": "command",
        "command": "xcrun agent plugin path --plugin-format claude",
        "mode": "link",
    },
}


# A hostile entry name: an ANSI escape and a non-ASCII character.
_HOSTILE_ENTRY = {
    "name": "evil\x1b[31m\u00e9",
    "source": {"source": "command", "command": "true"},
}


def _skipped(name: str, marketplace: str) -> str:
    return (
        f"[!] Skipped plugin '{name}' in marketplace '{marketplace}': "
        "unsupported source type 'command'"
    )


def _skipped_lines(result: CommandResult) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    assert all(" " <= char <= "~" for line in lines for char in line), _evidence(result)
    return [line.strip() for line in lines if "Skipped plugin" in line]


def _catalog_cache(world: _World, name: str) -> dict[str, object]:
    cache_root = world.isolated.config_root / "cache" / "marketplace"
    for path in cache_root.glob("*.json"):
        if not path.name.endswith(".meta.json"):
            data = json.loads(path.read_text("utf-8"))
            if data.get("name") == name:
                return data
    raise AssertionError(f"no cached catalog for {name!r}")


def test_marketplace_update_reports_unsupported_source_entry_once(world: _World) -> None:
    """A well-formed entry apm cannot install no longer blocks a refresh (#5886)."""
    _register(world, "acme")
    catalog = [_entry("foo", "v1"), _entry("bar", "v1"), _COMMAND_ENTRY, _HOSTILE_ENTRY]
    world.catalogs.publish("acme", catalog)

    for args in (("marketplace", "update", "acme"), ("marketplace", "update")):
        result = world.run(*args, scenario=" ".join(args))
        assert result.returncode == 0, _evidence(result)
        assert _skipped_lines(result) == [
            _skipped("xcode", "acme"),
            _skipped("evil?[31m?", "acme"),
        ], _evidence(result)
        assert _NOT_CURRENT not in _output(result)
        assert _catalog_cache(world, "acme")["plugins"] == catalog
    assert "Marketplace cache refreshed" in _output(result)

    # An ordinary install reads the warm cache and reports nothing.
    installed = world.run("install", "foo@acme", *_INSTALL, scenario="install-after-update")
    assert installed.returncode == 0, _evidence(installed)
    assert _skipped_lines(installed) == []
    assert world.deployed("foo") == _skill("foo", "v1")


def test_marketplace_update_still_rejects_malformed_entry(world: _World) -> None:
    """A malformed entry still fails the refresh and keeps the last valid cache (#5886)."""
    _register(world, "acme")
    cached = _catalog_cache(world, "acme")
    world.catalogs.publish(
        "acme", [_entry("foo", "v1"), {"name": "broken", "source": {"source": "github"}}]
    )
    before = world.state()

    result = world.run("marketplace", "update", "acme", scenario="malformed-update")
    assert result.returncode == 1, _evidence(result)
    output = _output(result)
    assert _NOT_CURRENT in output
    assert "plugins[1].source: github requires an owner/repository field" in output
    assert "Skipped plugin" not in output
    assert world.state() == before
    assert _catalog_cache(world, "acme") == cached


def test_update_intent_reports_unsupported_source_entry_once(world: _World) -> None:
    """Every update-intent command refreshes past the entry and reports it once (#5886)."""
    _register(world, "acme")
    _declare_from_catalog(world, "foo", "bar")
    seeded = world.run("install", *_INSTALL, scenario="seed")
    assert seeded.returncode == 0, _evidence(seeded)
    world.catalogs.publish("acme", [_entry("foo", "v2"), _entry("bar", "v2"), _COMMAND_ENTRY])

    for args in (
        ("install", "--refresh", *_INSTALL),
        ("install", "--refresh", "foo@acme", "bar@acme", *_INSTALL),
        ("update", "--yes", "--target", "codex"),
        ("deps", "update", "--target", "codex"),
        ("lock", "--update"),
    ):
        result = world.run(*args, scenario=" ".join(args))
        assert result.returncode == 0, _evidence(result)
        assert _skipped_lines(result) == [_skipped("xcode", "acme")], _evidence(result)
    assert world.deployed("foo") == _skill("foo", "v2")
    assert world.deployed("bar") == _skill("bar", "v2")

    ordinary = world.run("install", *_INSTALL, scenario="ordinary-cached")
    assert ordinary.returncode == 0, _evidence(ordinary)
    assert "xcode" not in ordinary.stdout + ordinary.stderr


def test_refresh_reports_each_catalog_skipped_entry_once(world: _World) -> None:
    """One refresh across two catalogs names each skipped entry once; cached reads stay quiet."""
    _register(world, "acme", "beta")
    for name in ("acme", "beta"):
        world.catalogs.publish(name, [_entry("foo", "v1"), _entry("bar", "v1"), _COMMAND_ENTRY])

    both = world.run(
        "install", "--refresh", "foo@acme", "bar@beta", *_INSTALL, scenario="refresh-two"
    )
    assert both.returncode == 0, _evidence(both)
    assert sorted(_skipped_lines(both)) == [_skipped("xcode", "acme"), _skipped("xcode", "beta")]

    cached = world.run("install", "bar@acme", *_INSTALL, scenario="ordinary-warm-cache")
    assert cached.returncode == 0, _evidence(cached)
    assert _skipped_lines(cached) == []
    assert world.deployed("bar") == _skill("bar", "v1")
