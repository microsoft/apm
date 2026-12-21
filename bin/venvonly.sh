#!/bin/bash
# venvonly <label> <sha>: as ver, a non-editable venv of <sha>'s package only (no dev sync); prints dir
set -e
S=/tmp/cloudF-repo.3jHNVs/src; d=$(vernew $1)
mkdir $d/t; git -C $S archive $2 | tar -x -C $d/t
cd $d && uv venv -q venv && uv pip install -q --python venv/bin/python ./t
echo "$1=$d" >> /home/ver/cloudF/builds.txt; echo "$2" > $d/sha; echo $d
