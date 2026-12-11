#!/usr/bin/env bash
# SessionStart hook: set up the development environment in a cloud session, through the one
# documented path (tools/setup_dev_env.py). Skipped outside cloud sessions, and when nothing that
# decides the install changed since the last set-up. Never fails the session: on an error it says so.
set -u

[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0

stamp=".venv/.karazhan-setup"
digest() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum; else shasum -a 256; fi
}
current=$(cat uv.lock pyproject.toml .pre-commit-config.yaml tools/setup_dev_env.py 2>/dev/null |
  digest | cut -d' ' -f1)
# Without a hash tool there is nothing to compare: set up every time rather than never again.

if [ -n "$current" ] && [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$current" ]; then
  exit 0
fi

# What this prints on standard output reaches the session; the set-up's own output goes to stderr.
if python3 tools/setup_dev_env.py 1>&2 && [ -d .venv ]; then
  [ -z "$current" ] || printf '%s\n' "$current" >"$stamp"
  echo "karazhan: development environment set up in .venv"
else
  echo "karazhan: tools/setup_dev_env.py failed; run it by hand and read its output"
fi
exit 0
