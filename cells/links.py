import sys; sys.path.insert(0, "/opt/ver")
from lib import *

LINKS = [
    ("frag", "../context/arch.context.md#intro"),
    ("plain1", "../context/arch.context.md?plain=1"),
    ("qf", "../context/arch.context.md?q#f"),
    ("fonly", "#intro"),
    ("long", "../context/arch.context.md#" + "a" * 300),
    ("ctrl", "../context/other.context.md"),
]

def pkg(w, base, n, extra_links=(), ship_missing=True):
    w.write(".apm/context/arch.context.md", "# Arch\n\n## intro\n\nArch body.\n", base)
    w.write(".apm/context/other.context.md", "# Other\n\nOther body.\n", base)
    body = "".join(f"{n} {k}: [{k}]({t})\n" for k, t in list(LINKS) + list(extra_links))
    w.write(f".apm/instructions/{n}-rules.instructions.md", f"---\napplyTo: '**'\n---\n{body}", base)
    w.write(f".apm/agents/{n}-agent.agent.md", f"---\nname: {n}-agent\ndescription: d\n---\n{body}", base)

def world(extra=(), dep_extra=()):
    w = World("links")
    w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\ndependencies:\n  apm:\n    - ./packages/shared\n")
    pkg(w, w.proj, "proj", extra)
    sh = w.proj / "packages/shared"
    w.write("apm.yml", "name: shared\nversion: 1.0.0\n", sh)
    pkg(w, sh, "shared", dep_extra)
    return w
