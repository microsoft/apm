"""Tests for registry config merging and default resolution."""

from __future__ import annotations

import pytest

import apm_cli.config as _conf
from apm_cli.deps.registry.config_loader import resolve_effective_registries
from tests.utils.config_cache import config_cache_for

pytestmark = pytest.mark.unit


def test_resolve_effective_registries_uses_config_default(monkeypatch):
    monkeypatch.setattr(
        _conf,
        "_config_cache",
        config_cache_for(
            {
                "registries": {
                    "corp-main": {
                        "url": "https://corp.example.com/apm",
                        "default": True,
                    }
                }
            }
        ),
    )
    merged, default = resolve_effective_registries(None, None)
    assert merged == {"corp-main": "https://corp.example.com/apm"}
    assert default == "corp-main"


def test_project_default_overrides_config_default(monkeypatch):
    monkeypatch.setattr(
        _conf,
        "_config_cache",
        config_cache_for(
            {
                "registries": {
                    "corp-main": {
                        "url": "https://corp.example.com/apm",
                        "default": True,
                    }
                }
            }
        ),
    )
    merged, default = resolve_effective_registries(
        {"project-main": "https://project.example.com/apm"},
        "project-main",
    )
    assert merged == {
        "corp-main": "https://corp.example.com/apm",
        "project-main": "https://project.example.com/apm",
    }
    assert default == "project-main"
