#!/bin/bash
# mutrun <A|B>: mutate C worktree local_bundle.py, reinstall, run union trio, restore, verify clean
set -e
d=/home/ver/cloudF/cloudF-j41C.Fz7msG; f=src/apm_cli/commands/uninstall/local_bundle.py; M=$1
cd $d/t; python3 /tmp/cloudF-mut.py $f $M; git --no-pager diff --stat | tail -1; git --no-pager diff > /home/ver/cloudF/logs/7372c-311b21b1/mut$M.diff
cd $d && uv pip install -q --python venv/bin/python --reinstall-package apm-cli ./t
W=$(vernew btm$M)
VRUN_UMASK=022 VRUN_BASETEMP=$W/b vrun $d "tests/integration/test_user_scope_linked_root_uninstall_lifecycle.py tests/integration/test_user_scope_unresolved_link_uninstall_lifecycle.py tests/integration/test_user_scope_linked_hook_config_uninstall_lifecycle.py tests/integration/test_relocated_hook_roots_lifecycle.py" 2 > /home/ver/cloudF/logs/7372c-311b21b1/mut$M.vrun || true
verrm $W | tail -1
cd $d/t && git checkout -- $f && echo "status: [$(git status --short)]"
cd $d && uv pip install -q --python venv/bin/python --reinstall-package apm-cli ./t && echo reinstalled-clean
