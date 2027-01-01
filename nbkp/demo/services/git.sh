#!/usr/bin/env bash
# Serve new git repositories on the loopback interface: git.sh NAME...
set -euo pipefail

root=$HOME/demo-git
mkdir -p "$root"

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
    git clone --quiet --bare "$work" "$root/$name.git"
    rm -rf "$work"
done

log=$root/daemon.log
nohup git daemon --verbose --reuseaddr --export-all --listen=127.0.0.1 --base-path="$root" \
    "$root" >"$log" 2>&1 </dev/null &
for _ in $(seq 100); do
    git ls-remote "git://127.0.0.1/$1.git" >/dev/null 2>&1 && exit 0
    sleep 0.1
done
cat "$log" >&2
echo "git daemon does not answer" >&2
exit 1
