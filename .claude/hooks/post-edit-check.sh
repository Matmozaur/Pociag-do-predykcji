#!/usr/bin/env bash
# PostToolUse(Write|Edit): fast checks on the file Claude just changed.
# Only exit 2 puts stderr in front of Claude; any other non-zero exit just shows the user a
# notice. So every failure here is reported on stderr with exit 2.
set -uo pipefail

f=$(jq -r '.tool_input.file_path // .tool_response.filePath // empty')
[ -n "$f" ] || exit 0
case "$f" in /*) abs=$f ;; *) abs=$PWD/$f ;; esac
[ -f "$abs" ] || exit 0
root=$(git -C "$(dirname "$abs")" rev-parse --show-toplevel 2>/dev/null) || exit 0
rel=${abs#"$root"/}

report() { printf '%s failed for %s:\n%s\n' "$1" "$rel" "$2" >&2; exit 2; }

case "$rel" in
  services/go/*.go)
    out=$(gofmt -w "$abs" 2>&1 && cd "$(dirname "$abs")" && go vet . 2>&1) || report "gofmt / go vet" "$out" ;;
  airflow/*.py)
    out=$(cd "$root/airflow" && uv run -q --extra dev ruff check "$abs" 2>&1) || report "ruff (airflow)" "$out" ;;
  services/python/predictor/*.py)
    out=$(cd "$root/services/python/predictor" && uv run -q --extra dev ruff check "$abs" 2>&1) ||
      report "ruff (predictor)" "$out" ;;
  CLAUDE.md | */CLAUDE.md | .github/instructions/*.instructions.md)
    out=$(bash "$root/.claude/hooks/check-instruction-mirrors.sh" "$rel" 2>&1) || report "mirror check" "$out" ;;
esac
exit 0
