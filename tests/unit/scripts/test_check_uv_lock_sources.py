"""Which uv.lock sources the Lint step refuses: only PyPI registries and files pass."""

from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "check_uv_lock_sources.py"


def _module():
    spec = importlib.util.spec_from_file_location("check_uv_lock_sources", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


offences = _module().offences

_PYPI_FILE = "https://files.pythonhosted.org/packages/aa/bb/demo-1.0-py3-none-any.whl"


def _lock(registry: str = "https://pypi.org/simple", url: str = _PYPI_FILE) -> dict:
    return {
        "package": [
            {
                "name": "demo",
                "version": "1.0",
                "source": {"registry": registry},
                "sdist": {"url": url.replace("-py3-none-any.whl", ".tar.gz")},
                "wheels": [{"url": url}],
            },
            {"name": "apm-cli", "version": "0.40.0", "source": {"editable": "."}},
            {"name": "gitdep", "version": "2.0", "source": {"git": "https://example.com/r.git"}},
        ]
    }


def test_pypi_registry_and_files_pass() -> None:
    assert offences(_lock()) == []


@pytest.mark.parametrize(
    ("registry", "url", "expected"),
    [
        (
            "https://mirror.example.com/pypi/simple/",
            _PYPI_FILE,
            ["demo 1.0: registry on mirror.example.com"],
        ),
        (
            "https://pypi.org/simple",
            "https://mirror.example.com/pypi/download/demo-1.0-py3-none-any.whl",
            ["demo 1.0: file on https://mirror.example.com"] * 2,
        ),
        (
            "https://pypi.org/simple",
            "https://files.pythonhosted.org.example.com/demo-1.0-py3-none-any.whl",
            ["demo 1.0: file on https://files.pythonhosted.org.example.com"] * 2,
        ),
        (
            "https://pypi.org/simple",
            "http://files.pythonhosted.org/packages/demo-1.0-py3-none-any.whl",
            ["demo 1.0: file on http://files.pythonhosted.org"] * 2,
        ),
    ],
    ids=["mirror-registry", "mirror-files", "look-alike-host", "plain-http"],
)
def test_non_pypi_sources_are_named(registry: str, url: str, expected: list[str]) -> None:
    assert offences(_lock(registry, url)) == expected


def test_the_committed_lockfile_is_pypi_only() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert offences(lock) == []
