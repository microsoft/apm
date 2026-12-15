"""APMLifecycle: enterprise registry marketplace lifecycle, stage 1 (#3299).

Drives the installed CLI through the enterprise path against an APM-controlled
loopback implementation of the documented Registry HTTP API
(``tests/utils/local_package_registry.py``); no vendor service, account or SDK
is involved. Three isolated environments play the roles:

* producer -- enables registries, publishes a package's required registry
  dependency first, then the package itself;
* employee -- installs the package directly from the registry with the
  registry URL mapping provisioned, then uninstalls it next to an unrelated
  file that must survive, and registers and browses a public HTTPS catalog;
* cold CI -- replays the committed ``apm.yml`` and ``apm.lock.yaml`` with
  ``install --frozen`` while the producer's Git host is unreachable, fails
  closed on an artifact outage and on wrong bytes, then passes ``audit --ci``.

Every step asserts the exit code, the resolved source and version, the
deployed bytes and the lockfile state.

Stage: catalog-following update. The company catalog routes ``widget`` to a
registry selector, then advertises v2 while v3 sits in the same registry.
Locked restore stays on the recorded selection without reading the catalog,
``apm update`` follows the company selection (never v3), a catalog outage
fails the refresh without changing a byte, and a manifest constraint outranks
a later catalog move.

Stage: protected company catalog over a registry entry. The catalog answers
only its own Bearer credential; the catalog and registry credentials each reach
only their own host; locked restore and cold CI need no catalog credential.
Other stages of #3299 land with their owning issues and
are deliberately not represented here.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import sys
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package_registry import (
    LocalPackageRegistry,
    RegistryArtifact,
    flat_registry_archive,
)
from tests.utils.local_scripted_https_proxy import (
    ScriptedHttpsProxy,
    ScriptedRequest,
    ScriptedResponse,
    local_scripted_https_proxy,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "req-rg-001",
        "P-LAW-lockfile.frozen_preserves_bytes",
        "P-OWN-credential-origin-scope",
        "P-OWN-marketplace-locked-selection",
        "P-OWN-marketplace-catalog-credentials",
    ),
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

REGISTRY_HOST = "registry.corp.example"
BASE = "/apm"
REGISTRY_URL = f"https://{REGISTRY_HOST}{BASE}"
REGISTRY_NAME = "corp"
TOKEN = "enterprise-registry-sentinel-3299"
CATALOG_HOST = "catalog.corp.example"
CATALOG_URL = f"https://{CATALOG_HOST}/apm/marketplace.json"
PARTNER_HOST = "catalog.partner.example"
PARTNER_URL = f"https://{PARTNER_HOST}/apm/marketplace.json"
# Shorthand identities resolve to github.com when they are not registry-routed.
PRODUCER_GIT_HOSTS = ("github.com", "api.github.com", "codeload.github.com")
VERSION = "1.0.0"
# Dependency first: the producer publishes ``base`` before ``widget`` needs it.
PACKAGES = (("base", ()), ("widget", (f"acme/base#{VERSION}",)))
INSTALL = ("install", "--target", "copilot", "--no-policy")
SENTINEL = ".github/instructions/team.instructions.md"
SENTINEL_BYTES = b"---\napplyTo: '**'\n---\n# Team rules owned by the consumer\n"
_MARKETPLACE_CREDENTIAL_PREFIXES = (
    "APM_MARKETPLACE_TOKEN_",
    "APM_MARKETPLACE_USER_",
    "APM_MARKETPLACE_PASS_",
)


def _instruction(name: str, version: str = VERSION) -> str:
    body = f"# {name}\n" if version == VERSION else f"# {name} {version}\n"
    return f"---\napplyTo: '**'\ndescription: {name} registry package\n---\n{body}"


def _deployed(name: str) -> str:
    return f".github/instructions/{name}.instructions.md"


def _member(archive: bytes, name: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        return package.read(f".apm/instructions/{name}.instructions.md")


def _evidence(result: CommandResult, proxy: ScriptedHttpsProxy | None = None) -> str:
    text = (
        f"command={result.command[1:]!r} rc={result.returncode}\n{result.stdout}\n{result.stderr}"
    )
    if proxy is not None:
        seen = [(o.host, o.method, o.path, o.status) for o in proxy.observations]
        text += f"\nobservations={seen!r}"
    return text


def _serve_catalog(request: ScriptedRequest, catalog: dict[str, object]) -> ScriptedResponse:
    if request.method == "GET" and request.path == "/apm/marketplace.json":
        body = json.dumps(catalog).encode()
        return ScriptedResponse(200, {"Content-Type": "application/json"}, body)
    return ScriptedResponse(404)


class EnterpriseRegistryWorld:
    """Producer, employee and cold-CI environments around one loopback registry."""

    def __init__(self, tmp_path: Path, binary: Path) -> None:
        self.registry = LocalPackageRegistry(BASE, bearer_token=TOKEN)
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        base_env = dict(os.environ)
        self.producer = IsolatedApmEnvironment.create(tmp_path / "producer", base_env=base_env)
        self.employee = IsolatedApmEnvironment.create(tmp_path / "employee", base_env=base_env)
        self.ci = IsolatedApmEnvironment.create(tmp_path / "cold-ci", base_env=base_env)
        self.tls = tmp_path / "tls"
        self.producer_git: list[ScriptedRequest] = []
        self.catalog_outage = False
        # When set, the company catalog answers only ``Bearer <catalog_token>``.
        self.catalog_token: str | None = None
        self.partner_catalog: dict[str, object] = {"name": "partner-catalog", "plugins": []}
        self.extra_hosts: dict[str, Callable[[ScriptedRequest], ScriptedResponse]] = {}
        self.catalog = {
            "name": "corp-catalog",
            "owner": {"name": "Corp Platform"},
            "plugins": [
                {
                    "name": "widget",
                    "description": "Widget registry package",
                    "source": {"source": "github", "repo": "acme/widget"},
                }
            ],
        }

    def _producer_git(self, request: ScriptedRequest) -> ScriptedResponse:
        self.producer_git.append(request)
        return ScriptedResponse(503, {"Content-Type": "text/plain"}, b"producer Git unreachable")

    def _catalog(self, request: ScriptedRequest) -> ScriptedResponse:
        if self.catalog_outage:
            return ScriptedResponse(503, {"Content-Type": "text/plain"}, b"catalog down")
        if self.catalog_token is not None:
            presented = request.header("Authorization")
            if presented is None:
                return ScriptedResponse(401, {"WWW-Authenticate": 'Bearer realm="corp"'})
            if presented != f"Bearer {self.catalog_token}":
                return ScriptedResponse(403)
        return _serve_catalog(request, self.catalog)

    def _partner(self, request: ScriptedRequest) -> ScriptedResponse:
        return _serve_catalog(request, self.partner_catalog)

    @contextmanager
    def serve(self) -> Iterator[ScriptedHttpsProxy]:
        handlers = {
            REGISTRY_HOST: self.registry.handle,
            CATALOG_HOST: self._catalog,
            PARTNER_HOST: self._partner,
        }
        handlers.update(self.extra_hosts)
        handlers.update(dict.fromkeys(PRODUCER_GIT_HOSTS, self._producer_git))
        with local_scripted_https_proxy(self.tls, handlers) as proxy:
            yield proxy

    def env(self, isolated: IsolatedApmEnvironment, proxy: ScriptedHttpsProxy) -> dict[str, str]:
        env = proxy.child_environment(isolated.subprocess_env())
        # A runner's own catalog credentials must not reach these worlds.
        for name in [key for key in env if key.startswith(_MARKETPLACE_CREDENTIAL_PREFIXES)]:
            del env[name]
        env["APM_NON_INTERACTIVE"] = "1"
        # Test mode keeps the CLI's own update check off the producer Git host.
        env["APM_E2E_TESTS"] = "1"
        env["COLUMNS"] = "400"
        # Let git reach HTTPS so any producer-Git fallback lands on the recorder.
        env["GIT_ALLOW_PROTOCOL"] = "file:https"
        env[f"APM_REGISTRY_TOKEN_{REGISTRY_NAME.upper()}"] = TOKEN
        return env

    def run(
        self, env: dict[str, str], cwd: Path, *args: str, step: str, expect: int | None = 0
    ) -> CommandResult:
        result = self.runner.run(args, scenario_id=step, cwd=cwd, env=env)
        if expect is not None:
            assert result.returncode == expect, f"step={step}\n{_evidence(result)}"
        return result

    def egress_step(
        self,
        proxy: ScriptedHttpsProxy,
        env: dict[str, str],
        cwd: Path,
        *args: str,
        step: str,
        allowed: str | frozenset[str] = REGISTRY_HOST,
        expect_failure: bool = False,
        token_hosts: frozenset[str] | None = None,
    ) -> CommandResult:
        """Run one networked step; egress is judged before the exit code."""
        hosts = {allowed} if isinstance(allowed, str) else allowed
        proxy.clear()
        result = self.run(env, cwd, *args, step=step, expect=None)
        foreign = [(o.host, o.method, o.path) for o in proxy.observations if o.host not in hosts]
        assert foreign == [], f"step={step} reached hosts other than {allowed}: {foreign}"
        assert self.producer_git == [], f"step={step} contacted the producer Git host"
        if token_hosts is not None:
            leaked = proxy.hosts_receiving(TOKEN)
            assert leaked == token_hosts, f"step={step} sent the registry token to {leaked}"
        failed = result.returncode != 0
        assert failed is expect_failure, f"step={step}\n{_evidence(result, proxy)}"
        return result

    def provision(self, isolated: IsolatedApmEnvironment, env: dict[str, str], cwd: Path) -> None:
        """Enable registries and provision the registry URL mapping in user config."""
        self.run(env, cwd, "experimental", "enable", "registries", step="enable-registries")
        self.run(
            env,
            cwd,
            "config",
            "set",
            f"registry.{REGISTRY_NAME}.url",
            REGISTRY_URL,
            step="provision-url-mapping",
        )
        config = json.loads((isolated.config_root / "config.json").read_text(encoding="utf-8"))
        assert config["experimental"]["registries"] is True, config
        assert config["registries"][REGISTRY_NAME]["url"] == REGISTRY_URL, config

    def manifest(
        self, name: str, dependencies: tuple[str, ...] = (), version: str = VERSION
    ) -> dict[str, object]:
        manifest: dict[str, object] = {
            "name": name,
            "version": version,
            "description": f"{name} enterprise registry fixture",
            "registries": {REGISTRY_NAME: {"url": REGISTRY_URL}, "default": REGISTRY_NAME},
        }
        if dependencies:
            manifest["dependencies"] = {"apm": list(dependencies)}
        return manifest

    def publish(
        self,
        proxy: ScriptedHttpsProxy,
        env: dict[str, str],
        name: str,
        version: str = VERSION,
        dependencies: tuple[str, ...] = (),
    ) -> RegistryArtifact:
        """Publish ``acme/<name>`` at *version* through the Registry HTTP API."""
        root = self.producer.work_root / f"{name}-{version}"
        (root / ".apm" / "instructions").mkdir(parents=True)
        dump_yaml(self.manifest(name, dependencies, version), root / "apm.yml")
        source = root / ".apm" / "instructions" / f"{name}.instructions.md"
        source.write_text(_instruction(name, version), encoding="utf-8")
        (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
        self.egress_step(
            proxy,
            env,
            root,
            "publish",
            "--package",
            f"acme/{name}",
            "--registry",
            REGISTRY_NAME,
            step=f"producer-publish-{name}-{version}",
        )
        artifact = self.registry.uploads[-1]
        assert (artifact.package, artifact.version) == (f"acme/{name}", version)
        assert _member(artifact.data, name) == source.read_bytes()
        return artifact

    def publish_all(self, proxy: ScriptedHttpsProxy) -> dict[str, RegistryArtifact]:
        env = self.env(self.producer, proxy)
        self.provision(self.producer, env, self.producer.work_root)
        artifacts = {
            name: self.publish(proxy, env, name, dependencies=dependencies)
            for name, dependencies in PACKAGES
        }
        assert [a.package for a in self.registry.uploads] == ["acme/base", "acme/widget"]
        return artifacts


def _locked(project: Path) -> dict[str, dict[str, object]]:
    lock_path = project / "apm.lock.yaml"
    if not lock_path.exists():
        return {}
    return {entry["repo_url"]: entry for entry in load_yaml(lock_path).get("dependencies") or []}


def _assert_registry_state(
    project: Path, artifacts: dict[str, RegistryArtifact], registry: LocalPackageRegistry
) -> None:
    """Resolved source, version, lockfile pins and deployed bytes for every package."""
    locked = _locked(project)
    assert set(locked) == {"acme/base", "acme/widget"}, locked
    for name, artifact in artifacts.items():
        entry = locked[f"acme/{name}"]
        assert entry["source"] == "registry", entry
        assert entry["version"] == VERSION, entry
        assert entry["resolved_url"] == (
            f"https://{REGISTRY_HOST}{registry.download_path(artifact.package, VERSION)}"
        ), entry
        assert entry["resolved_hash"] == artifact.digest, entry
        assert entry["deployed_files"] == [_deployed(name)], entry
        assert (project / _deployed(name)).read_bytes() == _member(artifact.data, name)
    assert locked["acme/base"].get("resolved_by") == "acme/widget"


def _assert_nothing_deployed(project: Path) -> None:
    for name, _ in PACKAGES:
        assert not (project / _deployed(name)).exists(), name
        assert not (project / "apm_modules" / "acme" / name / "apm.yml").exists(), name


def test_enterprise_registry_publish_install_frozen_replay_audit_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    with world.serve() as proxy:
        artifacts = world.publish_all(proxy)

        # Employee: direct registry install with the URL mapping provisioned.
        employee = world.env(world.employee, proxy)
        project = world.employee.work_root / "consumer"
        (project / SENTINEL).parent.mkdir(parents=True)
        (project / SENTINEL).write_bytes(SENTINEL_BYTES)
        consumer = world.manifest("consumer")
        consumer["targets"] = ["copilot"]
        dump_yaml(consumer, project / "apm.yml")
        world.provision(world.employee, employee, project)
        world.egress_step(
            proxy, employee, project, *INSTALL, f"acme/widget#{VERSION}", step="employee-install"
        )
        assert proxy.hosts_receiving(TOKEN) == {REGISTRY_HOST}
        assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [f"acme/widget#{VERSION}"]
        _assert_registry_state(project, artifacts, world.registry)
        assert (project / SENTINEL).read_bytes() == SENTINEL_BYTES

        # Cold CI: committed files only, empty cache, producer Git unreachable.
        checkout = world.ci.work_root / "checkout"
        for relative in ("apm.yml", "apm.lock.yaml", SENTINEL):
            (checkout / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(project / relative, checkout / relative)
        committed_lock = (checkout / "apm.lock.yaml").read_bytes()
        ci = world.env(world.ci, proxy)
        world.provision(world.ci, ci, checkout)
        frozen = (*INSTALL, "--frozen")
        widget_download = world.registry.download_path("acme/widget", VERSION)

        # --verbose surfaces which guard rejected the artifact (archive hash, not tree hash).
        for fault, reason in (
            ("outage", "registry HTTP 503"),
            ("wrong-bytes", "archive sha256 mismatch"),
        ):
            world.registry.download_fault = fault
            if fault == "wrong-bytes":
                world.registry.substitute_archive = flat_registry_archive(
                    (
                        ("apm.yml", f"name: widget\nversion: {VERSION}\n"),
                        (".apm/instructions/widget.instructions.md", "# substituted\n"),
                    )
                )
            failed = world.egress_step(
                proxy,
                ci,
                checkout,
                *frozen,
                "--verbose",
                step=f"ci-frozen-{fault}",
                expect_failure=True,
            )
            assert reason in " ".join((failed.stdout + failed.stderr).split()), _evidence(failed)
            fetched = [o for o in proxy.requests_to(REGISTRY_HOST) if o.path == widget_download]
            assert fetched, _evidence(failed, proxy)
            assert (checkout / "apm.lock.yaml").read_bytes() == committed_lock
            _assert_nothing_deployed(checkout)
        world.registry.download_fault = None

        world.egress_step(proxy, ci, checkout, *frozen, step="ci-frozen-replay")
        downloads = sorted(o.path for o in proxy.requests_to(REGISTRY_HOST))
        assert downloads == sorted(
            world.registry.download_path(f"acme/{name}", VERSION) for name, _ in PACKAGES
        ), downloads
        assert (checkout / "apm.lock.yaml").read_bytes() == committed_lock
        _assert_registry_state(checkout, artifacts, world.registry)
        assert (checkout / SENTINEL).read_bytes() == SENTINEL_BYTES

        audit = world.egress_step(
            proxy, ci, checkout, "audit", "--ci", "-f", "json", step="ci-audit"
        )
        checks = {c["name"]: c["passed"] for c in json.loads(audit.stdout)["checks"]}
        assert checks and all(checks.values()), _evidence(audit)
        assert {"ref-consistency", "deployed-files-present", "content-integrity", "drift"} <= set(
            checks
        )
        assert (checkout / "apm.lock.yaml").read_bytes() == committed_lock
        _assert_registry_state(checkout, artifacts, world.registry)

        # Employee uninstall removes both packages and keeps the unrelated file.
        world.egress_step(proxy, employee, project, "uninstall", "acme/widget", step="uninstall")
    assert _locked(project) == {}
    assert "dependencies" not in load_yaml(project / "apm.yml") or not (
        load_yaml(project / "apm.yml")["dependencies"].get("apm")
    )
    _assert_nothing_deployed(project)
    assert (project / SENTINEL).is_file(), "uninstall deleted the unrelated sentinel file"
    assert (project / SENTINEL).read_bytes() == SENTINEL_BYTES


def test_employee_registers_and_browses_public_https_catalog(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    project = world.employee.work_root / "consumer"
    project.mkdir()
    with world.serve() as proxy:
        env = world.env(world.employee, proxy)
        world.provision(world.employee, env, project)
        catalog_steps = {
            "add": ("marketplace", "add", CATALOG_URL),
            "browse": ("marketplace", "browse", "corp-catalog"),
        }
        results = {}
        for step, args in catalog_steps.items():
            results[step] = world.egress_step(
                proxy, env, project, *args, step=step, allowed=CATALOG_HOST, token_hosts=frozenset()
            )
            fetched = [o.path for o in proxy.requests_to(CATALOG_HOST)]
            assert fetched == ["/apm/marketplace.json"], f"step={step} fetched {fetched}"
        added, browse = results["add"], results["browse"]
    assert "corp-catalog" in added.stdout, _evidence(added)
    listing = " ".join(browse.stdout.split())
    assert "widget" in listing and "Widget registry package" in listing, _evidence(browse)
    assert "widget@corp-catalog" in listing, _evidence(browse)
    registered = json.loads((world.employee.config_root / "marketplaces.json").read_text("utf-8"))
    assert registered["marketplaces"] == [{"name": "corp-catalog", "url": CATALOG_URL, "path": ""}]
    assert not (project / "apm.yml").exists()
    assert not (project / "apm.lock.yaml").exists()


WIDGET_VERSIONS = ("1.0.0", "2.0.0", "2.1.0", "3.0.0")
CATALOG_NAME = "corp-catalog"
CATALOG_DECLARATION = {"name": "widget", "marketplace": CATALOG_NAME}


def _advertise(world: EnterpriseRegistryWorld, selector: str) -> None:
    """The company catalog routes ``widget`` to the registry at *selector*."""
    entry = world.catalog["plugins"][0]
    entry.update({"registry": REGISTRY_NAME, "version": selector})


def _assert_selected(
    project: Path, artifact: RegistryArtifact, registry: LocalPackageRegistry
) -> None:
    """Lock row, resolved URL and hash, and deployed bytes name exactly *artifact*."""
    name = artifact.package.split("/")[1]
    locked = _locked(project)
    assert set(locked) == {artifact.package}, locked
    entry = locked[artifact.package]
    assert entry["source"] == "registry", entry
    assert entry["version"] == artifact.version, entry
    assert entry["resolved_url"] == (
        f"https://{REGISTRY_HOST}{registry.download_path(artifact.package, artifact.version)}"
    ), entry
    assert entry["resolved_hash"] == artifact.digest, entry
    assert entry["marketplace_plugin_name"] == "widget", entry
    assert entry["deployed_files"] == [_deployed(name)], entry
    assert (project / _deployed(name)).read_bytes() == _member(artifact.data, name)
    assert (project / SENTINEL).read_bytes() == SENTINEL_BYTES


def _state(project: Path) -> dict[str, bytes]:
    """Every byte the consumer owns outside apm_modules/."""
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and "apm_modules" not in path.relative_to(project).parts
    }


def _employee(
    world: EnterpriseRegistryWorld,
    proxy: ScriptedHttpsProxy,
    declaration: dict[str, str],
    registries: dict[str, object],
) -> tuple[dict[str, str], Path, dict[str, object]]:
    """An employee project declaring *declaration*, with the company catalog added."""
    employee = world.env(world.employee, proxy)
    project = world.employee.work_root / "consumer"
    (project / SENTINEL).parent.mkdir(parents=True)
    (project / SENTINEL).write_bytes(SENTINEL_BYTES)
    consumer = world.manifest("consumer")
    consumer["targets"] = ["copilot"]
    consumer["registries"] = registries
    consumer["dependencies"] = {"apm": [declaration]}
    dump_yaml(consumer, project / "apm.yml")
    world.provision(world.employee, employee, project)
    _advertise(world, "1.0.0")
    add = ("marketplace", "add", CATALOG_URL)
    world.egress_step(proxy, employee, project, *add, step="add-catalog", allowed=CATALOG_HOST)
    return employee, project, consumer


def _downloaded(proxy: ScriptedHttpsProxy, registry: LocalPackageRegistry) -> set[str]:
    paths = {o.path for o in proxy.requests_to(REGISTRY_HOST)}
    return {v for v in WIDGET_VERSIONS if registry.download_path("acme/widget", v) in paths}


def test_company_catalog_selection_drives_update_not_newest_registry_version(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Catalog-following update (#3299): locked restore stays, update follows the catalog.

    The company catalog first routes ``widget`` to 1.0.0, then advertises
    ``^2.0.0`` while 3.0.0 sits in the same registry. Frozen and plain
    installs keep the recorded selection without reading the catalog; an
    explicit ``apm update`` follows the company selection to 2.1.0 and never
    takes 3.0.0; a manifest constraint outranks a later catalog move.
    """
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    both = frozenset({CATALOG_HOST, REGISTRY_HOST})
    update = ("update", "--yes", "--target", "copilot")
    with world.serve() as proxy:
        producer = world.env(world.producer, proxy)
        world.provision(world.producer, producer, world.producer.work_root)
        published = {v: world.publish(proxy, producer, "widget", v) for v in WIDGET_VERSIONS}

        employee, project, consumer = _employee(
            world, proxy, CATALOG_DECLARATION, {REGISTRY_NAME: {"url": REGISTRY_URL}}
        )
        world.egress_step(proxy, employee, project, *INSTALL, step="install", allowed=both)
        _assert_selected(project, published["1.0.0"], world.registry)
        assert _downloaded(proxy, world.registry) == {"1.0.0"}

        # The company advertises v2 while v3 is published in the same registry.
        _advertise(world, "^2.0.0")
        before = _state(project)
        for step, args in (("frozen", (*INSTALL, "--frozen")), ("reinstall", INSTALL)):
            world.egress_step(proxy, employee, project, *args, step=step)
            assert not proxy.requests_to(CATALOG_HOST), f"step={step} re-read the catalog"
            assert _state(project) == before, f"step={step} changed the locked selection"
        _assert_selected(project, published["1.0.0"], world.registry)

        plan = world.egress_step(
            proxy,
            employee,
            project,
            "update",
            "--dry-run",
            "--target",
            "copilot",
            step="update-plan",
            allowed=both,
        )
        assert "1.0.0 -> 2.1.0" in plan.stdout, _evidence(plan)
        assert _state(project) == before
        # The plan may fetch the selected archive to list its files; never v3.
        assert _downloaded(proxy, world.registry) <= {"2.1.0"}

        # A catalog outage fails the refresh, keeps every byte, and the printed
        # hint holds: a plain install still restores the locked selection.
        world.catalog_outage = True
        failed = world.egress_step(
            proxy,
            employee,
            project,
            *update,
            step="update-catalog-outage",
            allowed=both,
            expect_failure=True,
        )
        message = " ".join((failed.stdout + failed.stderr).split())
        assert "nothing was changed" in message, _evidence(failed, proxy)
        assert "a plain 'apm install' still uses the cached copy" in message, _evidence(failed)
        assert _state(project) == before, _evidence(failed, proxy)
        world.egress_step(proxy, employee, project, *INSTALL, step="hint-install-in-outage")
        assert _state(project) == before
        world.catalog_outage = False

        manifest = (project / "apm.yml").read_bytes()
        world.egress_step(proxy, employee, project, *update, step="update", allowed=both)
        _assert_selected(project, published["2.1.0"], world.registry)
        assert _downloaded(proxy, world.registry) == {"2.1.0"}
        # Catalog-following update leaves apm.yml byte-for-byte unchanged.
        assert (project / "apm.yml").read_bytes() == manifest
        updated = _state(project)
        world.egress_step(proxy, employee, project, *(*INSTALL, "--frozen"), step="frozen-2")
        assert _state(project) == updated

        # A manifest constraint outranks a later catalog move to v3.
        constrained = {**CATALOG_DECLARATION, "version": "^2.0.0"}
        consumer["dependencies"] = {"apm": [constrained]}
        dump_yaml(consumer, project / "apm.yml")
        _advertise(world, "^3.0.0")
        world.egress_step(
            proxy, employee, project, *update, step="update-constrained", allowed=both
        )
        _assert_selected(project, published["2.1.0"], world.registry)
        assert _downloaded(proxy, world.registry) <= {"2.1.0"}

        audit = world.egress_step(
            proxy, employee, project, "audit", "--ci", "-f", "json", step="audit"
        )
        checks = {c["name"]: c["passed"] for c in json.loads(audit.stdout)["checks"]}
        assert checks and all(checks.values()), _evidence(audit)
    assert world.registry.uploads[-1].version == "3.0.0"


UPDATE = ("update", "--yes", "--target", "copilot")
REBIND = ("marketplace", "add", PARTNER_URL, "--name", CATALOG_NAME)
_ORIGIN_MOVED = re.compile(
    r"now points at (?P<now>\S+?), but apm\.lock\.yaml recorded '(?P<plugin>[^']+)' "
    r"from (?P<recorded>\S+?)\. "
)
_KEEP_HINT = re.compile(r"run '(?P<command>apm marketplace add [^']+)' to keep the locked")


def _same_url(actual: str, expected: str) -> bool:
    a, e = urlparse(actual), urlparse(expected)
    return (a.scheme, a.hostname, a.port, a.path, a.query) == (
        e.scheme,
        e.hostname,
        e.port,
        e.path,
        e.query,
    )


class _RebindWorld:
    """An employee locked on the company ``widget``, then a consented rebind to a partner."""

    hosts = frozenset({CATALOG_HOST, PARTNER_HOST, REGISTRY_HOST})

    def __init__(self, world: EnterpriseRegistryWorld, proxy: ScriptedHttpsProxy) -> None:
        self.world, self.proxy = world, proxy
        producer = world.env(world.producer, proxy)
        world.provision(world.producer, producer, world.producer.work_root)
        self.widget = world.publish(proxy, producer, "widget", "1.0.0")
        self.gadget = world.publish(proxy, producer, "gadget", "1.0.0")
        self.env, self.project, self.consumer = _employee(
            world, proxy, CATALOG_DECLARATION, {REGISTRY_NAME: {"url": REGISTRY_URL}}
        )
        self.step(*INSTALL, name="install")
        _assert_selected(self.project, self.widget, world.registry)
        world.partner_catalog["plugins"] = [
            {
                "name": "widget",
                "description": "Partner widget",
                "registry": REGISTRY_NAME,
                "version": "1.0.0",
                "source": {"source": "github", "repo": "acme/gadget"},
            }
        ]
        self.before = _state(self.project)

    def step(self, *args: str, name: str, fail: bool = False) -> str:
        result = self.world.egress_step(
            self.proxy,
            self.env,
            self.project,
            *args,
            step=name,
            allowed=self.hosts,
            expect_failure=fail,
        )
        return " ".join((result.stdout + result.stderr).split())

    def rebind_and_refuse(self, name: str) -> tuple[str, list[str]]:
        """Consented rebind; ``update`` then refuses and changes nothing.

        Returns the refusal and the printed restore command's arguments.
        """
        self.step(*REBIND, "--yes", name=f"{name}-rebind")
        refusal = self.step(*UPDATE, name=f"{name}-update-refused", fail=True)
        moved = _ORIGIN_MOVED.search(refusal)
        assert moved is not None, refusal
        assert _same_url(moved["now"], PARTNER_URL), refusal
        assert _same_url(moved["recorded"], CATALOG_URL), refusal
        assert moved["plugin"] == "widget", refusal
        assert "Nothing was changed." in refusal, refusal
        hint = _KEEP_HINT.search(refusal)
        assert hint is not None, refusal
        argv = shlex.split(hint["command"])
        assert argv[:3] == ["apm", "marketplace", "add"], argv
        return refusal, argv[1:]


def test_consented_catalog_rebind_refuses_update_and_switches_only_on_purpose(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A consented catalog rebind (#4970 ``--yes``) never moves the locked package silently.

    The partner catalog's ``widget`` names a different registry package. The
    rebind is refused without ``--yes``. After a consented rebind, frozen and
    plain installs keep the locked package, and ``apm update`` refuses because
    the lock records the old catalog origin. The printed switch path (remove,
    install, add back, install) then moves to the partner's package while the
    unrelated sentinel survives.
    """
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    with world.serve() as proxy:
        rw = _RebindWorld(world, proxy)
        registrations = world.employee.config_root / "marketplaces.json"
        registered = registrations.read_bytes()
        refused = rw.step(*REBIND, name="rebind-without-yes", fail=True)
        assert "Re-run with --yes to replace it" in refused, refused
        assert registrations.read_bytes() == registered

        refusal, _keep = rw.rebind_and_refuse("rebind")
        assert _state(rw.project) == rw.before
        for name, args in (("frozen", (*INSTALL, "--frozen")), ("reinstall", INSTALL)):
            rw.step(*args, name=name)
            assert _state(rw.project) == rw.before, f"step={name} changed the locked package"

        entry = f"name: widget, marketplace: {CATALOG_NAME}"
        assert f"remove the entry '{entry}' from apm.yml, then run 'apm install'" in refusal
        rw.consumer["dependencies"] = {"apm": []}
        dump_yaml(rw.consumer, rw.project / "apm.yml")
        rw.step(*INSTALL, name="switch-drop")
        assert _locked(rw.project) == {}
        assert not (rw.project / _deployed("widget")).exists()
        assert (rw.project / SENTINEL).read_bytes() == SENTINEL_BYTES
        rw.consumer["dependencies"] = {"apm": [CATALOG_DECLARATION]}
        dump_yaml(rw.consumer, rw.project / "apm.yml")
        rw.step(*INSTALL, name="switch-add-back")
        _assert_selected(rw.project, rw.gadget, world.registry)
        assert not (rw.project / _deployed("widget")).exists()


def test_consented_catalog_rebind_restores_the_locked_catalog(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Restoring the recorded catalog after a rebind keeps the locked package.

    The rebound alias is removed and the recorded catalog added back under it;
    ``apm update`` then proceeds on the locked package.
    """
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    with world.serve() as proxy:
        rw = _RebindWorld(world, proxy)
        rw.rebind_and_refuse("rebind")
        rw.step("marketplace", "remove", CATALOG_NAME, "--yes", name="free-alias")
        rw.step("marketplace", "add", CATALOG_URL, "--name", CATALOG_NAME, name="restore")
        rw.step(*UPDATE, name="update-kept")
        _assert_selected(rw.project, rw.widget, world.registry)
        assert _state(rw.project) == rw.before


@pytest.mark.parametrize("selector", ["catalog-selector", "manifest-selector"])
def test_catalog_declaration_installs_under_a_default_registry(
    tmp_path: Path, apm_binary_path: Path, selector: str
) -> None:
    """A {name, marketplace} entry resolves through its catalog when
    ``registries.default`` is set; the default never claims it (#5256)."""
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    widget = world.catalog["plugins"][0]
    widget.update(registry=REGISTRY_NAME, version=VERSION)
    declaration: dict[str, str] = {"name": "widget", "marketplace": "corp-catalog"}
    if selector == "manifest-selector":
        declaration["version"] = f"^{VERSION}"
    with world.serve() as proxy:
        artifacts = world.publish_all(proxy)
        env = world.env(world.employee, proxy)
        project = world.employee.work_root / "consumer"
        project.mkdir()
        consumer = world.manifest("consumer")
        consumer["targets"] = ["copilot"]
        consumer["dependencies"] = {"apm": [declaration]}
        dump_yaml(consumer, project / "apm.yml")
        world.provision(world.employee, env, project)
        world.egress_step(
            proxy, env, project, "marketplace", "add", CATALOG_URL, step="add", allowed=CATALOG_HOST
        )
        installed = world.egress_step(
            proxy,
            env,
            project,
            *INSTALL,
            step="install",
            allowed=frozenset({CATALOG_HOST, REGISTRY_HOST}),
        )
        assert proxy.hosts_receiving(TOKEN) == {REGISTRY_HOST}, _evidence(installed, proxy)
    assert "_marketplace/" not in installed.stdout + installed.stderr, _evidence(installed)
    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [declaration]
    _assert_registry_state(project, artifacts, world.registry)


def test_a_shorthand_routes_to_the_default_registry_beside_a_catalog(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A plain shorthand naming a catalog plugin's package still routes to the
    default registry; the catalog never claims it (#5256)."""
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    with world.serve() as proxy:
        artifacts = world.publish_all(proxy)
        env = world.env(world.employee, proxy)
        project = world.employee.work_root / "consumer"
        project.mkdir()
        consumer = world.manifest("consumer", (f"acme/widget#{VERSION}",))
        consumer["targets"] = ["copilot"]
        dump_yaml(consumer, project / "apm.yml")
        world.provision(world.employee, env, project)
        world.egress_step(
            proxy, env, project, "marketplace", "add", CATALOG_URL, step="add", allowed=CATALOG_HOST
        )
        world.egress_step(proxy, env, project, *INSTALL, step="install")
    _assert_registry_state(project, artifacts, world.registry)
    widget = _locked(project)["acme/widget"]
    assert "discovered_via" not in widget and "marketplace_plugin_name" not in widget, widget


def test_a_failed_catalog_declaration_names_the_plugin_and_its_catalog(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Unregistered catalog and missing plugin both name widget and corp-catalog,
    never the internal id, and the printed hints run (#5256)."""
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    widget = world.catalog["plugins"][0]
    widget.update(registry=REGISTRY_NAME, version=VERSION)
    with world.serve() as proxy:
        artifacts = world.publish_all(proxy)
        env = world.env(world.employee, proxy)
        project = world.employee.work_root / "consumer"
        project.mkdir()
        consumer = world.manifest("consumer")
        consumer["targets"] = ["copilot"]
        consumer["dependencies"] = {"apm": [{"name": "widget", "marketplace": "corp-catalog"}]}
        dump_yaml(consumer, project / "apm.yml")
        world.provision(world.employee, env, project)

        def failed_install(step: str, hint: str) -> None:
            result = world.run(env, project, *INSTALL, step=step, expect=1)
            text = " ".join((result.stdout + result.stderr).split())
            assert "'widget' from marketplace 'corp-catalog'" in text, _evidence(result)
            assert "_marketplace/" not in text, _evidence(result)
            assert f"Run '{hint}" in text, _evidence(result)
            assert not (project / "apm.lock.yaml").exists()

        failed_install("unregistered", "apm marketplace add https://")
        world.egress_step(
            proxy, env, project, "marketplace", "add", CATALOG_URL, step="add", allowed=CATALOG_HOST
        )
        world.egress_step(
            proxy,
            env,
            project,
            *INSTALL,
            step="install-after-add",
            allowed=frozenset({CATALOG_HOST, REGISTRY_HOST}),
        )
        _assert_registry_state(project, artifacts, world.registry)

        world.run(env, project, "uninstall", "widget@corp-catalog", step="uninstall", expect=None)
        widget["name"] = "gadget"
        world.run(env, project, "marketplace", "update", "corp-catalog", step="refresh")
        dump_yaml(consumer, project / "apm.yml")
        (project / "apm.lock.yaml").unlink(missing_ok=True)
        failed_install("missing", "apm marketplace browse corp-catalog")
        browse = world.run(env, project, "marketplace", "browse", "corp-catalog", step="browse")
    assert "gadget" in browse.stdout, _evidence(browse)


def test_origin_restore_hint_runs_as_printed(tmp_path: Path, apm_binary_path: Path) -> None:
    """After a consented alias rebind, the printed restore command runs as
    printed and ``apm update`` then proceeds on the locked package (#5264)."""
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    world.catalog["plugins"][0].update(registry=REGISTRY_NAME, version=VERSION)
    partner_host = "catalog.partner.example"
    partner_url = f"https://{partner_host}/apm/marketplace.json"
    world.extra_hosts[partner_host] = world._catalog
    declaration = {"name": "widget", "marketplace": "corp-catalog"}
    with world.serve() as proxy:
        artifacts = world.publish_all(proxy)
        env = world.env(world.employee, proxy)
        project = world.employee.work_root / "consumer"
        project.mkdir()
        consumer = world.manifest("consumer")
        consumer["registries"] = {REGISTRY_NAME: {"url": REGISTRY_URL}}
        consumer["targets"] = ["copilot"]
        consumer["dependencies"] = {"apm": [declaration]}
        dump_yaml(consumer, project / "apm.yml")
        world.provision(world.employee, env, project)
        world.run(env, project, "marketplace", "add", CATALOG_URL, step="add")
        world.run(env, project, *INSTALL, step="install")
        locked = (project / "apm.lock.yaml").read_bytes()
        rebind = ("marketplace", "add", partner_url, "--name", "corp-catalog", "--yes")
        world.run(env, project, *rebind, step="rebind")

        refused = world.run(env, project, "update", "--yes", step="update-refused", expect=1)
        text = " ".join((refused.stdout + refused.stderr).split())
        restore = re.search(r"Otherwise, (.*?) to keep the locked marketplace", text)
        assert restore is not None, _evidence(refused)
        commands = re.findall(r"run '(apm [^']+)'", restore.group(1))
        assert commands and commands[-1].startswith("apm marketplace add "), commands
        assert (project / "apm.lock.yaml").read_bytes() == locked

        for number, command in enumerate(commands):
            world.run(env, project, *shlex.split(command)[1:], step=f"restore-{number}")
        world.run(env, project, "update", "--yes", step="update-after-restore")
    registered = json.loads((world.employee.config_root / "marketplaces.json").read_text("utf-8"))
    assert [(m["name"], m["url"]) for m in registered["marketplaces"]] == [
        ("corp-catalog", CATALOG_URL)
    ]
    entry = _locked(project)["acme/widget"]
    assert entry["source"] == "registry" and entry["version"] == VERSION, entry
    assert (project / _deployed("widget")).read_bytes() == _member(
        artifacts["widget"].data, "widget"
    )


CATALOG_TOKEN = "enterprise-catalog-sentinel-3299"
CATALOG_TOKEN_VAR = "APM_MARKETPLACE_TOKEN_CORP_CATALOG"


def test_protected_catalog_routes_registry_entry_with_isolated_credentials(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Protected company catalog over a registry entry (#3299 stage, #3300 twin).

    The catalog answers only its own Bearer credential. A missing or wrong
    credential refuses registration and names the variable to set. The catalog
    credential reaches only the catalog host and the registry credential only
    the registry host. Locked restore needs no catalog credential; a revoked or
    missing one fails the refresh without changing a byte, and a plain install
    still restores. Cold CI replays the lock with no catalog registered and no
    catalog credential, reaching only the registry.
    """
    world = EnterpriseRegistryWorld(tmp_path, apm_binary_path)
    world.catalog_token = CATALOG_TOKEN
    hosts = frozenset({CATALOG_HOST, REGISTRY_HOST})
    update = ("update", "--yes", "--target", "copilot")
    with world.serve() as proxy:
        producer = world.env(world.producer, proxy)
        world.provision(world.producer, producer, world.producer.work_root)
        published = {v: world.publish(proxy, producer, "widget", v) for v in ("1.0.0", "2.0.0")}

        employee = world.env(world.employee, proxy)
        project = world.employee.work_root / "consumer"
        (project / SENTINEL).parent.mkdir(parents=True)
        (project / SENTINEL).write_bytes(SENTINEL_BYTES)
        consumer = world.manifest("consumer")
        consumer["targets"] = ["copilot"]
        consumer["registries"] = {REGISTRY_NAME: {"url": REGISTRY_URL}}
        consumer["dependencies"] = {"apm": [CATALOG_DECLARATION]}
        dump_yaml(consumer, project / "apm.yml")
        world.provision(world.employee, employee, project)
        _advertise(world, "1.0.0")
        good = {**employee, CATALOG_TOKEN_VAR: CATALOG_TOKEN}
        registrations = world.employee.config_root / "marketplaces.json"

        def step(env: dict[str, str], *args: str, name: str, fail: bool = False) -> str:
            result = world.egress_step(
                proxy, env, project, *args, step=name, allowed=hosts, expect_failure=fail
            )
            for secret in {CATALOG_TOKEN, env.get(CATALOG_TOKEN_VAR)} - {None}:
                reached = proxy.hosts_receiving(secret)
                assert reached <= {CATALOG_HOST}, f"step={name} sent a catalog token to {reached}"
            leaked = proxy.hosts_receiving(TOKEN)
            assert leaked <= {REGISTRY_HOST}, f"step={name} sent the registry token to {leaked}"
            return " ".join((result.stdout + result.stderr).split())

        add = ("marketplace", "add", CATALOG_URL, "--name", CATALOG_NAME)
        before = _state(project)
        for name, env, status in (
            ("add-missing", employee, "HTTP 401): no credential is set"),
            ("add-wrong", {**employee, CATALOG_TOKEN_VAR: "wrong-0123456789"}, "HTTP 403"),
        ):
            refused = step(env, *add, name=name, fail=True)
            assert status in refused and CATALOG_TOKEN_VAR in refused, refused
            assert not registrations.exists() or CATALOG_NAME not in registrations.read_text()
            assert _state(project) == before
        step(good, *add, name="add")
        assert proxy.hosts_receiving(CATALOG_TOKEN) == {CATALOG_HOST}

        step(good, *INSTALL, name="install")
        _assert_selected(project, published["1.0.0"], world.registry)
        assert proxy.hosts_receiving(TOKEN) == {REGISTRY_HOST}

        # Locked restore needs no catalog credential and reads no catalog.
        locked = _state(project)
        step(employee, *INSTALL, "--frozen", name="frozen-without-credential")
        assert not proxy.observations, proxy.observations
        assert _state(project) == locked

        # A revoked or missing credential fails the refresh and changes nothing.
        _advertise(world, "^2.0.0")
        for name, env, status in (
            ("update-revoked", {**employee, CATALOG_TOKEN_VAR: "revoked-0123456789"}, "HTTP 403"),
            ("update-missing", employee, "HTTP 401): no credential is set"),
        ):
            refused = step(env, *update, name=name, fail=True)
            assert status in refused and CATALOG_TOKEN_VAR in refused, refused
            assert _state(project) == locked, name
        step(employee, *INSTALL, name="install-without-credential")
        assert not proxy.observations, proxy.observations
        assert _state(project) == locked

        step(good, *update, name="update")
        _assert_selected(project, published["2.0.0"], world.registry)
        assert proxy.hosts_receiving(CATALOG_TOKEN) == {CATALOG_HOST}

        # Cold CI: committed files, no catalog registered, no catalog credential.
        checkout = world.ci.work_root / "checkout"
        for relative in ("apm.yml", "apm.lock.yaml", SENTINEL):
            (checkout / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(project / relative, checkout / relative)
        committed = (checkout / "apm.lock.yaml").read_bytes()
        ci = world.env(world.ci, proxy)
        world.provision(world.ci, ci, checkout)
        world.egress_step(proxy, ci, checkout, *INSTALL, "--frozen", step="ci-frozen")
        assert not proxy.requests_to(CATALOG_HOST)
        assert (checkout / "apm.lock.yaml").read_bytes() == committed
        _assert_selected(checkout, published["2.0.0"], world.registry)
        audit = world.egress_step(
            proxy, ci, checkout, "audit", "--ci", "-f", "json", step="ci-audit"
        )
        checks = {c["name"]: c["passed"] for c in json.loads(audit.stdout)["checks"]}
        assert checks and all(checks.values()), _evidence(audit)
