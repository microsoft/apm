# source env.sh <worldroot>
W=$1; mkdir -p $W/{home/.apm,home/.config,cache,tmp,xdg-data,xdg-cache,proj}
printf '[protocol "file"]\n\tallow = always\n[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n' > $W/gitconfig
export HOME=$W/home XDG_CONFIG_HOME=$W/home/.config XDG_DATA_HOME=$W/xdg-data XDG_CACHE_HOME=$W/xdg-cache APM_HOME=$W/home/.apm APM_CACHE_DIR=$W/cache APM_TEMP_DIR=$W/tmp TMPDIR=$W/tmp GIT_CONFIG_GLOBAL=$W/gitconfig GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 GH_TELEMETRY=0 DO_NOT_TRACK=1 APM_NO_UPDATE_CHECK=1
unset GITHUB_TOKEN GH_TOKEN GITHUB_APM_PAT ADO_APM_PAT
V100=/opt/ver/v100/apm-linux-x86_64/apm; MAIN=/opt/ver/venv-edcf0b0b/bin/apm; RC4=/opt/ver/venv-d08e9223/bin/apm
