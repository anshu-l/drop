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
drop_py() { "$UV" run --project "$SERVER_DIR" --no-dev --quiet python -m drop_server "$@"; }
