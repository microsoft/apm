"""Generate the v0.39.2 hook-render goldens for every hook-capable target.

tests/integration/test_hook_render_golden_lifecycle.py asserts that
``apm install ./vendor/hookpkg --target T`` exits and renders, under T's root,
what the v0.39.2 engine did (tag v0.39.2 = 7c7f7993), with temp-dir
prefixes replaced by <PROJECT>. The world, package and collection come from that
module, so the golden and the test cannot drift. Regenerate with:

    mkdir -p <dir>/v0392 && git archive 7c7f7993 src | tar -x -C <dir>/v0392
    printf '#!/bin/sh\\nPYTHONPATH=<dir>/v0392/src exec python -m apm_cli.cli "$@"\\n' \\
        > <dir>/apm-v0392 && chmod +x <dir>/apm-v0392
    PYTHONPATH=src:. python tests/fixtures/hook_render_golden_v0392/generate.py \\
        <dir>/apm-v0392 <scratch-dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from tests.integration.test_hook_render_golden_lifecycle import (
    GOLDEN_DIR,
    HOOK_TARGETS,
    render_target,
)


def main(apm_binary: Path, scratch: Path) -> None:
    for target in HOOK_TARGETS:
        renders, _ = render_target(scratch / target, apm_binary, target)
        golden = {"engine": "v0.39.2 (7c7f7993)", "target": target, "renders": renders}
        (GOLDEN_DIR / f"{target}.json").write_text(
            json.dumps(golden, indent=2, sort_keys=True) + "\n", encoding="ascii"
        )
        print(
            f"[+] {target}: "
            + ", ".join(f"{k} exit={v['exit']} files={len(v['files'])}" for k, v in renders.items())
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
