"""Direct tests for the InstallService Application Service.

These tests bypass Click entirely -- they construct an InstallRequest
and call ``InstallService.run()`` directly.  This is the contract that
future programmatic / API callers will depend on.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apm_cli.install.request import InstallRequest
from apm_cli.install.service import InstallService

pytestmark = pytest.mark.unit


@pytest.fixture
def fake_apm_package():
    pkg = MagicMock()
    pkg.dependencies = {"apm": []}
    return pkg


def _make_request(pkg, **overrides):
    base = dict(
        apm_package=pkg,
        update_refs=False,
        verbose=False,
        only_packages=None,
        force=False,
        parallel_downloads=4,
        logger=None,
        scope=None,
        auth_resolver=None,
        target=None,
        allow_insecure=False,
        allow_insecure_hosts=(),
        marketplace_provenance=None,
    )
    base.update(overrides)
    return InstallRequest(**base)


class TestInstallRequest:
    def test_request_is_frozen(self, fake_apm_package):
        from dataclasses import FrozenInstanceError

        request = _make_request(fake_apm_package)
        with pytest.raises(FrozenInstanceError):
            request.force = True

    def test_request_defaults(self, fake_apm_package):
        request = InstallRequest(apm_package=fake_apm_package)
        assert request.update_refs is False
        assert request.parallel_downloads == 4
        assert request.only_packages is None
        assert request.target is None
        assert request.allow_insecure is False
        assert request.allow_insecure_hosts == ()

    def test_only_packages_is_shallow_immutable(self, fake_apm_package):
        # Documents the known limitation: frozen=True locks the
        # InstallRequest fields themselves, but the list reference is
        # still mutable.  Future hardening could swap to a tuple.
        request = _make_request(fake_apm_package, only_packages=["pkg-a"])
        request.only_packages.append("pkg-b")
        assert request.only_packages == ["pkg-a", "pkg-b"]


class TestInstallServiceDelegation:
    def test_run_delegates_to_pipeline_with_request_fields(self, fake_apm_package):
        request = _make_request(
            fake_apm_package,
            update_refs=True,
            verbose=True,
            force=True,
            parallel_downloads=8,
            target="copilot",
            allow_insecure=True,
            allow_insecure_hosts=("mirror.example.com",),
            only_packages=["alpha", "beta"],
            marketplace_provenance={"source": "test-marketplace"},
            trust_bin=True,
        )
        with patch("apm_cli.install.pipeline.run_install_pipeline") as mock_run:
            from apm_cli.models.results import InstallResult

            expected = InstallResult()
            mock_run.return_value = expected
            result = InstallService().run(request)

        assert result is expected
        mock_run.assert_called_once()
        args, kwargs = mock_run.call_args
        assert args[0] is fake_apm_package
        assert kwargs["update_refs"] is True
        assert kwargs["verbose"] is True
        assert kwargs["force"] is True
        assert kwargs["parallel_downloads"] == 8
        assert kwargs["target"] == "copilot"
        assert kwargs["allow_insecure"] is True
        assert kwargs["allow_insecure_hosts"] == ("mirror.example.com",)
        assert kwargs["only_packages"] == ["alpha", "beta"]
        assert kwargs["marketplace_provenance"] == {"source": "test-marketplace"}
        assert kwargs["trust_bin"] is True

    def test_run_passes_optional_collaborators(self, fake_apm_package):
        logger = MagicMock()
        auth = MagicMock()
        scope = MagicMock()
        request = _make_request(fake_apm_package, logger=logger, auth_resolver=auth, scope=scope)
        with patch("apm_cli.install.pipeline.run_install_pipeline") as mock_run:
            InstallService().run(request)

        kwargs = mock_run.call_args.kwargs
        assert kwargs["logger"] is logger
        assert kwargs["auth_resolver"] is auth
        assert kwargs["scope"] is scope

    def test_service_is_reusable_across_invocations(self, fake_apm_package):
        from apm_cli.models.results import InstallResult

        service = InstallService()
        with patch("apm_cli.install.pipeline.run_install_pipeline") as mock_run:
            mock_run.return_value = InstallResult()
            service.run(_make_request(fake_apm_package))
            service.run(_make_request(fake_apm_package, force=True))
        assert mock_run.call_count == 2


class TestInstallServiceInvocationScope:
    """#6825 review: a programmatic run gets the write-time seal the CLI scope gives."""

    def test_a_programmatic_run_serves_the_bytes_its_seal_bound(self, fake_apm_package, tmp_path):
        from apm_cli.utils.sealed_files import bind_files
        from apm_cli.utils.sealed_probe import verified_bytes

        hook = tmp_path / "guard.json"
        hook.write_bytes(b"approved")

        from apm_cli.models.results import InstallResult

        served = []

        def pipeline(*_args, **_kwargs):
            bind_files({str(hook): b"approved"})
            hook.write_bytes(b"swapped")  # replaced after its pin was checked
            served.append(verified_bytes(hook))
            return InstallResult()

        with patch("apm_cli.install.pipeline.run_install_pipeline", side_effect=pipeline):
            InstallService().run(_make_request(fake_apm_package))

        assert served == [b"approved"]
        assert hook.read_bytes() == b"swapped"

    def test_a_run_inside_the_cli_scope_reuses_it(self, fake_apm_package):
        from apm_cli.core.invocation_memo import invocation_active, invocation_scope
        from apm_cli.models.results import InstallResult

        active = []

        def pipeline(*_args, **_kwargs):
            active.append(invocation_active())  # a nested scope would switch memos off
            return InstallResult()

        with (
            invocation_scope(),
            patch("apm_cli.install.pipeline.run_install_pipeline", side_effect=pipeline),
        ):
            InstallService().run(_make_request(fake_apm_package))

        assert active == [True]


class TestClickWrapperUsesService:
    def test_install_apm_dependencies_builds_request_and_uses_service(self, fake_apm_package):
        from apm_cli.commands import install as install_mod

        with patch("apm_cli.install.service.InstallService.run") as mock_run:
            mock_run.return_value = "wrapped-result"
            result = install_mod._install_apm_dependencies(
                fake_apm_package,
                update_refs=True,
                force=True,
                parallel_downloads=2,
                target="claude",
                allow_insecure=True,
                allow_insecure_hosts=("mirror.example.com",),
                trust_bin=True,
            )

        assert result == "wrapped-result"
        mock_run.assert_called_once()
        request = mock_run.call_args.args[0]
        assert isinstance(request, InstallRequest)
        assert request.apm_package is fake_apm_package
        assert request.update_refs is True
        assert request.force is True
        assert request.parallel_downloads == 2
        assert request.target == "claude"
        assert request.allow_insecure is True
        assert request.allow_insecure_hosts == ("mirror.example.com",)
        assert request.trust_bin is True
