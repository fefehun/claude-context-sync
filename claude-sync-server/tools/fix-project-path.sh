#!/usr/bin/env bash
# fix-project-path.sh - repair the original folder (project_path) of sessions on the server.
#
# Sessions started in one folder and moved later (e.g. started without a project
# in a temporary scratch folder) show the FIRST folder as their project. This
# runs fix_project_path.py (next to this script) in a temporary container that
# reads the server's data directory and picks the folder that matches the
# session's Claude project folder. See fix_project_path.py for the details.
#
# Usage:
#   fix-project-path.sh --data HOST_DIR (--session PREFIX | --all) [--set-var NAME=VALUE ...]
#                       [--apply [--move-folder] --backup HOST_DIR]
#
#   --data HOST_DIR    the server's data directory, as a HOST path (the Docker
#                      daemon resolves it; e.g. /srv/dev/workspaces/.../data)
#   --session PREFIX   one session (id or prefix, at least 8 characters)
#   --all              every session
#   --set-var NAME=VALUE  value of a path variable on the pushing machine, e.g.
#                      --set-var 'PROJECTS=D:\workspaces': ${PROJECTS}/x is written
#                      as D:\workspaces\x (repeatable)
#   --apply            write the changes (default: dry run, nothing is written)
#   --move-folder      also move the session's versions into the project folder
#                      named after its real folder (stop the server first)
#   --backup HOST_DIR  required with --apply: the .meta.json sidecars are saved
#                      there as a .tgz before anything is changed
#   --gdrive HOST_DIR  the Google Drive mount folder (HOST path) when bundles were
#                      offloaded to Drive (symlinks to /gdrive/...); mounted read-only
#   --image IMAGE      image with Python 3 (default: ccsync-sync-server)
#
# Nothing is ever deleted and the bundles themselves are never modified.
set -euo pipefail

VARS=() ; GDRIVE="" ; DATA="" ; SESSION="" ; ALL=0 ; APPLY=0 ; MOVE=0 ; BACKUP="" ; IMAGE="ccsync-sync-server"
die() { echo "fix-project-path: $*" >&2; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --data) DATA="${2:-}"; shift 2 ;;
    --session) SESSION="${2:-}"; shift 2 ;;
    --all) ALL=1; shift ;;
    --set-var) VARS+=(--set-var "${2:-}"); shift 2 ;;
    --apply) APPLY=1; shift ;;
    --move-folder) MOVE=1; shift ;;
    --backup) BACKUP="${2:-}"; shift 2 ;;
    --image) IMAGE="${2:-}"; shift 2 ;;
    --gdrive) GDRIVE="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,32p' "$0"; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

[ -n "$DATA" ] || die "--data HOST_DIR is required"
case "$DATA" in /*) ;; *) die "--data must be an absolute HOST path" ;; esac
if [ "$ALL" = 1 ] && [ -n "$SESSION" ]; then die "use --session or --all, not both"; fi
if [ "$ALL" = 0 ] && [ -z "$SESSION" ]; then die "--session PREFIX or --all is required"; fi
if [ -n "$SESSION" ] && ! printf '%s' "$SESSION" | grep -Eq '^[0-9a-fA-F-]{8,36}$'; then
  die "--session must be a session id or prefix (8+ hex characters)"
fi
if [ "$MOVE" = 1 ] && [ "$APPLY" = 0 ]; then echo "(dry run: --move-folder only reports)"; fi
if [ "$APPLY" = 1 ]; then
  [ -n "$BACKUP" ] || die "--apply needs --backup HOST_DIR"
  case "$BACKUP" in /*) ;; *) die "--backup must be an absolute HOST path" ;; esac
fi

HELPER="$(cd "$(dirname "$0")" && pwd)/fix_project_path.py"
[ -f "$HELPER" ] || die "fix_project_path.py not found next to this script"

SEL=(--all); [ -n "$SESSION" ] && SEL=(--session "$SESSION")
ARGS=("${SEL[@]}" "${VARS[@]}"); [ "$APPLY" = 1 ] && ARGS+=(--apply); [ "$MOVE" = 1 ] && ARGS+=(--move-folder)
MOUNT_MODE=ro; [ "$APPLY" = 1 ] && MOUNT_MODE=rw
GD=(); [ -n "$GDRIVE" ] && GD=(--mount "type=bind,source=$GDRIVE,target=/gdrive,readonly,bind-propagation=rslave")

if [ "$APPLY" = 1 ]; then
  TS="$(date +%Y%m%d-%H%M%S)"
  docker run --rm --label ccsync=1 --memory 256m \
    -v "$DATA":/data:ro -v "$BACKUP":/backup \
    --entrypoint sh "$IMAGE" -c \
    "cd /data && find . -name '*.meta.json' | tar -czf /backup/meta-before-fix-project-path-$TS.tgz -T - && ls -l /backup/meta-before-fix-project-path-$TS.tgz" \
    || die "backup failed - nothing changed"
fi

# The helper is passed on stdin, so only the data directory is mounted.
docker run --rm -i --label ccsync=1 --memory 512m --cpus 1 \
  -v "$DATA":/data:"$MOUNT_MODE" "${GD[@]}" \
  --entrypoint python "$IMAGE" - /data "${ARGS[@]}" < "$HELPER"
