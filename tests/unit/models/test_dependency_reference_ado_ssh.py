"""Azure DevOps SSH v3 URLs: error echoes input, names working form (#7291)."""

import pytest

from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]


@pytest.mark.parametrize(
    "raw",
    [
        "git@ssh.dev.azure.com:v3/org/proj/repo",
        "ssh://git@ssh.dev.azure.com/v3/org/proj/repo",
    ],
)
def test_ado_ssh_v3_error_echoes_input_and_names_working_form(raw):
    with pytest.raises(ValueError) as exc:
        DependencyReference.parse(raw)
    message = str(exc.value)
    assert raw in message
    assert "dev.azure.com/org/proj/_git/repo" in message
    assert "--ssh" in message
