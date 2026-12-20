#!/bin/bash
# normalize a chaos output for diffing
sed -E 's/in [0-9.]+s/in Xs/g; s/(after|in) [0-9.]+s\./\1 Xs./g; s#/tmp/h1c-chaos2?-[A-Za-z0-9]+#T#g' "$1"
