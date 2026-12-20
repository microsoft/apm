#!/usr/bin/env bash
# Cloud A mirror of safe_rm.sh (r0.3.6). Usage: safe_rm.sh new [--dir] [--prefix P] | safe_rm.sh rm <path>
exec /usr/local/python/current/bin/python3 /opt/vercells/bin/saferm.py "$@"
