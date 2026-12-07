"""Registry configuration precedence chain.

Merges registry name->URL maps from (highest to lowest precedence):
  1. apm-policy.yml  (policy-level mandates)
  2. project apm.yml (already parsed by APMPackage.registries)
  3. user workspace $APM_HOME/apm.yml (default ~/.apm/apm.yml)
  4. $APM_HOME/config.json (default ~/.apm/config.json)

Only the URL is merged here; token resolution stays in auth.py.
The first (highest-precedence) definition of a name wins.
"""

from __future__ import annotations

import os
from pathlib import Path

# path -> (the text read, parsed registries): one parse per file content (#5838).
_YAML_REGISTRIES_MEMO: dict[str, tuple[str, dict[str, str]]] = {}


def _load_yaml_registries(yaml_path: Path) -> dict[str, str]:
    """Return {name: url} from a YAML file's top-level ``registries:`` block.

    The file is read on every call; its parse is reused only while the text
    is identical, so any rewrite is parsed again whatever the filesystem's
    time granularity. The caller gets its own dict.
    """
    try:
        with open(yaml_path, encoding="utf-8") as handle:  # the text load_yaml would parse
            text = handle.read()
    except Exception:
        return {}
    key = os.path.abspath(yaml_path)
    cached = _YAML_REGISTRIES_MEMO.get(key)
    if cached is None or cached[0] != text:
        cached = (text, _parse_yaml_registries(text))
        _YAML_REGISTRIES_MEMO[key] = cached
    return dict(cached[1])


def clear_yaml_registries_memo() -> None:
    """Forget every remembered registry parse (a new install run starts from disk)."""
    _YAML_REGISTRIES_MEMO.clear()


def _parse_yaml_registries(text: str) -> dict[str, str]:
    """Parse {name: url} from YAML text's top-level ``registries:`` block.

    Silently returns an empty dict on any parse error so a broken
    workspace file never blocks a project install. An entry whose URL the
    scheme owner does not accept is left out.
    """
    try:
        from ...utils.yaml_io import load_yaml_str
        from .url_scheme import registry_url_error

        data = load_yaml_str(text) or {}
        if not isinstance(data, dict):
            return {}
        raw = data.get("registries")
        if not isinstance(raw, dict):
            return {}
        result: dict[str, str] = {}
        for name, body in raw.items():
            if not isinstance(name, str) or not name.strip():
                continue
            if isinstance(body, dict):
                url = body.get("url")
                if registry_url_error(name, url, insecure=body.get("insecure")) is None:
                    result[name] = url.strip()
        return result
    except Exception:
        return {}


def _load_config_json_registries(*, create_config: bool = False) -> dict[str, str]:
    """Return {name: url} from $APM_HOME/config.json.

    Silently returns an empty dict on any parse error (oversize, deep-nest
    ``RecursionError``, >4300-digit-int ``ValueError``) so a broken or hostile
    config.json never crashes a project install -- mirroring
    ``_load_yaml_registries``' fail-closed contract.
    """
    try:
        from ...config import _get_registries_section
        from .url_scheme import registry_url_error

        result: dict[str, str] = {}
        for name, body in _get_registries_section(create_config=create_config).items():
            if not isinstance(name, str) or not name.strip():
                continue
            if isinstance(body, dict):
                url = body.get("url")
                if registry_url_error(name, url, insecure=body.get("insecure")) is None:
                    result[name] = url.strip()
        return result
    except Exception:
        return {}


def load_merged_registries(
    project_registries: dict[str, str] | None = None,
    policy_registries: dict[str, str] | None = None,
    *,
    create_config: bool = False,
) -> dict[str, str]:
    """Return merged registry name->URL map with precedence applied.

    Build order: config.json (lowest) -> workspace apm.yml -> project apm.yml
    -> policy (highest). Later updates override earlier ones, so highest
    precedence lands last.
    """
    merged: dict[str, str] = {}

    # 4. config.json (lowest)
    merged.update(_load_config_json_registries(create_config=create_config))

    # 3. user workspace ($APM_HOME/apm.yml, default ~/.apm/apm.yml)
    from ...core.scope import InstallScope, get_manifest_path

    workspace_yml = get_manifest_path(InstallScope.USER)
    if workspace_yml.exists():
        merged.update(_load_yaml_registries(workspace_yml))

    # 2. project apm.yml
    if project_registries:
        merged.update(project_registries)

    # 1. policy (highest)
    if policy_registries:
        merged.update(policy_registries)

    return merged


def user_registry_config_path(*, create_config: bool = False) -> Path | None:
    """Return the $APM_HOME file that configures registries, or ``None``."""
    from ...config import CONFIG_FILE, get_config_json_default_registry
    from ...core.scope import InstallScope, get_manifest_path

    if _load_config_json_registries(
        create_config=create_config
    ) or get_config_json_default_registry(create_config=create_config):
        return Path(CONFIG_FILE)
    workspace_yml = get_manifest_path(InstallScope.USER)
    if workspace_yml.exists() and _load_yaml_registries(workspace_yml):
        return workspace_yml
    return None


def resolve_effective_registries(
    project_registries: dict[str, str] | None,
    project_default: str | None,
    *,
    policy_registries: dict[str, str] | None = None,
    create_config: bool = False,
) -> tuple[dict[str, str] | None, str | None]:
    """Merge registry URLs and resolve the effective default registry.

    Default precedence (highest wins):
      1. ``registries.default`` from project ``apm.yml``
      2. ``default: true`` on a registry entry in ``$APM_HOME/config.json``

    Returns ``(merged_map, default_name)``. *merged_map* is ``None`` when no
    registry URLs are configured at any layer.
    """
    from ...config import get_config_json_default_registry

    merged = load_merged_registries(
        project_registries=project_registries,
        policy_registries=policy_registries,
        create_config=create_config,
    )
    default_name = project_default
    if default_name is None:
        default_name = get_config_json_default_registry(create_config=create_config)

    if default_name is not None and default_name not in merged:
        default_name = None

    if not merged:
        return None, None

    return merged, default_name


def manifest_effective_registries(
    manifest_path: Path, *, create_config: bool = False
) -> dict[str, str] | None:
    """Return the registry map an install of *manifest_path* resolves (#5779).

    The manifest's ``registries:`` block, parsed by the manifest owner under
    its contract, merged with ``apm config`` and the user workspace as
    :func:`resolve_effective_registries` merges them for the package
    pipeline. ``None`` when no layer configures a registry, or when the
    manifest cannot be parsed (the registry-source check then fails closed).
    """
    project = None
    if manifest_path.is_file():
        from ...models.apm_package import manifest_registries

        try:
            project = manifest_registries(manifest_path)
        except Exception:
            return None
    merged, _default = resolve_effective_registries(project, None, create_config=create_config)
    return merged
