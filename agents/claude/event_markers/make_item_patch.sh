#!/bin/sh
# usage (repo root): agents/claude/event_markers/make_item_patch.sh 75 ribbon_fix [outdir]
set -e
out="${3:-.}/stream_$1_$2.patch"
git add -N . && git diff > "$out"
git apply --check -R "$out" && git diff --stat | tail -12 && echo "$out"
