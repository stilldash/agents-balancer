import { Resvg } from "@resvg/resvg-js";
import { readFileSync, writeFileSync, copyFileSync } from "node:fs";
import { join } from "node:path";
const root = process.argv[2], img = join(root, "site/public/img");
const icon = readFileSync(join(root, "assets/icon/agents-balancer.svg"), "utf8");
const r = (src, w) => new Resvg(src, { fitTo: { mode: "width", value: w }, font: { loadSystemFonts: true, defaultFontFamily: "Helvetica Neue" } }).render().asPng();
// favicon: crop to the rounded square so it fills the tab
const fav = icon.replace('viewBox="0 0 1024 1024"', 'viewBox="100 100 824 824"').replace(/width="1024" height="1024"/, 'width="32" height="32"');
writeFileSync(join(img, "favicon.svg"), fav);
writeFileSync(join(img, "favicon-32.png"), r(fav, 32));
// apple touch icon: full-bleed square (iOS rounds it)
const touch = `<svg xmlns="http://www.w3.org/2000/svg" width="180" height="180" viewBox="100 100 824 824"><rect x="100" y="100" width="824" height="824" fill="#2C2C2A"/>${icon.replace(/^<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "")}</svg>`;
writeFileSync(join(img, "apple-touch-icon.png"), r(touch, 180));
writeFileSync(join(img, "icon-256.png"), r(icon, 256));
writeFileSync(join(img, "icon-512.png"), r(icon, 512));
// og 1200x630
const inner = icon.replace(/^<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "");
const og = `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630"><rect width="1200" height="630" fill="#F1EFE8"/>
<g transform="translate(70 115) scale(0.39)">${inner}</g>
<text x="500" y="270" font-family="Helvetica Neue, Helvetica, Arial" font-size="68" font-weight="700" fill="#2C2C2A" letter-spacing="-1.5">agents-balancer</text>
<text font-family="Helvetica Neue, Helvetica, Arial" font-size="34" fill="#5F5E59"><tspan x="500" y="335">Heavy work from many AI coding agents</tspan><tspan x="500" y="380">waits for a slot instead of freezing</tspan><tspan x="500" y="425">your machine.</tspan></text>
<text x="500" y="500" font-family="Helvetica Neue, Helvetica, Arial" font-size="24" fill="#8A5B1F">Free · open source · macOS, Windows, Linux</text></svg>`;
writeFileSync(join(img, "og.png"), r(og, 1200));
// placeholder panels 360x520 (rendered at 2x)
const panel = (dark) => {
  const bg = dark ? "#2C2C2A" : "#FAF9F5", ink = dark ? "#F1EFE8" : "#2C2C2A", ink2 = dark ? "#B4B1A8" : "#5F5E59", line = dark ? "#3D3D3A" : "#DEDBD1", sk = dark ? "#3D3D3A" : "#E8E5DC", acc = "#D4A05A";
  const row = (y, w1, w2, dot) => `<circle cx="34" cy="${y}" r="5" fill="${dot}"/><rect x="48" y="${y - 6}" width="${w1}" height="12" rx="6" fill="${sk}"/><rect x="${326 - w2}" y="${y - 6}" width="${w2}" height="12" rx="6" fill="${sk}"/>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="360" height="520" viewBox="0 0 360 520"><rect width="360" height="520" fill="${bg}"/>
<g transform="translate(24 22) scale(0.034)">${inner}</g>
<text x="66" y="44" font-family="Helvetica Neue, Helvetica, Arial" font-size="16" font-weight="700" fill="${ink}">agents-balancer</text>
<text x="66" y="62" font-family="Helvetica Neue, Helvetica, Arial" font-size="12" fill="${ink2}">memory normal · gate open</text>
<line x1="20" y1="84" x2="340" y2="84" stroke="${line}"/>
<text x="24" y="110" font-family="Helvetica Neue, Helvetica, Arial" font-size="11" font-weight="700" fill="${ink2}" letter-spacing="1">MEMORY</text>
<rect x="24" y="120" width="312" height="10" rx="5" fill="${sk}"/><rect x="24" y="120" width="184" height="10" rx="5" fill="${ink2}"/>
<text x="24" y="166" font-family="Helvetica Neue, Helvetica, Arial" font-size="11" font-weight="700" fill="${ink2}" letter-spacing="1">QUEUE</text>
${row(188, 150, 40, acc)}${row(212, 120, 40, acc)}${row(236, 170, 40, ink2)}
<text x="24" y="282" font-family="Helvetica Neue, Helvetica, Arial" font-size="11" font-weight="700" fill="${ink2}" letter-spacing="1">SESSIONS</text>
${row(304, 110, 60, ink2)}${row(328, 140, 50, ink2)}${row(352, 90, 70, ink2)}${row(376, 125, 40, ink2)}
<text x="24" y="422" font-family="Helvetica Neue, Helvetica, Arial" font-size="11" font-weight="700" fill="${ink2}" letter-spacing="1">LIMITS</text>
<rect x="24" y="434" width="312" height="8" rx="4" fill="${sk}"/><rect x="24" y="434" width="96" height="8" rx="4" fill="${acc}"/>
<rect x="24" y="456" width="312" height="8" rx="4" fill="${sk}"/><rect x="24" y="456" width="210" height="8" rx="4" fill="${acc}"/>
<text x="180" y="500" text-anchor="middle" font-family="Helvetica Neue, Helvetica, Arial" font-size="11" fill="${ink2}">Placeholder: screenshot coming</text></svg>`;
};
writeFileSync(join(img, "panel.png"), r(panel(false), 360));
writeFileSync(join(img, "panel-dark.png"), r(panel(true), 360));
