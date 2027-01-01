#!/bin/sh
# Mirrors git repositories into a directory, each as a bare repository that holds every
# ref of the original. Runs on the host of the volumes.
#
# Usage: mirror.sh MODE DEST PREVIOUS CREDENTIAL_URL USERNAME LFS "" [URL PATH]...
#        mirror.sh MODE DEST PREVIOUS CREDENTIAL_URL USERNAME LFS SOURCE [EXCLUDE]...
#
#   MODE            "run", or "preview" to say what a run would do and change nothing
#   DEST            the directory the mirrors go into
#   PREVIOUS        where the previous mirrors are, for a DEST that starts empty, or ""
#   CREDENTIAL_URL  the only place that gets USERNAME and $NBKP_GIT_PASSWORD, or ""
#   LFS             "lfs" to fetch the files that Git LFS keeps out of a repository, or ""
#   SOURCE          mirror every repository below this directory
#   EXCLUDE         a directory to leave out, with all that is below: a pattern of its
#                   name or, with a slash other than at the end, of its path below SOURCE
#   URL PATH        a repository, and the path of its mirror below DEST. With a slash at
#                   the start of PATH, its wiki too, if it has one
#
# A repository that fails does not keep the others from being mirrored. Exits 1 then.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.
set -u

mode=$1 dest=$2 previous=$3 credential_url=$4 username=$5 lfs=$6 source=$7
shift 7

newline='
'

# Out of any repository, whose own settings would apply, and off the drives.
cd / || exit 1

# Never ask: nobody is there to answer. In English, for what fetch_lfs reads.
export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true LC_ALL=C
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
    [ -d "$repository/lfs/objects" ] || continue
    # Hard-linked, as git lfs never edits them either. The rest of lfs/ it does edit.
    mkdir -p "$dest/$path/lfs" || return 1
    cp -Rl "$repository/lfs/objects" "$dest/$path/lfs/" || return 1
    refs=$(git -C "$repository" config nbkp.lfs-refs) || continue
    git -C "$dest/$path" config nbkp.lfs-refs "$refs" || return 1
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

# Tells whether any commit of a mirror has files that Git LFS keeps elsewhere.
uses_lfs() {
  [ -d "$1/lfs/objects" ] || [ -n "$(git -C "$1" -c log.showRoot=true log --all -1 \
    --format=%h -m --no-ext-diff --no-textconv -G'filter=lfs' -- ':(glob)**/.gitattributes')" ]
}

# Lists the LFS files of a repository on this host, as "INODE PATH".
lfs_inodes() {
  [ ! -d "$1" ] || (cd "$1" && find . -type f -links +1 -exec ls -i {} + | sed 's/^ *//')
}

# Replaces the files that a mirror shares with the repository it is of, on the same disk,
# by copies: git lfs hard-links them, and has no option against it.
unshare_lfs() {
  originals=$(git -C "${1#file://}" lfs env | sed -n 's/^LocalMediaDir=//p')
  { lfs_inodes "$originals"; lfs_inodes "$2/lfs/objects"; } | sort | uniq -d |
    while read -r _ path; do
      cp "$2/lfs/objects/$path" "$2/lfs/nbkp-copy" &&
        mv -f "$2/lfs/nbkp-copy" "$2/lfs/objects/$path" || exit 1
    done
}

# What git lfs says of a file that is gone for good, and then what it says anyway.
gone=': \[4(04|10)\] |remote missing object'
usual='^[[:space:]]*$|^Fetching all references|objects? found, done|^error: failed to fetch some'

without_lfs=
lfs_gone=
# Fetches the LFS files of every commit: fetch_lfs URL PATH.
fetch_lfs() {
  mirror=$dest/$2
  refs=$(git -C "$mirror" for-each-ref | git hash-object --stdin) || return 1
  # Nothing new since a run that got them all. Looking takes long in a large repository.
  [ "$refs" != "$(git -C "$mirror" config nbkp.lfs-refs)" ] || return 0
  if uses_lfs "$mirror"; then
    if ! git lfs version >/dev/null 2>&1; then
      without_lfs="$without_lfs$2$newline"
      return 0
    fi
    echo "fetching the LFS files of $2"
    # In the mirror, also when the user's git has them all in one place.
    git -C "$mirror" config lfs.storage lfs || return 1
    log=$mirror/nbkp-lfs.log
    run_git -C "$mirror" lfs fetch --all origin >"$log" 2>&1
    fetched=$?
    case $1 in
    /* | file://*) unshare_lfs "$1" "$mirror" || fetched=1 ;;
    esac
    if [ "$fetched" -ne 0 ]; then
      problems=$(tr '\r' '\n' <"$log" | grep -Ev "$usual")
      rm -f "$log"
      others=$(printf '%s\n' "$problems" | grep -Ev "$gone")
      printf '%s\n' "$problems" >&2
      [ -n "$problems" ] && [ -z "$others" ] || return 1
      # The others are there. Failing would keep every later backup from being made.
      lfs_gone="$lfs_gone$2$newline"
      return 0
    fi
    rm -f "$log"
  fi
  git -C "$mirror" config nbkp.lfs-refs "$refs"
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
    update "$1" "$dest/$2" && { [ -z "$lfs" ] || fetch_lfs "$1" "$2"; } ||
      failed="$failed$2$newline"
  else
    echo "cloning $1 into $2"
    # Not hard-linked to the original, even on the same disk: a copy that shares its
    # files with what it protects is no backup.
    run_git clone --mirror --no-local "$1" "$dest/$2" &&
      { [ -z "$lfs" ] || fetch_lfs "$1" "$2"; } || failed="$failed$2$newline"
  fi
}

# What git says of a wiki that is not there. Its repository was just read in the same way,
# so a refused sign-in says so too: a forge does not tell a stranger what is private.
no_wiki='repository.* not found|could not be found|does not appear to be a git repository'
refused='Authentication failed|could not read Username|wiki is disabled'
# What it always says, and all that Forgejo says.
hints='^$|^(Cloning into|Please make sure you|and the repository exists)|^fatal: Could not read from'

# Mirrors the wiki of a repository, beside it: mirror_wiki URL PATH, those of the
# repository. A forge keeps it as a repository of its own, which only exists, or only has
# something in it, once the wiki has a page.
mirror_wiki() {
  url=${1%.git}.wiki.git path=${2%.git}.wiki.git
  known=no
  { [ -e "$dest/$path/HEAD" ] || { [ -n "$previous" ] && [ -e "$previous/$path/HEAD" ]; }; } &&
    known=yes
  if [ "$mode" = preview ]; then
    mirrored="$mirrored$path$newline"
    [ "$known" = yes ] && echo "would update $path" ||
      echo "would look for the wiki of $2"
    return
  fi
  log=$dest/nbkp-wiki.log
  if [ "$known" = yes ]; then
    update "$url" "$dest/$path" >"$log" 2>&1
  else
    run_git clone --mirror --no-local "$url" "$dest/$path" >"$log" 2>&1
  fi
  code=$?
  said=$(cat "$log")
  rm -f "$log"
  if [ "$code" -eq 0 ]; then
    if [ "$known" = no ] && [ -z "$(git -C "$dest/$path" for-each-ref --count=1)" ]; then
      rm -rf "${dest:?}/$path"
      echo "$2 has no wiki"
    else
      echo "mirrored the wiki $path"
      mirrored="$mirrored$path$newline"
      [ -z "$lfs" ] || fetch_lfs "$url" "$path" || failed="$failed$path$newline"
    fi
  elif printf '%s\n' "$said" | grep -Eiq -e "$no_wiki" -e "$refused" ||
    ! printf '%s\n' "$said" | grep -Evq "$hints"; then
    echo "$2 has no wiki, or none that the sync may read"
  else
    printf '%s\n' "$said" >&2
    mirrored="$mirrored$path$newline"
    failed="$failed$path$newline"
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
  failed_before=$failed
  mirror "$1" "${2#/}"
  case $2 in
  /*)
    if [ "$failed" = "$failed_before" ]; then
      mirror_wiki "$1" "${2#/}"
    else
      wiki=${2#/}
      mirrored="$mirrored${wiki%.git}.wiki.git$newline"
    fi
    ;;
  esac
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

# say_of_each PATHS PREFIX SUFFIX
say_of_each() {
  printf '%s' "$1" | while IFS= read -r path; do echo "$2$path$3"; done
}
say_of_each "$without_lfs" "no LFS files in " ", as git-lfs is not installed"
say_of_each "$lfs_gone" "LFS files missing in " ", as its server no longer has them"

# Last, since the end of the output is what a report shows.
if [ -n "$failed" ]; then
  printf 'Not mirrored:\n%s' "$failed" >&2
fi
[ -z "$failed$unreadable" ]
