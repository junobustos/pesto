#!/bin/sh
# Build a HiDPI TIFF from the committed 1x and 2x DMG backgrounds.
# Finder uses this so the install window stays sharp on Retina and non-Retina Macs.
set -eu

root="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
dmg_dir="$root/desktop/src-tauri/dmg"
one="$dmg_dir/background.png"
two="$dmg_dir/background@2x.png"
out="$dmg_dir/background.tiff"

if [ ! -f "$one" ] || [ ! -f "$two" ]; then
  echo "DMG background PNGs are missing." >&2
  exit 1
fi

if ! command -v tiffutil >/dev/null 2>&1; then
  echo "tiffutil is required to build the HiDPI DMG background." >&2
  exit 1
fi

tiffutil -cathidpicheck "$one" "$two" -out "$out"
echo "Wrote $out"
