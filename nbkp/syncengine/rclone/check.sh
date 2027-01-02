#!/bin/sh
# Asks rclone about a path of a remote. Standard output has what rclone found, and
# standard error its messages, which say why when it fails.
#
# usage: check.sh <config> any|encrypted|copy <action> <remote:path> [argument...]
#
# <action> is one of:
#   list    the names in a folder. The arguments are options of rclone
#   read    the start of a file. The arguments are options of rclone
#   write   create and delete a folder, to see whether that works
#   create  make a file, in a folder that may be missing. Each argument is a line
#   locate  nothing more than the check below
#
# First, it ends with 71 when the remote leads to a folder of this host, and standard
# error has the address of that folder.
#
# <config> is the path of rclone's configuration, from the home directory when it is
# relative, or empty for the one that rclone uses by itself, such as that of
# $RCLONE_CONFIG. With "encrypted" and "copy", $RCLONE_CONFIG_PASS is its password.
#
# With "copy", the configuration is deleted afterwards. It ends with 70, and the names of
# the remotes, when some save a sign-in there each time it is renewed.

set -u

config=$1
kind=$2
action=$3
shift 3

if [ -n "$config" ]; then
  case $config in
  /*) RCLONE_CONFIG=$config ;;
  *) RCLONE_CONFIG=$HOME/$config ;;
  esac
  export RCLONE_CONFIG
fi

if [ "$kind" != any ]; then
  # rclone says nothing when it gets a password for a file that is not encrypted. It has
  # a command that tells, but only since version 1.69.
  config=$(rclone config file --ask-password=false 2>/dev/null | tail -n 1)
  if ! grep -q "^RCLONE_ENCRYPT_V" "$config" 2>/dev/null; then
    echo "its configuration file is not encrypted, or does not exist: $config" >&2
    exit 1
  fi
fi

# The names, from what rclone prints as JSON: each remote, indented once, then its
# settings. Most providers renew a "token". The others have a storage type of their own.
renewed_remotes() {
  name=
  while IFS= read -r line; do
    case $line in
    '    "'*'": {')
      name=${line#*'"'}
      name=${name%'": {'}
      ;;
    '        "token": "'[!'"']* | \
      '        "type": "iclouddrive"'* | \
      '        "type": "internxt"'* | \
      '        "type": "pikpak"'* | \
      '        "type": "protondrive"'*)
      echo "$name"
      ;;
    esac
  done
}

# Prints the folder of this host that the address $1 leads to, if any, from what rclone
# prints as JSON. An address is "remote:path", or a path. A remote may stand for that of
# its "remote", as an alias or an encrypted one does, or for its several "upstreams".
local_folder() {
  ADDRESS=$1 awk '
    function value(line) {
      sub(/^ *"[^"]*": "/, "", line)
      sub(/",?$/, "", line)
      return line
    }
    # Each address of a list that has spaces between them, and quotes around one that
    # has some. In JSON, a backslash comes before a quote.
    function each(list, is_named, depth,    i, c, word, quoted) {
      list = list " "
      for (i = 1; i <= length(list); i++) {
        c = substr(list, i, 1)
        if (c == "\"") quoted = !quoted
        else if (c == " " && !quoted) {
          if (is_named) sub(/^[^=]*=/, "", word)
          look(word, depth)
          word = ""
        } else if (c != backslash) word = word c
      }
    }
    function look(address, depth,    name) {
      if (found != "" || address == "" || depth > 20) return
      # A storage type with no remote of its own.
      if (match(address, /^:/)) {
        if (match(address, /^:local[,:]/)) found = address
      } else if (!match(address, /^[^\/:,]+(:|,[a-z_]+[=:,])/)) found = address
      else {
        name = address
        sub(/[:,].*/, "", name)
        if (type[name] == "local") found = address
        look(remote[name], depth + 1)
        each(upstreams[name], type[name] == "combine", depth + 1)
      }
    }
    BEGIN { backslash = sprintf("%c", 92) }
    /^    "/ { name = $0; sub(/^    "/, "", name); sub(/": .*/, "", name) }
    /^        "type": "/ { type[name] = value($0) }
    /^        "remote": "/ { remote[name] = value($0) }
    /^        "upstreams": "/ { upstreams[name] = value($0) }
    END { look(ENVIRON["ADDRESS"], 0); print found }
  '
}

if ! settings=$(rclone config dump --ask-password=false 2>&1); then
  if [ "$kind" = copy ]; then
    printf "%s" "$settings" >&2
    exit 1
  fi
  # What is asked below fails in the same way, and says why.
  settings=
fi

if [ "$kind" = copy ]; then
  renewed=$(printf "%s" "$settings" | renewed_remotes)
  if [ -n "$renewed" ]; then
    echo "$renewed" >&2
    exit 70
  fi
fi

folder=$(printf "%s\n" "$settings" | local_folder "$1") || exit 1
if [ -n "$folder" ]; then
  echo "$folder" >&2
  exit 71
fi

ask() {
  rclone "$@" --ask-password=false \
    --contimeout 10s --timeout 20s --retries 1 --low-level-retries 1
}

case $action in
list) ask lsf --max-depth 1 "$@" </dev/null ;;
read) ask cat --head 65536 "$@" </dev/null ;;
# A folder left by a check that got no answer is there already: deleting it asks too.
write) ask mkdir "$@" </dev/null && ask rmdir "$@" </dev/null ;;
create)
  file=$1
  shift
  printf "%s\n" "$@" | ask rcat "$file"
  ;;
esac
