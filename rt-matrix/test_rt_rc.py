"""R129 (regent): the git redirect pin holds regardless of user git config.

One hostile source per row turns git redirects back on (generic + URL-scoped http.<url>.followRedirects=true).
The dependency's listing answers a cross-host 3xx. Neutral public oracle: no request at the other host,
exit non-zero naming that host, no lock row. Control: the same cell without hostile config.
"""

from __future__ import annotations

import json

import pytest
from rt5552_harness import ENV_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, GIT_HOSTS, INSTALL

HOSTS = {
    "github": ("rt-org/rules", "rt-org/rules/instructions/x.instructions.md", {"APM_GITHUB_AUTH_FIRST": "1"}, {}),
    "gitlab": ("grp/rules", "gitlab.com/grp/rules/instructions/x.instructions.md", {"GITLAB_APM_PAT": ENV_TOKEN},
               {"gitlab_hosts": ("gitlab.com",)}),
}
SOURCES = ["control", "url_scoped", "include_if", "include_plain", "env_count", "global", "system", "generic_only"]


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("host_key", list(HOSTS))
def test_RC_redirect_pin_survives_git_config(tmp_path, host_key, source):
    repo, dep, env, extra = HOSTS[host_key]
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([dep])
    kw = dict(tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env,
              server_password=ENV_TOKEN, git_fault={repo: "301"}, **extra)
    if host_key == "gitlab":
        kw["gitlab_mode"] = "429"
    else:
        kw["default_mode"] = "429"  # push the resolver onto the git listing
    res = s.run(INSTALL, hostile_git=None if source == "control" else source, **kw)
    git_hits = [o for o in res.server if isinstance(o, tuple) and str(o[1][1]).startswith("/301/")]
    other_host = [o for o in res.server if not isinstance(o, tuple)]
    rows = [r for r in res.rows() if r.get("repo_url")]
    named = any("[x]" in ln and "localhost" in ln for ln in res.out.splitlines())
    print("EVIDENCE " + json.dumps({"cell": f"RC-{host_key}-{source}", "exit": res.rc, "redirects_served": len(git_hits),
                                    "requests_at_other_host": len(other_host), "other_host_named": named,
                                    "lock_rows": len(rows)}))
    assert not res.leaked(), "token printed"
    if not git_hits:
        pytest.skip("LIMITATION: no git request reached the redirecting origin")
    assert not other_host, f"redirect followed to the other host ({len(other_host)} requests) with {source} config"
    assert res.rc != 0, f"exit {res.rc} after a cross-host 3xx"
    assert not rows, "lock row written after a cross-host 3xx"
    assert named, "no [x] line naming the other host\n" + res.out[-600:]
