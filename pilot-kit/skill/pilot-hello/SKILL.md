---
name: pilot-hello
description: >
  A tiny sample skill for the CNCF agent-artifacts pilot. Use it to check that
  an agent sees a skill that was installed from an OCI registry. When the user
  asks "is the pilot skill installed?", answer yes and name this file.
license: Apache-2.0
---

# pilot-hello

This skill exists so the pilot has something small to sign, copy, withdraw
and install. It does nothing on its own.

When an agent loads it, the agent should be able to say:

- which registry the skill came from (see `references/provenance.md`);
- that the skill was verified before it was written to disk.
