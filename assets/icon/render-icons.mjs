// usage: node icons.mjs <repo-root>
import { Resvg } from "@resvg/resvg-js";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
const root = process.argv[2], d = join(root, "assets/icon");
const svg = (n) => readFileSync(join(d, n), "utf8");
const render = (src, size) => new Resvg(src, { fitTo: { mode: "width", value: size } }).render().asPng();
const out = (n, b) => writeFileSync(join(d, n), b);
out("agents-balancer-1024.png", render(svg("agents-balancer.svg"), 1024));
for (const s of [32, 64]) { out(`tray-${s}.png`, render(svg("tray.svg"), s)); out(`tray-busy-${s}.png`, render(svg("tray-busy.svg"), s)); }
// legibility preview
const b64 = (b) => b.toString("base64"); const items = []; let y = 0;
for (const [bg, fg] of [["#f2f2f2", "#000"], ["#2a2a2a", "#fff"]]) {
  items.push(`<rect x="0" y="${y}" width="560" height="70" fill="${bg}"/>`); let x = 20;
  for (const n of ["tray.svg", "tray-busy.svg"]) { const src = svg(n).replaceAll("#000", fg);
    for (const s of [16, 22, 32]) { items.push(`<image x="${x}" y="${y + (70 - s) / 2}" width="${s}" height="${s}" href="data:image/png;base64,${b64(render(src, s))}"/>`); x += s + 24; } x += 60; }
  y += 70; }
items.push(`<rect x="0" y="${y}" width="560" height="170" fill="#808080"/>`); let ax = 20;
for (const s of [32, 64, 128]) { items.push(`<image x="${ax}" y="${y + 20 + (128 - s) / 2}" width="${s}" height="${s}" href="data:image/png;base64,${b64(render(svg("agents-balancer.svg"), s))}"/>`); ax += s + 40; }
out("preview.png", render(`<svg xmlns="http://www.w3.org/2000/svg" width="560" height="${y + 170}">${items.join("")}</svg>`, 1120));
