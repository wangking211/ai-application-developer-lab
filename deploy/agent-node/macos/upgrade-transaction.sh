#!/usr/bin/env bash
# Sourced by upgrade.sh. Callbacks control only the selected service.
# Usage: switch_release CURRENT TARGET WAS_LOADED STOP START WAIT_RUNNING JOURNAL_STEP JOURNAL_ARCHIVE
# Tests substitute process-control callbacks but use real filesystem symlinks.
switch_release() (
  set -Eeuo pipefail
  # Bash 3.2 may unwind function locals before EXIT. The function already runs
  # in a subshell, so use subshell-scoped variables for rollback evidence.
  current="$1" target="$2" was_loaded="$3" stop="$4" start="$5" wait_running="$6"
  backup="${current}.rollback" next="${current}.next"
  journal_step="$7" journal_archive="$8"
  armed=0 switched=0 rc=0 old=""
  # Never overwrite existing operator recovery evidence or a regular file.
  [[ -L "$current" && -d "$current" ]] || { echo "Invalid current release binding." >&2; exit 2; }
  [[ ! -e "$backup" && ! -L "$backup" && ! -e "$next" && ! -L "$next" ]] || {
    echo "Pending upgrade recovery artifacts; inspect before retrying." >&2; exit 2;
  }
  old="$(readlink "$current")"
  [[ "$old" != "$target" ]] || { echo "Already on target release."; exit 0; }
  # os.replace renames the symlink itself, never follows the destination.
  replace_link(){ python3 -c 'import os,sys; os.replace(sys.argv[1],sys.argv[2])' "$1" "$2"; }
  rollback(){
    rc=$?
    trap - EXIT INT TERM
    if (( rc != 0 && armed )); then
      echo "Upgrade failed; restoring previous release binding." >&2
      "$journal_step" rollback_intent || { echo "ROLLBACK INCOMPLETE: journal transition failed." >&2; exit 3; }
      if (( switched )); then
        # No binding change until the new service is confirmed stopped.
        if ! "$stop"; then
          echo "ROLLBACK INCOMPLETE: could not stop candidate; preserve current and rollback binding." >&2
          exit 3
        fi
        if ! replace_link "$backup" "$current"; then
          echo "ROLLBACK INCOMPLETE: restore binding failed; preserve recovery artifacts." >&2
          exit 3
        fi
      fi
      if [[ "$was_loaded" == 1 ]]; then
        if ! "$start" || ! "$wait_running"; then
          echo "ROLLBACK INCOMPLETE: old binding available but service recovery failed." >&2
          exit 3
        fi
      fi
      "$journal_step" rolled_back || exit 3
      rm -f "$next" "$backup" || exit 3
      "$journal_archive" || exit 3
      echo "Previous binding and prior service state restored." >&2
    fi
    # Leave all pending evidence when cleanup or archive is interrupted.
    exit "$rc"
  }
  armed=1
  trap rollback EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  ln -s "$old" "$backup"
  ln -s "$target" "$next"
  # Recovery is armed before stopping the service.
  "$journal_step" stop_intent
  if [[ "$was_loaded" == 1 ]]; then "$stop"; fi
  "$journal_step" stopped
  "$journal_step" switch_intent
  # Set switched before rename, so a signal immediately after rename can recover.
  switched=1
  replace_link "$next" "$current"
  "$journal_step" switched
  "$journal_step" start_intent
  if [[ "$was_loaded" == 1 ]]; then
    "$start"
    "$wait_running"
  fi
  "$journal_step" verified
  "$journal_step" committed
  armed=0
  rm -f "$backup"
  "$journal_archive"
)

