"""#7891: the --verbose retry printed for a package the host did not serve never
repeats a credential its argument carried; it names ``<your-package>`` instead."""

from __future__ import annotations

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_SECRET = "FAKE0secret"
_WORD = f"https://x-access-token:{_SECRET}@github.com/o/r"


def test_the_verbose_retry_of_an_unserved_package_names_the_placeholder() -> None:
    from apm_cli.install.repository_access import inaccessible_package_reason
    from apm_cli.models.dependency.reference import DependencyReference

    reason = inaccessible_package_reason(DependencyReference.parse(_WORD), _WORD, None, False)

    assert _SECRET not in reason
    assert "apm install --verbose '<your-package>'" in reason
