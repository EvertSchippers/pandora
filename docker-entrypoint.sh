#!/bin/sh
# Entry point of the Pandora ToolBox image.
#
# The server runs as the unprivileged user `pandora`. A freshly created volume (Fly.io, Docker
# named volume, bind mount) is owned by root, so when the container starts as root this script
# hands the data directory to `pandora` once and then drops privileges for good. Started as any
# other user (`docker run --user ...`) it runs the command directly.
set -eu

data_dir="${PANDORA_DATA_DIR:-/data}"

if [ "$(id -u)" = "0" ]; then
  mkdir -p "$data_dir"
  if [ "$(stat -c %u "$data_dir")" != "$(id -u pandora)" ]; then
    echo "docker-entrypoint: giving $data_dir to user pandora" >&2
    chown -R pandora:pandora "$data_dir"
  fi
  exec setpriv --reuid=pandora --regid=pandora --init-groups --no-new-privs "$@"
fi

exec "$@"
