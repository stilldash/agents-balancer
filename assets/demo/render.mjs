// Renders demo.html into the README GIFs and the site videos, light and dark.
//   npm i playwright && npx playwright install chromium   (once, anywhere on NODE_PATH)
//   node assets/demo/render.mjs
// Needs ffmpeg. Writes docs/img/demo-{light,dark}.gif and site/public/img/demo-{light,dark}.{mp4,jpg}.
import { chromium } from "playwright";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..", "..");
const FPS = 30, W = 960, H = 540;
const ff = (...a) => execFileSync("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", ...a], { stdio: "inherit" });

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: W, height: H }, deviceScaleFactor: 2 });
for (const theme of ["light", "dark"]) {
  const dir = mkdtempSync(join(tmpdir(), "ab-demo-"));
  await page.goto(pathToFileURL(join(here, "demo.html")).href + `?t=0&theme=${theme}`);
  const total = await page.evaluate(() => window.TOTAL);
  const n = Math.round(total * FPS);
  for (let i = 0; i < n; i++) {
    await page.evaluate((t) => window.frame(t), i / FPS);
    await page.screenshot({ path: join(dir, `f${String(i).padStart(4, "0")}.png`) });
  }
  const frames = join(dir, "f%04d.png");
  const img = join(root, "site", "public", "img");
  ff("-framerate", String(FPS), "-i", frames, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "24",
     "-preset", "slow", "-movflags", "+faststart", join(img, `demo-${theme}.mp4`));
  ff("-i", join(dir, "f0390.png"), "-vf", `scale=${W * 2}:-1`, "-q:v", "4", join(img, `demo-${theme}.jpg`));
  ff("-framerate", String(FPS), "-i", frames, "-vf",
     `fps=15,scale=${W}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle`,
     join(root, "docs", "img", `demo-${theme}.gif`));
  rmSync(dir, { recursive: true, force: true });
  console.log(theme, "done");
}
await browser.close();
