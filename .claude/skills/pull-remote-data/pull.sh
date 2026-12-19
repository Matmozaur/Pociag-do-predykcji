#!/usr/bin/env bash
# Copies the curated tables of a remote PostgreSQL into the local database and merges them with the
# local rows (merge.sql). The source connection is read-only; the target must be on this machine.
# Usage: pull.sh [--dry-run] [prod | <source postgres:// URL>]      (default: prod)
# Env:   TARGET_DATABASE_URL  default: the local stack (127.0.0.1:5434, password from infra/.env)
#        EC2_INSTANCE_ID      prod host; default: the GitHub "production" environment variable
#        PULL_TUNNEL_PORT     local end of the SSM tunnel to production (default 15434)
# Never prints a password or a URL that contains one.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
root=$(git -C "$here" rev-parse --show-toplevel)
region=eu-central-1

die() { echo "pull-remote-data: $*" >&2; exit 1; }
# Hides the password of a postgres:// URL.
redact() { sed -E 's#^(postgres(ql)?://[^:@/]*):[^@/]*@#\1:***@#' <<<"$1"; }
query() { psql "$1" -XAtq -v ON_ERROR_STOP=1 -c "$2"; }

dry_run=false
if [ "${1:-}" = --dry-run ]; then
  dry_run=true
  shift
fi
source=${1:-prod}
[ $# -le 1 ] || die "usage: pull.sh [--dry-run] [prod | <source postgres:// URL>]"

# A closed port on WSL can time out instead of refusing, so never wait on a connection for long.
export PGCONNECT_TIMEOUT=${PGCONNECT_TIMEOUT:-10}

for tool in psql pg_isready timeout; do
  command -v "$tool" > /dev/null || die "$tool is missing (sudo apt install postgresql-client)"
done

if [ -z "${TARGET_DATABASE_URL:-}" ]; then
  password=$(sed -n 's/^POSTGRES_PASSWORD=//p' "$root/infra/.env" 2> /dev/null | tr -d '\r"')
  [ -n "$password" ] || die "no POSTGRES_PASSWORD in infra/.env; set TARGET_DATABASE_URL"
  TARGET_DATABASE_URL="postgres://pociag:$password@127.0.0.1:5434/pociag?sslmode=disable"
fi
case "$TARGET_DATABASE_URL" in
  postgres://* | postgresql://*) ;;
  *) die "TARGET_DATABASE_URL must be a postgres:// URL" ;;
esac
target_host=$(sed -E 's#^postgres(ql)?://([^@/]*@)?(\[[^]]*\]|[^:/?]*).*#\3#' <<<"$TARGET_DATABASE_URL")
case "$target_host" in
  localhost | 127.0.0.1 | '[::1]' | '') ;;
  *) die "the target must be a database on this machine, not $target_host" ;;
esac

tunnel=
cleanup() { if [ -n "$tunnel" ]; then kill -- "-$tunnel" 2> /dev/null || true; fi; }
trap cleanup EXIT
trap 'exit 130' INT TERM

if [ "$source" = prod ]; then
  for tool in aws session-manager-plugin; do
    command -v "$tool" > /dev/null || die "$tool is missing (AWS CLI v2 and the Session Manager plugin)"
  done
  instance=${EC2_INSTANCE_ID:-$(cd "$root" && gh variable get EC2_INSTANCE_ID --env production 2> /dev/null || true)}
  [ -n "$instance" ] || die "set EC2_INSTANCE_ID (the GitHub variable could not be read)"
  port=${PULL_TUNNEL_PORT:-15434}
  if timeout 2 bash -c "exec 3<> /dev/tcp/127.0.0.1/$port" 2> /dev/null; then
    die "port $port is already in use; set PULL_TUNNEL_PORT"
  fi
  password=$(aws ssm get-parameter --region "$region" --name /pociag/prod/POSTGRES_PASSWORD \
    --with-decryption --query Parameter.Value --output text) \
    || die "could not read /pociag/prod/POSTGRES_PASSWORD from SSM (is the AWS session logged in?)"
  echo "Opening an SSM tunnel to $instance (production PostgreSQL on its port 5434)..."
  # Own process group, so cleanup also stops the session-manager-plugin child.
  setsid aws ssm start-session --region "$region" --target "$instance" \
    --document-name AWS-StartPortForwardingSession \
    --parameters "portNumber=[\"5434\"],localPortNumber=[\"$port\"]" < /dev/null > /dev/null &
  tunnel=$!
  for _ in $(seq 1 30); do
    pg_isready -q -t 2 -h 127.0.0.1 -p "$port" && break
    kill -0 "$tunnel" 2> /dev/null || die "the SSM session ended before the tunnel opened"
    sleep 1
  done
  pg_isready -q -t 2 -h 127.0.0.1 -p "$port" || die "the SSM tunnel did not open on port $port"
  SRC_URL="postgres://pociag:$password@127.0.0.1:$port/pociag?sslmode=disable"
  label="production"
else
  case "$source" in
    postgres://* | postgresql://*) ;;
    *) die "the source must be 'prod' or a postgres:// URL" ;;
  esac
  SRC_URL=$source
  label=$(redact "$source")
fi
unset password

# Every session on the source is read-only, so nothing here can write to it.
case "$SRC_URL" in
  *\?*) SRC_URL="$SRC_URL&options=-c%20default_transaction_read_only%3Don" ;;
  *) SRC_URL="$SRC_URL?options=-c%20default_transaction_read_only%3Don" ;;
esac
export SRC_URL

system_id='SELECT system_identifier FROM pg_control_system()'
src_id=$(query "$SRC_URL" "$system_id")
dst_id=$(query "$TARGET_DATABASE_URL" "$system_id")
[ "$src_id" != "$dst_id" ] || die "the source and the target are the same PostgreSQL server"

version='SELECT version || CASE WHEN dirty THEN $$ (dirty)$$ ELSE $$$$ END FROM schema_migrations'
src_version=$(query "$SRC_URL" "$version")
dst_version=$(query "$TARGET_DATABASE_URL" "$version")
[ "$src_version" = "$dst_version" ] || die "schema versions differ: source $src_version, local \
$dst_version. If the local one is behind, run make db-migrate-up; production migrates on deploy."
case "$src_version" in
  *dirty*) die "migration $src_version is dirty; fix it before pulling" ;;
esac

mode=
if $dry_run; then mode=' (dry run)'; fi
echo "Pulling $label (schema version $src_version) into $(redact "$TARGET_DATABASE_URL")$mode"
psql "$TARGET_DATABASE_URL" -Xq -v ON_ERROR_STOP=1 -v dry_run="$dry_run" -f "$here/merge.sql"
