#!/bin/sh
# Mirrors git repositories into a directory, each as a bare repository that holds every
# ref of the original. Runs on the host of the volumes.
#
# Usage: mirror.sh MODE DEST PREVIOUS CREDENTIAL_URL USERNAME "" [URL PATH]...
#        mirror.sh MODE DEST PREVIOUS CREDENTIAL_URL USERNAME SOURCE [EXCLUDE]...
#
#   MODE            "run", or "preview" to say what a run would do and change nothing
#   DEST            the directory the mirrors go into
#   PREVIOUS        where the previous mirrors are, for a DEST that starts empty, or ""
#   CREDENTIAL_URL  the only place that gets USERNAME and $NBKP_GIT_PASSWORD, or ""
#   SOURCE          mirror every repository below this directory
#   EXCLUDE         a directory to leave out, with all that is below: a pattern of its
#                   name or, with a slash other than at the end, of its path below SOURCE
#   URL PATH        a repository, and the path of its mirror below DEST
#
# A repository that fails does not keep the others from being mirrored. Exits 1 then.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.
set -u

mode=$1 dest=$2 previous=$3 credential_url=$4 username=$5 source=$6
shift 6

newline='
'

# Out of any repository, whose own settings would apply, and off the drives.
cd / || exit 1

# Never ask: nobody is there to answer.
export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true
ssh=${GIT_SSH_COMMAND:-$(git config core.sshCommand || echo ssh)}
export GIT_SSH_COMMAND="$ssh -oBatchMode=yes -oConnectTimeout=10 -oServerAliveInterval=15"
# Set when nbkp itself was started by a git hook, they name another repository.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY

# Runs git in the background and waits for it, so that a signal is handled at once and
# git does not outlive this script. Upkeep stays in the foreground for that reason too:
# a snapshot or an unmount may follow.
child=
stop() {
  [ -z "$child" ] || { kill -TERM "$child" 2>/dev/null; wait "$child"; }
  exit 143
}
trap stop TERM INT HUP

run_git() {
  if [ -n "$credential_url" ]; then
    # The empty helper leaves out the user's own. The password is read when git asks.
    # shellcheck disable=SC2016 # expanded by the shell that git starts
    set -- -c "credential.$credential_url.helper=" \
      -c "credential.$credential_url.username=$username" \
      -c "credential.$credential_url.helper=!f() { printf 'password=%s\n' \"\$NBKP_GIT_PASSWORD\"; }; f" \
      "$@"
  fi
  git -c gc.autoDetach=false -c maintenance.autoDetach=false \
    -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 "$@" &
  child=$!
  wait "$child"
  code=$?
  child=
  return "$code"
}

# Prints the repositories below a directory, as paths relative to it. A symlink, such as
# "latest", is followed when it is the directory itself.
repositories_below() {
  find "$1/." -type d -name '*.git' -prune -print
}

# Prints the repositories to mirror below SOURCE, in the same way. Its arguments are the
# EXCLUDE patterns. A directory they match is not entered, so it may be unreadable.
source_repositories() {
  # From inside, so that no part of SOURCE itself is read as a pattern.
  cd "$source" || return 1
  for pattern do
    shift
    pattern=${pattern%/}
    case $pattern in
    */*) set -- "$@" -o -path "./${pattern#/}" ;;
    *) set -- "$@" -o -name "$pattern" ;;
    esac
  done
  # A pattern such as ".*" is not about SOURCE, nor about what makes a repository one.
  # The "! -type d", never true here, is for the patterns to follow.
  find . -type d ! -name . ! -name .git \( ! -type d "$@" \) -prune \
    -o -type d -name '*.git' -prune -print
}

# Copies the previous mirrors, so that the new ones only fetch what changed. git
# hard-links their objects, whose files it never edits.
start_from_previous() {
  found=$(repositories_below "$previous") || return 1
  while IFS= read -r repository; do
    [ -n "$repository" ] || continue
    path=${repository#"$previous/./"}
    run_git clone --quiet --mirror --local "$repository" "$dest/$path" || return 1
    url=$(git -C "$repository" config remote.origin.url) || continue
    git -C "$dest/$path" remote set-url origin "$url" || return 1
  done <<EOF
$found
EOF
}

update() {
  git -C "$2" remote set-url origin "$1" || return 1
  run_git -C "$2" fetch --prune origin || return 1
  # Follow a change of default branch, which a fetch leaves alone.
  head=$(run_git -C "$2" ls-remote --symref origin HEAD |
    sed -n 's|^ref: \(refs/heads/[^[:space:]]*\)[[:space:]].*|\1|p')
  [ -z "$head" ] || git -C "$2" symbolic-ref HEAD "$head"
}

mirrored=
failed=
mirror() {
  mirrored="$mirrored$2$newline"
  known=no
  { [ -e "$dest/$2/HEAD" ] || { [ -n "$previous" ] && [ -e "$previous/$2/HEAD" ]; }; } &&
    known=yes
  if [ "$mode" = preview ]; then
    [ "$known" = yes ] && echo "would update $2" || echo "would clone $1 into $2"
  elif [ "$known" = yes ]; then
    echo "updating $2"
    update "$1" "$dest/$2" || failed="$failed$2$newline"
  else
    echo "cloning $1 into $2"
    # Not hard-linked to the original, even on the same disk: a copy that shares its
    # files with what it protects is no backup.
    run_git clone --mirror --no-local "$1" "$dest/$2" || failed="$failed$2$newline"
  fi
}

if [ -n "$previous" ] && [ "$mode" = run ]; then
  start_from_previous || { echo "could not start from $previous" >&2; exit 1; }
fi

unreadable=
if [ -n "$source" ]; then
  found=$(source_repositories "$@") || unreadable=yes
  while IFS= read -r repository; do
    [ -n "$repository" ] || continue
    path=${repository#./}
    repository=$source/$path
    case $path in
    # A working copy: its mirror is named after the directory that holds it.
    .git) path=repository.git ;;
    */.git) path=${path%/.git}.git ;;
    esac
    case "$newline$mirrored" in
    *"$newline$path$newline"*)
      echo "two repositories have $path as their mirror: $repository is left out" >&2
      failed="$failed$path$newline"
      ;;
    *) mirror "$repository" "$path" ;;
    esac
  done <<EOF
$found
EOF
fi
while [ -z "$source" ] && [ $# -gt 0 ]; do
  mirror "$1" "$2"
  shift 2
done

# A repository that is gone is what a backup is for, so its mirror stays.
if [ "$mode" = run ]; then kept=$dest; else kept=${previous:-$dest}; fi
if [ -d "$kept" ]; then
  found=$(repositories_below "$kept") || unreadable=yes
  while IFS= read -r repository; do
    path=${repository#"$kept/./"}
    case "$newline$mirrored" in
    *"$newline$path$newline"*) ;;
    *) [ -z "$path" ] || echo "kept $path, which the sync no longer mirrors" ;;
    esac
  done <<EOF
$found
EOF
fi

# Last, since the end of the output is what a report shows.
if [ -n "$failed" ]; then
  printf 'Not mirrored:\n%s' "$failed" >&2
fi
[ -z "$failed$unreadable" ]
