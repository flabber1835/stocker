#!/usr/bin/env bash
# Default read-only checkpoint; explicit shared mode may publish the existing
# common byte-proof receipt. No cleanup and no retention mutation.
set -euo pipefail
STATUS_STARTED=$SECONDS
STATUS_TIMEOUT=600

cd "$(dirname "$0")/.."
PYTHON="${SENTINEL_HOST_PYTHON:-${SENTINEL_PYTHON:-python3}}"
"$PYTHON" scripts/sentinel_host_python.py >/dev/null
. scripts/sentinel-env.sh
sentinel_load_environment --profile maintenance

. scripts/sentinel-backup-lib.sh
BACKUP_ROOT="$(sentinel_backup_root)"
MAX_AGE_HOURS="${SENTINEL_BACKUP_MAX_AGE_HOURS:-30}"
STATUS_REASON_PREFIX="SENTINEL_BACKUP_STATUS_REASON="
COMPLETED_NAME_RE='^base-[0-9]{8}T[0-9]{6}Z$'

refuse() {
  local code="$1" rc="$2" message="$3"
  printf '%s%s\n' "$STATUS_REASON_PREFIX" "$code" >&2
  printf 'REFUSED: %s\n' "$message" >&2
  exit "$rc"
}

case "$MAX_AGE_HOURS" in *[!0-9]*|'')
  refuse "CONFIGURATION_INVALID" 2 \
    "SENTINEL_BACKUP_MAX_AGE_HOURS must be an integer" ;;
esac
[ "${#MAX_AGE_HOURS}" -le 15 ] ||
  refuse "CONFIGURATION_INVALID" 2 "SENTINEL_BACKUP_MAX_AGE_HOURS exceeds safe integer bounds"
# Bash interprets a leading zero as octal. Settings are decimal hours; the
# length bound also keeps hours-to-seconds multiplication inside signed int64.
MAX_AGE_HOURS="$((10#$MAX_AGE_HOURS))"

EXPECTED=""
SHARED_INTEGRITY=0
RELEASE_ARGS=()
EXPECTED_IMAGE_ARGS=()
if [ "${1:-}" = "--shared-integrity" ] || [ "${1:-}" = "--release-integrity" ]; then
  if [ "$1" = "--release-integrity" ]; then RELEASE_ARGS=(--release-check); fi
  SHARED_INTEGRITY=1
  shift
fi
if [ "${#RELEASE_ARGS[@]}" -eq 1 ] && [ "${1:-}" = "--release-image" ]; then
  [ "$#" -ge 2 ] || refuse "USAGE_INVALID" 2 "release image is missing"
  RELEASE_ARGS+=(--release-image "$2")
  shift 2
fi
if [ "$SHARED_INTEGRITY" -eq 1 ] && [ "${1:-}" = "--expect-runtime-image" ]; then
  [ "$#" -ge 2 ] || refuse "USAGE_INVALID" 2 "expected runtime image is missing"
  EXPECTED_IMAGE_ARGS=(--expect-runtime-image "$2")
  shift 2
fi
if [ "$SHARED_INTEGRITY" -eq 1 ] && [ "${1:-}" = "--timeout-seconds" ]; then
  [ "$#" -ge 2 ] || refuse "USAGE_INVALID" 2 "shared integrity timeout is missing"
  case "$2" in *[!0-9]*|'') refuse "CONFIGURATION_INVALID" 2 "shared integrity timeout must be integer seconds" ;; esac
  [ "${#2}" -le 3 ] && [ "$((10#$2))" -ge 1 ] && [ "$((10#$2))" -le 600 ] ||
    refuse "CONFIGURATION_INVALID" 2 "shared integrity timeout exceeds the existing status budget"
  STATUS_TIMEOUT="$((10#$2))"
  shift 2
fi
if [ "$#" -gt 0 ]; then
  [ "$#" -eq 2 ] && [ "$1" = "--backup" ] ||
    refuse "USAGE_INVALID" 2 \
      "usage: sentinel-backup-status.sh [--shared-integrity|--release-integrity [--release-image REF]] [--expect-runtime-image REF] [--timeout-seconds N] [--backup PATH]"
  EXPECTED="$2"
fi

COMPOSE=(docker compose -f docker-compose.sentinel.yml \
  -f docker-compose.sentinel-backup.yml)
. scripts/sentinel-backup-archive-identity.sh
sentinel_backup_archive_identity || refuse "WAL_ARCHIVE_SCRIPT_DRIFT" 4 \
  "running WAL archive script differs from checkout or is unreadable; recreate sentinel-postgres using sentinel-compose.sh, then create and verify a fresh base"
# pg_stat_archiver also reports normal .backup/.history metadata. Never
# truncate it to a segment or reuse an older observation as write authority.
for attempt in {0..30}; do
if ! ARCHIVER="$(${COMPOSE[@]} exec -T sentinel-postgres psql -U sentinel -d sentinel -Atc \
  "SELECT current_setting('archive_mode'), coalesce(last_archived_wal,''),
          coalesce(floor(extract(epoch from last_archived_time))::bigint,0),
          coalesce(floor(extract(epoch from last_failed_time))::bigint,0),
          failed_count, system_identifier::text,
          (coalesce(last_archived_time > clock_timestamp(),false) OR
           coalesce(last_failed_time > clock_timestamp(),false)),
          floor(extract(epoch from clock_timestamp()))::bigint,
          coalesce(last_failed_time > last_archived_time,false),
          pg_size_bytes(current_setting('wal_segment_size'))
     FROM pg_stat_archiver, pg_control_system()")"; then
  refuse "ARCHIVER_STATUS_UNAVAILABLE" 4 \
    "PostgreSQL archive status could not be read"
fi
IFS='|' read -r MODE LAST_WAL LAST_OK LAST_FAIL FAILED_COUNT SYSTEM_ID ARCHIVE_FUTURE ARCHIVE_NOW UNRESOLVED WAL_BYTES <<EOF
$ARCHIVER
EOF
[[ "$WAL_BYTES" =~ ^[0-9]+$ ]] && [ "$WAL_BYTES" -gt 0 ] ||
  refuse "CONFIGURATION_INVALID" 4 "WAL segment size is unavailable"
[ "$MODE" = "on" ] ||
  refuse "ARCHIVE_MODE_DISABLED" 4 "archive_mode=$MODE"
[[ "$SYSTEM_ID" =~ ^[0-9]+$ ]] ||
  refuse "POSTGRES_SYSTEM_ID_UNAVAILABLE" 4 \
    "current PostgreSQL system identifier is unavailable"
WAL_NAMESPACE="cluster-$SYSTEM_ID"
[ -n "$LAST_WAL" ] && [ "${LAST_OK:-0}" -gt 0 ] ||
  refuse "WAL_ARCHIVE_UNINITIALIZED" 4 \
    "no successful WAL archive is recorded"
[ "$ARCHIVE_FUTURE" = f ] ||
  refuse "ARCHIVE_CLOCK_INVALID" 4 "archive evidence is future-dated or its clock is unavailable"
[[ "$ARCHIVE_NOW" =~ ^[0-9]+$ ]] ||
  refuse "ARCHIVE_CLOCK_INVALID" 4 "database archive clock is unavailable"
[ "$UNRESOLVED" = f ] ||
  refuse "WAL_ARCHIVE_UNRESOLVED_FAILURE" 4 \
    "an unresolved archive failure is newer than the last success"
if ! KIND="$("$PYTHON" -m sentinel.backup_archive_names "$LAST_WAL" "$WAL_BYTES" 2>/dev/null)"; then
  refuse "WAL_OBJECT_INVALID" 4 "last archived object name or geometry is malformed"
fi
[ "$KIND" != SEGMENT ] || break
[ "$attempt" -lt 30 ] || refuse "WAL_ARCHIVE_FRONTIER_PENDING" 4 \
  "archive frontier is history metadata; awaiting a WAL segment"
sleep 1
done
if ! ${COMPOSE[@]} exec -T sentinel-postgres sh -ceu '
  namespace="$1" wal="$2"
  test -d "/sentinel-backup/wal/$namespace"
  test ! -L "/sentinel-backup/wal/$namespace"
  test -f "/sentinel-backup/wal/$namespace/$wal"
  test ! -L "/sentinel-backup/wal/$namespace/$wal"
  test -r "/sentinel-backup/wal/$namespace/$wal"
' sh "$WAL_NAMESPACE" "$LAST_WAL" >/dev/null 2>&1; then
  refuse "WAL_NAMESPACE_MISSING" 4 \
    "last archived WAL is not present in current PostgreSQL system-id namespace"
fi
WAL_AGE_HOURS="$(( (ARCHIVE_NOW - LAST_OK) / 3600 ))"
[ "$((ARCHIVE_NOW - LAST_OK))" -le "$((MAX_AGE_HOURS * 3600))" ] ||
  refuse "WAL_ARCHIVE_STALE" 4 \
    "last WAL archive is ${WAL_AGE_HOURS}h old"

backup_matches_current_cluster() {
  local candidate="$1"
  ${COMPOSE[@]} exec -T sentinel-postgres sh -ceu '
    name="$1" expected="$2"
    manifest="/sentinel-backup/base/$name/backup_manifest"
    label="/sentinel-backup/base/$name/backup_label"
    marker="/sentinel-backup/base/$name/sentinel-recovery-marker"
    identity="/sentinel-backup/base/$name/sentinel-pitr-base-identity"
    test -f "$manifest"
    test -f "$label"
    test -f "$marker"
    test -f "$identity"
    observed="$(sed -n "s/^system_identifier=//p" "$identity")"
    test "$observed" = "$expected"
    marker_observed="$(sed -n "s/^system_identifier=//p" "$marker")"
    test "$marker_observed" = "$expected"
  ' sh "$candidate" "$SYSTEM_ID" >/dev/null 2>&1
}

if [ -n "$EXPECTED" ]; then
  NAME="${EXPECTED##*/}"
  [[ "$NAME" =~ $COMPLETED_NAME_RE ]] ||
    refuse "BASE_BACKUP_INVALID_NAME" 4 \
      "requested backup has an invalid name"
  [ "$EXPECTED" = "$BACKUP_ROOT/base/$NAME" ] ||
    refuse "BASE_BACKUP_OUTSIDE_ROOT" 4 \
      "requested backup is outside the Sentinel base-backup root"
  backup_matches_current_cluster "$NAME" ||
    refuse "BASE_BACKUP_SYSTEM_ID_MISMATCH" 4 \
      "requested backup is incomplete or not bound to the current PostgreSQL cluster"
else
  if ! CANDIDATES="$(${COMPOSE[@]} exec -T sentinel-postgres sh -ceu '
    find /sentinel-backup/base -mindepth 1 -maxdepth 1 -type d \
      -printf "%f\n"
  ')"; then
    refuse "BASE_BACKUP_ENUMERATION_FAILED" 4 \
      "base-backup directory could not be enumerated"
  fi
  NAME=""
  while IFS= read -r CANDIDATE; do
    [ -n "$CANDIDATE" ] || continue
    if backup_matches_current_cluster "$CANDIDATE"; then
      NAME="$CANDIDATE"
      break
    fi
  done < <(printf '%s\n' "$CANDIDATES" \
    | grep -E "$COMPLETED_NAME_RE" | sort -r || true)
fi
[ -n "$NAME" ] ||
  refuse "BASE_BACKUP_MISSING" 4 \
    "no complete base backup exists for the current PostgreSQL cluster"
LATEST="$BACKUP_ROOT/base/$NAME"
if ! MTIME="$("${COMPOSE[@]}" exec -T sentinel-postgres sh -ceu '
  NAME="$1"
  test -d "/sentinel-backup/base/$NAME" || { echo NO_DIRECTORY; exit; }
  test -f "/sentinel-backup/base/$NAME/backup_manifest" || { echo NO_MANIFEST; exit; }
  test -f "/sentinel-backup/base/$NAME/sentinel-recovery-marker" || { echo NO_MARKER; exit; }
  stat -c %Y "/sentinel-backup/base/$NAME/backup_manifest"
' sh "$NAME")"; then
  refuse "BASE_BACKUP_METADATA_UNAVAILABLE" 4 "selected base metadata could not be read"
fi
case "$MTIME" in
  NO_DIRECTORY) refuse "BASE_BACKUP_NOT_FOUND" 4 "requested base backup does not exist: $LATEST" ;;
  NO_MANIFEST) refuse "BASE_BACKUP_MANIFEST_MISSING" 4 "latest backup has no manifest: $LATEST" ;;
  NO_MARKER) refuse "BASE_BACKUP_RECOVERY_MARKER_MISSING" 4 "latest backup lacks a post-base recovery marker" ;;
  ''|*[!0-9]*) refuse "BASE_BACKUP_CLOCK_INVALID" 4 "base backup manifest modification time is unavailable" ;;
esac
# A completed generation may have been published while it was enumerated.
NOW="$(date +%s)"
AGE_HOURS="$(( (NOW - MTIME) / 3600 ))"
[ "$MTIME" -le "$NOW" ] ||
  refuse "BASE_BACKUP_CLOCK_INVALID" 4 "base backup manifest is future-dated"
[ "$((NOW - MTIME))" -le "$((MAX_AGE_HOURS * 3600))" ] ||
  refuse "BASE_BACKUP_STALE" 4 \
    "latest base backup is ${AGE_HOURS}h old (max ${MAX_AGE_HOURS}h)"
# Prove the same restore-horizon invariants as runtime authority while remaining
# inside the private-media boundary. PostgreSQL parses its own manifest; the
# postgres OS identity verifies every WAL byte against its durable sidecar.
if [ "$SHARED_INTEGRITY" -eq 1 ]; then
  SHARED_REMAINING="$((STATUS_TIMEOUT - (SECONDS - STATUS_STARTED) - 1))"
  if [ "$SHARED_REMAINING" -lt 0 ]; then SHARED_REMAINING=0; fi
  if CHAIN="$("$PYTHON" scripts/sentinel_backup_shared_integrity.py \
      --base-backup "$NAME" --system-identifier "$SYSTEM_ID" \
      --wal-segment-bytes "$WAL_BYTES" --observed-frontier "$LAST_WAL" \
      --timeout-seconds "$SHARED_REMAINING" "${RELEASE_ARGS[@]}" "${EXPECTED_IMAGE_ARGS[@]}")"; then
    :
  else
    shared_rc=$?
    # Only the typed host record admits a transient. Preserve its actual exit
    # for the coordinator, which independently validates that closed record.
    if [ "$shared_rc" -eq 5 ] && [ "${#RELEASE_ARGS[@]}" -gt 0 ] &&
        [ "$CHAIN" = 'SENTINEL_BACKUP_CHAIN_REASON=RUNTIME_HORIZON_EXCEEDED' ]; then
      refuse "BASE_BACKUP_RUNTIME_HORIZON_EXCEEDED" 4 "selected base exceeds the runtime restore-horizon budget"
    fi
    if [ "$shared_rc" -ne 75 ]; then shared_rc=4; fi
    refuse "BASE_BACKUP_SHARED_INTEGRITY_REFUSED" "$shared_rc" \
      "common two-pass WAL proof failed; legacy verification is not a fallback"
  fi
elif CHAIN="$(${COMPOSE[@]} exec -T -u postgres sentinel-postgres \
    bash -s -- "$NAME" "$WAL_NAMESPACE" "$SYSTEM_ID" "$LAST_WAL" "$WAL_BYTES" \
    < scripts/sentinel-backup-verify-chain.sh)"; then
  :
else
  chain_rc=$?
  if [ "$chain_rc" -eq 5 ] && \
      [ "$CHAIN" = 'SENTINEL_BACKUP_CHAIN_REASON=RUNTIME_HORIZON_EXCEEDED' ]; then
    refuse "BASE_BACKUP_RUNTIME_HORIZON_EXCEEDED" 4 \
      "selected base exceeds the runtime restore-horizon budget; create a fresh verified base"
  fi
  refuse "BASE_BACKUP_RECOVERY_EVIDENCE_INVALID" 4 \
    "complete base/WAL restore horizon failed validation"
fi
printf '%s\n' "$CHAIN"
SEGMENTS="$(printf '%s\n' "$CHAIN" | sed -n 's/.* segments=\([0-9][0-9]*\).*/\1/p')"
[[ "$SEGMENTS" =~ ^[0-9]+$ ]] || refuse "WAL_CHAIN_REPORT_INVALID" 4 "verified chain omitted segment count"
printf 'backup_maintenance: age_seconds=%s wal_segments=%s wal_segment_bytes=%s\n' \
  "$((NOW - MTIME))" "$SEGMENTS" "$WAL_BYTES"
echo "backup_ready:true base=$LATEST age_hours=$AGE_HOURS wal_age_hours=$WAL_AGE_HOURS system_id=$SYSTEM_ID"
