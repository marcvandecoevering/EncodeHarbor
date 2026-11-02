#!/bin/sh
set -eu
umask 077
if [ "$(id -u)" = "0" ]; then
  case "$PUID:$PGID" in *[!0-9:]*|:*|*:) echo 'PUID and PGID must be numeric' >&2; exit 1;; esac
  if [ "$PUID" = "0" ]; then echo 'PUID must not be root' >&2; exit 1; fi
  # Only the mount roots are changed. Never recursively chown user media.
  chown "$PUID:$PGID" /config /output /work
  exec gosu "$PUID:$PGID" "$@"
fi
exec "$@"
