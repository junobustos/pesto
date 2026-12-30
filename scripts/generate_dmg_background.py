"""Render the macOS DMG installer background at 1x and 2x.

The committed PNGs are the source of truth for the disk image window.
Regenerate from the repository root with Pillow installed:

    python3 scripts/generate_dmg_background.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "desktop" / "src-tauri" / "dmg"
ICON_PATH = ROOT / "desktop" / "src-tauri" / "icons" / "128x128@2x.png"

WINDOW = (660, 440)
APP_POS = (180, 198)
FOLDER_POS = (480, 198)
ICON_SIZE = 128

PAPER = (247, 244, 238, 255)
INK = (40, 40, 48, 255)
MUTED = (111, 106, 98, 255)
LINE = (229, 222, 212, 255)
INDIGO = (88, 96, 176, 255)
CORAL = (248, 112, 96, 255)
TEAL = (40, 152, 168, 255)

SERIF = "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"
SANS = "/usr/share/fonts/truetype/macos/Inter-Regular.ttf"
SANS_MED = "/usr/share/fonts/truetype/macos/Inter-Medium.ttf"

DRAG_HINT = "Drag to Applications"
FIRST_OPEN = (
    "First open: if macOS blocks Pesto, go to System Settings, "
    "Privacy & Security, and click Open Anyway."
)


def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size=size)


def _center_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int, int],
) -> None:
    draw.text(xy, text, font=font, fill=fill, anchor="mm")


def render(scale: int) -> Image.Image:
    width, height = WINDOW[0] * scale, WINDOW[1] * scale
    image = Image.new("RGBA", (width, height), PAPER)
    draw = ImageDraw.Draw(image)

    # Quiet paper bands keep the window from looking flat without decoration.
    for y in range(height):
        t = y / max(height - 1, 1)
        lift = int(6 * (1 - abs(t - 0.38) / 0.62))
        if lift <= 0:
            continue
        shade = (
            min(255, PAPER[0] + lift),
            min(255, PAPER[1] + lift),
            min(255, PAPER[2] + lift),
            255,
        )
        draw.line([(0, y), (width, y)], fill=shade)

    title_font = _font(SERIF, 28 * scale)
    hint_font = _font(SANS_MED, 13 * scale)
    note_font = _font(SANS, 12 * scale)

    _center_text(draw, "Pesto", (width // 2, 46 * scale), title_font, INK)

    rule_y = 72 * scale
    rule_w = 36 * scale
    draw.line(
        [(width // 2 - rule_w, rule_y), (width // 2 + rule_w, rule_y)],
        fill=LINE,
        width=max(1, scale),
    )
    # Three short ticks echo the app mark without drawing a second logo.
    tick_y = 72 * scale
    for dx, color in ((-18, CORAL), (0, TEAL), (18, INDIGO)):
        cx = width // 2 + dx * scale
        draw.ellipse(
            [
                cx - 2 * scale,
                tick_y - 2 * scale,
                cx + 2 * scale,
                tick_y + 2 * scale,
            ],
            fill=color,
        )

    app_x, app_y = APP_POS[0] * scale, APP_POS[1] * scale
    folder_x = FOLDER_POS[0] * scale
    mid_x = (app_x + folder_x) // 2
    mid_y = app_y

    arrow_left = app_x + 78 * scale
    arrow_right = folder_x - 78 * scale
    shaft_y = mid_y - 10 * scale
    draw.line(
        [(arrow_left, shaft_y), (arrow_right - 8 * scale, shaft_y)],
        fill=INDIGO,
        width=max(2, 2 * scale),
    )
    head = 7 * scale
    draw.polygon(
        [
            (arrow_right, shaft_y),
            (arrow_right - head, shaft_y - head + scale),
            (arrow_right - head, shaft_y + head - scale),
        ],
        fill=INDIGO,
    )
    _center_text(draw, DRAG_HINT, (mid_x, mid_y + 16 * scale), hint_font, MUTED)

    note_y = 404 * scale
    max_note_width = width - 56 * scale
    if draw.textlength(FIRST_OPEN, font=note_font) <= max_note_width:
        _center_text(draw, FIRST_OPEN, (width // 2, note_y), note_font, MUTED)
    else:
        first = "First open: if macOS blocks Pesto, go to System Settings,"
        second = "Privacy & Security, and click Open Anyway."
        _center_text(draw, first, (width // 2, note_y - 8 * scale), note_font, MUTED)
        _center_text(draw, second, (width // 2, note_y + 8 * scale), note_font, MUTED)

    return image.convert("RGB")


def write_backgrounds() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    one = render(1)
    two = render(2)
    one_path = OUT_DIR / "background.png"
    two_path = OUT_DIR / "background@2x.png"
    one.save(one_path, format="PNG", dpi=(72, 72), optimize=True)
    two.save(two_path, format="PNG", dpi=(144, 144), optimize=True)


def write_mockup(path: Path) -> None:
    background = render(2)
    icon = Image.open(ICON_PATH).convert("RGBA")
    icon = icon.resize((ICON_SIZE * 2, ICON_SIZE * 2), Image.Resampling.LANCZOS)
    folder = _applications_folder(ICON_SIZE * 2)
    for image, pos in ((icon, APP_POS), (folder, FOLDER_POS)):
        x = pos[0] * 2 - image.size[0] // 2
        y = pos[1] * 2 - image.size[1] // 2
        background.paste(image, (x, y), image)
    draw = ImageDraw.Draw(background)
    label_font = _font(SANS, 22)
    _center_text(
        draw, "Pesto", (APP_POS[0] * 2, (APP_POS[1] + 82) * 2), label_font, INK
    )
    _center_text(
        draw,
        "Applications",
        (FOLDER_POS[0] * 2, (FOLDER_POS[1] + 82) * 2),
        label_font,
        INK,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    background.save(path, format="PNG")


def _applications_folder(size: int) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = size // 10
    tab_h = size // 7
    body = [margin, margin + tab_h, size - margin, size - margin]
    tab = [margin, margin + tab_h // 2, margin + size // 3, margin + tab_h + 4]
    fill = (92, 168, 214, 255)
    edge = (58, 126, 176, 255)
    draw.rounded_rectangle(tab, radius=size // 18, fill=fill, outline=edge)
    draw.rounded_rectangle(body, radius=size // 14, fill=fill, outline=edge)
    inset = size // 5
    draw.rounded_rectangle(
        [inset, size // 2 - size // 12, size - inset, size // 2 + size // 5],
        radius=size // 20,
        fill=(232, 244, 252, 255),
    )
    return image


def main() -> None:
    write_backgrounds()
    mockup = ROOT / ".cache" / "dmg-background-mockup.png"
    write_mockup(mockup)
    print(f"Wrote {OUT_DIR / 'background.png'}")
    print(f"Wrote {OUT_DIR / 'background@2x.png'}")
    print(f"Wrote {mockup}")


if __name__ == "__main__":
    main()
