"""Seed the user config cache for the APM home a test resolves (#5420).

``apm_cli.config`` caches each config.json by its resolved path, so a seeded
value is served only while the test's APM home is unchanged.
"""

from __future__ import annotations


def config_cache_for(values: dict) -> dict[str, dict]:
    """A config cache that serves *values* for the current config file path."""
    from apm_cli import config

    return {config.get_config_file(): values}
