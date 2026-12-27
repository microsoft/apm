"""AgentsCompiler names each package instruction skipped as a link out of its package (#7535).

Every compile call reports its own skipped links, and a compile without a logger
(the initial ``apm compile --watch`` run) returns them as warnings.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig
from apm_cli.primitives.models import PrimitiveCollection

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_MESSAGE = (
    "Skipped .apm/instructions/leak.instructions.md from _local/shared: it is a link "
    "that resolves outside the package, so it was not compiled"
)


def _primitives() -> PrimitiveCollection:
    primitives = PrimitiveCollection()
    primitives.outside_package_links.append(
        ("dependency:_local/shared", ".apm/instructions/leak.instructions.md")
    )
    return primitives


def _skipped(logger: MagicMock) -> list[str]:
    return [c.args[0] for c in logger.warning.call_args_list if "Skipped " in c.args[0]]


def test_each_compile_of_a_reused_compiler_names_the_skipped_link(tmp_path: Path) -> None:
    compiler = AgentsCompiler(str(tmp_path))
    config = CompilationConfig(target="codex", dry_run=True)
    for _ in range(2):
        logger = MagicMock()
        result = compiler.compile(config, _primitives(), logger=logger)
        assert _skipped(logger) == [_MESSAGE]
        assert _MESSAGE not in result.warnings


def test_compile_without_a_logger_returns_the_skipped_link_as_a_warning(tmp_path: Path) -> None:
    config = CompilationConfig(target="codex", dry_run=True)
    result = AgentsCompiler(str(tmp_path)).compile(config, _primitives())
    assert result.warnings.count(_MESSAGE) == 1
