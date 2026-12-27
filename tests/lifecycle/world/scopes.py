"""Scope and policy variants of a cloned lifecycle world (#4094).

Scopes: ``project`` (the default world), ``user`` (deploys under HOME, the
user manifest and approvals under APM_HOME = HOME/.apm), ``user`` with
APM_HOME outside HOME (``apm_home_outside_home``) and ``user`` with a space in
the home folder name (``spaced_home``). World factor ROOTLINK: a harness user
root that is a link (``link_user_root``), whose folder may then become an
installed package's folder (``root_into_package``, #7355).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import yaml

from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from tests.lifecycle.driver import driver_command, driver_env
from tests.lifecycle.world import registry, routes
from tests.lifecycle.world.contract import World
from tests.lifecycle.world.services import (
    ADO_BEARER,
    ADO_PAT,
    API_HOST,
    HOST_ALIASES,
    POLICY_REPO,
    policy_org,
)
from tests.lifecycle.world.shims import AZ_TOKEN_FILE

# A sha256 no served policy has: the hash-mismatch variant pins it.
WRONG_POLICY_HASH = "sha256:" + "0" * 64


def apm_home_outside_home(world: World) -> World:
    """Move APM_HOME (user manifest, approvals) to ``<root>/apm-home``, outside HOME."""
    target = world.root / "apm-home"
    shutil.move(str(world.apm_home), target)
    env = dict(world.env)
    env["APM_HOME"] = str(target)
    return replace(world, apm_home=target, env=env)


def spaced_home(world: World, name: str = "John Doe") -> World:
    """Move HOME to ``<parent>/<name>`` (a home folder name with a space, #7711) and
    rewrite every environment value and world path that named the old HOME."""
    target = world.home.parent / name
    shutil.move(str(world.home), target)
    # Only whole path components move, as in clone().
    pattern = re.compile(re.escape(str(world.home)) + r"(?=$|[/\\:;])")

    def moved(path: Path) -> Path:
        return Path(pattern.sub(lambda _match: str(target), str(path)))

    env = {key: pattern.sub(lambda _match: str(target), value) for key, value in world.env.items()}
    return replace(
        world,
        home=target,
        apm_home=moved(world.apm_home),
        env=env,
        user_cwd=moved(world.user_cwd) if world.user_cwd else None,
        watched={key: moved(path) for key, path in world.watched.items()},
    )


# ROOTLINK: where a user root's folder lives. ``outside`` and ``home`` configure the
# root as a link under HOME to that folder; ``plain`` configures the folder itself.
ROOT_FOLDERS = ("outside", "home", "plain")


def link_user_root(world: World, target: str, where: str) -> tuple[Path, Path]:
    """Point *target*'s user-root variable at a root; return ``(root, its folder)``.

    ``outside``: ``HOME/<target>-link`` links to ``<world>/elsewhere/<target>-real``;
    ``home``: the link's folder is ``HOME/dotfiles/<target>-real``; ``plain``: the root
    is the regular folder ``<world>/outside/<target>``. A folder outside HOME is added
    to ``world.watched``, so Law C sees every byte written there.
    """
    variable = USER_ROOT_VARIABLES[target]
    assert not variable.xdg_subdir, f"{target}: an XDG root names a subfolder"
    if where == "plain":
        root = folder = world.root / "outside" / target
    elif where in ("outside", "home"):
        base = world.home / "dotfiles" if where == "home" else world.root / "elsewhere"
        folder = base / f"{target}-real"
        root = world.home / f"{target}-link"
    else:
        raise ValueError(f"where must be one of {ROOT_FOLDERS}, got {where!r}")
    folder.mkdir(parents=True)
    (folder / "user-own.txt").write_text("mine\n", encoding="ascii")
    if root != folder:
        link_relative(root, folder)
    world.watched[f"root-{target}"] = folder
    world.env[variable.env_var] = str(root)
    return root, folder


def link_relative(link: Path, folder: Path) -> None:
    """Make *link* a relative link to *folder*, so a cloned world's link reaches its
    own copy of the folder (and Law C keeps watching it), never the original world."""
    link.symlink_to(os.path.relpath(folder, link.parent), target_is_directory=True)


def root_into_package(world: World, root: Path) -> Path:
    """Make the folder *root* reaches an installed package's folder (an ``apm.yml``);
    return that folder. A regular *root* is first moved into ``<world>/elsewhere``
    and replaced by a link to it: a root moved into a package after install."""
    if root.is_symlink():
        package = Path(os.path.realpath(root))
    else:
        package = world.root / "elsewhere" / f"pkg-{root.name}"
        package.parent.mkdir(parents=True, exist_ok=True)
        root.rename(package)
        link_relative(root, package)
        world.watched = {k: v for k, v in world.watched.items() if v != root}
        world.watched[f"package-{root.name}"] = package
        # The link itself sits outside every root: watch its folder too, so Law C
        # compares the link entry (a rewrite to an equivalent target is a write).
        world.watched[f"link-{root.name}"] = root.parent
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    return package


def use_policy(world: World, variant: str, host: str = "github") -> None:
    """Make org policy *variant* govern ``world.project``, as its git remote does for a user.

    ``host`` picks the remote's host: ``github`` (Contents API on api.github.com),
    ``ghe`` (GHE Cloud, ``https://api.<host>``) or ``ado`` (Azure DevOps Items API).
    """
    org = policy_org(variant)
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remote = {
        "github": f"https://github.com/{org}/consumer.git",
        "ghe": f"https://{HOST_ALIASES['ghe'][0]}/{org}/consumer.git",
        "ado": f"https://{HOST_ALIASES['ado'][0]}/{org}/lifecycle/_git/consumer",
    }[host]
    existing = subprocess.run(
        (*git, "remote"), env=world.env, capture_output=True, text=True, check=True
    ).stdout.split()
    verb = "set-url" if "origin" in existing else "add"
    subprocess.run((*git, "remote", verb, "origin", remote), env=world.env, check=True)
    if variant == "cached_stale":
        _seed_stale_policy_cache(world, org)
    if variant == "hash-mismatch":
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["policy"] = {"hash": WRONG_POLICY_HASH}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def use_registry(world: World, scope: str = "project") -> None:
    """Make the world package registry the default registry of *scope*'s manifest.

    Shorthand specs such as ``lifecycle/p-skill#1.0.0`` (``packages["p-skill:registry"]``)
    then resolve through it; the token and origin binding are already in the world.
    """
    root = world.project if scope == "project" else world.apm_home
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["registries"] = {registry.NAME: {"url": registry.URL}, "default": registry.NAME}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def use_ado_pat(world: World) -> None:
    """Give the CLI the world's Azure DevOps PAT (``ADO_APM_PAT``)."""
    world.env["ADO_APM_PAT"] = ADO_PAT


def login_azure(world: World) -> None:
    """Log the world's ``az`` stub in: it then hands APM the world's ADO bearer."""
    config = Path(world.env["AZURE_CONFIG_DIR"])
    config.mkdir(parents=True, exist_ok=True)
    token = {
        "accessToken": ADO_BEARER,
        "expiresOn": "2099-01-01 00:00:00.000000",
        "tenant": "lifecycle-tenant",
        "tokenType": "Bearer",
    }
    (config / AZ_TOKEN_FILE).write_text(json.dumps(token), encoding="ascii")


def use_registry_proxy(world: World, *, only: bool = True) -> None:
    """Route package downloads through the world's enterprise registry proxy.

    Sets ``PROXY_REGISTRY_URL`` and its token, and ``PROXY_REGISTRY_ONLY=1``
    when *only*. Pair with ``world.services.forbid_direct()`` to prove nothing
    goes direct.
    """
    world.env["PROXY_REGISTRY_URL"] = routes.PROXY_URL
    world.env["PROXY_REGISTRY_TOKEN"] = routes.PROXY_TOKEN
    if only:
        world.env["PROXY_REGISTRY_ONLY"] = "1"
    else:
        world.env.pop("PROXY_REGISTRY_ONLY", None)


# Past DEFAULT_CACHE_TTL (1 h), well within MAX_STALE_TTL (7 days): policy/discovery.py.
STALE_POLICY_AGE_SECONDS = 2 * 3600


def _seed_stale_policy_cache(world: World, org: str) -> None:
    """Cache *org*'s deny policy through the CLI, age it past the fresh window, take the remote down."""
    seeded = subprocess.run(
        (*driver_command("engine"), "policy", "status"),
        cwd=world.project,
        env=driver_env(world.env, "engine"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if world.cache_root is None:
        raise RuntimeError("cached_stale needs a world cache_root")
    metas = sorted(world.cache_root.rglob("*.meta.json"))
    if not metas:
        raise RuntimeError(f"policy status cached nothing: {seeded.stdout}{seeded.stderr}")
    for meta_file in metas:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta["cached_at"] = time.time() - STALE_POLICY_AGE_SECONDS
        meta_file.write_text(json.dumps(meta), encoding="utf-8")
    # The remote is down, not deleted: a 404 would tell APM the policy is gone
    # for good, while an outage is what makes it fall back to the stale cache.
    world.services.script(
        API_HOST, f"/repos/{org}/{POLICY_REPO}/", 503, {"Content-Type": "text/plain"}
    )
    world.services.proxy.clear()
