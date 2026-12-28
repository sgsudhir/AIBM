#!/usr/bin/env bash
set -euo pipefail

executable="${COPILOT_CLI:-copilot}"
if [[ "$executable" == "1" || "$executable" == "0" || "$executable" == "true" || "$executable" == "false" ]]; then
  executable="copilot"
fi
if ! command -v "$executable" >/dev/null 2>&1; then
  echo "NOT_INSTALLED: Copilot CLI executable '$executable' was not found." >&2
  exit 2
fi

if "$executable" --help >/dev/null 2>&1; then
  echo "INSTALLED: Copilot CLI executable responds to --help."
  exit 0
fi

echo "UNSUPPORTED: Copilot CLI executable '$executable' did not provide usable --help output." >&2
exit 1
