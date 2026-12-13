# Shared helpers for Drop scripts. Sourced, not run.
set -euo pipefail
DROP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER_DIR="$DROP_ROOT/server"
LABEL="${DROP_LAUNCHD_LABEL:-com.drop.server}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
# uv is only needed to run Drop from source (tests, benchmarks, a repository without an installed Drop.app).
need_uv() {
  if [ ! -x "$UV" ]; then
    echo "uv is not installed. Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    exit 1
  fi
}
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
    # The settings the login agent gives the server (DROP_* in its plist), as the Mac app does, so these
    # commands use the same data folder and pairing database as the running server.
    if [ -f "$PLIST" ]; then
      eval "$("$DEPLOYED_PY" -I -B -c 'import plistlib, shlex, sys
env = plistlib.load(open(sys.argv[1], "rb")).get("EnvironmentVariables") or {}
print("\n".join(f"export {k}={shlex.quote(v)}" for k, v in env.items() if k.startswith("DROP_") and k.isidentifier()))' "$PLIST")"
    fi
    "$DEPLOYED_PY" -I -B -m drop_server "$@"
  else
    need_uv
    "$UV" run --project "$SERVER_DIR" --no-dev --quiet python -m drop_server "$@"
  fi
}
