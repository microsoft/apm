"""pytest plugin (observer only): when tests.lifecycle Law C fires, print the refused command, its rc and its output."""
import sys


def pytest_configure(config):
    try:
        import tests.lifecycle.law_c as law_c
    except Exception:
        return
    real = law_c.message

    def message(cmd, result, found):
        out = (getattr(result, "stdout", "") or "") + (getattr(result, "stderr", "") or "") + (getattr(result, "output", "") or "")
        sys.stderr.write(f"\n=== LAWC-DUMP cmd={cmd!r} rc={getattr(result, 'returncode', getattr(result, 'exit_code', '?'))}\n{out[-3000:]}\n=== END\n")
        return real(cmd, result, found)
    law_c.message = message
