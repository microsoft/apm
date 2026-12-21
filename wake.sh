#!/bin/bash
# wake.sh : S141 post-gap check before acting (non-root). Harness synced? builds present? nothing stray running? disk?
cd /opt/ver || exit 2
G="git -c safe.directory=/opt/ver"
echo "user: $(id -un)"; echo "harness local $($G rev-parse --short HEAD) remote $(git ls-remote https://github.com/microsoft/apm.git refs/heads/ver/harness-cloud-e | cut -c1-7) dirty: $($G status --short | wc -l)"
echo "builds: $(ls -d venv-* 2>/dev/null | tr "\n" " ")"
echo "running drivers: $(pgrep -fa "final.sh|regate7186|parity7186|run_cells|one.py" | grep -v pgrep | wc -l)"
echo "worlds left in /tmp: $(ls -d /tmp/ver-* 2>/dev/null | wc -l)"
echo "mirror /opt/ver/repo shallow: $(git -C /opt/ver/repo rev-parse --is-shallow-repository)"
df -h / | tail -1
