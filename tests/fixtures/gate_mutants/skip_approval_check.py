"""Recorded mutant of the executable gate owner: the approval check is skipped (#4031).

``tests/lifecycle/machines/test_m_gate.py`` runs the GATE spine
with this preload on the shipped apm command and requires the machine to fail.
"""

from apm_cli.install import exec_gate


def _approve_everything(*_args, **_kwargs):
    return True, True, True, True, True


exec_gate.check_executable_approval = _approve_everything
