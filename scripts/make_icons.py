"""Draw the Claude Watch home-screen icon: a terminal prompt with a notification dot.

Usage: python scripts/make_icons.py      (needs Pillow; writes web/icon-180.png, icon-192.png and icon-512.png)
"""
import os

from PIL import Image, ImageDraw

S = 1024
BG, INK, DOT = (27, 26, 24), (242, 240, 233), (229, 85, 62)
img = Image.new("RGB", (S, S), BG)
d = ImageDraw.Draw(img)
w = int(S * 0.08)
chevron = [(S * 0.24, S * 0.34), (S * 0.43, S * 0.52), (S * 0.24, S * 0.70)]
d.line(chevron, fill=INK, width=w, joint="curve")
for x, y in (chevron[0], chevron[2]):
    d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=INK)
d.rounded_rectangle([S * 0.50, S * 0.66, S * 0.78, S * 0.66 + w], radius=w / 2, fill=INK)
r = S * 0.095
cx, cy = S * 0.74, S * 0.30
d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=DOT)

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
for size in (180, 192, 512):
    img.resize((size, size), Image.LANCZOS).save(os.path.join(out, f"icon-{size}.png"), optimize=True)
print("icons written to", out)
