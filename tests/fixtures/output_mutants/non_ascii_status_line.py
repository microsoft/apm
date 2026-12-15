"""Recorded mutant of CLI output: every command ends with a non-ASCII status line (#4113).

``tests/integration/test_apm_lifecycle_runner_contract.py`` runs a real
command with this preload and requires the global output oracle to fail it on I6.
"""

import atexit
import sys


def _print_check_mark() -> None:
    sys.stdout.flush()
    sys.stdout.buffer.write("[+] done \u2713\n".encode())
    sys.stdout.buffer.flush()


atexit.register(_print_check_mark)
