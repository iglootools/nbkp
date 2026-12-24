#!/bin/sh
# Asks whether a database server lets nbkp in. When it does not, says why on standard
# output, and exits 3 if nobody answered or 1 if the server refused.
#
# Usage: check.sh TYPE HOST PORT USER DATABASE PASSWORD_VARIABLE
#
# With a PASSWORD_VARIABLE, standard input holds the password to put in it.
set -u

type=$1 host=$2 port=$3 user=$4 database=$5 variable=$6
export LC_ALL=C

if [ -n "$variable" ]; then
  IFS= read -r password
  export "$variable=$password"
fi

if [ "$type" = postgresql ]; then
  [ -z "$host" ] || export PGHOST="$host"
  [ -z "$port" ] || export PGPORT="$port"
  [ -z "$user" ] || export PGUSER="$user"
  export PGCONNECT_TIMEOUT=10 PGDATABASE="$database"
  if ! server=$(psql -XAtw -c "show server_version_num" 2>&1 </dev/null); then
    echo "$server"
    pg_isready >/dev/null 2>&1 || exit 3
    exit 1
  fi
  server=$((server / 10000))
  tool=$(pg_dump --version | sed 's/^[^0-9]*//; s/[^0-9].*//')
  if [ "$tool" -lt "$server" ]; then
    echo "pg_dump has version $tool, too old for a server of version $server"
    exit 1
  fi
  exit 0
fi

# Both name their client after themselves.
message=$("$type" ${host:+"--host=$host"} ${port:+"--port=$port"} ${user:+"--user=$user"} \
  --connect-timeout=10 -e "select 1" 2>&1 >/dev/null </dev/null) && exit 0
printf '%s\n' "$message" | grep -v "^WARNING"
case $message in
# What the client says when it finds no server, or loses it.
*"ERROR 2002 "* | *"ERROR 2003 "* | *"ERROR 2005 "* | *"ERROR 2006 "* | *"ERROR 2013 "*) exit 3 ;;
esac
exit 1
