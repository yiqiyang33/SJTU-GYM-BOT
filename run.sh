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

CONDA_BIN=""
if command -v conda >/dev/null 2>&1; then
  CONDA_BIN="$(command -v conda)"
elif [[ -x "${HOME}/miniconda3/bin/conda" ]]; then
  CONDA_BIN="${HOME}/miniconda3/bin/conda"
elif [[ -x "${HOME}/anaconda3/bin/conda" ]]; then
  CONDA_BIN="${HOME}/anaconda3/bin/conda"
elif [[ -x "${HOME}/opt/anaconda3/bin/conda" ]]; then
  CONDA_BIN="${HOME}/opt/anaconda3/bin/conda"
elif [[ -x "/opt/anaconda3/bin/conda" ]]; then
  CONDA_BIN="/opt/anaconda3/bin/conda"
elif [[ -x "/opt/miniconda3/bin/conda" ]]; then
  CONDA_BIN="/opt/miniconda3/bin/conda"
else
  echo "conda not found in PATH or common install locations" >&2
  exit 127
fi

"${CONDA_BIN}" run --live-stream -n sjtu-gym-bot python -m gym_bot \
  "${GLOBAL_ARGS[@]+"${GLOBAL_ARGS[@]}"}" \
  scheduled-run --config config.yaml \
  "${CMD_ARGS[@]+"${CMD_ARGS[@]}"}"
