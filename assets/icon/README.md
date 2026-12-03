# Agents Balancer icon

**Mark:** a seesaw. One heavy ochre disc on the left is balanced by two light discs on the right:
heavy work and light work, kept in balance on one machine. Same family as Heron Focus: paper
`#F1EFE8` and ochre `#D4A05A` on charcoal `#2C2C2A`, rounded square rx 185 on a 1024 canvas.

**Menu bar:** the app's tray icons are drawn by `app/scripts/tray-icons.py` (an eye: calm, waiting,
away, alert with a red pupil). The files below are the older wide glyph:
the same seesaw as a monochrome template glyph. While work is waiting (or memory is
under pressure) the beam tilts toward the heavy disc, so the state reads at 16 px without colour.
The glyph is wide (46:32); macOS scales status-item images to 18 pt high. Windows and Linux trays
get a square, light version.

| file | what |
|---|---|
| `agents-balancer.svg` / `agents-balancer-1024.png` | full-colour app icon (source for `npx tauri icon`) |
| `tray.svg`, `tray-32.png`, `tray-64.png` | menu-bar glyph, idle (black on transparent, template) |
| `tray-busy.svg`, `tray-busy-32.png`, `tray-busy-64.png` | menu-bar glyph, busy: the beam tilts |
| `preview.png` | legibility sheet: tray at 12/16/22 pt on light and dark, app icon at 32/64/128 |
| `render-icons.mjs` | renders the PNGs above |
| `site-img.mjs` | renders the website's favicon, touch icon, hero icon and social card |

## Rendering

```bash
mkdir -p /tmp/ab-icons && cd /tmp/ab-icons && npm init -y >/dev/null && npm i @resvg/resvg-js@2.6.2
cp <repo>/assets/icon/*.mjs . && node render-icons.mjs <repo> && node site-img.mjs <repo>
cd <repo>/app && npx tauri icon ../assets/icon/agents-balancer-1024.png   # then drop icons/android and icons/ios
```

(The scripts must sit next to `node_modules`, so they are copied into a scratch folder; each takes
the repo root as its only argument.)
