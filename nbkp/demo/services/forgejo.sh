#!/usr/bin/env bash
# Serve new git repositories from Forgejo, and let the SSH key of this user read them:
#
#   forgejo.sh PORT SSH_PORT OWNER NAME...
#
# OWNER is a new administrator, whose password is read from the standard input. The
# server answers on every interface, for the container to publish PORT. It is left as it
# is when it runs already.
set -euo pipefail

port=$1 ssh_port=$2 owner=$3
shift 3
read -r password

url=http://127.0.0.1:$port
answers() {
    curl --fail --silent --output /dev/null "$url/api/v1/version"
}
answers && exit 0

root=$HOME/demo-forgejo
mkdir -p "$root"
cat >"$root/app.ini" <<CONFIG
[server]
HTTP_PORT = $port
START_SSH_SERVER = true
# Who signs in, as everywhere. By default, the user that runs the server.
BUILTIN_SSH_SERVER_USER = git
SSH_LISTEN_HOST = 127.0.0.1
SSH_LISTEN_PORT = $ssh_port
[database]
DB_TYPE = sqlite3
[security]
INSTALL_LOCK = true
[repository]
# A push creates the repository.
ENABLE_PUSH_CREATE_USER = true
DEFAULT_PUSH_CREATE_PRIVATE = false
[api]
# Fewer than nbkp asks for, so that a listing has several pages.
MAX_RESPONSE_ITEMS = 2
CONFIG

run() {
    forgejo --work-path "$root" --config "$root/app.ini" "$@"
}
log=$root.log
create_owner() {
    run migrate &&
        run admin user create --admin --username "$owner" --password "$password" \
            --email "$owner@example.com" --must-change-password=false
}
create_owner >"$log" 2>&1 || {
    cat "$log" >&2
    exit 1
}
nohup forgejo --work-path "$root" --config "$root/app.ini" web >>"$log" 2>&1 </dev/null &
for _ in $(seq 300); do
    answers && break
    sleep 0.1
done
answers || {
    cat "$log" >&2
    echo "Forgejo does not answer" >&2
    exit 1
}

commit() {
    git -C "$1" add --all
    git -C "$1" -c user.name=Demo -c user.email=demo@example.com commit --quiet -m "$2"
}
for name in "$@"; do
    work=$(mktemp -d)
    git init --quiet --initial-branch=main "$work"
    echo "# $name" >"$work/README.md"
    commit "$work" "Start $name"
    git -C "$work" tag v1
    echo "More about $name." >>"$work/README.md"
    commit "$work" "Describe $name"
    git -C "$work" push --quiet "http://$owner:$password@127.0.0.1:$port/$owner/$name.git" \
        main v1 2>"$work.log" || {
        cat "$work.log" >&2
        exit 1
    }
    rm -rf "$work" "$work.log"
done

key=$HOME/.ssh/id_ed25519
[ -e "$key" ] || ssh-keygen -q -t ed25519 -N "" -f "$key"
curl --fail --silent --show-error --output /dev/null --user "$owner:$password" \
    --json "{\"title\": \"storage host\", \"key\": \"$(cat "$key.pub")\"}" \
    "$url/api/v1/user/keys"
ssh-keyscan -p "$ssh_port" 127.0.0.1 2>/dev/null >>"$HOME/.ssh/known_hosts"
