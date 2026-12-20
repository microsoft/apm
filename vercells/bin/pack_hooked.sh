#!/usr/bin/env bash
# Usage: pack_hooked.sh <apm-binary> <dest-dir> [nomcp]  -> prints the bundle path (B2's "hooked" shape;
#   nomcp = hooks + scripts + skills only, for the D9-7267 leg; mcp-plain / mcp-env: MCP variants)
set -euo pipefail
APM=$1; B=$2; V=${3:-}; S=$B/src-hooked; mkdir -p $S/.apm/skills/s $S/.apm/skills/t $S/.apm/hooks $S/scripts $B/ph
printf -- '---\nname: s\ndescription: hooked marker\n---\nReply hooked.\n' > $S/.apm/skills/s/SKILL.md
printf -- '---\nname: t\ndescription: hooked second\n---\nSecond.\n' > $S/.apm/skills/t/SKILL.md
printf '#!/bin/sh\necho hi\n' > $S/scripts/start.sh; chmod 755 $S/scripts/start.sh
printf '// server\n' > $S/.apm/skills/s/server.js
printf '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}]}]}}' > $S/.apm/hooks/start.json
cat > $S/apm.yml <<'Y'
name: nb-hooked
version: 1.0.0
license: MIT
description: d
targets: [claude]
dependencies:
  apm: []
  mcp:
    - {"name": "nb-hooked-mcp", "registry": false, "transport": "stdio", "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/skills/s/server.js"]}
Y
[ "$V" = nomcp ] && sed -i '/^  mcp:/,$d' $S/apm.yml
# nomcp-other: the same hooks-only bundle under a second name (nb-other), for two-bundle cells
[ "$V" = nomcp-other ] && sed -i '/^  mcp:/,$d; s/^name: nb-hooked$/name: nb-other/' $S/apm.yml
# mcp-plain: a stdio server with no ${VAR} placeholder; mcp-env: a ${MY_TOKEN} placeholder in args (pack strips env values by design)
[ "$V" = mcp-plain ] && sed -i 's#"args": \["${CLAUDE_PLUGIN_ROOT}/skills/s/server.js"\]#"args": ["--stdio"]#' $S/apm.yml
[ "$V" = mcp-env ] && sed -i 's#"args": \["${CLAUDE_PLUGIN_ROOT}/skills/s/server.js"\]#"args": ["--token", "${MY_TOKEN}"]#' $S/apm.yml
(cd $S && env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=$B/ph $APM install --no-policy >$B/pack.log 2>&1 && env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=$B/ph $APM pack --format claude-plugin -o $S/dist >>$B/pack.log 2>&1)
ls -d $S/dist/*
