#!/usr/bin/env bash
# Start PostgreSQL on the loopback interface, with a database: database.sh USER DATABASE
#
# The password of USER is read from the standard input.
set -euo pipefail

user=$1 database=$2
read -r password

root=$HOME/demo-postgresql
bin=$(echo /usr/lib/postgresql/*/bin)
# pg_hba.conf then asks for the password, also of whoever is on this host.
"$bin/initdb" --pgdata="$root" --username="$user" --auth=scram-sha-256 \
    --pwfile=<(echo "$password") >/dev/null

# In files: systemd deletes the shared memory of a user who logs out.
options="-c listen_addresses=127.0.0.1 -c unix_socket_directories= \
-c dynamic_shared_memory_type=mmap"
"$bin/pg_ctl" --pgdata="$root" --wait --log="$root.log" --options="$options" start \
    >/dev/null || {
    cat "$root.log" >&2
    exit 1
}

export PGPASSWORD=$password PGHOST=127.0.0.1 PGUSER=$user
createdb "$database"
psql --no-psqlrc --quiet --set=ON_ERROR_STOP=1 "$database" <<'SQL'
create table notes (id serial primary key, body text not null);
insert into notes (body) values ('Buy a second drive'), ('Test a restore');
SQL
