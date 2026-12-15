"""The in-process fetch trusts a custom CA configured the supported way, per OS (#5476).

Each cell serves the tree-10-sha offline mirror (every dependency pinned to a commit, so no ref resolution runs before the fetch) through a proxy whose TLS leaf is
signed by a per-world test CA. A cold negative control first names no CA
source (no ``GIT_SSL_CAINFO``, ``SSL_CERT_FILE`` or ``http.sslCAInfo``) and
shows the in-process path attempted and refused (its anonymous ref listing
reads the same trust owner as the fetch) with nothing fetched in process. The same cell then
configures only the supported source -- ``http.sslCAInfo`` on Linux and
macOS, schannel with the test CA in the Windows store on Windows -- and shows
every package fetched in process, so a regression that ignores the source
fails here rather than for users behind a corporate TLS proxy.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.utils.git_env import reset_git_cache
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
from tests.fixtures.perf.offline import may_trust_mirror_ca

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.windows_compat,
    pytest.mark.platform_sensitive,
    pytest.mark.promise("P-OWN-git-transport-selection"),
]

_ENGAGED = "In-process fetch: "
# The in-process path's first github.com request is the anonymous ref listing,
# which reads the same trust owner (anonymous_ref_listing._verify) as the fetch.
_REFUSED = "anonymous ref listing falls back to git: "
# Every CA source the in-process fetch may read; a cell names exactly one.
_CA_SOURCES = ("GIT_SSL_CAINFO", "SSL_CERT_FILE")


@pytest.fixture(autouse=True)
def _fresh_ambient_git_config():
    """Each offline world has its own CA: drop the process-life ambient TLS probe around it."""
    reset_git_cache()
    yield
    reset_git_cache()


def _install(apm: Path, project: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(apm), "install"],
        cwd=project,
        env={**env, "APM_LOG_LEVEL": "DEBUG"},
        capture_output=True,
        text=True,
        timeout=600,
    )


def _without_ca_sources(env: dict[str, str]) -> dict[str, str]:
    """Drop every CA source, including one carried from the system git config."""
    child = {name: value for name, value in env.items() if name not in _CA_SOURCES}
    config = child["GIT_CONFIG_GLOBAL"]
    subprocess.run(
        ["git", "config", "--file", config, "--unset-all", "http.sslCAInfo"],
        capture_output=True,
        check=False,
    )
    left = subprocess.run(
        ["git", "config", "--file", config, "--get", "http.sslCAInfo"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert left.returncode == 1, f"the isolated config still names a CA: {left.stdout!r}"
    return child


def _git_config(env: dict[str, str], key: str, value: str) -> None:
    # Only the world's isolated global config file; never a shared or user config.
    subprocess.run(
        ["git", "config", "--file", env["GIT_CONFIG_GLOBAL"], key, value],
        capture_output=True,
        check=True,
    )


def _announce(world) -> None:
    subject = subprocess.run(
        ["openssl", "x509", "-noout", "-subject", "-in", str(world.services.proxy.ca_path)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    print(
        f"[i] test CA {subject or '(openssl unavailable)'}; proxy port {world.services.proxy.port}"
    )


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return f"rc={result.returncode}\n{result.stdout[-3000:]}\n{result.stderr[-6000:]}"


def _negative_control(apm: Path, project: Path, env: dict[str, str]) -> None:
    """No CA source named: the in-process path is attempted, refused, and lands nothing."""
    refused = _install(apm, project, _without_ca_sources(env))
    assert refused.stderr.count(_REFUSED) >= 1, _output(refused)
    assert refused.stderr.count(_ENGAGED) == 0, _output(refused)
    assert refused.returncode != 0, _output(refused)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows trusts the certificate store")
def test_in_process_fetch_trusts_the_ca_named_by_http_sslcainfo(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    tree = build_tree(TREE_RECIPES["tree-10-sha"], tmp_path / "fixture")
    with serve_offline(tree, tmp_path / "world") as world:
        _announce(world)
        env = dict(world.env)
        cold = tmp_path / "cold"
        shutil.copytree(tree.project, cold)
        _negative_control(apm_binary_path, cold, env)

        world.clear_cache()
        named = _without_ca_sources(env)
        _git_config(named, "http.sslCAInfo", str(world.services.proxy.ca_path))
        project = tmp_path / "named"
        shutil.copytree(tree.project, project)
        fetched = _install(apm_binary_path, project, named)

    assert fetched.returncode == 0, _output(fetched)
    assert fetched.stderr.count(_REFUSED) == 0, _output(fetched)
    assert fetched.stderr.count(_ENGAGED) == len(tree.packages) == 10, _output(fetched)
    assert (project / "apm.lock.yaml").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="schannel is Windows only")
@pytest.mark.skipif(
    not may_trust_mirror_ca(), reason="adds the test CA to the machine store: hosted runners only"
)
def test_in_process_fetch_trusts_the_windows_store_under_schannel(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    tree = build_tree(TREE_RECIPES["tree-10-sha"], tmp_path / "fixture")
    # Negative control under the positive phase's backend (#6259): schannel with
    # no CA file named, before the test CA enters the store, so a bypass in the
    # schannel trust path turns this phase red.
    with serve_offline(tree, tmp_path / "cold-world") as world:
        _announce(world)
        cold_env = dict(world.env)
        _git_config(cold_env, "http.sslBackend", "schannel")
        cold = tmp_path / "cold"
        shutil.copytree(tree.project, cold)
        _negative_control(apm_binary_path, cold, cold_env)

    with serve_offline(tree, tmp_path / "store-world", tls_mode="system") as world:
        _announce(world)
        named = _without_ca_sources(dict(world.env))
        _git_config(named, "http.sslBackend", "schannel")
        project = tmp_path / "store"
        shutil.copytree(tree.project, project)
        fetched = _install(apm_binary_path, project, named)

    assert fetched.returncode == 0, _output(fetched)
    assert fetched.stderr.count(_REFUSED) == 0, _output(fetched)
    assert fetched.stderr.count(_ENGAGED) == len(tree.packages) == 10, _output(fetched)
    assert (project / "apm.lock.yaml").is_file()


# RED-FIRST (#6259), DO NOT MERGE: the pre-fix cell, kept beside the new one so
# one Windows run shows the old negative control survives the schannel mutant.
@pytest.mark.skipif(sys.platform != "win32", reason="schannel is Windows only")
@pytest.mark.skipif(
    not may_trust_mirror_ca(), reason="adds the test CA to the machine store: hosted runners only"
)
def test_redfirst_old_cell_negative_control_under_openssl(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    tree = build_tree(TREE_RECIPES["tree-10-sha"], tmp_path / "fixture")
    with serve_offline(tree, tmp_path / "cold-world") as world:
        _announce(world)
        cold = tmp_path / "cold"
        shutil.copytree(tree.project, cold)
        _negative_control(apm_binary_path, cold, dict(world.env))

    with serve_offline(tree, tmp_path / "store-world", tls_mode="system") as world:
        _announce(world)
        named = _without_ca_sources(dict(world.env))
        _git_config(named, "http.sslBackend", "schannel")
        project = tmp_path / "store"
        shutil.copytree(tree.project, project)
        fetched = _install(apm_binary_path, project, named)

    assert fetched.returncode == 0, _output(fetched)
    assert fetched.stderr.count(_REFUSED) == 0, _output(fetched)
    assert fetched.stderr.count(_ENGAGED) == len(tree.packages) == 10, _output(fetched)
