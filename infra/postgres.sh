#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
state="$root/.demo-state"
data="$state/postgres"
socket="$state/socket"

case "${1:-}" in
  start)
    umask 077
    mkdir -p -m 700 -- "$state" "$socket"
    chmod 700 -- "$state" "$socket"
    if [[ ! -f "$data/PG_VERSION" ]]; then
      initdb -D "$data" --auth-local=peer --auth-host=reject --encoding=UTF8 --no-locale
      socket_setting=${socket//\\/\\\\}
      socket_setting=${socket_setting//\'/\'\'}
      {
        printf "\nlisten_addresses = ''\n"
        printf "port = 55432\n"
        printf "unix_socket_directories = '%s'\n" "$socket_setting"
      } >> "$data/postgresql.conf"
    fi
    if pg_ctl -D "$data" status >/dev/null; then
      echo "PostgreSQL FloodWatch уже запущен"
    else
      pg_ctl -D "$data" -l "$state/postgres.log" -w start
    fi
    ;;
  status)
    pg_ctl -D "$data" status
    ;;
  stop)
    if [[ -f "$data/PG_VERSION" ]] && pg_ctl -D "$data" status >/dev/null; then
      pg_ctl -D "$data" -m fast -w stop
    else
      echo "PostgreSQL FloodWatch остановлен"
    fi
    ;;
  *)
    echo "Запуск: $0 {start|status|stop}" >&2
    exit 2
    ;;
esac
