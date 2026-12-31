#!/bin/bash
# Mount a Pesto DMG, capture the Finder install window, and write a PNG.
# If Finder or screencapture is unavailable, write a faithful mockup instead.
set -euo pipefail

dmg="${1:?dmg path required}"
out="${2:?output png required}"
status_file="${3:-}"
mkdir -p "$(dirname "$out")"

note() {
  if [ -n "$status_file" ]; then
    printf '%s\n' "$1" > "$status_file"
  fi
  printf '%s\n' "$1"
}

mount_point=""
cleanup() {
  if [ -n "$mount_point" ]; then
    hdiutil detach "$mount_point" -quiet >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

# Tauri embeds the MIT license as a DMG EULA. On CI, stdin is not a
# terminal, so hdiutil prints "attach canceled" unless the agreement is
# accepted. Do not pass -quiet: that flag cancels the agreement.
attach_out=""
for attempt in 1 2 3; do
  if attach_out="$(printf 'Y\n' | PAGER=/bin/cat hdiutil attach -nobrowse -readonly -noverify "$dmg")"; then
    break
  fi
  echo "hdiutil attach attempt ${attempt} failed"
  printf '%s\n' "$attach_out"
  sleep 2
done
mount_point="$(printf '%s\n' "$attach_out" | sed -n 's/.*\(\/Volumes\/.*\)$/\1/p' | head -n 1)"
if [ -z "$mount_point" ] || [ ! -d "$mount_point/Pesto.app" ]; then
  echo "The disk image did not mount Pesto.app" >&2
  exit 1
fi

echo "Mounted $dmg at $mount_point"
ls -la "$mount_point" || true
if [ -d "$mount_point/.background" ]; then
  ls -la "$mount_point/.background" || true
fi
if [ -f "$mount_point/.DS_Store" ]; then
  echo "Found .DS_Store"
else
  echo "No .DS_Store in the mounted volume"
fi
if [ ! -f "$mount_point/Pesto.app/Contents/Resources/icon.icns" ]; then
  echo "Pesto.app is missing its icon.icns" >&2
  exit 1
fi
echo "Pesto.app icon: $(ls -l "$mount_point/Pesto.app/Contents/Resources/icon.icns")"
echo "Applications item:"
ls -l "$mount_point/Applications" || true
file "$mount_point/Applications" || true
if [ -L "$mount_point/Applications" ]; then
  echo "Applications is still a bare symlink; Finder may draw an empty placeholder" >&2
  exit 1
fi

finder_ok=0
if command -v osascript >/dev/null 2>&1; then
  if osascript <<EOF
tell application "Finder"
  activate
  open POSIX file "$mount_point"
  delay 3
  set targetWindow to window of disk "Pesto"
  set current view of targetWindow to icon view
  set toolbar visible of targetWindow to false
  set statusbar visible of targetWindow to false
  set icon size of icon view options of targetWindow to 128
  -- Keep the bundled 660x440 content size. Finder bounds include the title bar.
  set bounds of targetWindow to {120, 120, 780, 588}
  delay 8
end tell
EOF
  then
    finder_ok=1
  else
    echo "Finder AppleScript did not configure the DMG window"
  fi
fi

if [ "$finder_ok" -eq 1 ] && command -v screencapture >/dev/null 2>&1; then
  bounds="$(osascript -e 'tell application "Finder" to get bounds of window of disk "Pesto"' || true)"
  echo "Finder bounds: $bounds"
  if screencapture -x "$out.window-full.png"; then
    # Crop to the Finder window when bounds are available.
    if [ -n "$bounds" ] && command -v python3 >/dev/null 2>&1; then
      python3 -m pip install --quiet --break-system-packages pillow >/dev/null 2>&1 || true
      python3 - "$out.window-full.png" "$out" "$bounds" <<'PY' || cp "$out.window-full.png" "$out"
import sys
from pathlib import Path

src, dest, bounds = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    from PIL import Image
except ImportError:
    Path(dest).write_bytes(Path(src).read_bytes())
    raise SystemExit(0)

nums = [int(part.strip()) for part in bounds.replace("{", "").replace("}", "").split(",")]
if len(nums) != 4:
    Path(dest).write_bytes(Path(src).read_bytes())
    raise SystemExit(0)
left, top, right, bottom = nums
image = Image.open(src)
# Retina screenshots are often 2x the point bounds.
scale = 2 if right * 2 <= image.size[0] + 2 and bottom * 2 <= image.size[1] + 2 else 1
crop = image.crop((left * scale, top * scale, right * scale, bottom * scale))
crop.save(dest)
PY
    else
      cp "$out.window-full.png" "$out"
    fi
    if [ -s "$out" ]; then
      note "finder-screenshot"
      rm -f "$out.window-full.png"
      exit 0
    fi
  fi
  echo "screencapture did not produce a window image"
fi

echo "Rendering a mockup of the DMG window because a Finder screenshot was not available"
python3 -m pip install --quiet --break-system-packages pillow
python3 - "$mount_point" "$out" <<'PY'
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

mount = Path(sys.argv[1])
dest = Path(sys.argv[2])
root = Path.cwd()
background = Image.open(root / "desktop/src-tauri/dmg/background@2x.png").convert("RGBA")
icon_path = mount / "Pesto.app/Contents/Resources/icon.icns"
app_icon = None
if icon_path.exists():
    try:
        app_icon = Image.open(icon_path).convert("RGBA")
    except Exception:
        app_icon = None
if app_icon is None:
    app_icon = Image.open(root / "desktop/src-tauri/icons/128x128@2x.png").convert("RGBA")
app_icon = app_icon.resize((256, 256), Image.Resampling.LANCZOS)

folder = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
draw = ImageDraw.Draw(folder)
draw.rounded_rectangle([24, 70, 232, 230], radius=18, fill=(92, 168, 214, 255))
draw.rounded_rectangle([24, 48, 110, 86], radius=10, fill=(92, 168, 214, 255))

def paste_center(base, image, xy):
    x = xy[0] * 2 - image.size[0] // 2
    y = xy[1] * 2 - image.size[1] // 2
    base.paste(image, (x, y), image)

paste_center(background, app_icon, (180, 198))
paste_center(background, folder, (480, 198))
label_font = ImageFont.truetype(
    "/System/Library/Fonts/Supplemental/Arial.ttf"
    if Path("/System/Library/Fonts/Supplemental/Arial.ttf").exists()
    else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    22,
)
draw = ImageDraw.Draw(background)
draw.text((360, 560), "Pesto", font=label_font, fill=(40, 40, 48, 255), anchor="mm")
draw.text((960, 560), "Applications", font=label_font, fill=(40, 40, 48, 255), anchor="mm")
background.convert("RGB").save(dest)
PY
note "mockup"
