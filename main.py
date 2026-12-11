#!/usr/bin/env python3
"""One Image: The Fridge at 3 A.M.

A program that draws one PNG image - the inside of a fridge at 3 a.m.,
where the food is living its secret night life - using only the Python
standard library.

The scene, one joke, readable in two seconds: the pickles are holding
a secret poker game on the middle shelf. The dealer pickle wears a
visor, the left pickle is sweating over a bad hand, the right pickle
in sunglasses is sitting on a mountain of chips, and a fourth pickle
peeks over the table hiding behind its cards. The fridge bulb glows
warm against the dark; a little wall clock reads 3:00.

Everything is drawn by a small hand-rolled rasterizer (spans, ellipses,
polygons, gradients) into an RGB framebuffer, then encoded as PNG by a
hand-rolled encoder (zlib + struct). No third-party imports, no network,
no wall-clock reads, no unseeded randomness: a fixed seed drives every
"random" choice, so two runs produce byte-identical output.

Usage: python3 main.py
Writes entry.png to MAKEFUN_OUTPUT_DIR, else OUTPUT_DIR, else /output.
"""

import math
import os
import random
import struct
import zlib

W, H = 1024, 1024
OUT_NAME = "entry.png"
SEED = 20261211

rng = random.Random(SEED)
buf = bytearray(W * H * 3)

# Per-row background gradient colour, computed once; the bulb glow
# blends against it.
BG = []


def _lerp(a, b, t):
    return int(a + (b - a) * t)


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


# ---------------------------------------------------------------- rasterizer

def span(y, x0, x1, r, g, b, a=1.0):
    """Fill a horizontal run of pixels on row y (opaque or alpha-blended)."""
    if y < 0 or y >= H:
        return
    x0 = int(math.ceil(x0))
    x1 = int(math.floor(x1))
    if x0 < 0:
        x0 = 0
    if x1 > W - 1:
        x1 = W - 1
    if x1 < x0:
        return
    n = x1 - x0 + 1
    i = (y * W + x0) * 3
    if a >= 1.0:
        buf[i:i + n * 3] = bytes((r, g, b)) * n
    elif a > 0.0:
        ia = 1.0 - a
        for k in range(n):
            j = i + k * 3
            buf[j] = int(buf[j] * ia + r * a)
            buf[j + 1] = int(buf[j + 1] * ia + g * a)
            buf[j + 2] = int(buf[j + 2] * ia + b * a)


def rect(x0, y0, x1, y1, r, g, b, a=1.0):
    y0 = int(math.floor(y0))
    y1 = int(math.ceil(y1))
    for y in range(max(0, y0), min(H - 1, y1) + 1):
        span(y, x0, x1, r, g, b, a)


def ellipse(cx, cy, rx, ry, r, g, b, a=1.0):
    if rx <= 0 or ry <= 0:
        return
    y0 = max(0, int(math.floor(cy - ry)))
    y1 = min(H - 1, int(math.ceil(cy + ry)))
    for y in range(y0, y1 + 1):
        dy = (y - cy) / ry
        q = 1.0 - dy * dy
        if q <= 0:
            continue
        dx = rx * math.sqrt(q)
        span(y, cx - dx, cx + dx, r, g, b, a)


def circle(cx, cy, rad, r, g, b, a=1.0):
    ellipse(cx, cy, rad, rad, r, g, b, a)


def poly(pts, r, g, b, a=1.0):
    """Scanline fill of a polygon (even-odd)."""
    if not pts:
        return
    ys = [p[1] for p in pts]
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(H - 1, int(math.ceil(max(ys))))
    n = len(pts)
    for y in range(y0, y1 + 1):
        xs = []
        for i in range(n):
            x0, y0p = pts[i]
            x1, y1p = pts[(i + 1) % n]
            if (y0p <= y < y1p) or (y1p <= y < y0p):
                xs.append(x0 + (y - y0p) * (x1 - x0) / (y1p - y0p))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            span(y, xs[i], xs[i + 1], r, g, b, a)


def line(x0, y0, x1, y1, w, r, g, b, a=1.0):
    dx = x1 - x0
    dy = y1 - y0
    L = math.hypot(dx, dy) or 1.0
    nx = -dy / L * w / 2.0
    ny = dx / L * w / 2.0
    poly([(x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
          (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)], r, g, b, a)


def rrect(x0, y0, x1, y1, rad, r, g, b, a=1.0):
    rad = min(rad, (x1 - x0) / 2.0, (y1 - y0) / 2.0)
    rect(x0 + rad, y0, x1 - rad, y1, r, g, b, a)
    rect(x0, y0 + rad, x1, y1 - rad, r, g, b, a)
    circle(x0 + rad, y0 + rad, rad, r, g, b, a)
    circle(x1 - rad, y0 + rad, rad, r, g, b, a)
    circle(x0 + rad, y1 - rad, rad, r, g, b, a)
    circle(x1 - rad, y1 - rad, rad, r, g, b, a)


def rot(x, y, cx, cy, ang):
    c = math.cos(ang)
    s = math.sin(ang)
    return (cx + (x - cx) * c - (y - cy) * s,
            cy + (x - cx) * s + (y - cy) * c)


def rrect_rot(cx, cy, w, h, ang):
    """Corners of a rotated rectangle, for poly()."""
    hw, hh = w / 2.0, h / 2.0
    pts = [(cx - hw, cy - hh), (cx + hw, cy - hh),
           (cx + hw, cy + hh), (cx - hw, cy + hh)]
    return [rot(x, y, cx, cy, ang) for x, y in pts]


def glow(cx, cy, rx, ry, r, g, b, max_a, steps=18):
    """Warm light falloff, drawn as opaque rings blended against the
    background gradient (fast slice fills, no per-pixel alpha loop)."""
    for s in range(steps, 0, -1):
        t = s / steps
        a = max_a * (1.0 - t) ** 1.6
        if a <= 0.003:
            continue
        rxt, ryt = rx * t, ry * t
        y0 = max(0, int(math.floor(cy - ryt)))
        y1 = min(H - 1, int(math.ceil(cy + ryt)))
        for y in range(y0, y1 + 1):
            dy = (y - cy) / ryt
            q = 1.0 - dy * dy
            if q <= 0:
                continue
            dx = rxt * math.sqrt(q)
            br, bgc, bb = BG[y]
            span(y, cx - dx, cx + dx,
                 _lerp(br, r, a), _lerp(bgc, g, a), _lerp(bb, b, a), 1.0)


# ---------------------------------------------------------------- PNG encoder

def _chunk(typ, data):
    return (struct.pack(">I", len(data)) + typ + data +
            struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))


def write_png(path):
    raw = bytearray()
    prev = bytes(W * 3)
    for y in range(H):
        row = bytes(buf[y * W * 3:(y + 1) * W * 3])
        if y == 0:
            raw.append(0)
            raw += row
        else:
            raw.append(2)  # Up filter
            raw += bytes((c - p) & 0xFF for c, p in zip(row, prev))
        prev = row
    comp = zlib.compress(bytes(raw), 9)
    ihdr = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n"
    png += _chunk(b"IHDR", ihdr)
    png += _chunk(b"IDAT", comp)
    png += _chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ---------------------------------------------------------------- env chain

def output_dir():
    for name in ("MAKEFUN_OUTPUT_DIR", "OUTPUT_DIR"):
        v = os.environ.get(name)
        if v and v.strip():
            return v.strip()
    return "/output"

# ---------------------------------------------------------------- palette

GREEN = (86, 158, 58)        # pickle body
GREEN_DK = (56, 116, 36)     # pickle shade
GREEN_LT = (122, 192, 82)    # pickle highlight
BUMP = (68, 134, 44)
CARD = (246, 245, 238)
RED_PIP = (198, 48, 48)
BLACK_PIP = (30, 30, 36)
GOLD = (212, 164, 60)
GOLD_LT = (234, 192, 92)
WOOD = (122, 82, 48)
WOOD_DK = (92, 60, 34)
WOOD_LT = (140, 98, 58)


# ---------------------------------------------------------------- scene pieces

def shelf(y, x0=60, x1=964):
    """A fridge shelf: light top edge, body, dark underside."""
    rect(x0, y, x1, y + 2, 96, 114, 146)
    rect(x0, y + 2, x1, y + 14, 58, 72, 98)
    rect(x0, y + 14, x1, y + 20, 14, 18, 30)


def moon(cx, cy):
    circle(cx, cy, 26, 226, 230, 196, 0.9)
    br, bgc, bb = BG[int(cy)]
    circle(cx + 13, cy - 8, 24, br, bgc, bb, 1.0)


def clock(cx, cy):
    circle(cx, cy, 62, 200, 220, 255, 0.05)
    circle(cx, cy, 46, 150, 160, 180)
    circle(cx, cy, 40, 18, 26, 42)
    for k in range(12):
        a = k * math.pi / 6.0
        x0 = cx + 33 * math.sin(a)
        y0 = cy - 33 * math.cos(a)
        x1 = cx + 38 * math.sin(a)
        y1 = cy - 38 * math.cos(a)
        line(x0, y0, x1, y1, 2, 200, 205, 215)
    # 3:00 - hour hand points right (3), minute hand points up (12).
    line(cx, cy, cx + 26, cy, 5, 232, 236, 246)
    line(cx, cy, cx, cy - 32, 4, 232, 236, 246)
    circle(cx, cy, 4, 232, 236, 246)


def eye(x, y, r, lx, ly):
    """One googly eye; (lx, ly) is the look direction, unit-ish."""
    circle(x, y, r, 250, 250, 245)
    px = x + lx * r * 0.45
    py = y + ly * r * 0.45
    circle(px, py, r * 0.5, 18, 18, 22)
    circle(px - r * 0.18, py - r * 0.18, r * 0.16, 255, 255, 255)


def pickle(cx, cy, w, h, ang, look=(0, 0.3), visor=False, shades=False,
           sweat=False, brows=None, mouth="smile"):
    """A pickle character. (cx, cy) is body centre; ang tilts it.
    Local frame: body spans -h/2..h/2 vertically, eyes near the top."""
    hw, hh = w / 2.0, h / 2.0
    # Body: rotated capsule (rect + two end circles).
    poly(rrect_rot(cx, cy, w, h, ang), *GREEN)
    top = rot(cx, cy - hh + hw * 0.45, cx, cy, ang)
    bot = rot(cx, cy + hh - hw * 0.45, cx, cy, ang)
    circle(top[0], top[1], hw * 0.98, *GREEN)
    circle(bot[0], bot[1], hw * 0.98, *GREEN)
    # Highlight stripe down the lit side.
    hl = rot(cx - hw * 0.42, cy - hh * 0.5, cx, cy, ang)
    hl2 = rot(cx - hw * 0.42, cy + hh * 0.4, cx, cy, ang)
    line(hl[0], hl[1], hl2[0], hl2[1], 9, *GREEN_LT, a=0.55)
    # Bumps along both edges, fixed-seed jitter.
    for side in (-1, 1):
        for i in range(6):
            ly = -hh * 0.62 + i * hh * 0.25 + rng.uniform(-4, 4)
            lx = side * (hw - 7) + rng.uniform(-3, 3)
            bx, by = rot(cx + lx, cy + ly, cx, cy, ang)
            circle(bx, by, 6.5, *BUMP)
    # Eyes.
    ey = cy - hh + 34
    ex1, ey1 = rot(cx - 19, ey, cx, cy, ang)
    ex2, ey2 = rot(cx + 19, ey, cx, cy, ang)
    if shades:
        # Cool black sunglasses.
        for ex, eyy in ((ex1, ey1), (ex2, ey2)):
            poly(rrect_rot(ex, eyy, 34, 20, ang), 12, 12, 14)
            line(ex - 12, eyy - 4, ex - 4, eyy - 8, 2, 220, 220, 220, a=0.8)
        bx, by = rot(cx, ey, cx, cy, ang)
        line(ex1 + 14, ey1, ex2 - 14, ey2, 3, 12, 12, 14)
    else:
        eye(ex1, ey1, 13, look[0], look[1])
        eye(ex2, ey2, 13, look[0], look[1])
    # Eyebrows, if given: ((x1,y1,x2,y2), ...) in local coords.
    if brows:
        for (bx0, by0, bx1, by1) in brows:
            p0 = rot(cx + bx0, cy + by0, cx, cy, ang)
            p1 = rot(cx + bx1, cy + by1, cx, cy, ang)
            line(p0[0], p0[1], p1[0], p1[1], 4, 30, 60, 20)
    # Visor cap.
    if visor:
        cap = rot(cx, cy - hh + 12, cx, cy, ang)
        ellipse(cap[0], cap[1], hw + 4, 20, 44, 92, 28)
        brim = [rot(x, y, cx, cy, ang) for x, y in
                ((cx - hw - 6, cy - hh + 16), (cx + hw + 6, cy - hh + 16),
                 (cx + hw + 2, cy - hh + 30), (cx - hw - 2, cy - hh + 30))]
        poly(brim, 44, 92, 28)
    # Mouth.
    mx, my = rot(cx, cy - hh + 78, cx, cy, ang)
    if mouth == "smile":
        p0 = rot(cx - 12, cy - hh + 74, cx, cy, ang)
        p1 = rot(cx, cy - hh + 82, cx, cy, ang)
        p2 = rot(cx + 12, cy - hh + 74, cx, cy, ang)
        line(p0[0], p0[1], p1[0], p1[1], 3, 30, 60, 20)
        line(p1[0], p1[1], p2[0], p2[1], 3, 30, 60, 20)
    elif mouth == "flat":
        p0 = rot(cx - 12, cy - hh + 78, cx, cy, ang)
        p1 = rot(cx + 12, cy - hh + 78, cx, cy, ang)
        line(p0[0], p0[1], p1[0], p1[1], 3, 30, 60, 20)
    elif mouth == "smirk":
        p0 = rot(cx - 12, cy - hh + 76, cx, cy, ang)
        p1 = rot(cx + 2, cy - hh + 80, cx, cy, ang)
        p2 = rot(cx + 13, cy - hh + 72, cx, cy, ang)
        line(p0[0], p0[1], p1[0], p1[1], 3, 30, 60, 20)
        line(p1[0], p1[1], p2[0], p2[1], 3, 30, 60, 20)
    elif mouth == "open":
        ellipse(mx, my + 2, 11, 8, 58, 28, 26)
    # Sweat drop of nerves.
    if sweat:
        sx, sy = rot(cx + hw + 2, cy - hh + 22, cx, cy, ang)
        circle(sx, sy + 6, 7, 120, 180, 230)
        poly([(sx - 6, sy + 4), (sx + 6, sy + 4), (sx, sy - 8)], 120, 180, 230)
        circle(sx - 2, sy + 4, 2, 200, 230, 250)


def card(cx, cy, ang, face):
    """One playing card, 46x64, face 'red' (diamond) or 'black' (club)."""
    poly(rrect_rot(cx, cy, 50, 68, ang), 60, 60, 66)
    poly(rrect_rot(cx, cy, 46, 64, ang), *CARD)
    px, py = rot(cx, cy, cx, cy, ang)
    if face == "red":
        poly([(px, py - 13), (px + 10, py), (px, py + 13), (px - 10, py)],
             *RED_PIP)
        qx, qy = rot(cx - 14, cy - 22, cx, cy, ang)
        poly([(qx, qy - 5), (qx + 4, qy), (qx, qy + 5), (qx - 4, qy)],
             *RED_PIP)
    else:
        for dx, dy in ((-6, 3), (6, 3), (0, -6)):
            qx, qy = rot(cx + dx, cy + dy, cx, cy, ang)
            circle(qx, qy, 5.5, *BLACK_PIP)
        qx, qy = rot(cx, cy + 12, cx, cy, ang)
        line(qx, qy - 2, qx, qy + 6, 3, *BLACK_PIP)


def card_fan(cx, cy, faces=("red", "black", "red")):
    for i, face in enumerate(faces):
        ang = (i - 1) * 0.32
        ox = (i - 1) * 22
        card(cx + ox, cy - abs(i - 1) * -6, ang, face)


def chip(x, y, colour):
    ellipse(x, y, 30, 9, *colour)
    ellipse(x, y, 21, 6, _lerp(colour[0], 255, 0.25),
            _lerp(colour[1], 255, 0.25), _lerp(colour[2], 255, 0.25))
    rect(x - 30, y - 1, x - 22, y + 1, 240, 240, 235)
    rect(x + 22, y - 1, x + 30, y + 1, 240, 240, 235)


def chip_stack(x, y, colours, n=5):
    for i in range(n):
        chip(x, y - i * 8, colours[i % len(colours)])


def coin(x, y):
    circle(x, y, 10, *GOLD)
    circle(x, y, 6, *GOLD_LT)


def arm(x0, y0, x1, y1):
    line(x0, y0, x1, y1, 11, *GREEN_DK)
    circle(x1, y1, 6, *GREEN_DK)

# ---------------------------------------------------------------- the scene

def draw_scene():
    global BG
    # Background: cold vertical gradient, dark at the bottom.
    BG = []
    for y in range(H):
        t = y / (H - 1)
        c = (_lerp(16, 5, t), _lerp(24, 7, t), _lerp(44, 14, t))
        BG.append(c)
        buf[y * W * 3:(y + 1) * W * 3] = bytes(c) * W

    # Fridge walls and door frame.
    rect(26, 0, 72, H, 20, 31, 54)
    rect(952, 0, 998, H, 20, 31, 54)
    rect(72, 0, 75, H, 38, 56, 90, a=0.6)
    rect(949, 0, 952, H, 38, 56, 90, a=0.6)
    rect(0, 0, 26, H, 8, 10, 18)
    rect(998, 0, W, H, 8, 10, 18)
    rect(0, 0, W, 34, 8, 10, 18)

    # Fridge bulb: warm glow against the dark, and its cone of light.
    glow(512, 100, 470, 360, 255, 214, 130, 0.50, steps=48)
    # Feathered cone of light: nested trapezoids, each wider and fainter.
    for k in range(5, 0, -1):
        wdt = 20 + (5 - k) * 26
        poly([(512 - wdt, 104), (512 + wdt, 104),
              (512 + 248 + (5 - k) * 22, 720),
              (512 - 248 - (5 - k) * 22, 720)],
             255, 214, 130, a=0.012)
    rect(505, 34, 519, 60, 40, 44, 54)
    rect(488, 34, 536, 56, 40, 44, 54)
    circle(512, 80, 24, 255, 248, 220)
    circle(512, 80, 14, 255, 252, 240)

    # Night cues: a crescent moon sticker and a clock reading 3:00.
    moon(150, 150)
    clock(852, 132)

    # Top shelf: ordinary food, asleep in the dark.
    shelf(300)
    # Milk carton.
    poly([(150, 196), (190, 180), (230, 196)], 148, 152, 162)
    rrect(150, 196, 230, 300, 8, 148, 152, 162)
    rect(176, 182, 204, 198, 70, 110, 160)
    rect(150, 240, 230, 272, 88, 128, 178)
    # Egg carton.
    rrect(300, 262, 430, 300, 6, 118, 112, 102)
    for ex in range(315, 420, 20):
        circle(ex, 258, 9, 118, 112, 102)
    # Jam jar.
    rrect(600, 222, 680, 300, 10, 96, 32, 36)
    rect(608, 208, 672, 224, 150, 140, 120)
    rect(612, 252, 668, 282, 198, 188, 168)
    # Bottle.
    rrect(762, 210, 808, 300, 8, 28, 68, 42)
    rect(776, 186, 794, 212, 28, 68, 42)
    rect(774, 178, 796, 188, 118, 98, 58)

    # The dealer pickle, behind the table, visor on, poker face on.
    pickle(512, 545, 84, 150, 0.0, look=(0, 0.3), visor=True,
           mouth="flat",
           brows=((-30, -62, -10, -68), (10, -58, 30, -58)))

    # Middle shelf front face; the table sits on it.
    shelf(745)

    # The poker table: a round wooden board.
    ellipse(512, 655, 330, 100, *WOOD_DK)
    ellipse(512, 650, 330, 98, *WOOD)
    ellipse(512, 648, 300, 86, *WOOD_LT)
    # Pool of warm light on the table.
    ellipse(512, 650, 300, 86, 255, 214, 130, a=0.10)

    # The pot: an ace, two chip stacks, loose coins.
    card(512, 598, 0.15, "red")
    chip_stack(468, 628, [(198, 52, 52), (52, 92, 198), (235, 235, 228)], 4)
    chip_stack(556, 628, [(52, 158, 92), (52, 92, 198)], 4)
    coin(500, 650)
    coin(528, 654)
    coin(542, 642)
    # The dealer's deck, face down.
    for i in range(3):
        poly(rrect_rot(585 + i * 2, 588 - i * 2, 46, 64, 0.2), 150, 50, 50)
    poly(rrect_rot(591, 582, 46, 64, 0.2), 168, 58, 58)

    # Shadows where the players sit.
    ellipse(330, 738, 70, 12, 0, 0, 0, a=0.25)
    ellipse(694, 738, 70, 12, 0, 0, 0, a=0.25)
    ellipse(512, 828, 62, 10, 0, 0, 0, a=0.30)

    # Left pickle: sweating over a bad hand, cards fanned.
    pickle(330, 640, 92, 200, -0.24, look=(1, 0.2), sweat=True,
           mouth="flat",
           brows=((-32, -56, -12, -64), (12, -64, 32, -56)))
    arm(352, 690, 392, 716)
    card_fan(330, 700, ("red", "black", "red"))

    # Right pickle: sunglasses, smirk, sitting on a mountain of chips.
    pickle(694, 640, 92, 200, 0.24, shades=True, mouth="smirk")
    arm(672, 690, 636, 714)
    chip_stack(700, 700, [(198, 52, 52), (235, 235, 228), (52, 92, 198)], 7)
    chip_stack(742, 706, [(52, 158, 92), (212, 164, 60)], 5)

    # Fourth pickle: peeking over the table from the front, hiding
    # behind its cards, eyes wide.
    pickle(512, 745, 100, 150, 0.0, look=(0, 0.2), mouth="open",
           brows=((-32, -58, -12, -64), (12, -64, 32, -58)))
    card_fan(452, 712, ("black", "red", "black"))

    # Bottom shelf with a couple of dim jars, then the fridge floor.
    shelf(940)
    rrect(280, 880, 350, 940, 8, 70, 50, 60)
    rect(300, 866, 330, 880, 120, 110, 100)
    poly(rrect_rot(700, 925, 90, 34, 0.5), 40, 60, 50)
    rect(0, 980, W, H, 3, 4, 8)

    # Cold-air wisps drifting up from the bottom.
    for k in range(3):
        cx0 = 300 + k * 200
        for t in range(0, 101, 2):
            x = cx0 + 18 * math.sin(t / 100.0 * 2 * math.pi * 1.5 + k)
            y = 860 + t * 0.8
            circle(x, y, 5, 200, 220, 240, 0.04)

    # Vignette: the dark fridge closes in at the corners.
    for cx, cy in ((0, 0), (W, 0), (0, H), (W, H)):
        circle(cx, cy, 430, 0, 0, 0, a=0.25)


def main():
    import hashlib
    out = output_dir()
    os.makedirs(out, exist_ok=True)
    draw_scene()
    path = os.path.join(out, OUT_NAME)
    n = write_png(path)
    h = hashlib.sha256(open(path, "rb").read()).hexdigest()
    print(f"wrote {path}: {n} bytes, {W}x{H}, sha256 {h}")


if __name__ == "__main__":
    main()
