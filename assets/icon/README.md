# agents-balancer icon

Mark: three rounded bars (agents' work) stacked off-centre but in balance on a beam resting on
a small fulcrum; the top bar is ochre (`#D4A05A`). Same family as Heron Focus: paper `#F1EFE8`
on charcoal `#2C2C2A`, rounded square rx 185 in a 1024 canvas.

| file | what |
|---|---|
| `agents-balancer.svg` / `agents-balancer-1024.png` | full-colour app icon |
| `tray.svg`, `tray-32.png`, `tray-64.png` | monochrome template glyph (black on transparent) |
| `tray-busy.svg`, `tray-busy-32.png`, `tray-busy-64.png` | same glyph + dot: queue busy / pressure warn |
| `preview.png` | legibility check: tray at 16/22/32 on light and dark, app icon at 32/64/128 |

## Rendering

PNGs are rendered with resvg (`@resvg/resvg-js` 2.6.2) by `render-icons.mjs`:

```bash
mkdir -p /tmp/ab-icons && cd /tmp/ab-icons && npm init -y >/dev/null && npm i @resvg/resvg-js@2.6.2
cp <repo>/assets/icon/render-icons.mjs . && node render-icons.mjs <repo>
```

(The script must sit next to `node_modules`, so it is copied into the scratch dir; it takes the
repo root as its only argument.)
