#!/bin/sh
# offload-to-drive.sh - move older session bundles of the sync server to Google Drive.
#
# Runs INSIDE a container of the rclone image (busybox sh + rclone), e.g. the
# `offload` service of the deployment compose file, with:
#   /data    the server's data directory (read-write)
#   /gdrive  the Drive folder as FUSE-mounted by the `gdrive` service (read-only)
#   an rclone remote named "gdrive" (RCLONE_CONFIG_GDRIVE_* environment)
#
# For every bundle older than MIN_AGE_MINUTES (or MIN_AGE_DAYS) that is still a
# regular local file (bundles never change after upload, so a few minutes are enough):
#   1. upload it to gdrive:<same relative path> (modification time kept)
#   2. verify the copy on Drive: same size and same MD5
#   3. wait until the copy is visible through the mount (/gdrive/<path>)
#   4. replace the local file with a symlink to /gdrive/<path> (atomic rename)
# The server and the NAS backup read the bundle through the symlink as before.
# The .meta.json sidecars (small, changed in place) always stay local.
# Bundles are immutable after upload, so a copy on Drive never goes stale.
# If any step fails, the local file is left as it is.
#
# Usage: offload-to-drive.sh [--apply] [--min-age-minutes N | --min-age-days N] [--limit N] [--loop SECONDS]
#   default is a dry run: only lists what would be moved.
#   --loop SECONDS: run forever, one pass every SECONDS (service mode; quiet
#   when there is nothing to move).
# Environment: DATA_DIR (/data), MOUNT_DIR (/gdrive), REMOTE (gdrive:),
#              MIN_AGE_MINUTES (unset), MIN_AGE_DAYS (7, used when MIN_AGE_MINUTES
#              is unset), VISIBLE_TIMEOUT (180 s)
set -eu

DATA_DIR="${DATA_DIR:-/data}"
MOUNT_DIR="${MOUNT_DIR:-/gdrive}"
REMOTE="${REMOTE:-gdrive:}"
MIN_AGE_DAYS="${MIN_AGE_DAYS:-7}"
MIN_AGE_MINUTES="${MIN_AGE_MINUTES:-}"
LOOP=0
VISIBLE_TIMEOUT="${VISIBLE_TIMEOUT:-180}"
APPLY=0
LIMIT=0

while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --min-age-days) MIN_AGE_DAYS="$2"; MIN_AGE_MINUTES=""; shift 2 ;;
    --min-age-minutes) MIN_AGE_MINUTES="$2"; shift 2 ;;
    --loop) LOOP="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "offload: unknown option $1" >&2; exit 2 ;;
  esac
done
case "$MIN_AGE_DAYS" in ''|*[!0-9]*) echo "offload: --min-age-days must be a number" >&2; exit 2 ;; esac
case "$LIMIT" in ''|*[!0-9]*) echo "offload: --limit must be a number" >&2; exit 2 ;; esac
case "$LOOP" in ''|*[!0-9]*) echo "offload: --loop must be a number of seconds" >&2; exit 2 ;; esac
case "${MIN_AGE_MINUTES:-0}" in *[!0-9]*) echo "offload: --min-age-minutes must be a number" >&2; exit 2 ;; esac

one_pass() {
  [ -d "$DATA_DIR/sessions" ] || { echo "offload: $DATA_DIR/sessions not found" >&2; return 2; }
  if [ "$APPLY" = 1 ]; then
    # the mount must be up, otherwise the symlinks would point nowhere
    grep -q " $MOUNT_DIR fuse" /proc/mounts || [ -n "${OFFLOAD_TEST_NO_FUSE:-}" ] \
      || { echo "offload: $MOUNT_DIR is not mounted - nothing moved" >&2; return 1; }
  fi

  moved=0; candidates=0; failed=0; bytes=0
  list="$(mktemp)"
  # regular files only (already offloaded bundles are symlinks), no sidecars, no hidden/partial files
  if [ -n "$MIN_AGE_MINUTES" ]; then AGE_LABEL="${MIN_AGE_MINUTES}m"; else AGE_LABEL="${MIN_AGE_DAYS}d"; fi
  if [ -n "$MIN_AGE_MINUTES" ]; then AGE="-mmin +$MIN_AGE_MINUTES"
  elif [ "$MIN_AGE_DAYS" -gt 0 ]; then AGE="-mtime +$((MIN_AGE_DAYS - 1))"; else AGE=""; fi
  # shellcheck disable=SC2086
  find "$DATA_DIR/sessions" -type f -name '*.bundle*' ! -name '*.meta.json' ! -name '.*' $AGE | sort > "$list"

  while IFS= read -r f; do
    [ -n "$f" ] || continue
    if [ "$LIMIT" -gt 0 ] && [ "$candidates" -ge "$LIMIT" ]; then break; fi
    candidates=$((candidates + 1))
    rel="${f#"$DATA_DIR"/}"
    size="$(stat -c %s "$f")"
    if [ "$APPLY" = 0 ]; then
      echo "WOULD MOVE  $rel  ($size bytes)"
      bytes=$((bytes + size)); continue
    fi
    if ! rclone copyto "$f" "$REMOTE$rel" -q; then
      echo "FAILED      $rel  (upload)"; failed=$((failed + 1)); continue
    fi
    lmd5="$(md5sum "$f" | cut -d' ' -f1)"
    rmd5="$(rclone md5sum "$REMOTE$rel" -q | cut -d' ' -f1)"
    rsize="$(rclone size "$REMOTE$rel" --json -q | sed -n 's/.*"bytes":\([0-9]*\).*/\1/p')"
    if [ "$lmd5" != "$rmd5" ] || [ "$size" != "$rsize" ]; then
      echo "FAILED      $rel  (verify: size $size/$rsize md5 $lmd5/$rmd5) - local file kept"
      failed=$((failed + 1)); continue
    fi
    waited=0
    while [ "$(stat -c %s "$MOUNT_DIR/$rel" 2>/dev/null || echo -1)" != "$size" ]; do
      if [ "$waited" -ge "$VISIBLE_TIMEOUT" ]; then break; fi
      sleep 5; waited=$((waited + 5))
    done
    if [ "$(stat -c %s "$MOUNT_DIR/$rel" 2>/dev/null || echo -1)" != "$size" ]; then
      echo "FAILED      $rel  (not visible in $MOUNT_DIR after ${VISIBLE_TIMEOUT}s) - local file kept"
      failed=$((failed + 1)); continue
    fi
    # deleted (or already replaced) on the server meanwhile: do not bring it back
    if [ ! -f "$f" ] || [ -L "$f" ]; then
      echo "SKIPPED     $rel  (deleted or changed on the server during the upload; Drive copy left)"
      continue
    fi
    dir="$(dirname "$f")"; base="$(basename "$f")"
    tmp="$dir/.offload-$base"
    ln -sfn "$MOUNT_DIR/$rel" "$tmp"
    mv -f "$tmp" "$f"
    echo "MOVED       $rel  ($size bytes, md5 ok)"
    moved=$((moved + 1)); bytes=$((bytes + size))
  done < "$list"
  rm -f "$list"

  [ "$LOOP" -gt 0 ] && [ "$candidates" = 0 ] && return 0
  echo "$(date '+%Y-%m-%dT%H:%M:%S') SUMMARY {\"candidates\": $candidates, \"moved\": $moved, \"failed\": $failed, \"bytes\": $bytes, \"applied\": $([ "$APPLY" = 1 ] && echo true || echo false), \"min_age\": \"$AGE_LABEL\"}"
  [ "$failed" = 0 ]
}

if [ "$LOOP" -gt 0 ]; then
  echo "offload: service mode, a pass every ${LOOP}s (apply=$APPLY)"
  while true; do
    one_pass || echo "offload: pass failed (exit $?), retrying in ${LOOP}s" >&2
    sleep "$LOOP"
  done
fi
one_pass
