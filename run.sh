#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

GLOBAL_ARGS=()
CMD_ARGS=()

for arg in "$@"; do
  case "$arg" in
    --verbose)
      GLOBAL_ARGS+=("$arg")
      ;;
    *)
      CMD_ARGS+=("$arg")
      ;;
  esac
done

conda run --live-stream -n sjtu-gym-bot python -m gym_bot \
  "${GLOBAL_ARGS[@]+"${GLOBAL_ARGS[@]}"}" \
  scheduled-run --config config.yaml \
  "${CMD_ARGS[@]+"${CMD_ARGS[@]}"}"
