"""APM_HOME through a symlink: exact layouts, verbatim output, per binary."""
import sys; sys.path.insert(0, "/opt/ver")
from lib import *

def layout(w, variant):
    home = w.root / "home"
    if variant == "A-cell":            # the D9-7223gf leg: link OUTSIDE HOME -> HOME/.apm
        os.symlink("home/.apm", w.root / "apmlink")
        return w.root / "apmlink"
    w.rm_in(home / ".apm")
    (home / "dotfiles/apm").mkdir(parents=True)
    if variant == "B-dotfiles-dot-apm":  # ~/.apm -> ~/dotfiles/apm (default location is the link)
        os.symlink("dotfiles/apm", home / ".apm")
        return home / ".apm"
    if variant == "C-dotfiles-abs":      # ~/.apm -> absolute ~/dotfiles/apm
        os.symlink(str(home / "dotfiles/apm"), home / ".apm")
        return home / ".apm"
    if variant == "D-other-name":        # ~/apmlink -> ~/dotfiles/apm, APM_HOME=~/apmlink
        (home / ".apm").mkdir()
        os.symlink("dotfiles/apm", home / "apmlink")
        return home / "apmlink"

def describe(p):
    t = os.path.realpath(p); st = os.stat(t)
    import pwd
    return f"{p} -> {os.readlink(p)} (real {t}; owner {pwd.getpwuid(st.st_uid).pw_name}, mode {oct(st.st_mode & 0o777)})"

for variant in ("A-cell", "B-dotfiles-dot-apm", "C-dotfiles-abs", "D-other-name"):
    for lab in ("v100", "bb21d378", "a0e6b95f"):
        with World("ahl") as w:
            home = w.root / "home"
            pg = w.root / "pkgg"; w.write("apm.yml", "name: pg\nversion: 1.0.0\n", pg)
            w.write(".apm/instructions/pg.instructions.md", "---\ndescription: pg\napplyTo: '**'\n---\npg rules.\n", pg)
            link = layout(w, variant)
            w.env["APM_HOME"] = str(link)
            subprocess.run(["chown", "-hR", "vscode:vscode", str(w.root)])
            r = w.run(bin_for(lab), "install", "-g", str(pg), cwd=home)
            out = r.out.replace(str(w.root), "<W>")
            print(f"===== {variant} | {lab} | rc={r.rc}")
            print("  APM_HOME=" + describe(link).replace(str(w.root), "<W>") + f"; HOME=<W>/home; link inside HOME={str(link).startswith(str(home))}")
            print("  manifest written at target:", (Path(os.path.realpath(link)) / "apm.yml").exists())
            print("  output:\n    " + "\n    ".join(out.strip().splitlines()[-12:]))
