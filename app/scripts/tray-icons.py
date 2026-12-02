#!/usr/bin/env python3
"""Draw the menu-bar (tray) icons of Agents Balancer: SVG sources plus PNGs, no dependencies.

    python3 app/scripts/tray-icons.py            # writes app/src-tauri/icons/tray/*.{svg,png}
    python3 app/scripts/tray-icons.py --sheet D  # also a comparison sheet (SVG) in D

The mark is the seesaw, simplified for 16-18 pt: a thick beam, one heavy disc, one light disc and
a fulcrum, with clear gaps so the parts do not merge. States are told apart by shape:

    calm     level beam
    waiting  beam tilts toward the heavy disc (work is queued)
    away     heavy disc is hollow (away / night work is running)
    alert    a red dot, the only colour (memory, swap or disk at risk)

Geometry is in a 36x36 unit box, i.e. @2x pixels of an 18x18 pt status item. The same shapes go
to the .svg (vector source) and to the .png (8x8 supersampled), so the two always agree.
"""
from __future__ import annotations

import argparse
import base64
import math
import struct
import sys
import zlib
from pathlib import Path

SIZE = 36  # units = @2x pixels
RED = (255, 59, 48)  # macOS system red
LIGHT_INK = (241, 239, 232)  # Windows / Linux trays are mostly dark

# ---------------------------------------------------------------- shapes
# ("disc", cx, cy, r) | ("ring", cx, cy, r, width) | ("bar", x1, y1, x2, y2, width) | ("poly", [(x, y), ...])


def _rot(p, c, a):
    s, co = math.sin(a), math.cos(a)
    dx, dy = p[0] - c[0], p[1] - c[1]
    return (c[0] + dx * co - dy * s, c[1] + dx * s + dy * co)


def _rotate(shape, c, a):
    k = shape[0]
    if k in ("disc", "ring"):
        x, y = _rot(shape[1:3], c, a)
        return (k, x, y, *shape[3:])
    if k == "bar":
        p, q = _rot(shape[1:3], c, a), _rot(shape[3:5], c, a)
        return ("bar", *p, *q, shape[5])
    return ("poly", [_rot(p, c, a) for p in shape[1]])


def design(*, beam_y=21.0, beam_w=4.0, x0=3.0, x1=33.0, heavy=(10.0, 6.5), light=((27.0, 3.6),),
           gap=1.6, fulcrum=(18.0, 6.0, 8.0), centered=False, tilt_deg=13.0):
    """Return a function state -> list of shapes (ink) and list of holes."""

    def build(state: str):
        top = beam_y - beam_w / 2
        hx, hr = heavy
        if centered:
            hy = beam_y
        else:
            hy = top - gap - hr
        ink = [("bar", x0 + beam_w / 2, beam_y, x1 - beam_w / 2, beam_y, beam_w)]
        if state == "away":
            ink.append(("ring", hx, hy, hr, 2.4))
        else:
            ink.append(("disc", hx, hy, hr))
        for lx, lr in light:
            ink.append(("disc", lx, beam_y if centered else top - gap - lr, lr))
        pivot = (fulcrum[0], beam_y)
        if state == "waiting":
            ink = [_rotate(s, pivot, -math.radians(tilt_deg)) for s in ink]
        fx, half, h = fulcrum
        ftop = beam_y + beam_w / 2 + gap
        ink.append(("poly", [(fx, ftop), (fx + half, ftop + h), (fx - half, ftop + h)]))
        dots, holes = [], []
        if state == "alert":
            dots.append(("disc", 31.0, 5.0, 4.5))
            holes.append(("disc", 31.0, 5.0, 6.3))
        return ink, holes, dots

    return build


CANDIDATES = {
    # one heavy disc, one light disc, discs float above the beam
    "A": design(),
    # heavy disc only: the plainest seesaw
    "B": design(heavy=(10.5, 7.0), light=()),
    # the original cast (heavy + two light discs), thickened
    "C": design(heavy=(9.0, 6.0), light=((22.5, 3.0), (29.5, 3.0)), beam_w=3.6),
    # dumbbell: discs sit on the beam ends, fulcrum below
    "D": design(beam_y=18.0, heavy=(9.0, 7.0), light=((29.0, 4.2),), centered=True, x0=6.0, x1=30.0,
                fulcrum=(18.0, 6.5, 9.0)),
}


def _tri_outline(cx, top, half, h, w):
    a, b, c = (cx, top), (cx + half, top + h), (cx - half, top + h)
    return [("bar", *a, *b, w), ("bar", *b, *c, w), ("bar", *c, *a, w)]


def concept(*, fixed, moving, heavy, pivot, ring_w=2.4, tilt_deg=13.0, tile=False):
    """fixed: shapes that never move; moving: beam and light discs (tilt when waiting);
    heavy: the heavy disc (cx, cy, r), hollow when away. tile=True knocks the mark out of a
    rounded square instead of drawing it."""

    def build(state):
        hx, hy, hr = heavy
        mov = list(moving) + [("ring", hx, hy, hr, ring_w) if state == "away" else ("disc", hx, hy, hr)]
        if state == "waiting":
            mov = [_rotate(s, pivot, -math.radians(tilt_deg)) for s in mov]
        mark = list(fixed) + mov
        dots, holes = [], []
        if tile:
            ink = [("poly", [(2, 6), (6, 2), (30, 2), (34, 6), (34, 30), (30, 34), (6, 34), (2, 30)])]
            holes = mark
        else:
            ink = mark
        if state == "alert":
            dots.append(("disc", 31.0, 5.0, 4.5))
            holes = holes + [("disc", 31.0, 5.0, 6.3)]
        return ink, holes, dots

    return build


ROUND2 = {
    # SF Symbols-like line drawing: thin beam, outlined fulcrum, filled heavy disc, outlined light disc
    "E": concept(fixed=_tri_outline(18, 23.5, 5.0, 7.5, 2.2),
                 moving=[("bar", 4, 21, 32, 21, 2.4), ("ring", 27.5, 16.2, 3.6, 2.0)],
                 heavy=(10.5, 13.2, 6.0), pivot=(18, 21), ring_w=2.2),
    # app-tile: the seesaw knocked out of a solid rounded square (like the app icon, in one ink)
    "G": concept(fixed=[("poly", [(18, 23), (23, 30), (13, 30)])],
                 moving=[("bar", 7, 21, 29, 21, 2.8), ("disc", 25, 16.8, 2.6)],
                 heavy=(12.5, 14.5, 4.6), pivot=(18, 21), ring_w=1.8, tile=True),
    # bare minimum: a long thin beam, a small fulcrum and one heavy dot, lots of air
    "J": concept(fixed=[("poly", [(18, 23.5), (22.5, 30), (13.5, 30)])],
                 moving=[("bar", 3, 21, 33, 21, 2.6)],
                 heavy=(8.5, 14.5, 5.0), pivot=(18, 21), ring_w=2.0),
    # weight-heavy: big disc resting on a short beam, fulcrum set off-centre under it (lever)
    "K": concept(fixed=[("poly", [(14, 24), (19.5, 31), (8.5, 31)])],
                 moving=[("bar", 3, 22, 33, 22, 3.2), ("disc", 29, 17.4, 2.8)],
                 heavy=(10.5, 12.4, 8.0), pivot=(14, 22), ring_w=2.6),
}
CANDIDATES.update(ROUND2)

# Round 3: no seesaw, thin (about 1.1 pt) strokes like the system's own menu-bar symbols.
T = 2.2  # stroke, units (@2x px)


def _moon(cx, cy, r):
    return ("sub", ("disc", cx, cy, r), ("disc", cx + r * 0.55, cy - r * 0.45, r * 0.85))


def _alert(ink, holes=()):
    return ink, list(holes) + [("disc", 31.0, 5.0, 6.3)], [("disc", 31.0, 5.0, 4.5)]


def level(state):
    """A round gauge: thin ring, fill level low when calm, high when work waits; a moon when away."""
    ink = [("ring", 18, 18, 14, T)]
    inner = ("disc", 18, 18, 14 - T - 1.6)
    if state == "away":
        ink.append(_moon(16.5, 19.5, 7.5))
    else:
        ink.append(("and", inner, ("below", 12.0 if state in ("waiting", "alert") else 21.5)))
    return _alert(ink) if state == "alert" else (ink, [], [])


def meters(state):
    """Three thin bars: low and even when calm, rising when work waits; a moon above when away."""
    hs = (8, 14, 20) if state in ("waiting", "alert") else (5, 5, 5)
    ink = [("bar", x, 30 - 1.6, x, 30 - 1.6 - h, 3.2) for x, h in zip((10, 18, 26), hs)]
    if state == "away":
        ink.append(_moon(16, 13, 6.5))
    return _alert(ink) if state == "alert" else (ink, [], [])


def queue(state):
    """A slot with job dots: one dot when calm, full when work waits; a moon in the first place when away."""
    ink = [("sub", ("bar", 9.5, 18, 26.5, 18, 15), ("bar", 9.5, 18, 26.5, 18, 15 - 2 * T))]
    if state == "away":
        ink.append(_moon(11, 18, 3.8))
    else:
        for x in ((10.5,) if state == "calm" else (10.5, 18, 25.5)):
            ink.append(("disc", x, 18, 2.9))
    return _alert(ink) if state == "alert" else (ink, [], [])


def dial(state):
    """A half-dial with a needle: needle low-left when calm, up-right when work waits; hollow hub when away."""
    cx, cy, r = 18, 25, 14
    ink = [("arc", cx, cy, r, T, 180, 360)]
    ang = math.radians({"calm": 215, "away": 215}.get(state, 305))
    tip = (cx + (r - 5) * math.cos(ang), cy + (r - 5) * math.sin(ang))
    ink.append(("bar", cx, cy, *tip, T + 0.4))
    ink.append(("ring", cx, cy, 3.6, T) if state == "away" else ("disc", cx, cy, 3.4))
    holes = [("disc", cx, cy, 1.4)] if state == "away" else []
    return _alert(ink, holes) if state == "alert" else (ink, holes, [])


CANDIDATES.update({"L": level, "M": meters, "N": queue, "O": dial})
CHOSEN = "A"
STATES = ("calm", "waiting", "away", "alert")

# ---------------------------------------------------------------- raster


def _inside(shape, x, y):
    k = shape[0]
    if k == "and":
        return all(_inside(t, x, y) for t in shape[1:])
    if k == "sub":
        return _inside(shape[1], x, y) and not _inside(shape[2], x, y)
    if k == "below":
        return y >= shape[1]
    if k == "arc":  # ring limited to angles a0..a1 (degrees, screen coords: 0 = right, 90 = down)
        _, cx, cy, r, w, a0, a1 = shape
        d = math.hypot(x - cx, y - cy)
        ang = math.degrees(math.atan2(y - cy, x - cx)) % 360
        return r - w <= d <= r and (a0 <= ang <= a1 if a0 <= a1 else (ang >= a0 or ang <= a1))
    if k == "disc":
        return (x - shape[1]) ** 2 + (y - shape[2]) ** 2 <= shape[3] ** 2
    if k == "ring":
        d = math.hypot(x - shape[1], y - shape[2])
        return shape[3] - shape[4] <= d <= shape[3]
    if k == "bar":
        x1, y1, x2, y2, w = shape[1:]
        vx, vy = x2 - x1, y2 - y1
        t = max(0.0, min(1.0, ((x - x1) * vx + (y - y1) * vy) / (vx * vx + vy * vy)))
        return math.hypot(x - x1 - t * vx, y - y1 - t * vy) <= w / 2
    pts, n, c = shape[1], len(shape[1]), False
    for i in range(n):
        (xa, ya), (xb, yb) = pts[i], pts[(i + 1) % n]
        if (ya > y) != (yb > y) and x < xa + (y - ya) * (xb - xa) / (yb - ya):
            c = not c
    return c


def raster(layers, px: int, ss: int = 8):
    """layers: [(shapes, holes, rgb)] drawn in order -> list of RGBA rows at px x px."""
    scale = SIZE / px
    rows = []
    for j in range(px):
        row = []
        for i in range(px):
            acc = [0.0, 0.0, 0.0, 0.0]  # premultiplied
            for sj in range(ss):
                for si in range(ss):
                    x, y = (i + (si + 0.5) / ss) * scale, (j + (sj + 0.5) / ss) * scale
                    for shapes, holes, rgb in reversed(layers):
                        if any(_inside(s, x, y) for s in shapes) and not any(_inside(h, x, y) for h in holes):
                            acc[0] += rgb[0]; acc[1] += rgb[1]; acc[2] += rgb[2]; acc[3] += 1
                            break
            n = ss * ss
            a = acc[3] / n
            row.append((0, 0, 0, 0) if a == 0 else
                       (round(acc[0] / acc[3]), round(acc[1] / acc[3]), round(acc[2] / acc[3]), round(a * 255)))
        rows.append(row)
    return rows


def png(rows) -> bytes:
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\0" + bytes(c for p in r for c in p) for r in rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# ---------------------------------------------------------------- svg


def _svg_shape(s, fill):
    k = s[0]
    if k == "disc":
        return f'<circle cx="{s[1]:.2f}" cy="{s[2]:.2f}" r="{s[3]:.2f}" fill="{fill}"/>'
    if k == "ring":
        r = s[3] - s[4] / 2
        return f'<circle cx="{s[1]:.2f}" cy="{s[2]:.2f}" r="{r:.2f}" fill="none" stroke="{fill}" stroke-width="{s[4]}"/>'
    if k == "bar":
        return (f'<line x1="{s[1]:.2f}" y1="{s[2]:.2f}" x2="{s[3]:.2f}" y2="{s[4]:.2f}" stroke="{fill}" '
                f'stroke-width="{s[5]}" stroke-linecap="round"/>')
    return f'<polygon points="{" ".join(f"{x:.2f},{y:.2f}" for x, y in s[1])}" fill="{fill}"/>'


def svg(build, state, ink="#000") -> str:
    shapes, holes, dots = build(state)
    body = "".join(_svg_shape(s, ink) for s in shapes)
    if holes:
        mask = "".join(_svg_shape(h, "#000") for h in holes)
        body = (f'<mask id="m"><rect width="{SIZE}" height="{SIZE}" fill="#fff"/>{mask}</mask>'
                f'<g mask="url(#m)">{body}</g>')
    body += "".join(_svg_shape(d, "#FF3B30") for d in dots)
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIZE}" height="{SIZE}" viewBox="0 0 {SIZE} {SIZE}">{body}</svg>\n'


def render(build, state, px, ink=(0, 0, 0)):
    shapes, holes, dots = build(state)
    return raster([(shapes, holes, ink), (dots, [], RED)], px)


# ---------------------------------------------------------------- sheet


def sheet(path: Path, names):
    """Comparison sheet: each candidate x state, at real size (1x and 2x) and 4x zoom, light and dark bars."""
    bars = [("light menu bar", "#F6F6F6", (0, 0, 0)), ("dark menu bar", "#2B2B2D", (255, 255, 255))]
    col_w, row_h, left, top = 250, 150, 70, 60
    H = top + row_h * len(names) * len(bars)
    W = max(H, left + col_w * len(STATES))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{W}" height="{H}">',
           f'<rect width="{W}" height="{H}" fill="#fff"/>',
           '<style>text{font:600 15px -apple-system,Helvetica,sans-serif}.s{font:400 13px -apple-system,Helvetica}</style>']
    labels = {"calm": "спокойно", "waiting": "работа ждёт", "away": "ночная работа", "alert": "нужна ты"}
    for c, st in enumerate(STATES):
        out.append(f'<text x="{left + c * col_w + 10}" y="35">{labels[st]}</text>')
    r = 0
    for name in names:
        for bar, bg, ink in bars:
            y = top + r * row_h
            out.append(f'<rect x="0" y="{y}" width="{W}" height="{row_h - 6}" fill="{bg}"/>')
            fg = "#000" if ink == (0, 0, 0) else "#fff"
            out.append(f'<text x="18" y="{y + 50}" fill="{fg}" style="font-size:30px">{name}</text>')
            out.append(f'<text x="10" y="{y + 80}" fill="{fg}" class="s">{bar.split()[0]}</text>')
            for c, st in enumerate(STATES):
                x = left + c * col_w + 10
                b1 = base64.b64encode(png(render(CANDIDATES[name], st, 18, ink))).decode()
                b2 = base64.b64encode(png(render(CANDIDATES[name], st, 36, ink))).decode()
                # real size: @1x (18 px) and @2x (36 px shown in 18 px = retina, drawn 2x here for a normal screen)
                out.append(f'<image x="{x}" y="{y + 20}" width="18" height="18" xlink:href="data:image/png;base64,{b1}"/>')
                out.append(f'<text x="{x + 24}" y="{y + 34}" fill="{fg}" class="s">3</text>' if st == "waiting" else "")
                out.append(f'<image x="{x}" y="{y + 50}" width="36" height="36" xlink:href="data:image/png;base64,{b2}"/>')
                out.append(f'<image x="{x + 60}" y="{y + 4}" width="136" height="136" style="image-rendering:pixelated" '
                           f'image-rendering="optimizeSpeed" xlink:href="data:image/png;base64,{b2}"/>')
            r += 1
    out.append("</svg>")
    path.write_text("\n".join(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sheet", type=Path, help="write a comparison sheet of candidates into this folder")
    ap.add_argument("--only", help="comma-separated candidate names for the sheet")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "src-tauri/icons/tray")
    a = ap.parse_args()
    if a.sheet:
        a.sheet.mkdir(parents=True, exist_ok=True)
        sheet(a.sheet / "tray-candidates.svg", a.only.split(",") if a.only else list(CANDIDATES))
        print(a.sheet / "tray-candidates.svg")
        return 0
    build = CANDIDATES[CHOSEN]
    a.out.mkdir(parents=True, exist_ok=True)
    for st in STATES:
        (a.out / f"{st}.svg").write_text(svg(build, st))
        (a.out / f"{st}.png").write_bytes(png(render(build, st, 36)))  # macOS template (black + alpha), @2x
        if st == "alert":  # not a template (it has colour), so it needs an ink for dark menu bars
            (a.out / f"{st}-white.png").write_bytes(png(render(build, st, 36, (255, 255, 255))))
        (a.out / f"{st}-light.png").write_bytes(png(render(build, st, 36, LIGHT_INK)))  # Windows / Linux
    print(f"wrote design {CHOSEN} to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
