"""HOST and ENV values of the network rows: origins, dependency shapes, host variables.

Each HOST is one shape of the lifecycle world's services
(``tests/lifecycle/world/services.py``): its git origin, the API origins that
answer the commits (resolve) channel, the dependency it declares and the host
variable the ENV factor spells. The dependency is one unpinned virtual file,
so every install resolves the branch through the host's commits channel.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.lifecycle.world.services import API_HOST, HOST_ALIASES, ORG, RAW_HOST

REPO = "p-net"
SLUG = f"{ORG}/{REPO}"
FILE = "instructions/net.instructions.md"
MARKER_PREFIX = "net-rev-"

# Sentinel credentials, one per credential family; fake and unique.
SENTINELS = {
    "GITHUB_APM_PAT": "net-world-gh-sentinel-5f20c1",
    "GITLAB_APM_PAT": "net-world-gl-sentinel-9a41e7",
    "ADO_APM_PAT": "net-world-ado-sentinel-3c88d2",
}

ENV_SHAPES = ("bare", "scheme", "trailing-dot", "case")


@dataclass(frozen=True)
class HostSpec:
    name: str
    git_host: str
    # Origins of this HOST that serve the dependency (git, API, raw).
    origins: frozenset[str]
    # The host variable the ENV factor spells (None: the HOST has none, ENV is bare only).
    host_variable: str | None
    # R63-D-a "API host": a commits answer of 429/5xx/unreachable falls back to one
    # same-host listing that locks the commit (exit 0).
    api_host: bool
    # GitHub-family throttle classification of 403s (R1, R30).
    github_family: bool
    transport: str = "https"

    @property
    def repo_url(self) -> str:
        """The https (or ssh) clone URL of the world repository on this HOST."""
        if self.transport == "ssh":
            return f"ssh://git@{self.git_host}/{SLUG}.git"
        if self.name == "github":
            return f"https://{self.git_host}/{SLUG}"
        host, prefix = HOST_ALIASES[_ALIAS[self.name]]
        return f"https://{host}/{prefix}/{REPO}"

    def dependency(self) -> str | dict[str, str]:
        """The manifest entry: unqualified for GitHub-family hosts (GITHUB_HOST decides)."""
        if self.github_family:
            return f"{SLUG}/{FILE}"
        if self.name == "ado":
            host, prefix = HOST_ALIASES["ado"]
            return f"{host}/{prefix}/{REPO}/{FILE}"
        if self.transport == "ssh":
            return {"git": f"git@{self.git_host}:{SLUG}.git", "path": FILE}
        return {"git": f"{self.repo_url}.git", "path": FILE}

    def environment(self, env_shape: str) -> dict[str, str]:
        if self.host_variable is None:
            if env_shape != "bare":
                raise ValueError(f"HOST={self.name} has no host variable; ENV={env_shape}")
            return {}
        return {self.host_variable: spell(self.git_host, env_shape)}

    def credential_origins(self, variable: str) -> frozenset[str]:
        """Origins *variable*'s sentinel may reach in this HOST's world.

        GITHUB_APM_PAT belongs to the GitHub host GITHUB_HOST names (github.com
        when the world's HOST is not GitHub-family); a GHE/GHES token never
        goes to github.com and the reverse.
        """
        if variable == "GITHUB_APM_PAT":
            return self.origins if self.github_family else HOSTS["github"].origins
        if variable == "GITLAB_APM_PAT":
            return HOSTS["gitlab"].origins
        return HOSTS["ado"].origins


def spell(host: str, env_shape: str) -> str:
    """*host* written in ENV shape *env_shape* (R107: every shape normalises to *host*)."""
    return {
        "bare": host,
        "scheme": f"https://{host}",
        "trailing-dot": f"{host}.",
        "case": host.upper(),
    }[env_shape]


_ALIAS = {"ghe.com": "ghe", "ghes": "ghes", "gitlab": "gitlab", "ado": "ado", "generic": "generic"}
_GHE = HOST_ALIASES["ghe"][0]
_GHES = HOST_ALIASES["ghes"][0]
_GITLAB = HOST_ALIASES["gitlab"][0]
_ADO = HOST_ALIASES["ado"][0]
_GENERIC = HOST_ALIASES["generic"][0]

HOSTS: dict[str, HostSpec] = {
    spec.name: spec
    for spec in (
        HostSpec(
            "github",
            "github.com",
            frozenset({"github.com", API_HOST, RAW_HOST, "codeload.github.com"}),
            "GITHUB_HOST",
            api_host=True,
            github_family=True,
        ),
        HostSpec(
            "ghe.com",
            _GHE,
            frozenset({_GHE, f"api.{_GHE}"}),
            "GITHUB_HOST",
            api_host=True,
            github_family=True,
        ),
        HostSpec("ghes", _GHES, frozenset({_GHES}), "GITHUB_HOST", True, True),
        HostSpec("gitlab", _GITLAB, frozenset({_GITLAB}), "GITLAB_HOST", True, False),
        HostSpec("ado", _ADO, frozenset({_ADO}), None, False, False),
        HostSpec("generic", _GENERIC, frozenset({_GENERIC}), None, False, False),
        HostSpec(
            "generic-ssh", _GENERIC, frozenset({_GENERIC}), None, False, False, transport="ssh"
        ),
    )
}
