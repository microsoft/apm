"""A Git host answering its ref listing with an HTML page fails by name (#5620).

PROMISE: P-LAW-outcome.status_matches_state -- an update whose ref resolution
cannot read Git refs exits 1 with a named error (the dependency, the host and
"did not answer as a Git smart-HTTP endpoint"), never a raw subprocess error
or a temp path, and writes no lock row for it.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the failed update
leaves the lockfile and the deployed files byte for byte as they were.

CELL: OP=install then update SRC=git(github|ghe|ghes|gitlab|ado|generic)
REF=unpinned PRIM=package NET=info/refs answers 200 text/html. Git then falls
back to the dumb-HTTP protocol and clones an empty repository.
"""

from __future__ import annotations

import re

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import serve_repository
from tests.lifecycle.world.scopes import use_ado_pat
from tests.lifecycle.world.services import ADO_HOST, GITHUB_HOST, HOST_ALIASES
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-outcome.status_matches_state",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-INV-I8",
    ),
]

SLUG = "html5620/rules"
_OWNER, _NAME = SLUG.split("/")
TOKEN = "ghp_" + "Html5620Sentinel".ljust(36, "0")
RULE = "---\napplyTo: '**'\ndescription: html\n---\n# Rules\n"
GHE, GHES = HOST_ALIASES["ghe"][0], HOST_ALIASES["ghes"][0]
GITLAB, GENERIC = HOST_ALIASES["gitlab"][0], HOST_ALIASES["generic"][0]
EVERY_HOST = {
    "github": (GITHUB_HOST, SLUG),
    "ghe": (GHE, f"{GHE}/{SLUG}"),
    "ghes": (GHES, f"{GHES}/{SLUG}"),
    "gitlab": (GITLAB, f"{GITLAB}/{SLUG}"),
    "generic": (GENERIC, f"{GENERIC}/{SLUG}"),
    "ado": (ADO_HOST, {"git": f"https://{ADO_HOST}/{_OWNER}/lifecycle/_git/{_NAME}"}),
}
HTML = b"<!DOCTYPE html><html><body>Sign in to continue</body></html>\n"


def _publish(world) -> None:
    factory = LocalGitRepositoryFactory(world.root / "html-repos", env=world.env)
    tree = world.root / "html-src"
    (tree / ".apm" / "instructions").mkdir(parents=True)
    (tree / "apm.yml").write_text("name: rules\nversion: 1.0.0\n", encoding="ascii")
    (tree / ".apm" / "instructions" / "html.instructions.md").write_text(RULE, encoding="ascii")
    repository = factory.create("html5620-rules", source_tree=tree)
    factory.commit(repository, message="v1")
    serve_repository(world, SLUG, repository.origin)


def _project(world, alias: str, dep) -> None:
    manifest = {"name": "html-consumer", "version": "1.0.0", "dependencies": {"apm": [dep]}}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    world.env["GITHUB_APM_PAT"] = TOKEN
    if alias == "ghes":
        world.env["GITHUB_HOST"] = GHES
    if alias == "ado":
        use_ado_pat(world)


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _serve_html_listing(world, host: str) -> None:
    world.services.script(
        host,
        "/",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
        HTML,
        when=lambda request: request.path.endswith("/info/refs") and _NAME in request.path,
    )


def _assert_named_failure(world, result, host: str) -> None:
    out = _out(result)
    assert result.returncode == 1, out  # I8: the documented error exit
    assert "did not answer as a Git smart-HTTP endpoint" in out, out
    assert re.search(rf"\b{re.escape(host)} returned no ", out), out
    assert re.search(rf"\b{re.escape(_OWNER)}\b.*\b{re.escape(_NAME)}\b", out), out
    assert "Traceback" not in out and "CalledProcessError" not in out, out
    assert "rev-parse" not in out and str(world.root) not in out, out


@pytest.mark.parametrize("alias", EVERY_HOST.keys())
def test_html_ref_listing_fails_by_name_and_keeps_state(lifecycle_world, alias) -> None:
    world = lifecycle_world
    host, dep = EVERY_HOST[alias]
    _publish(world)
    _project(world, alias, dep)
    installed = driver.run(world, "install --target copilot")
    assert installed.returncode == 0, _out(installed)
    before = ArtifactSnapshotSet.capture({"project": world.project})

    _serve_html_listing(world, host)
    result = driver.run(world, "update --target copilot")

    _assert_named_failure(world, result, host)
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture({"project": world.project}))


@pytest.mark.parametrize("alias", EVERY_HOST.keys())
def test_fresh_install_against_an_html_ref_listing_fails_by_name(lifecycle_world, alias) -> None:
    """INSTALL: the HTML listing is served before the first install. Exit 1, named, no lock
    file and no other project change."""
    world = lifecycle_world
    host, dep = EVERY_HOST[alias]
    _publish(world)
    _project(world, alias, dep)
    before = ArtifactSnapshotSet.capture({"project": world.project})
    _serve_html_listing(world, host)

    result = driver.run(world, "install --target copilot")

    _assert_named_failure(world, result, host)
    assert not (world.project / "apm.lock.yaml").exists()
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture({"project": world.project}))
