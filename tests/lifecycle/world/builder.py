"""Build the lifecycle template world once per pytest worker (#4094).

Layout under ``base`` (an ``IsolatedApmEnvironment`` root, cloned per test)::

    home/            HOME; home/.apm is APM_HOME (user manifest + approvals)
    cache/           APM_CACHE_DIR
    packages/        every world package (local-path sources)
    work/project/    the consumer project (apm.yml, executables gate on)
    work/elsewhere/  the cwd of user-scope commands (no apm.yml)
    bundles/         ``apm pack`` output of p-exec (default plugin format)
    bundles-lsp/     ``apm pack`` output of p-lsp (default plugin format)
    bundles-pack/    ``apm pack`` output of p-pack (default plugin format)
    bundles-apm/     ``apm pack --format apm`` of a consumer of approved p-exec
                     (what ``apm unpack`` reads: the deployed hook and MCP entry)
    executables/     OS-aware shims (``shims.py``): trap ``claude`` / ``codex``
                     binaries that must never run, and a hermetic ``az``

APM_HOME/config.json enables the experimental ``canvas`` primitive.

Shared per worker, never cloned (``shared-<base name>`` beside ``base``)::

    repositories/    bare git repositories served by the local HTTPS server
    services/        CA material of the recording proxy
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

from tests.lifecycle.driver import driver_command, driver_env
from tests.lifecycle.world import registry
from tests.lifecycle.world.clone import remove_tree
from tests.lifecycle.world.contract import PackageRef, World
from tests.lifecycle.world.packages import GIT_PACK_ONLY, GIT_PUBLISHED, author_packages
from tests.lifecycle.world.services import (
    MARKETPLACE_NAME,
    MARKETPLACE_REPO,
    ORG,
    POLICY_FILE,
    POLICY_REPO,
    WorldServices,
    policy_documents,
    policy_org,
)
from tests.lifecycle.world.shims import install_shims, shim_environment
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

TAG = "v1.0.0"
# Every world command's console width; the I9 oracle undoes wraps at it.
WORLD_COLUMNS = 400
_NATIVE = frozenset(
    {"p-native-claude", "p-native-codex", "p-native-claude-bin", "p-native-claude-exec"}
)


def _manifest(name: str) -> dict[str, object]:
    return {
        "name": name,
        "version": "1.0.0",
        "targets": ["copilot"],
        "dependencies": {"apm": []},
        # The executables gate is on and nothing is approved yet.
        "executables": {"allow": {}},
    }


def _write_manifest(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(_manifest(name)), encoding="utf-8")


def marketplace_document() -> dict[str, object]:
    """The world marketplace catalog (``.claude-plugin/marketplace.json``) as served."""
    plugins = [
        {
            "name": name,
            "description": f"Lifecycle world package {name}",
            "source": {"source": "github", "repo": f"{ORG}/{name}", "ref": TAG},
        }
        for name in (*GIT_PUBLISHED, *GIT_PACK_ONLY)
    ]
    return {"name": MARKETPLACE_NAME, "owner": {"name": "APM Lifecycle"}, "plugins": plugins}


def _publish(shared: Path, env: dict[str, str], packages) -> dict[str, Path]:
    """Commit each served repository; return ``owner/repo`` -> bare repository."""
    factory = LocalGitRepositoryFactory(shared / "repositories", env=env)
    served: dict[str, Path] = {}

    def publish(owner: str, repo: str, tree: Path) -> None:
        repository = factory.create(f"{owner}__{repo.lstrip('.')}", source_tree=tree)
        commit = factory.commit(repository, message=f"{owner}/{repo} {TAG}")
        factory.tag(repository, TAG, commit)
        served[f"{owner}/{repo}"] = repository.origin

    for name in (*GIT_PUBLISHED, *GIT_PACK_ONLY):
        publish(ORG, name, packages[name].root)
    trees = shared / "trees"
    for variant, document in policy_documents().items():
        tree = trees / policy_org(variant)
        tree.mkdir(parents=True)
        text = document if isinstance(document, str) else yaml.safe_dump(document)
        (tree / POLICY_FILE).write_text(text, encoding="utf-8")
        publish(policy_org(variant), POLICY_REPO, tree)
    catalog = trees / MARKETPLACE_REPO
    (catalog / ".claude-plugin").mkdir(parents=True)
    (catalog / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps(marketplace_document(), indent=2) + "\n", encoding="ascii"
    )
    publish(ORG, MARKETPLACE_REPO, catalog)
    return served


def _engine(args: tuple[str, ...], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        (*driver_command("engine"), *args),
        cwd=cwd,
        env=driver_env(env, "engine"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _scratch_env(env: dict[str, str], scratch: Path) -> dict[str, str]:
    """Packing must not leave receipts, approvals or cache in the template's HOME."""
    (scratch / ".apm").mkdir(parents=True)
    return {
        **env,
        "HOME": str(scratch),
        "USERPROFILE": str(scratch),
        "APM_HOME": str(scratch / ".apm"),
        "APM_CACHE_DIR": str(scratch / "cache"),
    }


def _checked(result: subprocess.CompletedProcess, what: str) -> None:
    if result.returncode != 0:
        raise RuntimeError(f"{what} failed ({result.returncode}): {result.stdout}{result.stderr}")


def _pack_bundle(source: Path, output: Path, env: dict[str, str]) -> Path:
    """Pack package *source* itself (default plugin format); return the bundle."""
    output.mkdir()
    work = output.parent / f"pack-src-{output.name}"
    scratch = output.parent / f"pack-home-{output.name}"
    shutil.copytree(source, work)
    try:
        _checked(
            _engine(("pack", "--archive", "-o", str(output)), work, _scratch_env(env, scratch)),
            "apm pack",
        )
    finally:
        remove_tree(work)
        remove_tree(scratch)
    (bundle,) = sorted(output.iterdir())
    return bundle


def _pack_apm_bundle(source: Path, output: Path, env: dict[str, str]) -> Path:
    """Pack the deployed files of an approved *source* as a ``--format apm`` bundle.

    The APM layout ships a consumer's deployed dependency files, so a scratch
    consumer named after the package installs its git-served copy, approves it
    and packs. Needs the world services running.
    """
    output.mkdir()
    work = output.parent / f"pack-consumer-{output.name}" / source.name
    scratch = output.parent / f"pack-home-{output.name}"
    work.mkdir(parents=True)
    # pack refuses local-path dependencies, so depend on the git-served copy.
    remote = f"{ORG}/{source.name}"
    manifest = {
        **_manifest(source.name),
        "license": "MIT",
        "dependencies": {"apm": [f"{remote}#{TAG}"]},
    }
    (work / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    env = _scratch_env(env, scratch)
    try:
        _checked(_engine(("install",), work, env), "apm install")
        _checked(_engine(("approve", remote), work, env), "apm approve")
        _checked(_engine(("install",), work, env), "apm install")
        _checked(
            _engine(("pack", "--format", "apm", "--archive", "-o", str(output)), work, env),
            "apm pack --format apm",
        )
    finally:
        remove_tree(work.parent)
        remove_tree(scratch)
    (bundle,) = sorted(output.iterdir())
    return bundle


def _publish_registry(services: WorldServices, authored, scratch: Path) -> None:
    """Publish the registry packages; later versions carry a changed skill body."""
    for name, versions in registry.REGISTRY_PUBLISHED.items():
        source = authored[name].root
        for index, version in enumerate(versions):
            tree = source
            if index:
                tree = scratch / f"{name}-{version}"
                shutil.copytree(source, tree)
                manifest = yaml.safe_load((tree / "apm.yml").read_text(encoding="utf-8"))
                manifest["version"] = version
                (tree / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
                for skill in tree.rglob("SKILL.md"):
                    text = skill.read_text(encoding="utf-8")
                    skill.write_text(f"{text}\nRegistry release {version}.\n", encoding="ascii")
            services.package_registry.publish(f"{ORG}/{name}", version, registry.zip_tree(tree))


def _quiet_git_maintenance(config: Path) -> None:
    """No git call in a world starts a detached auto-maintenance (#6961).

    It writes ``.git/objects/maintenance.lock`` while the state snapshot walks the
    project tree. The file is the world's own git config, never the host's.
    """
    with config.open("a", encoding="utf-8") as handle:
        handle.write("[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n")


def build_template(base: Path) -> World:
    """Author the template world under *base* (which must not exist yet) and start services."""
    base = base.parent.resolve() / base.name
    shared = base.parent / f"shared-{base.name}"
    shared.mkdir()
    isolated = IsolatedApmEnvironment.create(base, base_env=dict(os.environ))
    _quiet_git_maintenance(Path(isolated.subprocess_env()["GIT_CONFIG_GLOBAL"]))
    authored = author_packages(isolated.package_root)
    repositories = _publish(shared, isolated.subprocess_env(), authored)
    services = WorldServices(repositories).start(shared / "services")
    _publish_registry(services, authored, shared / "registry-trees")

    env = isolated.subprocess_env()
    # Goldens are host-independent: a CI runner's CI/GITHUB_ACTIONS must not
    # switch on CI-only banners that a local recording never shows.
    for host_flag in ("CI", "GITHUB_ACTIONS"):
        env.pop(host_flag, None)
    env["APM_NON_INTERACTIVE"] = "1"
    # Wide output keeps one diagnostic per line, so I9 never sees wrap artifacts.
    env["COLUMNS"] = str(WORLD_COLUMNS)
    env["CLAUDE_CONFIG_DIR"] = str(isolated.home / ".claude")
    env["CODEX_HOME"] = str(isolated.home / ".codex")
    env[registry.TOKEN_ENV] = registry.TOKEN
    # The hermetic az stub's config and call log live beside HOME, never in it: the log
    # is the test double's, not the user's, so no law that watches HOME may see it.
    azure_config = base / "azure-cli"
    env = shim_environment(env, base, azure_config, install_shims(base, azure_config))
    env = services.child_environment(env)
    if os.name == "nt":
        # Git for Windows defaults to schannel, which checks revocation and
        # ignores GIT_SSL_CAINFO; the world's fixture CA has no revocation
        # data ("schannel: the revocation status is unknown"). APM inherits
        # http.sslBackend from the global config (#2545), so openssl applies.
        with Path(env["GIT_CONFIG_GLOBAL"]).open("a", encoding="utf-8") as config:
            config.write("[http]\n\tsslBackend = openssl\n")
    seed_home_harnesses(isolated.home)

    project = isolated.work_root / "project"
    _write_manifest(project / "apm.yml", "lifecycle-consumer")
    _write_manifest(isolated.config_root / "apm.yml", "lifecycle-user")
    user_cwd = isolated.work_root / "elsewhere"
    user_cwd.mkdir()
    try:
        # Canvas is an experimental primitive; the world's user has turned it on.
        enabled = _engine(("experimental", "enable", "canvas"), user_cwd, env)
        if enabled.returncode != 0:
            raise RuntimeError(f"enabling canvas failed: {enabled.stdout}{enabled.stderr}")
        # The package registry is experimental too; the user binds its token to
        # the registry origin, as APM requires before presenting a credential.
        _checked(_engine(("experimental", "enable", "registries"), user_cwd, env), "registries")
        bind = ("config", "set", f"registry.{registry.NAME}.url", registry.URL)
        _checked(_engine(bind, user_cwd, env), "apm config set registry url")
        bundle = _pack_bundle(authored["p-exec"].root, base / "bundles", env)
        lsp_bundle = _pack_bundle(authored["p-lsp"].root, base / "bundles-lsp", env)
        pack_bundle = _pack_bundle(authored["p-pack"].root, base / "bundles-pack", env)
        # ``apm unpack`` reads only the legacy APM bundle layout.
        apm_bundle = _pack_apm_bundle(authored["p-exec"].root, base / "bundles-apm", env)
    except Exception:
        services.close()
        raise

    packages = {
        name: PackageRef(
            name,
            str(package.root),
            package.kinds,
            "native-plugin" if name in _NATIVE else "local-path",
        )
        for name, package in authored.items()
    }
    for name in GIT_PUBLISHED:
        kinds = authored[name].kinds
        packages[f"{name}:git"] = PackageRef(name, f"{ORG}/{name}#{TAG}", kinds, "git")
        packages[f"{name}:marketplace"] = PackageRef(
            name, f"{name}@{MARKETPLACE_NAME}", kinds, "marketplace"
        )
    for name in GIT_PACK_ONLY:
        packages[f"{name}:git"] = PackageRef(
            name, f"{ORG}/{name}#{TAG}", authored[name].kinds, "git"
        )
        packages[f"{name}:marketplace"] = PackageRef(
            name, f"{name}@{MARKETPLACE_NAME}", authored[name].kinds, "marketplace"
        )
    for name in registry.REGISTRY_PUBLISHED:
        version = registry.REGISTRY_PUBLISHED[name][0]
        packages[f"{name}:registry"] = PackageRef(
            name, f"{ORG}/{name}#{version}", authored[name].kinds, "registry"
        )
    packages["p-exec:bundle"] = PackageRef(
        "p-exec", str(bundle), authored["p-exec"].kinds, "local-bundle"
    )
    packages["p-lsp:bundle"] = PackageRef(
        "p-lsp", str(lsp_bundle), authored["p-lsp"].kinds, "local-bundle"
    )
    packages["p-pack:bundle"] = PackageRef(
        "p-pack", str(pack_bundle), authored["p-pack"].kinds, "local-bundle"
    )
    packages["p-exec:apm-bundle"] = PackageRef(
        "p-exec", str(apm_bundle), authored["p-exec"].kinds, "local-bundle"
    )
    return World(
        base,
        project,
        isolated.home,
        isolated.config_root,
        env,
        packages,
        services,
        cache_root=isolated.cache_root,
        user_cwd=user_cwd,
    )


# Harness home folders the world's user-scope cells deploy into.
HOME_HARNESSES = (".copilot", ".claude", ".codex")


_SEEDED_HOMES: set[str] = set()  # worlds whose harness homes were seeded once
_BARE_HOMES: set[str] = set()  # worlds of a bare_home cell: no harness home, ever


def seed_home_harnesses(home: Path) -> None:
    """Create the harness home folders (a developer who has these harnesses)."""
    for user_root in HOME_HARNESSES:
        (home / user_root).mkdir(exist_ok=True)
    _SEEDED_HOMES.add(os.fspath(home))


def seed_home_harnesses_once(home: Path) -> None:
    """Seed a world's harness homes at most once: a home APM later removed (an
    emptied harness root it pruned) is never recreated behind the cell's back. A
    bare home (``bare_home`` mark) is never seeded, so a harness home the product
    creates there shows in the cell's changed set."""
    key = os.fspath(home)
    if key not in _SEEDED_HOMES and key not in _BARE_HOMES:
        seed_home_harnesses(home)


def keep_home_bare(home: Path, bare: bool) -> None:
    """Record whether *home* belongs to a ``bare_home`` cell (no harness home seeded)."""
    if bare:
        _BARE_HOMES.add(os.fspath(home))
    else:
        _BARE_HOMES.discard(os.fspath(home))


def unseed_home_harnesses(home: Path) -> None:
    """Remove the still-empty harness home folders: a project-scope cell models a
    developer with no harness at home unless it opts in (``home_harnesses`` mark)."""
    for user_root in HOME_HARNESSES:
        with contextlib.suppress(OSError):
            (home / user_root).rmdir()
    _SEEDED_HOMES.discard(os.fspath(home))
