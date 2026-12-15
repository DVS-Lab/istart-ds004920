#!/usr/bin/env bash
# Attach to the existing worker without touching its frozen code snapshot.
monitor_chloe_recovery() {
  local publisher revision action snapshot path analysis previous
  action="${2:-start}"
  revision=$(git rev-parse --verify "$1^{commit}") || return 1
  snapshot="$PWD/work/chloe-publisher-$revision"
  publisher="$snapshot/publish_chloe_status.py"
  if [[ ! -x .venv/bin/python || ! -f config/linux2.json ]]; then
    echo "Run in the iSTART project root on Linux2." >&2
    return 1
  fi
  case "$action" in
    start|status|preview|launch) ;;
    *) echo "Choose start, status, preview or launch." >&2; return 1 ;;
  esac
  if [[ ! -e "$snapshot" ]]; then
    mkdir -p work && mkdir "$snapshot" || return 1
    for path in publish_chloe_status.py publish_processing_status.py verify_chloe_package.py verify_chloe_recovery.py start_chloe_recovery.sh; do
      git show "$revision:code/$path" > "$snapshot/$path" || return 1
    done
    printf '%s\n' "$revision" > "$snapshot/REVISION" || return 1
  fi
  if [[ -L $snapshot || $(cat "$snapshot/REVISION") != "$revision" ]]; then
    echo "Check the publisher snapshot at $snapshot" >&2
    return 1
  fi
  if [[ $action == launch ]]; then
    previous=absent
    if [[ -s work/chloe-recovery-v1/state.json ]]; then
      previous=$(git hash-object work/chloe-recovery-v1/state.json) || return 1
    fi
    analysis="$revision"
    if [[ -s work/chloe-recovery-v1/REVISION ]]; then
      analysis=$(cat work/chloe-recovery-v1/REVISION) || return 1
    fi
    bash "$snapshot/start_chloe_recovery.sh" "$analysis" launch || return 1
    .venv/bin/python "$publisher" start --root "$PWD" --previous "$previous"
    return $?
  fi
  .venv/bin/python "$publisher" "$action" --root "$PWD"
}

monitor_chloe_recovery "$@"
