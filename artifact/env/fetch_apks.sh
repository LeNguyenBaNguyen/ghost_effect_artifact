#!/bin/sh
# Download the three app versions used on the emulators from F-Droid and check their SHA-256.
# Usage: sh env/fetch_apks.sh [destination folder, default env/apks]
# F-Droid moves older builds from /repo to /archive; both are tried.
set -eu
DEST="${1:-$(dirname "$0")/apks}"
mkdir -p "$DEST"
while read -r file sha; do
  [ -n "$file" ] || continue
  if [ ! -f "$DEST/$file" ]; then
    curl -fL -o "$DEST/$file" "https://f-droid.org/repo/$file" || curl -fL -o "$DEST/$file" "https://f-droid.org/archive/$file"
  fi
  echo "$sha  $DEST/$file" | shasum -a 256 -c -
done <<LIST
ws.xsoh.etar_57.apk dae01d93c8920aa63845868db2190bcc4aa6ff8410b1289de1ce27b1bb89c599
at.bitfire.davdroid_405210002.apk 41cf9832d97c31e3fc694e5c66b38990dec3312936cc336141714db07259081b
im.vector.app_40106622.apk ff73751599211c709c1e691d1a2b7412df0bab979ffbe8ff0d4b7f31c6a444c9
LIST
