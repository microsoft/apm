"""Per-bundle fs work of a project-scope install of N packed claude-plugin bundles.

usage: python bundle_cost.py SRC_TREE OUT_DIR N
SRC_TREE is a checkout (its src/ is the apm under test, its tests/ the kit and counter).
"""
import json, os, stat, subprocess, sys
from pathlib import Path

tree, out, n = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
kind = sys.argv[4] if len(sys.argv) > 4 else "hooked"
sys.path.insert(0, str(tree))
sys.path.insert(1, str(tree / "src"))
from tests.integration._claude_plugin_bundle_kit import _World, _evidence  # noqa: E402

out.mkdir(parents=True, exist_ok=True)
wrapper = out / "apm"
wrapper.write_text(
    "#!/bin/sh\nexec %s -c 'import sys; sys.path.insert(0, \"%s\"); "
    "from apm_cli.entrypoint import main; sys.argv[0] = \"apm\"; sys.exit(main())' \"$@\"\n"
    % (sys.executable, tree / "src")
)
wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
world = _World(out / "world", wrapper)
def hookless(i):
    """A packed bundle with a plugin-root MCP server and no hooks: root plugin.json only."""
    plugin, source = f"rh-pack-{i}", world.work / f"hookless-{i}"
    skill = source / ".apm" / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: s\ndescription: marker\n---\nReply.\n", encoding="utf-8")
    (skill / "server.js").write_text("// server\n", "utf-8")
    server = {"name": f"pack-mcp-{i}", "registry": False, "transport": "stdio", "command": "node",
              "args": ["${CLAUDE_PLUGIN_ROOT}/skills/s/server.js"]}
    (source / "apm.yml").write_text(
        f"name: {plugin}\nversion: 1.0.0\nlicense: MIT\ndescription: d\n"
        "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n" f"    - {json.dumps(server)}\n",
        encoding="utf-8")
    for args in (("install", "--no-policy"), ("pack", "--format", "claude-plugin", "-o", "dist")):
        result = world.apm(source, *args)
        assert result.returncode == 0, _evidence(result)
    (bundle,) = sorted((source / "dist").glob(f"{plugin}-*"))
    assert (bundle / "plugin.json").is_file() and not (bundle / ".claude-plugin" / "plugin.json").exists()
    return bundle

bundles = [hookless(i) if kind == "hookless" else world.pack(plugin=f"rh-pack-{i}", server_name=f"pack-mcp-{i}")[0] for i in range(n)]
project = world.project()

def counted(label, *args):
    log = out / f"{label}.jsonl"
    log.unlink(missing_ok=True)
    env = dict(world.env)
    env.update(
        APM_PERF_SPAWN_LOG=str(log), APM_PERF_COUNT_FS="1", APM_PERF_PIN_CLOCK="1",
        PYTHONPATH=str(tree / "tests/benchmarks/spawn_counter"),
    )
    result = subprocess.run([str(wrapper), *args], cwd=project, env=env,
                            capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, _evidence(result)
    fs = {}
    for line in log.read_text().splitlines():
        for k, v in (json.loads(line).get("fs") or {}).items():
            if isinstance(v, int):
                fs[k] = fs.get(k, 0) + v
    return fs, result

first, r1 = counted("install", "install", "--no-policy", "--target", "claude", *map(str, bundles))
again, r2 = counted("noop", "install", "--no-policy", "--target", "claude")
native = sorted(p.name for p in (project / ".agents" / "plugins").glob("*")) if (project / ".agents" / "plugins").is_dir() else []
loose = sorted(p.name for p in (project / ".claude" / "skills").glob("*")) if (project / ".claude" / "skills").is_dir() else []
marker = sorted(str(p.relative_to(project)) for p in project.glob(".agents/plugins/*/.apm-claude-manifest"))
print(json.dumps({"marker": marker, "n": n, "install": first, "noop": again, "native": native, "loose": loose}))
