#!/usr/bin/env bash
# PostToolUse(Write|Edit), async + asyncRewake: eslint on an edited frontend .ts/.tsx file.
# Slow on the /mnt/c checkout (~50 s), hence async; exit 2 wakes Claude with the findings
# on stderr.
set -uo pipefail

f=$(jq -r '.tool_input.file_path // .tool_response.filePath // empty')
[ -n "$f" ] || exit 0
case "$f" in /*) abs=$f ;; *) abs=$PWD/$f ;; esac
[ -f "$abs" ] || exit 0
root=$(git -C "$(dirname "$abs")" rev-parse --show-toplevel 2>/dev/null) || exit 0

case "${abs#"$root"/}" in
  services/frontend/*.ts | services/frontend/*.tsx)
    cd "$root/services/frontend" && node_modules/.bin/eslint "$abs" >&2 || exit 2 ;;
esac
exit 0
