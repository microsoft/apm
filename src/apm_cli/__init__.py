"""APM package."""


def __getattr__(name: str) -> str:
    """``__version__`` on first use, so importing the CLI scans no package metadata (#7235)."""
    if name == "__version__":
        from .version import get_version

        return get_version()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
