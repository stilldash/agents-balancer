#!/usr/bin/env python3
"""Draw the menu-bar (tray) icons of Agents Balancer: SVG sources plus PNGs, no dependencies.

    python3 app/scripts/tray-icons.py              # writes app/src-tauri/icons/tray/*.{svg,png}
    python3 app/scripts/tray-icons.py --sheet DIR  # also a preview sheet (SVG) on light and dark bars

The mark is an eye: the balancer watches the machine. Its states:

    calm     the eye looks straight ahead
    waiting  the pupil looks aside, at the queue (work is waiting)
    away     the eye is half closed (work saved for later is running while you are away)
    alert    the pupil turns red, the only colour (memory, swap or disk at risk)

Geometry is in a 36x36 unit box, i.e. @2x pixels of an 18x18 pt status item. The .png files are
rasterised here (8x8 supersampling) from the same numbers the .svg files are written from.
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
STROKE = 2.2  # outline width, about 1.1 pt
CX, CY, HW, HH = 18.0, 18.0, 15.0, 9.0  # eye centre, half width, half height
PUPIL = 4.6
LOOK = 4.6  # pupil shift while work waits
LID_Y = 15.0  # upper lid line when half closed
STATES = ("calm", "waiting", "away", "alert")
BLACK, WHITE = (0, 0, 0), (255, 255, 255)
RED = (255, 59, 48)  # macOS system red
LIGHT_INK = (241, 239, 232)  # Windows / Linux trays are mostly dark


# ---------------------------------------------------------------- geometry


def _lens(hw: float, hh: float):
    """Almond (vesica) with corners at (CX +- hw, CY): the intersection of two discs."""
    r = (hw * hw + hh * hh) / (2 * hh)
    return r, r - hh


R_OUT, D_OUT = _lens(HW, HH)
R_IN, D_IN = _lens(HW - STROKE * 1.6, HH - STROKE)


def _in_lens(x, y, r, d):
    return (x - CX) ** 2 + (y - CY - d) ** 2 <= r * r and (x - CX) ** 2 + (y - CY + d) ** 2 <= r * r


def shapes(state: str):
    """Point tests for the outline (ink) and the pupil, for one state."""
    px = CX + (LOOK if state == "waiting" else 0.0)
    shut = state == "away"

    def ink(x, y):
        if shut and abs(y - LID_Y) <= STROKE / 2 and _in_lens(x, y, R_OUT, D_OUT):
            return True
        if shut and y < LID_Y:
            return False
        return _in_lens(x, y, R_OUT, D_OUT) and not _in_lens(x, y, R_IN, D_IN)

    def pupil(x, y):
        if shut and y < LID_Y:
            return False
        return (x - px) ** 2 + (y - CY) ** 2 <= PUPIL * PUPIL

    return ink, pupil, px


# ---------------------------------------------------------------- raster


def render(state: str, px: int, ink_rgb=BLACK, ss: int = 8):
    """RGBA rows at px x px. The pupil is red when alert, otherwise the ink colour."""
    ink, pupil, _ = shapes(state)
    pupil_rgb = RED if state == "alert" else ink_rgb
    scale = SIZE / px
    rows = []
    for j in range(px):
        row = []
        for i in range(px):
            r = g = b = n = 0
            for sj in range(ss):
                for si in range(ss):
                    x, y = (i + (si + 0.5) / ss) * scale, (j + (sj + 0.5) / ss) * scale
                    c = pupil_rgb if pupil(x, y) else ink_rgb if ink(x, y) else None
                    if c:
                        r += c[0]; g += c[1]; b += c[2]; n += 1
            row.append((0, 0, 0, 0) if not n else (round(r / n), round(g / n), round(b / n), round(255 * n / ss / ss)))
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


def _lens_path(hw, r):
    x0, x1 = CX - hw, CX + hw
    return f"M{x0:.2f} {CY:.2f}A{r:.2f} {r:.2f} 0 0 1 {x1:.2f} {CY:.2f}A{r:.2f} {r:.2f} 0 0 1 {x0:.2f} {CY:.2f}Z"


def svg(state: str, ink="#000") -> str:
    _, _, px = shapes(state)
    outline = f'<path fill-rule="evenodd" d="{_lens_path(HW, R_OUT)}{_lens_path(HW - STROKE * 1.6, R_IN)}"/>'
    pupil = f'<circle cx="{px:.2f}" cy="{CY:.2f}" r="{PUPIL}"{" fill=\"#FF3B30\"" if state == "alert" else ""}/>'
    body = outline + pupil
    if state == "away":
        lid = LID_Y - STROKE / 2
        body = (f'<clipPath id="eye"><path d="{_lens_path(HW, R_OUT)}"/></clipPath>'
                f'<clipPath id="low"><rect y="{LID_Y}" width="{SIZE}" height="{SIZE}"/></clipPath>'
                f'<g clip-path="url(#low)">{body}</g>'
                f'<rect y="{lid:.2f}" width="{SIZE}" height="{STROKE}" clip-path="url(#eye)"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIZE}" height="{SIZE}" viewBox="0 0 {SIZE} {SIZE}" '
            f'fill="{ink}">{body}</svg>\n')


# ---------------------------------------------------------------- preview


def sheet(path: Path):
    """Every state at real size (18 px and 36 px) and zoomed, on light and dark menu bars."""
    b64 = lambda rows: base64.b64encode(png(rows)).decode()  # noqa: E731
    W, H = 760, 300
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{W}" height="{H}">',
           f'<rect width="{W}" height="{H}" fill="#fff"/>',
           '<style>text{font:13px -apple-system,Helvetica,sans-serif;fill:#666}</style>']
    for c, st in enumerate(STATES):
        out.append(f'<text x="{20 + c * 185}" y="22">{st}</text>')
    for r, (bg, ink) in enumerate([("#F6F6F6", BLACK), ("#2B2B2D", WHITE)]):
        y = 34 + r * 132
        out.append(f'<rect y="{y}" width="{W}" height="124" fill="{bg}"/>')
        for c, st in enumerate(STATES):
            x = 20 + c * 185
            out.append(f'<image x="{x}" y="{y + 20}" width="18" height="18" xlink:href="data:image/png;base64,{b64(render(st, 18, ink))}"/>')
            out.append(f'<image x="{x}" y="{y + 60}" width="36" height="36" xlink:href="data:image/png;base64,{b64(render(st, 36, ink))}"/>')
            out.append(f'<image x="{x + 50}" y="{y + 8}" width="108" height="108" style="image-rendering:pixelated" '
                       f'xlink:href="data:image/png;base64,{b64(render(st, 36, ink))}"/>')
    out.append("</svg>")
    path.write_text("\n".join(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sheet", type=Path, help="also write tray-preview.svg into this folder")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "src-tauri/icons/tray")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for st in STATES:
        (a.out / f"{st}.svg").write_text(svg(st))
        (a.out / f"{st}.png").write_bytes(png(render(st, 36)))  # macOS template (black + alpha), @2x
        (a.out / f"{st}-light.png").write_bytes(png(render(st, 36, LIGHT_INK)))  # Windows / Linux
    # The alert icon has colour, so macOS cannot tint it as a template: it needs a white ink too.
    (a.out / "alert-white.png").write_bytes(png(render("alert", 36, WHITE)))
    print(f"wrote {len(STATES) * 3 + 1} files to {a.out}")
    if a.sheet:
        a.sheet.mkdir(parents=True, exist_ok=True)
        sheet(a.sheet / "tray-preview.svg")
        print(a.sheet / "tray-preview.svg")
    return 0


if __name__ == "__main__":
    sys.exit(main())
