"""Closed-world scan: no inline GitHub-family API base outside the owner (#5575).

Reads every ``src/apm_cli`` module, so it is a component test. The static
twin is the architecture rule ``transport-platform-github-api-base-owner``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-host-credential-resolution"),
]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"


_OWNER = Path("core/host_providers.py")
# Sites allowed to spell an API prefix themselves, with the reason.
_ALLOWED = {
    # Gitea/Gogs generic backend: /api/v1 with a legacy /api/v3 fallback.
    (Path("deps/host_backends.py"), "/api/v3"),
    # GHES release metadata keeps the configured GITHUB_URL (scheme, port, path).
    (Path("utils/version_checker.py"), "/api/v3"),
}
_INLINE = re.compile(r"/api/v3|https://api\.$")


def _inline_api_bases(sources: dict[Path, str]) -> list[tuple[Path, int, str]]:
    found: list[tuple[Path, int, str]] = []
    for relative, text in sorted(sources.items()):
        if relative == _OWNER:
            continue
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if not isinstance(node, ast.JoinedStr):
                continue
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    match = _INLINE.search(part.value)
                    if match and (relative, match.group(0)) not in _ALLOWED:
                        found.append((relative, node.lineno, part.value))
    return found


def test_no_inline_github_family_api_base_outside_the_owner() -> None:
    """Every REST base comes from ``github_api_base`` / the host provider (#5575)."""
    sources = {
        path.relative_to(_SRC): path.read_text(encoding="utf-8") for path in _SRC.rglob("*.py")
    }
    assert sources
    assert _inline_api_bases(sources) == []


def test_guard_detects_an_inline_ghe_cloud_base(tmp_path: Path) -> None:
    """Negative control: the scanner flags both inline spellings it guards."""
    for source in ('url = f"https://{host}/api/v3/repos"', 'url = f"https://api.{host}/repos"'):
        tree = ast.parse(source)
        parts = [
            part.value
            for node in ast.walk(tree)
            if isinstance(node, ast.JoinedStr)
            for part in node.values
            if isinstance(part, ast.Constant)
        ]
        assert any(_INLINE.search(value) for value in parts), source
