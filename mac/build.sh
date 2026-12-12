#!/usr/bin/env bash
# Build Drop.app with the Swift compiler from Apple's free Command Line Tools (no Xcode needed).
#   mac/build.sh [output-folder]      # default: mac/build
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${1:-$HERE/build}"
APP="$OUT/Drop.app"
if ! command -v swiftc >/dev/null 2>&1; then
  echo "swiftc not found. Install Apple's Command Line Tools: xcode-select --install" >&2
  exit 1
fi
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
rm -rf "$APP"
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
# Ad-hoc signature: required to run on Apple silicon; no Apple developer account involved.
codesign --force --sign - "$APP" >/dev/null 2>&1
echo "$APP"
