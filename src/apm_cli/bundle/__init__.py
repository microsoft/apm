"""Bundle creation and consumption for APM packages."""

from apm_cli._lazy_exports import lazy_exports

_EXPORTS = {
    "PackResult": "packer",
    "UnpackResult": "unpacker",
    "export_plugin_bundle": "plugin_exporter",
    "pack_bundle": "packer",
    "unpack_bundle": "unpacker",
}

__getattr__ = lazy_exports(__name__, _EXPORTS)

__all__ = [
    "PackResult",
    "UnpackResult",
    "export_plugin_bundle",
    "pack_bundle",
    "unpack_bundle",
]
