#!/bin/bash
# Make Finder draw the real Pesto and Applications icons in the disk image.
# Tauri/create-dmg leaves Applications as a bare symlink. On macOS 26 that
# often renders as an empty dashed placeholder. A Finder alias with the
# Applications folder icon baked in keeps the drop target and the icon.
set -euo pipefail

dmg="${1:?dmg path required}"
if [ ! -f "$dmg" ]; then
  echo "Disk image not found: $dmg" >&2
  exit 1
fi

workdir="$(mktemp -d "${TMPDIR:-/tmp}/pesto-dmg-icons.XXXXXX")"
rw="$workdir/pesto-rw.dmg"
final="$workdir/pesto-final"
mount_point=""

run_with_timeout() {
  local seconds="$1"
  shift
  perl -e 'alarm shift; exec @ARGV' "$seconds" "$@"
}

cleanup() {
  if [ -n "$mount_point" ]; then
    hdiutil detach "$mount_point" -quiet >/dev/null 2>&1 || true
  fi
  rm -rf "$workdir"
}
trap cleanup EXIT

attach_rw() {
  local image="$1"
  local attempt attach_out
  for attempt in 1 2 3; do
    if attach_out="$(printf 'Y\n' | PAGER=/bin/cat hdiutil attach -nobrowse -noverify "$image")"; then
      mount_point="$(printf '%s\n' "$attach_out" | sed -n 's/.*\(\/Volumes\/.*\)$/\1/p' | head -n 1)"
      if [ -n "$mount_point" ]; then
        return 0
      fi
    fi
    echo "hdiutil attach attempt ${attempt} failed" >&2
    sleep 2
  done
  return 1
}

echo "Converting disk image to a writable copy"
hdiutil convert "$dmg" -format UDRW -o "$rw" >/dev/null
echo "Mounting writable disk image"
attach_rw "$rw"

if [ ! -d "$mount_point/Pesto.app" ]; then
  echo "Mounted image is missing Pesto.app" >&2
  exit 1
fi
if [ ! -f "$mount_point/Pesto.app/Contents/Resources/icon.icns" ]; then
  echo "Pesto.app is missing Contents/Resources/icon.icns" >&2
  exit 1
fi

cat > "$workdir/bake_icon.swift" <<'SWIFT'
import AppKit
let target = CommandLine.arguments[1]
let iconPath = CommandLine.arguments.count > 2 ? CommandLine.arguments[2] : ""
let icon: NSImage
if iconPath.isEmpty {
    let folderIcon = "/System/Library/CoreServices/CoreTypes.bundle/Contents/Resources/ApplicationsFolderIcon.icns"
    if let loaded = NSImage(contentsOfFile: folderIcon) {
        icon = loaded
    } else {
        icon = NSWorkspace.shared.icon(forFile: "/Applications")
    }
} else if let loaded = NSImage(contentsOfFile: iconPath) {
    icon = loaded
} else {
    fputs("Could not read icon \(iconPath)\n", stderr)
    exit(1)
}
if !NSWorkspace.shared.setIcon(icon, forFile: target, options: []) {
    fputs("Could not bake icon onto \(target)\n", stderr)
    exit(1)
}
SWIFT

echo "Baking the Pesto app icon"
run_with_timeout 60 swift "$workdir/bake_icon.swift" \
  "$mount_point/Pesto.app" \
  "$mount_point/Pesto.app/Contents/Resources/icon.icns"

echo "Replacing the Applications symlink with a Finder alias"
rm -rf "$mount_point/Applications"
run_with_timeout 60 osascript - "$mount_point" <<'APPLESCRIPT'
on run argv
  set mountPath to item 1 of argv
  tell application "Finder"
    set destFolder to POSIX file mountPath as alias
    set appsFolder to POSIX file "/Applications" as alias
    make new alias file at destFolder to appsFolder with properties {name:"Applications"}
  end tell
end run
APPLESCRIPT

if [ ! -e "$mount_point/Applications" ]; then
  echo "Could not create the Applications alias" >&2
  exit 1
fi

echo "Baking the Applications folder icon"
if ! run_with_timeout 45 swift "$workdir/bake_icon.swift" "$mount_point/Applications"; then
  echo "Applications icon bake did not finish; keeping the Finder alias"
fi

sync
echo "Detaching writable disk image"
hdiutil detach "$mount_point" >/dev/null
mount_point=""

echo "Compressing finalized disk image"
hdiutil convert "$rw" -format UDZO -imagekey zlib-level=9 -o "$final" >/dev/null
mv "$final.dmg" "$dmg"
echo "Finalized disk image icons in $dmg"
