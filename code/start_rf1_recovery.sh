#!/usr/bin/env bash
# Run in the iSTART project. Pin the new workflow independently of the iSTART worker.
start_rf1_recovery() {
  local revision snapshot work previous action publisher
  action="${2:-launch}"
  case "$action" in
    launch|monitor|status|verify|preview) ;;
    *) echo 'Use launch, monitor, status, verify or preview.' >&2; return 1 ;;
  esac
  if [[ ! -x .venv/bin/python || ! -s derivatives/release-candidates/chloe-harmonized-l1-v1/READY.json ]]; then
    echo 'Run from the iSTART root with the original release and L1 virtual environment.' >&2
    return 1
  fi
  work="$PWD/work/chloe-rf1-recovery-v1"
  if [[ -L $work ]]; then
    echo "Unexpected RF1 workspace link" >&2
    return 1
  fi
  revision=$(git rev-parse --verify "$1^{commit}") || return 1
  if [[ -s "$work/REVISION" ]]; then
    revision=$(git rev-parse --verify "$(cat "$work/REVISION")^{commit}") || return 1
  fi
  snapshot="$PWD/work/chloe-rf1-code-$revision"
  if [[ ! -e $snapshot ]]; then
    mkdir -p work && mkdir "$snapshot" || return 1
    git archive --output="$snapshot/source.tar" "$revision" code config templates vendor docs/RF1_RECOVERY_README.txt || return 1
    tar -xf "$snapshot/source.tar" -C "$snapshot" || return 1
    printf '%s\n' "$revision" > "$snapshot/REVISION" || return 1
  fi
  if [[ -L $snapshot || $(cat "$snapshot/REVISION") != "$revision" ]]; then
    echo "Check the RF1 code snapshot at $snapshot" >&2
    return 1
  fi
  publisher="$snapshot/code/publish_chloe_status.py"
  case "$action" in
    launch)
      mkdir -p -m 700 "$work" || return 1
      if [[ ! -e "$work/REVISION" ]]; then
        (set -C; printf '%s\n' "$revision" > "$work/REVISION") || return 1
      fi
      [[ $(cat "$work/REVISION") == "$revision" ]] || return 1
      previous=absent
      if [[ -s "$work/state.json" ]]; then
        previous=$(git hash-object "$work/state.json") || return 1
      fi
      .venv/bin/python "$snapshot/code/recover_rf1.py" launch || return 1
      .venv/bin/python "$publisher" start --rf1 --root "$PWD" --previous "$previous"
      ;;
    status)
      .venv/bin/python "$snapshot/code/recover_rf1.py" status &&
        .venv/bin/python "$publisher" status --rf1 --root "$PWD"
      ;;
    verify) .venv/bin/python "$snapshot/code/recover_rf1.py" verify ;;
    monitor) .venv/bin/python "$publisher" start --rf1 --root "$PWD" ;;
    preview) .venv/bin/python "$publisher" preview --rf1 --root "$PWD" ;;
  esac
}

start_rf1_recovery "$@"
