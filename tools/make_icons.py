"""Generate the PWA icons (run once: python tools/make_icons.py)."""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "static" / "icons"
NAVY, WHITE, ACCENT = (18, 53, 91), (255, 255, 255), (255, 176, 32)


def bus(draw: ImageDraw.ImageDraw, cx: float, cy: float, w: float) -> None:
    """A simple front-view bus glyph centred on (cx, cy) with width w."""
    h = w * 1.05
    x0, y0 = cx - w / 2, cy - h / 2
    r = w * 0.14
    draw.rounded_rectangle([x0, y0, x0 + w, y0 + h * 0.86], r, fill=WHITE)
    m = w * 0.1
    draw.rounded_rectangle([x0 + m, y0 + h * 0.12, x0 + w - m, y0 + h * 0.48], r * 0.5, fill=NAVY)
    draw.rectangle([x0 + m, y0 + h * 0.04, x0 + w - m, y0 + h * 0.08], fill=ACCENT)
    lr = w * 0.075
    for lx in (x0 + w * 0.22, x0 + w * 0.78):
        draw.ellipse([lx - lr, y0 + h * 0.64 - lr, lx + lr, y0 + h * 0.64 + lr], fill=ACCENT)
    ww = w * 0.16
    for wx in (x0 + w * 0.12, x0 + w * 0.72):
        draw.rounded_rectangle([wx, y0 + h * 0.8, wx + ww, y0 + h], ww * 0.3, fill=WHITE)


def icon(size: int, maskable: bool = False, scale: int = 4) -> Image.Image:
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if maskable:
        d.rectangle([0, 0, s, s], fill=NAVY)          # full bleed; glyph inside 80 % safe zone
        bus(d, s / 2, s / 2, s * 0.42)
    else:
        d.rounded_rectangle([0, 0, s - 1, s - 1], s * 0.22, fill=NAVY)
        bus(d, s / 2, s / 2, s * 0.56)
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    icon(192).save(OUT / "icon-192.png")
    icon(512).save(OUT / "icon-512.png")
    icon(512, maskable=True).save(OUT / "icon-maskable-512.png")
    icon(180, maskable=True).convert("RGB").save(OUT / "apple-touch-icon.png")
    print("Icons written to", OUT)
