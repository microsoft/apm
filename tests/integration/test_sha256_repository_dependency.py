"""A dependency from a SHA-256 repository fails with one clear error (#6503).

PROMISE: P-OWN-git-ref-freshness -- install refuses a dependency whose repository
uses the SHA-256 object format, as a subdirectory or a whole repository, naming the
dependency and the local ``path`` workaround, and writes nothing; a SHA-1
repository installs as before.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-git-ref-freshness"),
]

_URL = "https://git.example.invalid/org/source.git"
_SKILL = "---\nname: probe\ndescription: Review a sample.\n---\n\n# Probe\nReview the sample.\n"


def _git(*args: str, cwd: Path, env: dict) -> None:
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


# Where the package sits in the source repository, and the manifest line that names it.
_LAYOUTS = {"subdirectory": ("pkg", "      path: pkg\n"), "whole-repository": ("", "")}


# How the dependency names its commit: a branch, no ref (the default branch) or the full id.
_REFS = ("branch", "default", "full-id")


def _world(
    tmp_path: Path, object_format: str, layout: str, ref: str = "branch"
) -> tuple[Path, dict]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "APM_"))
        and key not in ("COPILOT_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "HERMES_HOME")
    }
    env.update(
        HOME=str(tmp_path),
        APM_HOME=str(tmp_path / ".apm"),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="file",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0=f"url.file://{tmp_path}/.insteadOf",
        GIT_CONFIG_VALUE_0="https://git.example.invalid/org/",
        APM_NO_UPDATE_CHECK="1",
    )
    source = tmp_path / "source.git"
    try:
        _git(
            "init",
            "-q",
            "-b",
            "main",
            f"--object-format={object_format}",
            str(source),
            cwd=tmp_path,
            env=env,
        )
    except subprocess.CalledProcessError:
        pytest.skip(f"git cannot create a {object_format} repository here")
    subdir, path_line = _LAYOUTS[layout]
    package = source / subdir if subdir else source
    skill = package / ".apm" / "skills" / "probe"
    skill.mkdir(parents=True)
    (package / "apm.yml").write_text("name: probe\nversion: 0.1.0\n", encoding="utf-8")
    (skill / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    _git("add", "-A", cwd=source, env=env)
    _git(
        "-c",
        "user.name=T",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-qm",
        "init",
        cwd=source,
        env=env,
    )
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    _git("init", "-q", cwd=consumer, env=env)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    ref_line = {"branch": "      ref: main\n", "default": "", "full-id": f"      ref: {head}\n"}[
        ref
    ]
    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 0.1.0\ntargets: [agent-skills]\ndependencies:\n  apm:\n"
        f"    - git: {_URL}\n{path_line}{ref_line}",
        encoding="utf-8",
    )
    return consumer, env


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


# What main printed for the issue's reproduction (the mirror message, with no cause).
_MAIN_OUTPUT = (
    "  [x] 1 package failed:\n"
    "    +- source-pkg -- Failed to download dependency org/source: Failed to clone "
    "repository: Failed to clone repository org/source via Git URL rewrite (file). "
    "The configured local Git mirror failed. Verify that its path exists and is readable.\n"
)


def _clear_refusal(output: str) -> bool:
    """The oracle: the failure names the dependency and the unsupported object format,
    with no misleading mirror diagnosis and no traceback."""
    return (
        "Failed to download dependency org/source" in output
        and "SHA-256 repositories are not supported yet" in output
        and "'path' dependency" in output
        and "local Git mirror failed" not in output
        and "Traceback" not in output
    )


def test_the_clear_refusal_oracle_rejects_the_mirror_message() -> None:
    """Negative control: the oracle fails on main's recorded run of this case."""
    main = subprocess.CompletedProcess(["apm", "install"], 1, stdout="", stderr=_MAIN_OUTPUT)

    assert main.returncode == 1
    assert not _clear_refusal(main.stdout + main.stderr)
    assert "local Git mirror failed" in main.stderr


def _install(apm: Path, consumer: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(apm), "install"],
        cwd=consumer,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize("ref", _REFS)
@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_sha256_repository_dependency_fails_clearly_and_writes_nothing(
    tmp_path, apm_binary_path, layout, ref
) -> None:
    consumer, env = _world(tmp_path, "sha256", layout, ref)
    before = _files(consumer)

    result = _install(apm_binary_path, consumer, env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Failed to download dependency org/source" in output, output
    assert _clear_refusal(output), output
    assert _files(consumer) == before


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize("ref", _REFS)
@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_sha1_repository_dependency_still_installs(
    tmp_path, apm_binary_path, layout, ref
) -> None:
    consumer, env = _world(tmp_path, "sha1", layout, ref)

    result = _install(apm_binary_path, consumer, env)

    assert result.returncode == 0, result.stdout + result.stderr
    deployed = consumer / ".agents" / "skills" / "probe" / "SKILL.md"
    assert deployed.read_text(encoding="utf-8") == _SKILL
