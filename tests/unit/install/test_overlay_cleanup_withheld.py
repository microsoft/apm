"""Team orphan cleanup and personal publish share one "every personal write withheld" answer.

#5955 clause 8 (Copilot on #6862, overlay_policy:79): a personal write that cannot
update the exclude block after a successful setup cancels personal retirement, so team
orphan cleanup must leave every personal file to the overlay in that run too.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_personal import protect_tracked_personal
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.overlay_policy import cleanup_withheld

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def test_a_late_exclude_refusal_withholds_every_harness_from_team_cleanup() -> None:
    ctx = SimpleNamespace(policy_withheld=(), personal_exclude_refused=None)
    with invocation_scope():
        before = cleanup_withheld(ctx)  # the exclude block was established
        protect_tracked_personal((), ("cursor",), refused="the exclude file is read-only")
        after = cleanup_withheld(ctx)

    assert before == ()
    assert {"cursor", "claude", "copilot"} <= set(after)
