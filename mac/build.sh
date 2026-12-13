#!/usr/bin/env bash
# Build Drop.app: the window (Swift, from Apple's free Command Line Tools, no Xcode needed) plus its own
# Python, the server and the phone app, so the installed app needs nothing else (decision D-029).
#   mac/build.sh [output-folder]      # default: mac/build
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="${1:-$HERE/build}"
if ! command -v swiftc >/dev/null 2>&1; then
  echo "swiftc not found. Install Apple's Command Line Tools: xcode-select --install" >&2
  exit 1
fi
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [ ! -x "$UV" ]; then
  echo "uv is needed to build Drop. Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# Assembled outside OUT, then moved there whole: once a folder holds an app's program and Info.plist, macOS
# (App Management) may refuse further writes into it from other apps such as Terminal.
APP="$TMP/Drop.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
EXTRA=()
# Known Command Line Tools packaging bug: an old usr/include/swift/module.modulemap left next to the newer
# bridging.modulemap defines SwiftBridging twice, and every Swift build fails ("redefinition of module
# 'SwiftBridging'"). Hide the stale copy with a compiler overlay instead of touching system files.
# Permanent fix: sudo rm <that module.modulemap>, or reinstall the Command Line Tools.
INC="$(cd "$(dirname "$(xcrun --find swiftc 2>/dev/null || command -v swiftc)")/../include/swift" 2>/dev/null && pwd || true)"
if [ -n "$INC" ] && [ -f "$INC/module.modulemap" ] && [ -f "$INC/bridging.modulemap" ] \
   && grep -q "module SwiftBridging" "$INC/module.modulemap" && grep -q "module SwiftBridging" "$INC/bridging.modulemap"; then
  : > "$TMP/empty.modulemap"
  cat > "$TMP/overlay.yaml" <<YAML
{ "version": 0, "roots": [ { "type": "directory", "name": "$INC",
  "contents": [ { "type": "file", "name": "module.modulemap", "external-contents": "$TMP/empty.modulemap" } ] } ] }
YAML
  EXTRA=(-vfsoverlay "$TMP/overlay.yaml")
  echo "note: working around a duplicate SwiftBridging module map in the Command Line Tools ($INC)" >&2
fi
swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos13.0" ${EXTRA[@]+"${EXTRA[@]}"} \
  -framework AppKit -framework CoreImage -framework UserNotifications \
  -o "$APP/Contents/MacOS/Drop" "$HERE"/Sources/*.swift
cp "$HERE/Info.plist" "$APP/Contents/Info.plist"
# App icon from the phone app's icon.
ICONSET="$TMP/AppIcon.iconset"
mkdir -p "$ICONSET"
SRC="$HERE/../web/icons/icon-512.png"
for s in 16 32 128 256 512; do
  sips -z $s $s "$SRC" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); [ $d -le 512 ] && sips -z $d $d "$SRC" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

# --- Python, the server and the phone app, inside the app ---
"$UV" python install 3.13 >/dev/null 2>&1
SRC_PY="$("$UV" python find --managed-python --no-project 3.13)"
PY_HOME="$(cd "$(dirname "$(readlink -f "$SRC_PY")")/.." && pwd)"  # python-build-standalone: relocatable
RT="$APP/Contents/Resources/runtime"
mkdir -p "$RT"
ditto "$PY_HOME" "$RT/python"
LIB="$(echo "$RT"/python/lib/python3.*)"
# What Drop never uses: tests, Tk, IDLE, pip, headers, the static library.
rm -rf "$LIB"/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3} "$LIB"/config-3.*-darwin \
       "$LIB"/site-packages/pip "$LIB"/site-packages/pip-* "$LIB/EXTERNALLY-MANAGED" "$LIB"/lib-dynload/_tkinter*.so \
       "$RT"/python/lib/{libtcl*,tcl[0-9]*,tk[0-9]*,itcl*,thread[0-9]*,pkgconfig} "$RT/python/include" "$RT/python/share"
find "$RT/python/bin" -mindepth 1 \( -name 'python3.*-config' -o -name 'python3-config' -o -name 'idle*' \
     -o -name 'pip*' -o -name 'pydoc*' \) -delete
PY="$RT/python/bin/python3"
"$UV" export --project "$ROOT/server" --frozen --no-dev --no-hashes --no-emit-project --quiet -o "$TMP/requirements.txt"
"$UV" pip install --quiet --no-cache --python "$PY" -r "$TMP/requirements.txt"
"$UV" pip install --quiet --no-cache --python "$PY" --no-deps --reinstall "$ROOT/server"
# Fail loudly if the bundled package is not exactly the source (e.g. a stale cached build).
for f in "$ROOT"/server/src/drop_server/*.py; do
  if ! cmp -s "$f" "$LIB/site-packages/drop_server/$(basename "$f")"; then
    echo "Bundled code differs from source ($(basename "$f")). Aborting." >&2
    exit 1
  fi
done
# Only the phone app's tracked files: the server serves this folder to the tailnet without a token, so a
# stray file (.DS_Store, a note, a test fixture) must not end up in it.
mkdir -p "$RT/web"
if git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  (cd "$ROOT" && git ls-files -- web | grep -v '^web/tests/' | tar -cf - -T - | tar -xf - -C "$RT")
else
  cp -R "$ROOT/web/." "$RT/web/"
  rm -rf "$RT/web/tests"
  find "$RT/web" -name '.*' -exec rm -rf {} +
fi
[ -f "$RT/web/index.html" ] || { echo "The phone app's files are missing. Aborting." >&2; exit 1; }
# The install record would carry this Mac's repository path (and user name) into the app.
rm -f "$LIB"/site-packages/drop_server-*.dist-info/direct_url.json
# Python's build settings record where uv unpacked it (this Mac's user name). Only compilers read them.
for f in "$LIB"/_sysconfigdata_*.py; do
  [ -f "$f" ] && PY_HOME="$PY_HOME" /usr/bin/perl -pi -e 's/\Q$ENV{PY_HOME}\E/\/install/g' "$f"
done
# Bytecode now, never at run time (the server runs with -B): unchecked-hash .pyc files stay valid however
# the app is copied, and nothing inside the signed app changes after the build.
"$PY" -I -m compileall -q -j0 --invalidation-mode unchecked-hash "$LIB" >/dev/null
"$PY" -I -B -c "import sqlite3, ssl, hashlib, ctypes, zlib, asyncio, json, plistlib
import drop_server.cli, drop_server.api, drop_server.service, uvicorn, starlette, httptools, qrcode" \
  || { echo "The bundled Python is incomplete. Aborting." >&2; exit 1; }

# Ad-hoc signatures: required to run on Apple silicon; no Apple developer account involved. Every library
# and executable first, then the app, which seals all of its files.
find "$RT" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 \
  | while IFS= read -r -d '' f; do
      if file -b "$f" | grep -q Mach-O; then codesign --force --sign - "$f" >/dev/null 2>&1; fi
    done
codesign --force --sign - "$APP" >/dev/null 2>&1
codesign --verify --deep --strict "$APP"
mkdir -p "$OUT"
rm -rf "$OUT/Drop.app"
mv "$APP" "$OUT/Drop.app"
echo "$OUT/Drop.app"
