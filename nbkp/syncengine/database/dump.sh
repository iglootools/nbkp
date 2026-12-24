#!/bin/sh
# Dumps databases into a directory, each into a file of its own, with the tools of the
# database. Runs on the host of the volumes.
#
# Usage: dump.sh MODE TYPE DEST SOURCE HOST PORT USER ROLES [DATABASE]...
#
#   MODE      "run", or "preview" to say what a run would dump and change nothing
#   TYPE      "postgresql", "mysql", "mariadb" or "sqlite"
#   DEST      the directory the dumps go into
#   SOURCE    the directory that holds the SQLite files, else ""
#   HOST ...  how to reach the server; "" leaves it to the tool. The password is in the
#             variable the tool reads.
#   ROLES     "yes" to dump the roles of a PostgreSQL server too
#   DATABASE  every one the user may see when there is none; for SQLite, a path below
#             SOURCE
#
# A database that fails does not keep the others from being dumped. Exits 1 then.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.
set -u

mode=$1 type=$2 dest=$3 source=$4 host=$5 port=$6 user=$7 roles=$8
shift 8

newline='
'

# A dump holds all the data, whoever may read the database.
umask 077

# Each dump is written here, then renamed: a dump that fails leaves the last good one.
# What a killed run leaves is written over by the next, and no rsync sync copies it.
partial=.nbkp-partial

child=
stop() {
  [ -z "$child" ] || { kill -TERM "$child" 2>/dev/null; wait "$child"; }
  [ "$mode" = preview ] || rm -f "$partial"
  exit 143
}
trap stop TERM INT HUP

# Runs a command in the background and waits for it, so that a signal is handled at once
# and the command does not outlive this script.
run() {
  "$@" &
  child=$!
  wait "$child"
  code=$?
  child=
  return "$code"
}

list_databases() {
  case $type in
  postgresql)
    PGDATABASE=postgres psql -XAtw -v ON_ERROR_STOP=1 -c \
      "select datname from pg_database where datallowconn and not datistemplate order by 1"
    ;;
  *)
    run_client "show databases" |
      grep -vxE "information_schema|performance_schema|sys|mysql"
    ;;
  esac
}

# Runs a query with the client of MySQL or MariaDB.
run_client() {
  "$client" ${host:+"--host=$host"} ${port:+"--port=$port"} ${user:+"--user=$user"} \
    --connect-timeout=10 -N -B -e "$1"
}

dump() {
  case $type in
  postgresql)
    # Not as an argument, which could also hold the address of another server.
    export PGDATABASE="$1"
    run pg_dump -w --format=custom --file="$partial"
    ;;
  sqlite)
    # sqlite3 would create the file it does not find, and dump that.
    [ -f "$source/$1" ] || { echo "$source/$1 does not exist" >&2; return 1; }
    run sqlite3 -batch -bail -init /dev/null -cmd ".timeout 10000" \
      "$source/$1" ".backup $partial"
    ;;
  *)
    # The server's transaction identifiers would keep the dump from being restored there.
    gtid=--set-gtid-purged=OFF
    # Some distributions install the tool of MariaDB, which has no such option, as this.
    case $("$dumper" --version) in *MariaDB*) gtid= ;; esac
    run "$dumper" ${host:+"--host=$host"} ${port:+"--port=$port"} \
      ${user:+"--user=$user"} ${gtid:+"$gtid"} --single-transaction --quick \
      --routines --events --triggers --no-tablespaces --databases -- "$1" >"$partial"
    ;;
  esac
}

dump_roles() {
  run pg_dumpall -w --globals-only --file="$partial"
}

seen=$newline
failed=

# Runs a command that writes $partial, and gives the result its name.
# usage: save WHAT FILE COMMAND [ARGUMENT]...
save() {
  what=$1 file=$2
  shift 2
  # As some filesystems do not tell upper from lower case.
  key=$(printf %s "$file" | tr "[:upper:]" "[:lower:]")
  case $seen in
  *"$newline$key$newline"*)
    echo "$file is already the dump of another database: $what is left out" >&2
    failed="$failed$what$newline"
    return
    ;;
  esac
  seen="$seen$key$newline"
  if [ "$mode" = preview ]; then
    echo "would dump $what into $dest/$file"
    return
  fi
  echo "dumping $what"
  rm -f "$partial"
  if ! { "$@" && mkdir -p "$(dirname "./$file")" && mv -f "$partial" "./$file"; }; then
    rm -f "$partial"
    failed="$failed$what$newline"
  fi
}

[ -z "$host" ] || export PGHOST="$host"
[ -z "$port" ] || export PGPORT="$port"
[ -z "$user" ] || export PGUSER="$user"
export PGCONNECT_TIMEOUT=10
client=$type dumper=$type-dump suffix=.sql
case $type in
mysql) dumper=mysqldump ;;
postgresql) suffix=.dump ;;
sqlite) suffix= ;;
esac

if [ $# -eq 0 ]; then
  databases=$(list_databases) || databases=
  if [ -z "$databases" ]; then
    # Success would hide an account that lost its access.
    echo "No database to dump was found." >&2
    exit 1
  fi
else
  databases=$(printf '%s\n' "$@")
fi

[ "$mode" = preview ] || cd "$dest" || exit 1

[ "$roles" != yes ] || save "the roles" roles.sql dump_roles
while IFS= read -r database; do
  case $type:$database in
  sqlite:*) ;;
  *:.* | *:*/*)
    echo "a dump cannot be named after $database" >&2
    failed="$failed$database$newline"
    continue
    ;;
  esac
  save "$database" "$database$suffix" dump "$database"
done <<EOF
$databases
EOF

# --single-transaction gives a consistent dump of tables that have transactions.
case $mode:$type in
run:mysql | run:mariadb)
  found=$(run_client "select distinct table_schema from information_schema.tables where engine in ('MyISAM', 'Aria', 'MRG_MyISAM')")
  while IFS= read -r database; do
    case "$newline$databases$newline" in
    *"$newline$database$newline"*) echo "not consistent: $database" ;;
    esac
  done <<EOF
$found
EOF
  ;;
esac

# Last, since the end of the output is what a report shows.
if [ -n "$failed" ]; then
  printf 'Not dumped:\n%s' "$failed" >&2
  exit 1
fi
