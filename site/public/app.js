// agents-balancer landing: OS-aware download button + latest GitHub release.

// The demo plays on its own; with reduced motion it stays on its poster frame.
(function () {
  if (!window.matchMedia || !matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  var vids = document.querySelectorAll(".demo video");
  for (var i = 0; i < vids.length; i++) { vids[i].removeAttribute("autoplay"); vids[i].pause(); vids[i].controls = true; }
})();
(function () {
  "use strict";

  var REPO = "stilldash/agents-balancer";
  var API = "https://api.github.com/repos/" + REPO + "/releases/latest";
  var FALLBACK = "https://github.com/" + REPO + "/releases/latest";
  var CACHE_KEY = "agents-balancer-release-v1";
  var CACHE_MS = 10 * 60 * 1000;

  var NAMES = { mac: "macOS", windows: "Windows", linux: "Linux" };
  var NOTES = {
    mac: "Apple Silicon. Not notarized yet: open the app once, then System Settings → Privacy & Security → Open Anyway.",
    windows: "Not code-signed yet: if SmartScreen warns you, click More info → Run anyway.",
    linux: "AppImage: chmod +x, then run it. .deb for Debian and Ubuntu."
  };

  var $ = function (id) { return document.getElementById(id); };
  var primary = $("dl-primary");
  var label = $("dl-label");
  var meta = $("dl-meta");
  var others = $("dl-others");
  var note = $("dl-note");
  if (!primary) return;

  function detectOS() {
    var uad = navigator.userAgentData;
    var p = ((uad && uad.platform) || navigator.platform || "").toLowerCase();
    var ua = (navigator.userAgent || "").toLowerCase();
    if (/android|iphone|ipad|ipod/.test(ua) || (uad && uad.mobile)) return "mobile";
    if (/mac/.test(p) || /mac os x|macintosh/.test(ua)) {
      // iPadOS reports "MacIntel" but has touch.
      if (navigator.maxTouchPoints > 1 && !/macintosh/.test(ua)) return "mobile";
      return "mac";
    }
    if (/win/.test(p) || /windows/.test(ua)) return "windows";
    if (/linux|x11|cros|bsd/.test(p) || /linux|x11/.test(ua)) return "linux";
    return "unknown";
  }

  function pickAssets(assets) {
    var by = { mac: null, windows: null, linux: null, deb: null };
    (assets || []).forEach(function (a) {
      var n = (a.name || "").toLowerCase();
      var url = a.browser_download_url;
      if (!url) return;
      if (/\.dmg$/.test(n)) {
        if (!by.mac || /aarch64|arm64|universal/.test(n)) by.mac = url;
      } else if (/\.exe$/.test(n)) {
        if (!by.windows || /setup|install/.test(n)) by.windows = url;
      } else if (/\.appimage$/.test(n)) {
        if (!by.linux || /amd64|x86_64/.test(n)) by.linux = url;
      } else if (/\.deb$/.test(n)) {
        if (!by.deb || /amd64|x86_64/.test(n)) by.deb = url;
      }
    });
    if (!by.linux && by.deb) by.linux = by.deb;
    return by;
  }

  var os = detectOS();

  function render(release) {
    var assets = release ? pickAssets(release.assets) : {};
    var version = release && release.tag_name ? release.tag_name.replace(/^v?/, "v") : "";
    var target = NAMES[os] ? os : null;

    // Primary button.
    if (target) {
      label.textContent = "Download for " + NAMES[target];
      primary.href = assets[target] || FALLBACK;
      primary.setAttribute("data-os", target);
    } else {
      label.textContent = "Download Agents Balancer";
      primary.href = FALLBACK;
    }

    // Meta line.
    var bits = [];
    if (version) bits.push(version);
    bits.push("Free", "MIT licensed");
    if (os === "mobile") bits.push("for macOS, Windows and Linux");
    meta.textContent = bits.join(" · ");

    // Other platforms.
    var links = others.querySelectorAll("a[data-os]");
    for (var i = 0; i < links.length; i++) {
      var a = links[i];
      var k = a.getAttribute("data-os");
      a.href = assets[k] || FALLBACK;
      if (k === target) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    }
    var debLink = others.querySelector("a[data-deb]");
    if (target === "linux" && assets.deb && assets.deb !== assets.linux) {
      if (!debLink) {
        debLink = document.createElement("a");
        debLink.setAttribute("data-deb", "");
        debLink.textContent = ".deb package";
        others.insertBefore(debLink, others.firstChild);
      }
      debLink.href = assets.deb;
      if (assets.linux && /\.appimage$/i.test(assets.linux)) label.textContent = "Download for Linux (AppImage)";
    }

    // Honest first-launch note.
    if (target && NOTES[target]) {
      note.textContent = NOTES[target];
      note.hidden = false;
    }
  }

  function readCache() {
    try {
      var raw = sessionStorage.getItem(CACHE_KEY);
      if (!raw) return null;
      var c = JSON.parse(raw);
      if (Date.now() - c.t > CACHE_MS) return null;
      return c.r;
    } catch (e) { return null; }
  }
  function writeCache(r) {
    try { sessionStorage.setItem(CACHE_KEY, JSON.stringify({ t: Date.now(), r: r })); } catch (e) {}
  }

  // Render immediately with fallback links, then upgrade if the API answers.
  render(null);

  var cached = readCache();
  if (cached) { render(cached); return; }
  if (!window.fetch) return;

  var ctrl = window.AbortController ? new AbortController() : null;
  var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, 6000);

  fetch(API, { headers: { Accept: "application/vnd.github+json" }, signal: ctrl ? ctrl.signal : undefined })
    .then(function (res) { if (!res.ok) throw new Error(res.status); return res.json(); })
    .then(function (data) {
      var slim = {
        tag_name: data.tag_name,
        assets: (data.assets || []).map(function (a) { return { name: a.name, browser_download_url: a.browser_download_url }; })
      };
      writeCache(slim);
      render(slim);
    })
    .catch(function () { /* keep fallback links */ })
    .then(function () { clearTimeout(timer); });
})();
