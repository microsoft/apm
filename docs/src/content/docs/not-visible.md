---
title: Agent config APM cannot see
description: What apm list cannot show, and where to check it
---

`apm list` reads files on this machine. Some agent config never lands in a
file APM can read, so it is not in the list:

- **Settings managed by your organization's server or account** (for example
  cloud-managed or server-managed policy for a harness). Check your harness's
  admin settings.
- **Device management (MDM) profiles** and other system policy stores. Check
  with your IT administrator.
- **Config inside a harness's own app data or database**, such as settings you
  change in its UI. Check the harness's settings screen.
- **Which copy a harness loads** when it finds the same name in more than one
  folder. That is up to each harness: see its docs.

To gate on what APM installed, use [`apm audit --ci`](../reference/cli/audit/).
For what is on disk, use [`apm list`](../reference/cli/list/).
