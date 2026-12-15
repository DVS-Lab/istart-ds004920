#!/usr/bin/env bash
# Run in a child shell at the Linux2 project root. Reuse the exact code
# snapshot across retries because analysis receipts pin source paths.
start_chloe_recovery() {
  local revision snapshot
  revision=$(git rev-parse --verify "$1^{commit}") || return 1
  snapshot="$PWD/work/chloe-recovery-code-$revision"
  if [[ ! -x .venv/bin/python || ! -s derivatives/release-candidates/chloe-harmonized-l1-v1/READY.json ]]; then
    echo "Run from the iSTART root with the original package and L1 environment present." >&2
    return 1
  fi
  mkdir -p work || return 1
  if [[ ! -e $snapshot ]]; then
    mkdir "$snapshot" || return 1
    git archive --output="$snapshot/source.tar" "$revision" code config templates vendor docs/CHLOE_RECOVERY_README.txt || return 1
    tar -xf "$snapshot/source.tar" -C "$snapshot" || return 1
    printf '%s\n' "$revision" > "$snapshot/REVISION" || return 1
  fi
  if [[ -L $snapshot || ! -f $snapshot/code/recover_chloe.py || $(cat "$snapshot/REVISION") != "$revision" ]]; then
    echo "Unexpected code snapshot at $snapshot" >&2
    return 1
  fi
  if [[ ${2:-launch} == launch ]]; then
    if [[ -L work/chloe-recovery-v1 ]]; then
      echo "Unexpected recovery workspace link" >&2
      return 1
    fi
    mkdir -p -m 700 work/chloe-recovery-v1 || return 1
    if [[ ! -e work/chloe-recovery-v1/REVISION ]]; then
      (set -C; printf '%s\n' "$revision" > work/chloe-recovery-v1/REVISION) || return 1
    fi
    if [[ $(cat work/chloe-recovery-v1/REVISION) != "$revision" ]]; then
      echo "Use the recovery revision in work/chloe-recovery-v1/REVISION to resume." >&2
      return 1
    fi
  fi
  .venv/bin/python "$snapshot/code/recover_chloe.py" "${2:-launch}"
}

start_chloe_recovery "$@"
