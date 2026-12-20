# VER Cloud seat A black-box harness (1.0.1 verification)

Black-box cells that drive a built `apm` binary in hermetic mktemp worlds (non-root, isolated HOME,
network blocked through a closed-port proxy). Deletions go through bin/saferm.py / bin/safe_rm.sh
(owner-marker rule r0.3.6). Not product code; not shipped.

- bin/build_candidate.sh <sha>: non-editable venv per SHA under /opt/vercells/art/<sha>/venv
- run_reloc.sh <sha> [ctl]: relocatable user-root legs (D9-7267, D9-7229, PLUGIN-7272, PARITY, CONTROLS)
- run_ugone.sh <sha> ...: U-GONE (second uninstall says "not installed")
- bin/mcp_parity.py (OUTCOME_ONLY=1): dry-run listing == real writes; bin/wouldfail.py; bin/i7_gate.py
- bin/b4gate.py: project local-bundle MCP write to cursor/gemini/pi with no target dir

Files that reproduce open security finds are withheld; see CONF_WITHHELD.sha256.
