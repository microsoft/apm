"""The environment a CI runner sets that makes APM non-interactive (one owner).

``apm_cli.utils.env_prompt.CI_ENV_MARKERS`` owns the CI marker list; a test
that pins a developer terminal ([interactive]) clears every name here.
"""

from __future__ import annotations

from apm_cli.utils.env_prompt import CI_ENV_MARKERS

NON_INTERACTIVE_ENV = (*CI_ENV_MARKERS, "APM_NON_INTERACTIVE")
