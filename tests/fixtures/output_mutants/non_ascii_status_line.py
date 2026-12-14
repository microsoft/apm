"""Recorded mutant of CLI output: every command ends with a non-ASCII status line (#4113).

``tests/integration/test_apm_lifecycle_runner_contract.py`` runs a real
command through this launcher (the shipped entrypoint with the mutation
applied first, #6295) instead of the apm command and requires the global output oracle to fail it on I6.
"""

import atexit
import sys

from apm_cli.entrypoint import main
from apm_cli.install import verdict_record


def _print_check_mark() -> None:
    sys.stdout.flush()
    sys.stdout.buffer.write("[+] done \u2713\n".encode())
    sys.stdout.buffer.flush()


atexit.register(_print_check_mark)
# The mutant is not the build a verified-state record names: no replay, no record.
verdict_record._hits_allowed = lambda: False
sys.argv[0] = "apm"
sys.exit(main())
