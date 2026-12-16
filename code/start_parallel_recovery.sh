#!/usr/bin/env bash
# Use in a child shell with the existing Linux2 project and its original workers.
start_parallel_recovery() {
  local revision snapshot action
  action="${2:-launch}"
  case "$action" in
    launch|status) ;;
    *) echo "Use launch or status." >&2; return 1 ;;
  esac
  if [[ ! -x .venv/bin/python || ! -s derivatives/release-candidates/chloe-harmonized-l1-v1/READY.json || ! -d work || -L work ]]; then
    echo "Run inside the original Linux2 iSTART project." >&2
    return 1
  fi
  revision=$(git rev-parse --verify "$1^{commit}") || return 1
  snapshot="$PWD/work/chloe-parallel-code-$revision"
  if [[ ! -e "$snapshot" ]]; then
    mkdir -m 700 "$snapshot" || return 1
    git archive --output="$snapshot/source.tar" "$revision" code config templates vendor || return 1
    tar -xf "$snapshot/source.tar" -C "$snapshot" || return 1
    printf '%s\n' "$revision" > "$snapshot/REVISION" || return 1
  fi
  if [[ -L "$snapshot" || $(cat "$snapshot/REVISION") != "$revision" ]]; then
    echo "Check the parallel recovery code snapshot." >&2
    return 1
  fi
  if [[ $action == launch ]]; then
    nproc
    free -h
    df -h work
  fi
  .venv/bin/python "$snapshot/code/parallel_recovery.py" "$action"
}

start_parallel_recovery "$@"
