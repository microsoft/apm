"""Local services of the lifecycle world: one recording HTTPS proxy (#4094).

Every HTTPS request the CLI or its git children make goes through one
``ScriptedHttpsProxy`` per pytest worker (``tests/utils/local_scripted_https_proxy.py``),
so ``egress_log`` sees all of it. The proxy terminates TLS for these origins:

- git smart HTTP for ``github.com`` and the host aliases (GHE Cloud, GHES,
  Azure DevOps, GitLab URL shapes), answered by ``git http-backend`` from
  local bare repositories;
- ``api.github.com`` (and the GHE Cloud / GHES API shapes, including
  ``https://<host>/api/v3`` on both): repository
  metadata, commits and the Contents API, read from the same repositories --
  policy discovery and marketplace catalogs use it;
- ``raw.githubusercontent.com``;
- a local MCP registry (``/v0.1/servers``);
- a private APM package registry (``registry.py``);
- scripted routes, the enterprise registry proxy and proxy-only mode
  (``routes.py``).

Policy variants live in one org per variant: the project's ``origin`` remote
selects the org, as it does for a real user (``use_policy`` in
``tests/lifecycle/world/__init__.py``). Any other host is refused by the proxy
and still recorded.
"""

from __future__ import annotations

import base64
import contextlib
import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from tests.lifecycle.world import registry as package_registry
from tests.lifecycle.world import revisions, routes
from tests.utils.local_scripted_https_proxy import (
    Handler,
    ScriptedHttpsProxy,
    ScriptedRequest,
    ScriptedResponse,
    git_smart_http,
    local_scripted_https_proxy,
)

ORG = "lifecycle"
POLICY_REPO = ".github"
POLICY_FILE = "apm-policy.yml"
MARKETPLACE_REPO = "marketplace"
MARKETPLACE_NAME = "lifecycle-market"
REGISTRY_SERVER = "io.github.lifecycle/p-registry"
REGISTRY_REMOTE = "https://mcp.lifecycle.test/p-registry"

GITHUB_HOST = "github.com"
API_HOST = "api.github.com"
RAW_HOST = "raw.githubusercontent.com"
REGISTRY_HOST = "mcp-registry.lifecycle.test"
# shape -> (git host, repository URL prefix under that host)
HOST_ALIASES: Mapping[str, tuple[str, str]] = {
    "ghe": ("lifecycle.ghe.com", ORG),
    "ghes": ("ghes.lifecycle.test", ORG),
    "ado": ("dev.azure.com", f"{ORG}/{ORG}/_git"),
    "gitlab": ("gitlab.com", f"{ORG}/group"),
    # A generic (Gitea-style) git host: /api/v1 with an /api/v3 fallback.
    "generic": ("git.lifecycle.test", ORG),
}
ADO_HOST = HOST_ALIASES["ado"][0]
# Azure DevOps credentials of the world: a PAT (ADO_APM_PAT) and the bearer
# the az stub hands out after ``login_azure`` (shaped like a JWT, as APM checks).
ADO_PAT = "lifecycle-ado-pat-7d41e2"
ADO_BEARER = "eyJ" + "lifecycle-ado-bearer-" + "0" * 96
_ADO_ITEMS = "/_apis/git/repositories/"
# Org policy repositories APM reads on Azure DevOps (policy/discovery.py), both
# served from the variant's ``.github`` repository.
_ADO_POLICY_REPOS = {("apm", "apm-policy"), ("_apm", "_apm")}
# API base per GitHub-family host: GHE Cloud uses an api. subdomain, GHES /api/v3.
_API_HOSTS = {API_HOST: "", f"api.{HOST_ALIASES['ghe'][0]}": ""}
_GHES_API_PREFIX = "/api/v3"
# Hosts that answer ``https://<host>/api/v3``: GHES only. GHE Cloud serves its
# API only at ``api.<subdomain>.ghe.com`` (#5575), so a request APM sends to
# ``<subdomain>.ghe.com/api/v3`` is not answered.
_V3_API_HOSTS = frozenset({HOST_ALIASES["ghes"][0]})
_GITLAB_HOST = HOST_ALIASES["gitlab"][0]
_GITLAB_API_PREFIX = "/api/v4/projects/"
_GENERIC_HOST = HOST_ALIASES["generic"][0]
_GIT_SERVICES = ("/info/refs", "/git-upload-pack", "/HEAD")

# Policy documents per variant (schema: src/apm_cli/policy/schema.py).
POLICY_VARIANTS = (
    "allow",
    "deny-pkg",
    "exec-deny-all",
    "mcp-deny",
    "unreachable",
    "hash-mismatch",
    "chain-cycle",
    "deny-lsp",
    "deny-native",
    "exec-gate-on",
    "malformed",
    "garbage_response",
    "cached_stale",
    "deny-all-deps",
    "deny-range-tags",
    "deny-p-skill-tree",
    "mcp-deny-all",
    "allow-list",
    "explicit-targets",
    "scripts-deny",
    "unmanaged-deny",
    "unmanaged-deny-dirs",
    "unmanaged-deny-kiro",
    "unmanaged-deny-lsp",
    "unmanaged-warn-lsp",
    "unmanaged-deny-lsp-excluded",
    "unmanaged-deny-mcp-excluded",
    "fields-warn",
    "max-depth-1",
    "max-depth-2",
    "deny-marketplaces",
    "deny-team-exact",
    "deny-team-tree",
    "deny-team-namespace",
)
DENIED_PACKAGE = "p-exec"
# allow-list: only this package is allowed; ``**/`` also matches a bundle named after it.
ALLOWED_PACKAGE = "p-skill"
# exec-gate-on: any org executables signal turns the gate on
# (security/executables.py org_signal); recommending a package the world never
# serves denies nothing.
RECOMMENDED_ONLY = f"{ORG}/p-recommended"
_CHAIN_PEER = "chain-cycle-peer"
# Served beside the listed variants: a leaf whose shorthand extends: names deny-pkg.
CHAIN_DENY = "chain-deny"
# The directories holding the LSP config files an install writes (#4956).
_LSP_GOVERNED = [".github", ".claude", "opencode.json"]


def policy_org(variant: str) -> str:
    if variant not in (*POLICY_VARIANTS, _CHAIN_PEER, CHAIN_DENY):
        raise ValueError(f"unknown policy variant {variant!r}; known: {POLICY_VARIANTS}")
    return f"policy-{variant}"


# malformed: not YAML at all. garbage_response: a 200 whose body is no policy
# (a sign-in page a proxy or SSO gateway serves instead of the file).
MALFORMED_POLICY = "name: malformed\nversion: '1.0'\nenforcement: [block\n  : : unclosed\n"
GARBAGE_POLICY = (
    "<!DOCTYPE html>\n<html><head><title>Sign in</title></head>"
    "<body><form action='/login'>Sign in to continue</form></body></html>\n"
)


def policy_documents() -> dict[str, dict[str, object] | str]:
    """The served ``apm-policy.yml`` per variant (``unreachable`` serves none).

    A ``str`` document is served verbatim; ``cached_stale`` serves a deny
    policy that ``use_policy`` caches, ages past the fresh window and then
    unserves (the remote is gone).
    """
    base = {"version": "1.0", "enforcement": "block"}
    return {
        "allow": {"name": "allow", **base},
        # J34 (iFood shape): the org requires a declared target set, which an empty
        # team (targets: []) satisfies, and allows four harnesses.
        "explicit-targets": {
            "name": "explicit-targets",
            **base,
            "manifest": {"require_explicit_targets": True},
            "compilation": {"target": {"allow": ["copilot", "claude", "cursor", "codex"]}},
        },
        "deny-pkg": {
            "name": "deny-pkg",
            **base,
            "dependencies": {"deny": [f"**/{DENIED_PACKAGE}", f"{ORG}/{DENIED_PACKAGE}"]},
        },
        "exec-deny-all": {"name": "exec-deny-all", **base, "executables": {"deny_all": True}},
        # No marketplace origin is allowed (marketplace.allow: []), Law C's control.
        "deny-marketplaces": {"name": "deny-marketplaces", **base, "marketplace": {"allow": []}},
        "mcp-deny": {"name": "mcp-deny", **base, "mcp": {"deny": ["*"]}},
        # ``*`` stays within one segment (policy/matcher.py); ``**`` also denies
        # namespaced registry servers such as io.github.lifecycle/p-registry.
        "mcp-deny-all": {"name": "mcp-deny-all", **base, "mcp": {"deny": ["**"]}},
        # The project pins a different hash (``use_policy``); the served bytes are benign.
        "hash-mismatch": {"name": "hash-mismatch", **base},
        "deny-lsp": {
            "name": "deny-lsp",
            **base,
            "dependencies": {"deny": ["**/p-lsp", f"{ORG}/p-lsp"]},
        },
        "deny-native": {
            "name": "deny-native",
            **base,
            "dependencies": {
                "deny": ["**/p-native-claude", "**/p-native-codex", "**/p-native-claude-bin"]
            },
        },
        # Every dependency the M-GATE matrix declares (machines/_gate_matrix.py):
        # its packages and, through ``**`` (``*`` stays in one segment), the
        # namespaced registry server ``install --mcp`` requests.
        "deny-all-deps": {
            "name": "deny-all-deps",
            **base,
            "dependencies": {
                "deny": [
                    f"**/{name}"
                    for name in (
                        "p-skill",
                        "p-exec",
                        "p-lsp",
                        "p-canvas",
                        "p-mixed",
                        "p-bmix",
                        "p-mixgit",
                    )
                ]
            },
            "mcp": {"deny": ["**"]},
        },
        # #6803: a version-range diamond on a denied repository lists none of its tags.
        "deny-range-tags": {
            "name": "deny-range-tags",
            **base,
            "dependencies": {"deny": ["**/g-tags"]},
        },
        # Denies p-skill and every subdirectory a catalog entry selects in it (#6332).
        "deny-p-skill-tree": {
            "name": "deny-p-skill-tree",
            **base,
            "dependencies": {"deny": ["**/p-skill", "**/p-skill/**"]},
        },
        # #7758: an exact repository coordinate and its tree, for the plain and
        # split spellings of a three-part registry id (acme/team/skills).
        "deny-team-exact": {
            "name": "deny-team-exact",
            **base,
            "dependencies": {"deny": ["acme/team"]},
        },
        "deny-team-tree": {
            "name": "deny-team-tree",
            **base,
            "dependencies": {"deny": ["acme/team/**"]},
        },
        "deny-team-namespace": {
            "name": "deny-team-namespace",
            **base,
            "dependencies": {"deny": ["acme/team", "acme/team/**"]},
        },
        "scripts-deny": {"name": "scripts-deny", **base, "manifest": {"scripts": "deny"}},
        "unmanaged-deny": {
            "name": "unmanaged-deny",
            **base,
            "unmanaged_files": {"action": "deny"},
        },
        "unmanaged-deny-dirs": {
            "name": "unmanaged-deny-dirs",
            **base,
            "unmanaged_files": {"action": "deny", "directories": ["governed"]},
        },
        # A governed entry that may be a directory link (#5507).
        "unmanaged-deny-kiro": {
            "name": "unmanaged-deny-kiro",
            **base,
            "unmanaged_files": {"action": "deny", "directories": [".kiro/settings"]},
        },
        # The three LSP config files an install writes are governed (#4956).
        "unmanaged-deny-lsp": {
            "name": "unmanaged-deny-lsp",
            **base,
            "unmanaged_files": {"action": "deny", "directories": _LSP_GOVERNED},
        },
        "unmanaged-warn-lsp": {
            "name": "unmanaged-warn-lsp",
            **base,
            "unmanaged_files": {"action": "warn", "directories": _LSP_GOVERNED},
        },
        "unmanaged-deny-lsp-excluded": {
            "name": "unmanaged-deny-lsp-excluded",
            **base,
            "unmanaged_files": {
                "action": "deny",
                "directories": _LSP_GOVERNED,
                "exclude": [".github/lsp.json", "opencode.json", ".claude/skills/apm-lsp/**"],
            },
        },
        # The Kiro MCP config is allow-listed; every other governed file is denied (#4956).
        "unmanaged-deny-mcp-excluded": {
            "name": "unmanaged-deny-mcp-excluded",
            **base,
            "unmanaged_files": {
                "action": "deny",
                "directories": [".github", ".kiro"],
                "exclude": [".kiro/settings/mcp.json"],
            },
        },
        # scripts-deny and unmanaged-deny under enforcement: warn (#4957).
        "fields-warn": {
            "name": "fields-warn",
            **base,
            "enforcement": "warn",
            "manifest": {"scripts": "deny"},
            "unmanaged_files": {"action": "deny"},
        },
        "max-depth-1": {"name": "max-depth-1", **base, "dependencies": {"max_depth": 1}},
        "max-depth-2": {"name": "max-depth-2", **base, "dependencies": {"max_depth": 2}},
        "allow-list": {
            "name": "allow-list",
            **base,
            "dependencies": {"allow": [f"**/{ALLOWED_PACKAGE}", f"{ORG}/{ALLOWED_PACKAGE}"]},
        },
        "malformed": MALFORMED_POLICY,
        "garbage_response": GARBAGE_POLICY,
        "cached_stale": {
            "name": "cached-stale",
            **base,
            "dependencies": {"deny": [f"**/{DENIED_PACKAGE}", f"{ORG}/{DENIED_PACKAGE}"]},
        },
        "exec-gate-on": {
            "name": "exec-gate-on",
            **base,
            "executables": {"recommend": [RECOMMENDED_ONLY]},
        },
        "chain-cycle": {
            "name": "chain-cycle",
            **base,
            "extends": f"{policy_org(_CHAIN_PEER)}/{POLICY_REPO}",
        },
        _CHAIN_PEER: {
            "name": "chain-cycle-peer",
            **base,
            "extends": f"{policy_org('chain-cycle')}/{POLICY_REPO}",
        },
        # A shorthand extends: on the leaf's own origin, port included (#7236).
        CHAIN_DENY: {
            "name": CHAIN_DENY,
            **base,
            "extends": f"{policy_org('deny-pkg')}/{POLICY_REPO}",
        },
    }


def _json(status: int, payload: object) -> ScriptedResponse:
    body = json.dumps(payload, sort_keys=True).encode("utf-8")
    return ScriptedResponse(status, {"Content-Type": "application/json"}, body)


def _check_slug(slug: str) -> None:
    owner, _, repo = slug.partition("/")
    if not owner or not repo or "/" in repo:
        raise ValueError(f"slug must be owner/repo, got {slug!r}")


def _not_found() -> ScriptedResponse:
    return _json(404, {"message": "Not Found"})


class WorldServices:
    """The ``Services`` of a lifecycle world; one instance per pytest worker."""

    git_base_url = f"https://{GITHUB_HOST}/{ORG}"
    marketplace_url = f"https://{GITHUB_HOST}/{ORG}/{MARKETPLACE_REPO}"
    mcp_registry_url = f"https://{REGISTRY_HOST}"

    package_registry_url = package_registry.URL

    def __init__(self, repositories: Mapping[str, Path]) -> None:
        self._repositories = dict(repositories)
        self._proxy: ScriptedHttpsProxy | None = None
        self.package_registry = package_registry.PackageRegistry()
        self.ado_auth_required = False
        self._unserved: dict[str, Path] = {}
        self.routes = routes.Routes()
        self._ref_snapshots: dict[str, dict[str, str]] = {}
        self._published: set[str] = set()
        self._overridden: dict[str, Path] = {}
        self._directory: Path | None = None
        self.registry_proxy = routes.RegistryProxy(self._slug_repository)
        # Extra MCP registry server documents a scenario publishes, by name.
        self.mcp_servers: dict[str, dict] = {}

    @property
    def proxy(self) -> ScriptedHttpsProxy:
        if self._proxy is None:
            raise RuntimeError("world services are not running")
        return self._proxy

    @property
    def proxy_url(self) -> str:
        return self.proxy.proxy_url

    @property
    def ca_path(self) -> Path:
        return self.proxy.ca_path

    def policy_url(self, variant: str) -> str:
        """The org policy repository of *variant* (also the project remote's org)."""
        return f"https://{GITHUB_HOST}/{policy_org(variant)}/{POLICY_REPO}"

    def host_alias(self, shape: str) -> str:
        """URL prefix of a world repository under *shape*: append ``/<repo>``."""
        if shape == "github":
            return self.git_base_url
        if shape not in HOST_ALIASES:
            raise ValueError(f"unknown host shape {shape!r}; known: {sorted(HOST_ALIASES)}")
        host, prefix = HOST_ALIASES[shape]
        return f"https://{host}/{prefix}"

    def egress_log(self) -> list[dict]:
        """Every request seen since the last ``reset``, refused CONNECTs included."""
        return [
            {
                "host": request.host,
                "method": request.method,
                "path": request.path if request.method != "CONNECT" else request.target,
                "query": request.query if request.method != "CONNECT" else "",
                "status": request.status if request.method != "CONNECT" else 502,
            }
            for request in self.proxy.observations
        ]

    def reset(self) -> None:
        """Clear the egress log and every per-test mode (services are shared per worker)."""
        self.proxy.clear()
        self.ado_auth_required = False
        self.routes.clear()
        self.restore_revisions()
        for slug in self._published:
            self._repositories.pop(slug, None)
        self._published.clear()
        self._repositories.update(self._overridden)
        self._overridden.clear()
        for slug in list(self._unserved):
            self.restore(slug)

    def restore_revisions(self) -> None:
        """Move every ref ``publish_revision`` changed back to where it was."""
        for slug, refs in self._ref_snapshots.items():
            revisions.restore_refs(self._repositories.get(slug) or self._unserved[slug], refs)
        self._ref_snapshots.clear()

    def require_ado_auth(self, required: bool = True) -> None:
        """Make dev.azure.com refuse anonymous git and REST requests with 401."""
        self.ado_auth_required = required

    def serve(self, slug: str, origin: Path) -> None:
        """Serve bare repository *origin* as ``owner/repo`` *slug* on every git host.

        For repositories a test authors itself (``file://`` dependency specs are
        refused by the CLI). Served until the worker's services close.
        """
        _check_slug(slug)
        self._repositories[slug] = origin

    def served_repository(self, slug: str) -> Path:
        """The bare repository served as ``owner/repo`` *slug* (``KeyError`` when none)."""
        return self._repositories[slug]

    def script(
        self,
        host: str,
        path_prefix: str,
        status: int,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
        when: Callable[[ScriptedRequest], bool] | None = None,
    ) -> None:
        """Answer requests to *host* under *path_prefix* with a fixed response until ``reset``.

        With *when*, only the requests it accepts are scripted.
        """
        response = ScriptedResponse(status, dict(headers or {}), body)
        self.routes.scripted.append(routes.ScriptedRoute(host, path_prefix, response, when))

    def redirect(self, host: str, path_prefix: str, location: str, status: int = 307) -> None:
        """Answer *host* + *path_prefix* with a 3xx to *location* (another host or path)."""
        self.script(host, path_prefix, status, {"Location": location})

    def forbid_direct(self, forbidden: bool = True) -> None:
        """Proxy-only mode: every direct content host answers 403 (still recorded).

        Sanctioned routes stay open: the registry proxy, the operator-configured
        MCP registry and package registry, and org policy fetches.
        """
        self.routes.direct_forbidden = forbidden

    def _bare_for(self, slug: str) -> Path:
        if self._directory is None:
            raise RuntimeError("world services are not running")
        root = self._directory.parent / "published"
        root.mkdir(exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=slug.replace("/", "__") + "-", dir=root))

    def publish(self, slug: str, path: Path, *, tag: str | None = "v1.0.0") -> Path:
        """Serve directory *path* as a new repository *slug* (one commit, *tag*); until reset.

        Returns the bare repository. Refuses a slug the world already serves:
        use ``override_repository`` to replace one.
        """
        _check_slug(slug)
        if slug in self._repositories:
            raise ValueError(f"{slug!r} is already served; use override_repository")
        bare = revisions.create_repository(self._bare_for(slug), path, tag=tag)
        self._repositories[slug] = bare
        self._published.add(slug)
        return bare

    def override_repository(self, slug: str, path: Path, *, tag: str | None = "v1.0.0") -> Path:
        """Serve directory *path* in place of world repository *slug* until reset."""
        if slug not in self._repositories:
            raise KeyError(f"{slug!r} is not served")
        bare = revisions.create_repository(self._bare_for(slug), path, tag=tag)
        self._overridden.setdefault(slug, self._repositories[slug])
        self._repositories[slug] = bare
        return bare

    def publish_revision(
        self,
        slug: str,
        files: Mapping[str, str | bytes | None],
        *,
        message: str = "lifecycle revision",
        tag: str | None = None,
    ) -> str:
        """Commit *files* on ``main`` of served *slug* (``None`` deletes a file); return the sha.

        ``tag`` creates or moves that tag to the new commit, so the same ref
        resolves to changed content. ``reset`` restores every ref.
        """
        repository = self._repositories.get(slug)
        if repository is None:
            raise KeyError(f"{slug!r} is not served")
        self._ref_snapshots.setdefault(slug, revisions.snapshot_refs(repository))
        return revisions.publish_revision(repository, files, message=message, tag=tag)

    def unserve(self, slug: str) -> None:
        """Stop serving repository *slug*: every host answers 404 for it until ``restore``.

        Simulates a deleted or renamed upstream. ``reset`` restores every
        unserved repository, so the next world sees them again.
        """
        if slug not in self._repositories:
            raise KeyError(f"{slug!r} is not served; served: {sorted(self._repositories)}")
        self._unserved[slug] = self._repositories.pop(slug)

    def restore(self, slug: str) -> None:
        """Serve an ``unserve``d repository again."""
        if slug not in self._unserved:
            raise KeyError(f"{slug!r} is not unserved")
        self._repositories[slug] = self._unserved.pop(slug)

    def start(self, directory: Path, *, crl_url: str | None = None) -> WorldServices:
        """Start the proxy; ``directory`` receives its private CA material.

        *crl_url* puts a CRL distribution point on the proxy's leaf certificate.
        """
        stack = contextlib.ExitStack()
        self._proxy = stack.enter_context(
            local_scripted_https_proxy(directory, self.handlers(), crl_url=crl_url)
        )
        self._directory = directory
        self._stack = stack
        return self

    def close(self) -> None:
        if self._proxy is not None:
            self._stack.close()
            self._proxy = None

    def child_environment(self, environment: Mapping[str, str]) -> dict[str, str]:
        """Route HTTPS through the proxy, trust only its CA, and allow git over https."""
        child = self.proxy.child_environment(environment)
        child["GIT_ALLOW_PROTOCOL"] = "file:https"
        child["APM_GIT_PROTOCOL"] = "https"
        child["MCP_REGISTRY_URL"] = self.mcp_registry_url
        return child

    # -- handlers ------------------------------------------------------------

    def handlers(self) -> dict[str, Handler]:
        direct: dict[str, Handler] = {GITHUB_HOST: self._git, RAW_HOST: self._raw}
        for host in _API_HOSTS:
            direct[host] = self._api
        for host, _prefix in HOST_ALIASES.values():
            direct[host] = self._git
        handlers = {host: self._routed(handler, direct=True) for host, handler in direct.items()}
        # Operator-configured registries stay reachable in proxy-only mode:
        # PROXY_REGISTRY_ONLY sanctions the MCP registry named by MCP_REGISTRY_URL
        # (registry/client.py) and the package registry bound in user config.
        sanctioned: dict[str, Handler] = {
            REGISTRY_HOST: self._registry,
            package_registry.HOST: self.package_registry.handle,
            routes.PROXY_HOST: self.registry_proxy.handle,
        }
        for host, handler in sanctioned.items():
            handlers[host] = self._routed(handler, direct=False)
        for host in routes.MIRROR_HOSTS:
            handlers[host] = self._routed(lambda _request: _not_found(), direct=False)
        return handlers

    def _routed(self, handler: Handler, *, direct: bool) -> Handler:
        """Scripted routes first; in proxy-only mode direct hosts refuse package content."""

        def route(request: ScriptedRequest) -> ScriptedResponse:
            scripted = self.routes.match(request)
            if scripted is not None:
                return scripted
            # Policy fetches stay direct under PROXY_REGISTRY_ONLY (by design).
            if direct and self.routes.direct_forbidden and "/policy-" not in request.path:
                return routes.forbidden_direct()
            return handler(request)

        return route

    def _slug_repository(self, owner: str, repo: str) -> Path | None:
        return self._repositories.get(f"{owner}/{repo.removesuffix('.git')}")

    def _ado_refusal(self, request: ScriptedRequest) -> ScriptedResponse | None:
        if request.host != ADO_HOST or not self.ado_auth_required:
            return None
        header = request.header("Authorization") or ""
        scheme, _, value = header.partition(" ")
        if scheme == "Bearer" and value == ADO_BEARER:
            return None
        if scheme == "Basic":
            with contextlib.suppress(ValueError):
                if base64.b64decode(value).decode("ascii").partition(":")[2] == ADO_PAT:
                    return None
        return ScriptedResponse(
            401, {"WWW-Authenticate": f'Basic realm="https://{ADO_HOST}/"'}, b"Unauthorized"
        )

    def _git(self, request: ScriptedRequest) -> ScriptedResponse:
        path = unquote(request.path)
        refusal = self._ado_refusal(request)
        if refusal is not None:
            return refusal
        api = self._repository_api(request, path)
        if api is not None:
            return api
        service = next((s for s in _GIT_SERVICES if path.endswith(s)), None)
        if service is None:
            return _not_found()
        segments = [s for s in path[: -len(service)].split("/") if s and s != "_git"]
        if len(segments) < 2:
            return _not_found()
        repository = self._slug_repository(segments[0], segments[-1])
        if repository is None:
            return _not_found()
        return git_smart_http(repository, request, service)

    def _repository_api(self, request: ScriptedRequest, path: str) -> ScriptedResponse | None:
        """Repository-file REST routes on git hosts; None when *path* is a git route."""
        if request.host in _V3_API_HOSTS and path.startswith(_GHES_API_PREFIX + "/"):
            return self._api(request, path[len(_GHES_API_PREFIX) :])
        if request.host == _GENERIC_HOST:
            for prefix in ("/api/v1", _GHES_API_PREFIX):
                if path.startswith(prefix + "/"):
                    return self._api(request, path[len(prefix) :])
        if request.host == _GITLAB_HOST and path.startswith(_GITLAB_API_PREFIX):
            return self._gitlab_api(request, path[len(_GITLAB_API_PREFIX) :])
        if request.host == ADO_HOST and _ADO_ITEMS in path:
            return self._ado_api(request, path)
        return None

    def _gitlab_api(self, request: ScriptedRequest, tail: str) -> ScriptedResponse:
        """GitLab v4: ``{project}/repository/files/{path}[/raw]`` and ``.../commits/{ref}``."""
        project, _, rest = tail.partition("/repository/")
        segments = [s for s in project.split("/") if s]
        repository = self._slug_repository(segments[0], segments[-1]) if segments else None
        if repository is None:
            return _json(404, {"message": "404 Project Not Found"})
        ref = (parse_qs(request.query).get("ref") or ["HEAD"])[0]
        if rest.startswith("commits/"):
            sha = self._rev_parse(repository, rest[len("commits/") :])
            return (
                _json(200, {"id": sha}) if sha else _json(404, {"message": "404 Commit Not Found"})
            )
        if not rest.startswith("files/"):
            return _not_found()
        file_path, raw = rest[len("files/") :], False
        if file_path.endswith("/raw"):
            file_path, raw = file_path[: -len("/raw")], True
        content = self._blob(repository, ref, file_path)
        if content is None:
            return _json(404, {"message": "404 File Not Found"})
        if raw:
            return ScriptedResponse(200, {"Content-Type": "text/plain"}, content)
        encoded = base64.b64encode(content).decode("ascii")
        return _json(200, {"file_path": file_path, "encoding": "base64", "content": encoded})

    def _ado_api(self, request: ScriptedRequest, path: str) -> ScriptedResponse:
        """Azure DevOps ``/{org}/{project}/_apis/git/repositories/{repo}/{items|commits}``."""
        head, _, tail = path.partition(_ADO_ITEMS)
        org, _, project = head.strip("/").partition("/")
        repo, _, endpoint = tail.partition("/")
        if org == policy_org("unreachable"):
            return _json(503, {"message": "Service Unavailable"})
        slug_repo = POLICY_REPO if (project, repo) in _ADO_POLICY_REPOS else repo
        repository = self._slug_repository(org, slug_repo)
        query = parse_qs(request.query)
        if repository is None:
            return _json(404, {"message": f"TF401019: The Git repository {repo} does not exist."})
        if endpoint == "commits" or endpoint.startswith("commits/"):
            ref = (
                endpoint.partition("/")[2]
                or (query.get("searchCriteria.itemVersion.version") or ["HEAD"])[0]
            )
            sha = self._rev_parse(repository, ref)
            if sha is None:
                return _json(404, {"message": f"TF401175: The version '{ref}' does not exist."})
            commit = {"commitId": sha}
            return _json(200, commit if "/" in endpoint else {"count": 1, "value": [commit]})
        file_path = (query.get("path") or [""])[0].lstrip("/")
        if endpoint != "items" or not file_path:
            return _not_found()
        ref = (query.get("versionDescriptor.version") or ["HEAD"])[0]
        content = self._blob(repository, ref, file_path)
        if content is None:
            return _json(404, {"message": f"TF401174: The item '{file_path}' could not be found."})
        return ScriptedResponse(200, {"Content-Type": "application/octet-stream"}, content)

    def _blob(self, repository: Path, ref: str, file_path: str) -> bytes | None:
        git = shutil.which("git") or "git"
        result = subprocess.run(
            (git, "--git-dir", str(repository), "cat-file", "blob", f"{ref}:{file_path}"),
            capture_output=True,
            check=False,
            timeout=30,
        )
        return result.stdout if result.returncode == 0 else None

    def _rev_parse(self, repository: Path, ref: str) -> str | None:
        git = shutil.which("git") or "git"
        result = subprocess.run(
            (
                git,
                "--git-dir",
                str(repository),
                "rev-parse",
                "--verify",
                "--quiet",
                f"{ref}^{{commit}}",
            ),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    def _head_branch(self, repository: Path) -> str:
        """The branch the bare repository's HEAD names (the served default branch)."""
        git = shutil.which("git") or "git"
        result = subprocess.run(
            (git, "--git-dir", str(repository), "symbolic-ref", "--short", "HEAD"),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return result.stdout.strip() if result.returncode == 0 else "main"

    def _api(self, request: ScriptedRequest, path: str | None = None) -> ScriptedResponse:
        parts = unquote(path or request.path).lstrip("/").split("/", 4)
        if len(parts) < 3 or parts[0] != "repos":
            return _not_found()
        owner, repo = parts[1], parts[2]
        if owner == policy_org("unreachable"):
            return _json(503, {"message": "Service Unavailable"})
        repository = self._slug_repository(owner, repo)
        if repository is None:
            return _not_found()
        if len(parts) == 3:
            return _json(
                200,
                {"full_name": f"{owner}/{repo}", "default_branch": self._head_branch(repository)},
            )
        if len(parts) == 5 and parts[3] == "commits":
            return self._api_commit(request, repository, parts[4])
        if len(parts) == 5 and parts[3] == "contents":
            return self._api_contents(request, repository, parts[4])
        return _not_found()

    def _api_commit(self, request: ScriptedRequest, repository: Path, ref: str) -> ScriptedResponse:
        sha = self._rev_parse(repository, ref)
        if sha is None:
            return _not_found()
        if "sha" in (request.header("Accept") or ""):
            return ScriptedResponse(200, {"Content-Type": "text/plain"}, sha.encode("ascii"))
        return _json(200, {"sha": sha})

    def _api_contents(
        self, request: ScriptedRequest, repository: Path, file_path: str
    ) -> ScriptedResponse:
        ref = (parse_qs(request.query).get("ref") or ["HEAD"])[0]
        content = self._blob(repository, ref, file_path)
        if content is None:
            return _not_found()
        if "raw" in (request.header("Accept") or ""):
            return ScriptedResponse(200, {"Content-Type": "application/octet-stream"}, content)
        return _json(
            200,
            {
                "type": "file",
                "name": file_path.rsplit("/", 1)[-1],
                "path": file_path,
                "encoding": "base64",
                "content": base64.b64encode(content).decode("ascii"),
            },
        )

    def _raw(self, request: ScriptedRequest) -> ScriptedResponse:
        parts = unquote(request.path).lstrip("/").split("/")
        if len(parts) < 4:
            return _not_found()
        repository = self._slug_repository(parts[0], parts[1])
        if repository is None:
            return _not_found()
        for split in range(3, len(parts)):
            content = self._blob(repository, "/".join(parts[2:split]), "/".join(parts[split:]))
            if content is not None:
                return ScriptedResponse(200, {"Content-Type": "text/plain"}, content)
        return _not_found()

    def registry_documents(self) -> dict[str, dict]:
        """Every MCP registry server document this world serves, by name."""
        document = {
            "name": REGISTRY_SERVER,
            "description": "Lifecycle world registry server",
            "version": "1.0.0",
            "remotes": [{"transport_type": "http", "url": REGISTRY_REMOTE}],
        }
        return {REGISTRY_SERVER: document, **self.mcp_servers}

    def _registry(self, request: ScriptedRequest) -> ScriptedResponse:
        documents = self.registry_documents()
        path = urlsplit(request.target).path
        if path == "/v0.1/servers":
            summaries = [
                {"server": {"name": name, "description": doc.get("description", "")}}
                for name, doc in documents.items()
            ]
            return _json(200, {"servers": summaries, "metadata": {}})
        for name, doc in documents.items():
            detail = f"/v0.1/servers/{quote(name, safe='')}/versions/latest"
            if path in (detail, f"/v0.1/servers/{name}/versions/latest"):
                return _json(200, {"server": doc})
        return _not_found()
