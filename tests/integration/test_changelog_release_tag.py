"""release-check reads the CEO-approved notes digest from a real annotated tag (#7174)."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from apm_cli.utils.git_env import get_git_executable

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / ".apm/skills/cut-release/scripts/changelog_fragments.py"
BLOCK = (
    "## [1.0.1] - 2026-12-19\n\n### Highlights\n\n- The 1.0.0 issues are fixed. (#6655)\n\n"
    "### Fixed\n\n- `apm uninstall` removes MCP servers. (#7120)\n\n"
    "### Security\n\n- The stricter policy action wins. (#7104)\n"
)
BODY = BLOCK.split("\n", 2)[2]
CHANGELOG = (
    "# Changelog\n\nIntro.\n\n## [Unreleased]\n\n"
    f"{BLOCK}\n## [0.1.0] - 2026-01-01\n\n### Fixed\n\n- Old fix. (#1)\n"
)
DIGEST_LINE = f"approved-sha256: {hashlib.sha256(BLOCK.encode('utf-8')).hexdigest()}"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cut_release_changelog_release_tag", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fragments = _load()


def _git(repo: Path, *args: str) -> None:
    identity = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"}
    identity |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    env = {**os.environ, **identity, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run([get_git_executable(), "-C", str(repo), *args], env=env, check=True)


@pytest.mark.parametrize(
    ("tag_args", "problem"),
    [
        (["-a", "-m", f"Release 1.0.1\n\n{DIGEST_LINE}"], None),
        (["-a", "-m", f"approved-sha256: {'0' * 64}"], "differs from the digest approved in tag"),
        (["-a", "-m", "Release 1.0.1"], "needs exactly one line 'approved-sha256: <64 hex>'"),
        ([], "is lightweight; the approved digest travels in an annotated tag"),
        (None, "tag v1.0.1 does not exist"),
    ],
    ids=[
        "annotated-approved",
        "annotated-other-digest",
        "annotated-no-digest",
        "lightweight",
        "missing",
    ],
)
def test_release_check_reads_the_approved_digest_from_the_annotated_tag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    tag_args: list[str] | None,
    problem: str | None,
) -> None:
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "release"]):
        _git(tmp_path, *args)
    if tag_args is not None:
        _git(tmp_path, "tag", *tag_args, "v1.0.1")
    # Text mode: CRLF on Windows; the digest is of the LF-normalized block.
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    body = tmp_path / "notes.md"

    code = fragments.main(
        [
            "--root",
            str(tmp_path),
            "release-check",
            "--version",
            "1.0.1",
            "--approved-sha256-from-tag",
            "v1.0.1",
            "--body-out",
            str(body),
        ]
    )
    out = capsys.readouterr().out

    if problem is None:
        assert code == 0
        assert "[+] 1.0.1: release bar met" in out and "[!]" not in out
        assert body.read_text(encoding="utf-8") == BODY
    else:
        assert code == 1
        assert problem in out
        assert [line for line in out.splitlines() if line.startswith("[x]")] == [
            line for line in out.splitlines() if problem in line
        ]
        assert not body.exists()
