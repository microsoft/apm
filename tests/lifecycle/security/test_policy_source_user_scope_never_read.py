"""User scope never reads an APM_POLICY_SOURCE URL (#5547).

PROMISE: P-OWN-trust-policy-outcome -- ``APM_POLICY_SOURCE`` replaces
discovery for project-scope commands only; user scope (``-g``) ignores it
(source: docs/src/content/docs/reference/environment-variables.md). Ignoring
means never reading: a ``-g`` install sends no request to the selected URL and
leaves no policy cache, while the same selection at project scope (positive
control) is fetched, cached and enforced.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import pytest
import yaml

from apm_cli.policy.discovery import POLICY_CACHE_DIR
from tests.lifecycle import driver
from tests.lifecycle.world import World, routes

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-INV-I5"),
]

SOURCE_HOST = routes.MIRROR_HOSTS[0]
_DENY_EVERYTHING = {
    "name": "deny-everything",
    "version": "1.0",
    "enforcement": "block",
    "dependencies": {"deny": ["**"]},
}
_PACKAGE = "p-skill"


def _serve(world: World, name: str, document: dict) -> str:
    path = f"/policies/{name}"
    body = yaml.safe_dump(document).encode()
    world.services.script(SOURCE_HOST, path, 200, {"Content-Type": "text/yaml"}, body)
    return f"https://{SOURCE_HOST}{path}"


_NOTICE = (
    "[i] APM_POLICY_SOURCE does not apply to user-scope (-g) commands; run "
    "'apm config set policy-source <file-or-https-url>' to enforce an org policy on "
    "user-scope (-g) commands."
)


def _policy_caches(world: World) -> list[str]:
    """Every policy cache directory anywhere in *world*."""
    return sorted(
        path.relative_to(world.root).as_posix() for path in world.root.rglob(POLICY_CACHE_DIR)
    )


def _requests_for(world: World, url: str) -> list[dict]:
    path = urlparse(url).path
    return [entry for entry in world.services.egress_log() if entry["path"] == path]


def _output(result) -> str:
    return result.stdout + result.stderr


def _source_host_mentions(text: str) -> list[str]:
    """Each place *text* names SOURCE_HOST: a URL whose parsed hostname is it, or
    the bare host as an exact token (never a substring match)."""
    urls = [tok.strip("()[]<>'\",;") for tok in text.split() if "://" in tok]
    hosts = [urlparse(u).hostname for u in urls]
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9]", text)
    return [h for h in hosts if h == SOURCE_HOST] + [t for t in tokens if t == SOURCE_HOST]


@pytest.mark.parametrize(("scope", "reads"), [("project", True), ("user", False)])
def test_a_user_scope_install_never_reads_a_selected_url(
    lifecycle_world: World, scope: str, reads: bool
) -> None:
    """``-g`` never fetches or caches an APM_POLICY_SOURCE URL; project scope does both.

    The project row is the positive control: it proves the URL is fetchable
    and that a read leaves a policy cache, so the user row's two absences
    (no request, no ``policy_v1`` directory) mean the source was never read.
    """
    world = lifecycle_world
    url = _serve(world, "deny-everything.yml", _DENY_EVERYTHING)
    world.env["APM_POLICY_SOURCE"] = url
    assert _policy_caches(world) == []

    result = driver.run(world, ["install", world.packages[_PACKAGE].spec], scope=scope)

    assert result.returncode == (1 if reads else 0), _output(result)
    assert bool(_requests_for(world, url)) is reads, world.services.egress_log()
    assert bool(_policy_caches(world)) is reads, _policy_caches(world)
    if not reads:
        # #3703: one notice names the ignored variable, never its value (QL rule (e)).
        lines = [line for line in _output(result).splitlines() if "APM_POLICY_SOURCE" in line]
        assert [" ".join(line.split()) for line in lines] == [_NOTICE], _output(result)
        assert _source_host_mentions(_output(result)) == [], _output(result)
        for marker in ("deny-everything", "Policy:"):
            assert marker not in _output(result), _output(result)
