# rt-matrix (do not merge)

Acceptance cells for #5552 (unpinned refs under GitHub API throttling), #5544 (read-only local
packages) and #5541 (hook entries
after a package stops shipping hooks). They run the real CLI against loopback fixtures only:
REST responses are faulted in-process, git remotes are rewritten to a local server, and
https remotes are blocked. No external network and no real credentials.

`targets.txt` lists the commits to test. A push to this branch runs `.github/workflows/rt-matrix.yml`
once per target and posts PASS/FAIL per cell in the job summary.

Hook-cluster cells (test_rt_hk*.py, branch ql-rt-hk): hook config special files, script paths outside the
package, user-owned links at user scope, entries APM cannot attribute, scope of cleanup at a HOME-rooted project.
