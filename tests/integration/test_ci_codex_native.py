"""Regression coverage for the Codex integration result gate."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

_RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "ci_codex_native.py"


@pytest.mark.parametrize(
    ("test_body", "exit_code", "counts"),
    [
        ("pass", 0, "passed=1, failed=0, skipped=0"),
        (r'assert False, "\u00e9"', 1, "passed=0, failed=1, skipped=0"),
        (
            'request.addfinalizer(lambda: pytest.fail("teardown"))\n    pytest.fail("call")',
            1,
            "passed=0, failed=1, skipped=0",
        ),
        ('pytest.skip("runtime unavailable")', 1, "passed=0, failed=0, skipped=1"),
        ("request.node.user_properties.clear()", 1, "passed=0, failed=0, skipped=0"),
    ],
)
def test_result_gate_ignores_unrelated_collection_skip(
    tmp_path: Path, test_body: str, exit_code: int, counts: str
) -> None:
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers = requires_runtime_codex: requires Codex\n", encoding="ascii"
    )
    integration = tmp_path / "tests" / "integration"
    integration.mkdir(parents=True)
    (integration / "test_codex.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.requires_runtime_codex\n"
        "def test_native_plugin(request):\n"
        f"    {test_body}\n",
        encoding="ascii",
    )
    (integration / "test_unrelated.py").write_text(
        'import pytest\npytest.skip("unrelated dependency missing", allow_module_level=True)\n',
        encoding="ascii",
    )

    result = subprocess.run(
        [sys.executable, str(_RUNNER)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONIOENCODING": "ascii:backslashreplace",
        },
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == exit_code, (result.stdout, result.stderr)
    assert f"collected=1, {counts}".encode("ascii") in result.stdout
    assert result.stdout.isascii() and result.stderr.isascii()
