"""P-INV-I7: removing another dependency must never silently lose a surviving hook."""

import shutil

import pytest

from tests.lifecycle import driver

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I7"),
]


@pytest.mark.parametrize(
    ("command", "scope"),
    [("uninstall ./drop", "project"), ("uninstall _local/drop", "user"), ("prune", "project")],
)
@pytest.mark.parametrize("missing", ["all", "empty", "keep", "plain", "none"])
def test_missing_hook_survivor(lifecycle_world, command, scope, missing):
    world = lifecycle_world
    root = world.apm_home if scope == "user" else world.project
    claude = (world.home if scope == "user" else root) / ".claude"
    claude.mkdir(parents=True, exist_ok=True)
    for name in ("keep", "plain", "drop"):
        package = root / name
        (package / ".apm" / "instructions").mkdir(parents=True)
        (package / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n")
        (package / ".apm" / "instructions" / f"{name}.instructions.md").write_text(
            f'---\ndescription: {name}\napplyTo: "src/**"\n---\nhello\n'
        )
    hooks = root / "keep" / ".apm" / "hooks"
    hooks.mkdir()
    (hooks / "guard.json").write_text(
        '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"echo guard"}]}]}}'
    )
    shared_marker = missing == "plain" and scope == "project"
    if shared_marker:
        project_hooks = root / ".apm" / "hooks"
        project_hooks.mkdir(parents=True)
        (project_hooks / "project.json").write_text(
            (hooks / "guard.json").read_text().replace("echo guard", "echo project")
        )
    manifest = root / "apm.yml"
    prefix = root.as_posix() if scope == "user" else "."
    project_name = "plain" if shared_marker else "app"
    manifest.write_text(
        f"name: {project_name}\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        f"  apm: [{prefix}/keep, {prefix}/plain, {prefix}/drop]\n"
    )

    def run(argv):
        return driver.run(world, argv, scope=scope)

    installed = run("install")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    settings = claude / "settings.json"
    original = settings.read_bytes()
    assert b"echo guard" in original
    if shared_marker:
        assert b"echo project" in original
        assert b"_local/plain" in (claude / "apm-hooks.json").read_bytes()
    if command == "prune":
        manifest.write_text(manifest.read_text().replace(", ./drop", ""))
    modules = root / "apm_modules"
    if missing in ("all", "empty"):
        shutil.rmtree(modules)
        if missing == "empty":
            modules.mkdir()
    elif missing != "none":
        shutil.rmtree(modules / "_local" / missing)

    if missing in ("all", "empty", "keep"):
        files = (manifest, root / "apm.lock.yaml", settings, claude / "apm-hooks.json")
        before = [path.read_bytes() for path in files]
        result = run(command)
        text = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, text
        remedy = "apm install -g" if scope == "user" else "apm install"
        assert "keep" in text and remedy in text and "nothing was changed" in text.lower(), text
        assert [path.read_bytes() for path in files] == before
        repaired = run("install")
        assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    removed = run(command)
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert settings.read_bytes() == original
