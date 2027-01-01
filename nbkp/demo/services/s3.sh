#!/usr/bin/env bash
# Serve S3 on the loopback interface, and have rclone know it:
#
#   s3.sh PORT BUCKET REMOTE CONFIG
#
# REMOTE is the name it gets in CONFIG, a configuration of rclone below the home directory.
# The secret key is read from the standard input.
set -euo pipefail

port=$1 bucket=$2 remote=$3 config=$HOME/$4
read -r secret

root=$HOME/demo-s3
# A bucket is a directory.
mkdir -p "$root/$bucket"
mkdir -p "$(dirname "$config")"
(
    umask 077
    cat >"$config" <<CONFIG
[$remote]
type = s3
provider = Other
endpoint = http://127.0.0.1:$port
region = us-east-1
access_key_id = demo
secret_access_key = $secret
CONFIG
)

log=$HOME/demo-s3.log
ROOT_ACCESS_KEY=demo ROOT_SECRET_KEY=$secret nohup versitygw --port "127.0.0.1:$port" \
    posix "$root" >"$log" 2>&1 </dev/null &
for _ in $(seq 100); do
    (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && exit 0
    sleep 0.1
done
cat "$log" >&2
echo "The S3 server does not answer" >&2
exit 1
