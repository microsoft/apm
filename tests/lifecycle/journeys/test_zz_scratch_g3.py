import subprocess, shutil, pytest
from pathlib import Path
from tests.lifecycle import driver

def _sh(world, *args):
    return subprocess.run(list(args), cwd=world.project, env=world.env, capture_output=True, text=True)

def _apm(world, *args, env=None):
    saved = dict(world.env); world.env.update(env or {})
    try: r = driver.run(world, args)
    finally: world.env.clear(); world.env.update(saved)
    print("$ apm", " ".join(args), "->", r.returncode, "\n", r.stdout[-4000:], r.stderr[-1500:])
    return r

@pytest.mark.parametrize('variant',['wiped'])
def test_scratch(lifecycle_world, journey_twins, variant):
    w = lifecycle_world
    for k in ("CI","GITHUB_ACTIONS"): w.env.pop(k, None)
    (w.home / ".claude").mkdir(parents=True, exist_ok=True)
    (w.project / "apm.yml").unlink()
    _sh(w, "git", "init", "-q", "--initial-branch=main")
    _apm(w, "init", "-y", "--target", "claude" if variant=="empty" else "copilot")
    if variant=="empty": _apm(w, "targets", "remove", "claude")
    _apm(w, "install", "acme/release-kit#6a2b9bdb90792fcee80ecbbb345b368446506e71")
    _apm(w, "install", "acme/live-kit#main")
    _sh(w, "git", "add", "-A"); _sh(w, "git", "-c", "commit.gpgsign=false", "commit", "-qm", "base")
    proj = w.project
    w.services.publish_revision("acme/live-kit", {".apm/instructions/live.instructions.md": "---\napplyTo: '**'\n---\nlive kit, v2\n"}, message="bump")
    try:
        bot = proj.parent/"bot"; _sh(w, "git", "clone", "-q", ".", str(bot)); w.project = bot
        _apm(w, "update", "--yes", "acme/live-kit", env={"CI":"true","CLAUDE_CONFIG_DIR":"nohome"})
        _sh(w, "git", "add", "-A"); _sh(w, "git", "-c", "commit.gpgsign=false", "commit", "-qm", "bot")
        w.project = proj
        print("BEFORE", sorted(str(p.relative_to(proj)) for p in (proj/".claude").rglob("*") if p.is_file()))
        if variant == "wiped":
            shutil.rmtree(w.apm_home); Path(w.apm_home).mkdir(parents=True)
        print(_sh(w, "git", "pull", "-q", "--ff-only", "../bot", "main"))
        _apm(w, "install")
        print("STATUS", _sh(w, "git", "status", "--porcelain").stdout)
        print("VARIANT", variant, "RULE EXISTS", (proj/".claude/rules/live.md").exists(), sorted(str(p.relative_to(proj)) for p in (proj/".claude").rglob("*") if p.is_file()))
        _apm(w, "install")
        print("VARIANT", variant, "AFTER RERUN RULE EXISTS", (proj/".claude/rules/live.md").exists())
    finally:
        w.services.restore_revisions()
