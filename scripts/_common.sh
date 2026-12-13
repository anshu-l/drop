# Shared helpers for Drop scripts. Sourced, not run.
set -euo pipefail
DROP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER_DIR="$DROP_ROOT/server"
LABEL="${DROP_LAUNCHD_LABEL:-com.drop.server}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [ ! -x "$UV" ]; then
  echo "uv is not installed. Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi
# Use the installed app's own Python when there is one: it is the code that is running, and it needs no
# development environment. Otherwise run from source through uv.
DEPLOYED_PY=""
for app in "$HOME/Applications/Drop.app" "/Applications/Drop.app"; do
  if [ -x "$app/Contents/Resources/runtime/python/bin/python3" ]; then
    DEPLOYED_PY="$app/Contents/Resources/runtime/python/bin/python3"
    break
  fi
done
drop_py() {
  if [ -n "$DEPLOYED_PY" ]; then
    "$DEPLOYED_PY" -I -B -m drop_server "$@"
  else
    "$UV" run --project "$SERVER_DIR" --no-dev --quiet python -m drop_server "$@"
  fi
}
