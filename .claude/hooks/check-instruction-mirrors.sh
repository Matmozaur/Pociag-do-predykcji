#!/usr/bin/env bash
# Each .github/instructions/*.instructions.md is a copy of a CLAUDE.md, named in its
# "<!-- Mirror of <path> -->" line, behind Copilot front matter. Prints a diff and exits 1
# for every copy that has drifted. With a path argument (a CLAUDE.md or a mirror), checks
# only that pair.
set -uo pipefail

root=$(git rev-parse --show-toplevel) || exit 1
only=${1:-}
status=0

for m in "$root"/.github/instructions/*.instructions.md; do
  src=$(sed -n 's/^<!-- Mirror of \(.*\) -->$/\1/p' "$m" | head -n 1)
  [ -n "$src" ] || continue
  mrel=${m#"$root"/}
  if [ -n "$only" ] && [ "$only" != "$src" ] && [ "$only" != "$mrel" ]; then continue; fi

  # Body = everything after the front matter, minus the marker line and leading blank lines.
  body=$(awk 'n < 2 && /^---$/ { n++; next } n >= 2' "$m" | sed '/^<!-- Mirror of /d' | sed '/./,$!d')
  if ! d=$(diff -u --label "$src" --label "$mrel" "$root/$src" <(printf '%s\n' "$body")); then
    printf '%s no longer matches %s. Copy the change across, keeping its front matter:\n' "$mrel" "$src"
    printf '%s\n' "$d" | head -n 40
    status=1
  fi
done
exit "$status"
