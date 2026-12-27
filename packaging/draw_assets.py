"""Draws the app icon, the worn-paper texture and the tick in the HLRN style: python packaging/draw_assets.py [preview.png]"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

S = 1536
U = S / 100   # coordinates are 0..100
BLACK, RED, WHITE = (9, 9, 9), (178, 28, 32), (214, 205, 195)
OUT = Path(__file__).resolve().parents[1] / "ps5joystick" / "app" / "assets"


def blade(d, a, b, w, fat=0.45, rag=0.10, seed=0, n=26, fill=255):
    """A stroke sharp at both ends, with torn edges."""
    rng = np.random.default_rng(seed)
    a, b = np.array(a, float), np.array(b, float)
    v = b - a
    t = v / np.hypot(*v)
    m = np.array([-t[1], t[0]])
    left, right = [], []
    for s in np.linspace(0, 1, n):
        k = (s / fat) ** 0.55 if s < fat else ((1 - s) / (1 - fat)) ** 0.55
        c = a + v * s
        j = rng.normal(0, rag, 2) * w * (0 < s < 1)
        left.append(tuple((c + m * (w / 2 * k + j[0])) * U))
        right.append(tuple((c - m * (w / 2 * k + j[1])) * U))
    d.polygon(left + right[::-1], fill=fill)


def ring(d, r, w, start, end, seed, cx=50, cy=50):
    rng = np.random.default_rng(seed)
    n = 220
    out, inn = [], []
    wob = np.convolve(rng.normal(0, 1, n + 20), np.ones(7) / 7, "same")[10:n + 10]
    for i, s in enumerate(np.linspace(0, 1, n)):
        an = np.radians(start + (end - start) * s)
        k = min(1, (s / 0.10) ** 0.7, ((1 - s) / 0.22) ** 0.7) if 0 < s < 1 else 0
        k *= 0.82 + 0.25 * np.sin(s * 5 + 1)
        c = np.array([np.sin(an), -np.cos(an)])
        o, q = r + w / 2 * k + wob[i] * 0.55 * k, r - w / 2 * k + wob[-i] * 0.55 * k
        out.append(((cx + c[0] * o) * U, (cy + c[1] * o) * U))
        inn.append(((cx + c[0] * q) * U, (cy + c[1] * q) * U))
    d.polygon(out + inn[::-1], fill=255)


def smooth(points, n=14):
    """Closed Catmull-Rom curve through the points."""
    p, out = np.array(points, float), []
    for i in range(len(p)):
        a, b, c, e = p[i - 1], p[i], p[(i + 1) % len(p)], p[(i + 2) % len(p)]
        for t in np.linspace(0, 1, n, endpoint=False):
            out.append(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - e) * t * t + (3 * b - a - 3 * c + e) * t ** 3))
    return out


def gamepad(d, small):
    half = [(50, 36), (59, 36), (64, 32.5), (71, 34), (76, 42), (80.5, 57), (81, 68), (76.5, 72.5), (70.5, 68), (64, 59.5), (57, 58), (50, 58)]
    pts = half + [(100 - x, y) for x, y in half[::-1][1:-1]]
    rng = np.random.default_rng(6)
    k = 1.0 if small else 0.92
    body = [(((50 + (x - 50) * k) + rng.normal(0, 0 if small else 0.22)) * U, ((50 + (y - 51) * k) + rng.normal(0, 0 if small else 0.22)) * U)
            for x, y in smooth(pts)]
    d.polygon(body, fill=255)
    w = 6.5 if small else 4.4      # cross on the left, two cuts on the right
    blade(d, (28, 46), (43, 46), w, 0.5, 0.03, 3, fill=0)
    blade(d, (35.5, 38.5), (35.5, 53.5), w, 0.5, 0.03, 4, fill=0)
    blade(d, (58, 52), (71, 40), w, 0.5, 0.03, 5, fill=0)
    if not small:
        blade(d, (62, 55.5), (73, 45.5), w * 0.6, 0.5, 0.03, 7, fill=0)
        for a, b, s in (((24, 66), (15.5, 80), 1), ((76, 66), (84.5, 80), 2), ((32, 36), (28, 25), 8), ((68, 36), (72, 25), 9)):
            blade(d, a, b, 5, 0.3, 0.05, s)


def glitch(mask, seed, count, shift):
    a, rng = np.asarray(mask).copy(), np.random.default_rng(seed)
    for _ in range(count):
        y, h = int(rng.uniform(0.2, 0.8) * S), int(rng.uniform(0.006, 0.02) * S)
        a[y:y + h] = np.roll(a[y:y + h], int(rng.choice([-1, 1]) * rng.uniform(0.4, 1) * shift * U), axis=1)
    return Image.fromarray(a)


def icon(small=False):
    red, white = Image.new("L", (S, S)), Image.new("L", (S, S))
    ring(ImageDraw.Draw(red), 41, 11 if small else 7.5, 28, 338, 4)
    gamepad(ImageDraw.Draw(white), small)
    if not small:
        white, red = glitch(white, 3, 6, 2.6), glitch(red, 5, 6, 3)
    im = Image.new("RGBA", (S, S), BLACK + (255,))
    im.paste(RED, (0, 0), red)
    im.paste(WHITE, (0, 0), white)
    a = Image.new("L", (S, S))
    ImageDraw.Draw(a).rounded_rectangle((0, 0, S - 1, S - 1), int(S * 0.17), fill=255)
    im.putalpha(a)
    return im


def grunge(n=512):
    """Specks and cracks, tiles without a seam."""
    rng = np.random.default_rng(0x484C)
    a = np.zeros((n, n), "uint8")
    a[rng.integers(0, n, 9000), rng.integers(0, n, 9000)] = rng.integers(8, 42, 9000)
    for _ in range(7):
        x, y, way = rng.uniform(0, n), rng.uniform(0, n), rng.uniform(0, 6.28)
        for _ in range(int(rng.uniform(150, 410))):
            way += rng.uniform(-0.45, 0.45)
            x, y = (x + np.cos(way)) % n, (y + np.sin(way)) % n
            if rng.random() > 0.25:
                a[int(y) % n, int(x) % n] = rng.integers(12, 42)
    im = Image.new("RGBA", (n, n), (208, 199, 189, 0))
    im.putalpha(Image.fromarray(a))
    return im


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    big, small = icon(), icon(True)
    sizes = {n: (small if n <= 40 else big).resize((n, n), Image.LANCZOS) for n in (256, 128, 64, 48, 40, 32, 24, 20, 16)}
    sizes[256].save(OUT / "icon.ico", append_images=[v for k, v in sizes.items() if k != 256], sizes=[(k, k) for k in sizes])
    sizes[128].save(OUT / "icon.png")
    grunge().save(OUT / "grunge.png")
    tick = Image.new("RGBA", (64, 64))
    ImageDraw.Draw(tick).line([(13, 33), (26, 47), (51, 17)], fill=(240, 232, 224, 255), width=8, joint="curve")
    tick.resize((16, 16), Image.LANCZOS).save(OUT / "tick.png")
    if len(sys.argv) > 1:
        p = Image.new("RGB", (620, 360), (46, 46, 52))
        p.paste(big.resize((320, 320), Image.LANCZOS), (20, 20), big.resize((320, 320), Image.LANCZOS))
        x = 360
        for z in (64, 48, 32, 24, 16):
            p.paste(sizes[z], (x, 40), sizes[z])
            x += z + 12
        p.save(sys.argv[1])
