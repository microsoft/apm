"""Name the instructions compile skips for a same-name dependency winner (#7024)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..primitives.models import PrimitiveCollection
    from .agents_compiler import CompilationResult


def dropped_instruction_lines(primitives: PrimitiveCollection) -> list[str]:
    """One line per instruction a same-name winner dropped, once per run (#6403 sibling).

    The one reporter for both compile writers: the team compile (AgentsCompiler)
    and the personal-harness render (personal_instructions), so a run that does
    both names each skipped instruction once.

    Compile keeps the first declared dependency's instruction and skips a later
    one of the same name (PrimitiveCollection.conflicts); install names the same
    choice for the files it deploys, in the same words (the fix is the package
    author's rename, so the line names no command). The project's own instruction
    overrides a dependency's on purpose and is not named, as in install.

    cost: none beyond the recorded conflicts (no file read).
    """
    from ..core.invocation_memo import invocation_memo
    from ..utils.diagnostics import printable_ascii_text

    named = invocation_memo("compile-dropped-instructions")
    lines: list[str] = []
    for conflict in getattr(primitives, "conflicts", None) or ():
        if conflict.primitive_type != "instruction" or conflict.winning_source == "local":
            continue
        kept = printable_ascii_text(conflict.winning_source.removeprefix("dependency:"))
        for loser in conflict.losing_sources:
            key = (conflict.primitive_name, conflict.winning_source, loser)
            if named is not None and key in named:
                continue
            if named is not None:
                named[key] = True
            skipped = printable_ascii_text(loser.removeprefix("dependency:"))
            name = printable_ascii_text(conflict.primitive_name)
            lines.append(
                f"{kept} and {skipped} both ship an instruction named '{name}'; kept "
                f"{kept}'s (declared first), skipped {skipped}'s. Rename one of the "
                "instruction files."
            )
    return lines


def with_dropped_instructions(
    result: CompilationResult, primitives: PrimitiveCollection
) -> CompilationResult:
    """*result* with the skipped-instruction lines leading its warnings."""
    result.warnings[:0] = dropped_instruction_lines(primitives)
    return result
