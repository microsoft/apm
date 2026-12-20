#!/usr/bin/env bash
# S133: resync the non-CONF harness into the scratch repo and push ver/harness-cloud-a. CONF list is fixed below.
set -euo pipefail
V=/opt/vercells; R=$(cat $V/results/.s133_dir)/repo
CONF="d7326.py cells.py fakegh.py d9_7259.py d9_7259_refusal_probe.py d9_7259_upgrade.py d9_7259_wording.py f1f2.py twins303.py d9_7276.py d9_7279.py d9_7279b.py twobundle.py claude_reloc_repro.py pack_probe.py"
CONFTOP="run_cells.sh run_final.sh"
for f in $V/bin/*; do b=$(basename $f); case " $CONF " in *" $b "*) continue;; esac; sudo -u vscode cp $f $R/vercells/bin/; done
for f in $V/run_*.sh $V/s133_push.sh $V/PLAN.md; do b=$(basename $f); case " $CONFTOP " in *" $b "*) continue;; esac; sudo -u vscode cp $f $R/vercells/; done
{ echo "# CONF-withheld files (S133 CONF screen). Kept local only on Cloud A; sha256 for later verification."
  for b in $CONF; do echo "$(sha256sum $V/bin/$b | cut -d' ' -f1)  bin/$b"; done
  for b in $CONFTOP; do echo "$(sha256sum $V/$b | cut -d' ' -f1)  $b"; done; } | sudo -u vscode tee $R/vercells/CONF_WITHHELD.sha256 >/dev/null
cd $R
if grep -rnIE "ghp_[A-Za-z0-9]{20,}|github_pat_|GITHUB_APM_PAT|GH_TOKEN|canary|BEGIN (RSA|EC|OPENSSH|PRIVATE)|Authorization:|x-access-token" vercells | grep -v CONF_WITHHELD; then echo "REFUSED: secret-like hit"; exit 1; fi
sudo -u vscode git add -A
sudo -u vscode git diff --cached --quiet && { echo "no change"; git -c safe.directory=$R rev-parse HEAD; exit 0; }
sudo -u vscode git -c user.name=ver-cloud-a -c user.email=ver-cloud-a@local commit -q -m "${1:-ver: harness update}"
git -c safe.directory=$R -c credential.helper= -c credential.helper='!gh auth git-credential' push -q https://github.com/microsoft/apm.git ver/harness-cloud-a:refs/heads/ver/harness-cloud-a
git -c safe.directory=$R rev-parse HEAD
