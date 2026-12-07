#!/usr/bin/env bash
# PreToolUse(Bash): block a test run whose POCIAG_TEST_DATABASE_URL names a stack database.
# The Go and Python SQL suites recreate the public schema of that database, so `pociag`
# (curated tables, including the delay history the model trains on) or `airflow` would be
# wiped. CI uses `pociag_test`. POCIAG_RESEARCH_DATABASE_URL (read-only) is not affected.
set -uo pipefail

cmd=$(jq -r '.tool_input.command // empty')
[ -n "$cmd" ] || exit 0

re_dq='POCIAG_TEST_DATABASE_URL="([^"]*)"'
re_sq="POCIAG_TEST_DATABASE_URL='([^']*)'"
re_bare='POCIAG_TEST_DATABASE_URL=([^[:space:];&|]+)'
re_tests='(make[[:space:]].*test|go[[:space:]]+test|pytest)'
re_kv='dbname=([^[:space:]]+)'

url=""
if [[ $cmd =~ $re_dq || $cmd =~ $re_sq || $cmd =~ $re_bare ]]; then
  url=${BASH_REMATCH[1]}
elif [[ -n ${POCIAG_TEST_DATABASE_URL:-} && $cmd =~ $re_tests ]]; then
  url=$POCIAG_TEST_DATABASE_URL # exported in the session: matters only when tests run
fi
[ -n "$url" ] || exit 0

if [[ $url =~ $re_kv ]]; then # key=value DSN
  db=${BASH_REMATCH[1]}
else # URL: postgres://user:pass@host:port/db?params; libpq defaults the db to the user
  rest=${url#*://}
  rest=${rest%%\?*}
  db=""
  [[ $rest == */* ]] && db=${rest#*/}
  if [[ -z $db && $rest == *@* ]]; then
    user=${rest%%@*}
    db=${user%%:*}
  fi
fi

case "$db" in
  pociag | airflow)
    echo "Blocked: POCIAG_TEST_DATABASE_URL points at the '$db' database, and the SQL tests recreate its public schema. Use a disposable database such as pociag_test (see the verify skill)." >&2
    exit 2 ;;
esac
exit 0
