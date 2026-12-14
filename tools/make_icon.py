"""Draws the app icon and writes assets/icon.ico (16-256 px) and assets/icon.png (1024 px).

Style follows Apple's app-icon grid: a continuous-corner rounded square, one system blue,
one simple white symbol. Small sizes (16-32 px) use a simplified drawing so they stay
legible in the title bar and taskbar.

Run: python tools/make_icon.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets"
SS = 4  # supersampling factor

BLUE_TOP = (40, 150, 255)    # a slight top-to-bottom tone shift, as macOS icons have
BLUE_BOTTOM = (0, 110, 235)
WHITE = (255, 255, 255, 255)
GLYPH_BLUE = (0, 113, 236, 255)
SKY = (214, 233, 255, 255)


def squircle_mask(size, inset, n=5.0):
    """Superellipse ('continuous corners') mask, the shape of Apple app icons."""
    s = size * SS
    img = Image.new("L", (s, s), 0)
    r = (s - 2 * inset * SS) / 2
    c = s / 2
    pts = []
    for i in range(720):
        t = 2 * math.pi * i / 720
        ct, st = math.cos(t), math.sin(t)
        x = c + r * math.copysign(abs(ct) ** (2 / n), ct)
        y = c + r * math.copysign(abs(st) ** (2 / n), st)
        pts.append((x, y))
    ImageDraw.Draw(img).polygon(pts, fill=255)
    return img


def background(size, inset):
    s = size * SS
    grad = Image.new("RGBA", (s, s))
    d = ImageDraw.Draw(grad)
    for y in range(s):
        t = y / (s - 1)
        col = tuple(round(a + (b - a) * t) for a, b in zip(BLUE_TOP, BLUE_BOTTOM))
        d.line([(0, y), (s, y)], fill=col + (255,))
    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    out.paste(grad, (0, 0), squircle_mask(size, inset))
    return out


def full_glyph(img, size, inset):
    """Photo card with mountains and a sun, and an import arrow badge."""
    s = size * SS
    u = (s - 2 * inset * SS) / 100  # 1 unit = 1% of the icon body
    o = inset * SS
    P = lambda x, y: (o + x * u, o + y * u)  # noqa: E731

    # soft shadow under the card
    shadow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([*P(19, 23), *P(81, 73)], radius=8 * u, fill=(0, 40, 110, 90))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(3 * u)))

    d = ImageDraw.Draw(img)
    # card
    d.rounded_rectangle([*P(18, 20), *P(82, 70)], radius=8 * u, fill=WHITE)
    # picture area
    pic = [*P(24, 26), *P(76, 64)]
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle(pic, radius=4 * u, fill=255)
    scene = Image.new("RGBA", (s, s), SKY)
    sd = ImageDraw.Draw(scene)
    sd.ellipse([*P(60, 31), *P(70, 41)], fill=(255, 255, 255, 255))
    sd.polygon([P(20, 66), P(40, 40), P(56, 66)], fill=GLYPH_BLUE)
    sd.polygon([P(42, 66), P(60, 46), P(80, 66)], fill=(70, 160, 255, 255))
    img.paste(scene, (0, 0), mask)

    # badge: white circle with a blue down arrow, overlapping the card corner
    cx, cy, r = 70, 72, 15
    d.ellipse([*P(cx - r - 2.5, cy - r - 2.5), *P(cx + r + 2.5, cy + r + 2.5)], fill=GLYPH_BLUE)
    d.ellipse([*P(cx - r, cy - r), *P(cx + r, cy + r)], fill=WHITE)
    w = 3.4 * u
    d.line([P(cx, cy - 8), P(cx, cy + 6)], fill=GLYPH_BLUE, width=round(w))
    d.line([P(cx - 6.5, cy - 0.5), P(cx, cy + 6.5), P(cx + 6.5, cy - 0.5)], fill=GLYPH_BLUE, width=round(w), joint="curve")
    for x, y in (P(cx, cy + 6.5), P(cx, cy - 8)):
        d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=GLYPH_BLUE)


def small_glyph(img, size, inset):
    """For 16-32 px: just the photo card with one mountain, drawn bold."""
    s = size * SS
    u = (s - 2 * inset * SS) / 100
    o = inset * SS
    P = lambda x, y: (o + x * u, o + y * u)  # noqa: E731
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([*P(16, 22), *P(84, 78)], radius=9 * u, fill=WHITE)
    d.polygon([P(24, 70), P(44, 42), P(62, 70)], fill=GLYPH_BLUE)
    d.polygon([P(48, 70), P(62, 52), P(76, 70)], fill=(70, 160, 255, 255))
    d.ellipse([*P(60, 30), *P(72, 42)], fill=GLYPH_BLUE)


def render(size):
    small = size <= 32
    inset = 0 if small else size * 0.06   # big sizes keep a margin like the macOS grid
    img = background(size, inset)
    (small_glyph if small else full_glyph)(img, size, inset)
    return img.resize((size, size), Image.LANCZOS)


def main():
    OUT.mkdir(exist_ok=True)
    render(1024).save(OUT / "icon.png")
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    images = [render(s) for s in sizes]
    images[-1].save(OUT / "icon.ico", sizes=[(s, s) for s in sizes], append_images=images[:-1])
    print("wrote", OUT / "icon.png", "and", OUT / "icon.ico")


if __name__ == "__main__":
    main()
