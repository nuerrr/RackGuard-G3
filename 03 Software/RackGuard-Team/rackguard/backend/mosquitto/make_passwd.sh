#!/bin/sh
# Creates mosquitto/passwd with every account in the acl. Run once from the backend/ folder:
#   sh mosquitto/make_passwd.sh BACKEND ADMIN RACK01 RACK02 POWER01 ROOM01
# (six passwords, in that order). passwd is NOT committed to Git.
set -e
[ $# -eq 6 ] || { echo "usage: $0 BACKEND_PASS ADMIN_PASS RACK01_PASS RACK02_PASS POWER01_PASS ROOM01_PASS"; exit 1; }
if [ -e mosquitto/passwd ]; then
  echo "mosquitto/passwd already exists; keep it or move it before regenerating it." >&2
  exit 1
fi
dir=$(pwd -W 2>/dev/null || pwd)
MSYS_NO_PATHCONV=1 docker run --rm --mount "type=bind,source=$dir/mosquitto,target=/m" \
  --entrypoint sh eclipse-mosquitto:2.0 -ec '
    tmp=$(mktemp /m/.passwd.XXXXXX)
    trap "rm -f \"$tmp\"" EXIT
    mosquitto_passwd -b "$tmp" backend "$1"
    mosquitto_passwd -b "$tmp" admin   "$2"
    mosquitto_passwd -b "$tmp" rack01  "$3"
    mosquitto_passwd -b "$tmp" rack02  "$4"
    mosquitto_passwd -b "$tmp" power01 "$5"
    mosquitto_passwd -b "$tmp" room01  "$6"
    chmod 0644 "$tmp"
    mv -n "$tmp" /m/passwd
    if [ -e "$tmp" ]; then
      echo "mosquitto/passwd was created by another process." >&2
      exit 1
    fi
  ' sh "$@"
echo "mosquitto/passwd created"
