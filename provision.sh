#!/bin/bash
# provision.sh : rebuild the non-git parts of /opt/ver on a fresh seat (run as root; apm runs as user vscode).
# Clone ver/harness-cloud-e into /opt/ver first. CONF fragments (conf/*.py) are NOT in git: get them from VER.
set -e
cd /opt/ver; chown -R vscode:vscode /opt/ver; chmod 755 /opt/ver
[ -x v100/apm-linux-x86_64/apm ] || { gh release download v1.0.0 -R microsoft/apm -p 'apm-linux-x86_64.tar.gz*' --clobber \
  && sha256sum -c apm-linux-x86_64.tar.gz.sha256 && mkdir -p v100 && tar -xzf apm-linux-x86_64.tar.gz -C v100; }
[ -x v042/apm-linux-x86_64/apm ] || { mkdir -p v042 && gh release download v0.42.0 -R microsoft/apm -p 'apm-linux-x86_64.tar.gz*' -D v042 --clobber \
  && (cd v042 && sha256sum -c apm-linux-x86_64.tar.gz.sha256 && tar xzf apm-linux-x86_64.tar.gz); }
mkdir -p evidence/7235; chown -R vscode:vscode /opt/ver
[ -x hv/bin/python ] || (cd /tmp; su vscode -c 'UV_NO_CONFIG=1 uv venv -q --python 3.12 /opt/ver/hv && VIRTUAL_ENV=/opt/ver/hv UV_NO_CONFIG=1 uv pip install -q pyyaml')
/opt/ver/prep.sh bb21d3785ac4e0938401fe2765a40b63b303c308   # main control CTRL_MAIN (cells.py)
for p in /opt/ver/*.py /opt/ver/cells/*.py; do python3 -c "import ast,sys;ast.parse(open(sys.argv[1]).read())" "$p"; done; echo provisioned
