"""OCI registry credentials stay in one closed world (#6989, SEC-1/SEC-2).

Ports the OCI part of the ``credential-origin-scope`` decision in
``.apm/architecture/owners/transport-auth-platform.json``:

* ``AuthResolver.oci_registry_credentials`` (core/auth.py) is the only place
  that builds the Docker-config provider, wrapped so one install reads the
  config and spawns a credential helper at most once per registry;
* ``deps/oci/credentials.py`` alone reads ``DOCKER_CONFIG``;
* ``deps/oci/config.py`` takes the provider from that entry point;
* ``deps/oci/client.py`` answers a 401 only when the registry origin itself
  sent it: a redirect target (CDN, bucket) never names a token realm, so the
  registry's credentials never reach a host it chose.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from scripts.architecture_linter.checks.transport_platform_shared import (
    GROUP,
    _forbid_scan,
    _require_subs,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-oci-registry-credentials"
_AUTH = "src/apm_cli/core/auth.py"
_OWNER = "src/apm_cli/deps/oci/credentials.py"
_SETTINGS = "src/apm_cli/deps/oci/config.py"
_CLIENT = "src/apm_cli/deps/oci/client.py"

_CLOSED_WORLD: tuple[tuple[re.Pattern[str], frozenset[str], str], ...] = (
    (
        re.compile(r"\b(?:DockerConfigCredentials|MemoizedCredentials)\("),
        frozenset({_AUTH}),
        "OCI registry credentials are built only by AuthResolver.oci_registry_credentials",
    ),
    (
        re.compile(r"DOCKER_CONFIG"),
        frozenset({_OWNER}),
        "DOCKER_CONFIG is read only by deps/oci/credentials.py",
    ),
    (
        re.compile(r"\boci_registry_credentials\("),
        frozenset({_AUTH, _SETTINGS}),
        "Only deps/oci/config.py obtains OCI registry credentials",
    ),
)

_OWNER_CONTRACTS: Mapping[str, tuple[str, ...]] = {
    _AUTH: ("return MemoizedCredentials(DockerConfigCredentials())",),
    _SETTINGS: ("else AuthResolver.oci_registry_credentials(),",),
    _CLIENT: ("if status == 401 and origin_key(answered) != self._origin:",),
}


def _check_oci_registry_credentials(provider: FactsProvider) -> tuple[Violation, ...]:
    """One builder and one consumer of OCI registry credentials; 401s only from the origin."""
    inventory = frozenset(provider.inventory)
    findings: list[Violation] = []
    for pattern, allowed, message in _CLOSED_WORLD:
        findings.extend(
            _forbid_scan(
                provider,
                inventory,
                _RULE_ID,
                _src_python(provider, exclude=allowed),
                pattern,
                message,
                exempt=False,
            )
        )
    for path, needles in sorted(_OWNER_CONTRACTS.items()):
        findings.extend(
            _require_subs(
                provider, inventory, _RULE_ID, path, needles, "OCI credential contract changed"
            )
        )
    return tuple(findings)


RULES = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "OCI registry credentials have one builder (AuthResolver) and reach only the "
            "registry origin."
        ),
        check=_check_oci_registry_credentials,
    ),
)
COLLECTORS: tuple[object, ...] = ()
