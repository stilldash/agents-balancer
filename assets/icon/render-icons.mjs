// Renders every PNG derived from the icon SVGs in this folder.
// usage: node render-icons.mjs <repo-root>   (run next to node_modules with @resvg/resvg-js 2.6.2)
import { Resvg } from "@resvg/resvg-js";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = process.argv[2], d = join(root, "assets/icon"), tray = join(root, "app/src-tauri/icons/tray");
const svg = (n) => readFileSync(join(d, n), "utf8");
const byW = (src, w) => new Resvg(src, { fitTo: { mode: "width", value: w } }).render().asPng();
const byH = (src, h) => new Resvg(src, { fitTo: { mode: "height", value: h } }).render().asPng();
const out = (dir, n, b) => writeFileSync(join(dir, n), b);
const body = (s) => s.replace(/^<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "");

// App icon (feed this to `npx tauri icon` for app/src-tauri/icons).
out(d, "agents-balancer-1024.png", byW(svg("agents-balancer.svg"), 1024));

// macOS menu bar: template images (black + alpha), wide glyph; macOS scales them to 18 pt tall.
for (const [name, file] of [["idle", "tray.svg"], ["busy", "tray-busy.svg"]]) {
  out(d, `${file.replace(".svg", "")}-32.png`, byH(svg(file), 32));
  out(d, `${file.replace(".svg", "")}-64.png`, byH(svg(file), 64));
  out(tray, `${name}.png`, byH(svg(file), 64));
  // Windows / Linux trays want a square icon: centre the glyph on a square canvas, light ink.
  const sq = `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="4 4 92 92">${body(svg(file)).replaceAll("#000", "#F1EFE8")}</svg>`;
  out(tray, `${name}-light.png`, byW(sq, 64));
}

// Legibility sheet: tray at menu-bar heights on light and dark, app icon at 32/64/128.
const b64 = (b) => b.toString("base64"); const items = []; let y = 0;
for (const [bg, fg] of [["#f2f2f2", "#000"], ["#2a2a2a", "#fff"]]) {
  items.push(`<rect x="0" y="${y}" width="560" height="70" fill="${bg}"/>`); let x = 20;
  for (const n of ["tray.svg", "tray-busy.svg"]) {
    const src = svg(n).replaceAll("#000", fg);
    for (const h of [12, 16, 22]) { const w = Math.round(h * 46 / 32); items.push(`<image x="${x}" y="${y + (70 - h) / 2}" width="${w}" height="${h}" href="data:image/png;base64,${b64(byH(src, h * 2))}"/>`); x += w + 24; }
    x += 50;
  }
  y += 70;
}
items.push(`<rect x="0" y="${y}" width="560" height="170" fill="#808080"/>`); let ax = 20;
for (const s of [32, 64, 128]) { items.push(`<image x="${ax}" y="${y + 20 + (128 - s) / 2}" width="${s}" height="${s}" href="data:image/png;base64,${b64(byW(svg("agents-balancer.svg"), s * 2))}"/>`); ax += s + 40; }
out(d, "preview.png", byW(`<svg xmlns="http://www.w3.org/2000/svg" width="560" height="${y + 170}">${items.join("")}</svg>`, 1120));
