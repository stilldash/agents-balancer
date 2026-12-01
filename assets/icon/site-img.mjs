// Renders the website's icon images and social card from assets/icon/agents-balancer.svg.
// usage: node site-img.mjs <repo-root>   (run next to node_modules with @resvg/resvg-js 2.6.2)
// The panel screenshots (site/public/img/panel*.png) are real captures of the panel in demo mode:
//   agents-balancer app-server --demo --forever, open /panel at 380x600, light and dark, 2x.
import { Resvg } from "@resvg/resvg-js";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = process.argv[2], img = join(root, "site/public/img");
const icon = readFileSync(join(root, "assets/icon/agents-balancer.svg"), "utf8");
const inner = icon.replace(/^<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "");
const r = (src, w) => new Resvg(src, { fitTo: { mode: "width", value: w }, font: { loadSystemFonts: true, defaultFontFamily: "Helvetica Neue" } }).render().asPng();

// favicon: crop to the rounded square so it fills the tab
const fav = `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="100 100 824 824">${inner}</svg>`;
writeFileSync(join(img, "favicon.svg"), fav);
writeFileSync(join(img, "favicon-32.png"), r(fav, 32));
// apple touch icon: full-bleed square (iOS rounds it)
writeFileSync(join(img, "apple-touch-icon.png"), r(`<svg xmlns="http://www.w3.org/2000/svg" width="180" height="180" viewBox="100 100 824 824"><rect x="100" y="100" width="824" height="824" fill="#2C2C2A"/>${inner}</svg>`, 180));
writeFileSync(join(img, "icon-256.png"), r(icon, 256));
writeFileSync(join(img, "icon-512.png"), r(icon, 512));

// social card 1200x630
const font = `font-family="Helvetica Neue, Helvetica, Arial"`;
const og = `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630"><rect width="1200" height="630" fill="#F1EFE8"/>
<g transform="translate(60 115) scale(0.39)">${inner}</g>
<text x="500" y="262" ${font} font-size="66" font-weight="700" fill="#1F1F1D" letter-spacing="-1.5">Agents Balancer</text>
<text ${font} font-size="34" fill="#5F5E59"><tspan x="500" y="328">Run many AI coding agents on one</tspan><tspan x="500" y="373">machine. Heavy work waits for a slot</tspan><tspan x="500" y="418">instead of freezing it.</tspan></text>
<text x="500" y="495" ${font} font-size="24" fill="#8A5B1F">Free · open source · macOS, Windows, Linux</text></svg>`;
writeFileSync(join(img, "og.png"), r(og, 1200));
