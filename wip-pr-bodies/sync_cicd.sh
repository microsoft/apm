#!/usr/bin/env bash
# Make the self-deployed cicd instruction source equal its deployed copy and relock its hash.
set -euo pipefail
F=.github/instructions/cicd.instructions.md
OLD=$(grep -E "^  $F: sha256:" apm.lock.yaml | sed 's/.*sha256://')
cp "$F" .apm/instructions/cicd.instructions.md
NEW=$(sha256sum "$F" | cut -d' ' -f1)
if [ "$OLD" != "$NEW" ]; then sed -i "s/$OLD/$NEW/g" apm.lock.yaml; fi
git add "$F" .apm/instructions/cicd.instructions.md apm.lock.yaml
if git diff --cached --quiet; then echo "nothing to sync"; exit 0; fi
git commit -q -F - <<MSG
chore(lock): sync the cicd instruction source with its deployed copy

The real-harness notes were added to the deployed
.github/instructions/cicd.instructions.md only; the .apm source and
the locked hash now match it, so apm audit reports no drift.

Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>
Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com>
MSG
git log --oneline -1
