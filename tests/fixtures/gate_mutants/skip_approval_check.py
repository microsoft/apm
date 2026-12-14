"""Recorded mutant of the executable gate owner: the approval check is skipped (#4031).

``tests/lifecycle/machines/test_m_gate.py`` runs the GATE spine
with this launcher (the shipped entrypoint with the mutation applied first,
#6295) instead of the apm command and requires the machine to fail.
"""

import sys

from apm_cli.entrypoint import main
from apm_cli.install import exec_gate, verdict_record


def _approve_everything(*_args, **_kwargs):
    return True, True, True, True, True


exec_gate.check_executable_approval = _approve_everything
# The mutant is not the build a verified-state record names: no replay, no record.
verdict_record._hits_allowed = lambda: False
sys.argv[0] = "apm"
sys.exit(main())
