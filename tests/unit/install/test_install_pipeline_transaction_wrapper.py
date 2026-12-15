"""The install pipeline keeps its rollback wrapper (#5645).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- every install,
update and lock runs inside ``transactional_pipeline`` (owner:
install/transaction.py); a helper inserted between the decorator and the
pipeline must not steal it.
"""

from __future__ import annotations

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def test_the_install_pipeline_stays_transactional() -> None:
    """Every install, update and lock runs inside the rollback wrapper (I7, #5645).

    A helper inserted between the decorator and the pipeline steals the
    decorator: the pipeline then loses its rollback and the helper receives
    ``transaction=``.
    """
    from apm_cli.install import pipeline
    from apm_cli.install.transaction import transactional_pipeline

    wrapper_code = transactional_pipeline(lambda **_kwargs: None).__code__
    run = pipeline.run_install_pipeline
    assert run.__code__ is wrapper_code
    assert run.__wrapped__.__name__ == "run_install_pipeline"
