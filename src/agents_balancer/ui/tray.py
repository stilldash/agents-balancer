"""Menu-bar / tray icon (pystray + Pillow, extra `tray`).

pystray must own the main thread on macOS, so `run()` starts the dashboard server and the refresh
loop in daemon threads and then blocks in `icon.run()` on the calling (main) thread.
"""
from __future__ import annotations

import subprocess
import sys
import threading
import webbrowser

from . import model

INSTALL_HINT = "pip install 'agents-balancer[tray]'"
REFRESH_S = 5.0


def render_icon(snap: dict | None, size: int = 64):
    """Three rounded bars (memory used, queue load, top limit) in the state colour."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    colour = model.COLORS[model.icon_state(snap)]
    track = colour + (70,)
    pad, gap = size // 8, size // 10
    bw = (size - 2 * pad - 2 * gap) // 3
    top, bottom = pad, size - pad
    for i, level in enumerate(model.gauge_levels(snap)):
        x0 = pad + i * (bw + gap)
        d.rounded_rectangle([x0, top, x0 + bw, bottom], radius=bw // 3, fill=track)
        h = max(bw, int((bottom - top) * max(level, 0.12)))
        d.rounded_rectangle([x0, bottom - h, x0 + bw, bottom], radius=bw // 3, fill=colour + (255,))
    return img


def open_app(url: str) -> None:
    """Open the app window in a child process (pywebview also wants the main thread), else the browser."""
    try:
        import webview  # noqa: F401
    except ImportError:
        webbrowser.open(url)
        return
    subprocess.Popen([sys.executable, "-m", "agents_balancer", "app", "--url", url],
                     stdin=subprocess.DEVNULL, start_new_session=True)


def on_main(fn) -> None:
    """Run fn on the GUI thread. macOS: via the main operation queue; elsewhere pystray is thread-safe."""
    if sys.platform == "darwin":
        try:
            from Foundation import NSOperationQueue
            NSOperationQueue.mainQueue().addOperationWithBlock_(fn)
            return
        except ImportError:
            pass
    fn()


class Tray:
    def __init__(self, cfg: dict, show_title: bool = True):
        import pystray
        from . import server as srv
        self.pystray = pystray
        self.cfg = cfg
        self.server = srv.create(cfg)
        self.provider = self.server.provider
        self.show_title = show_title and sys.platform == "darwin"
        self.snap: dict | None = None
        self.last_msg = ""
        self._stop = threading.Event()
        self.icon = pystray.Icon("agents-balancer", render_icon(None), "agents-balancer", menu=self._menu())

    # ---------- actions ----------
    def _act(self, name: str, args: dict | None = None):
        from .server import safe_dispatch
        r = safe_dispatch(self.server.dispatch, name, args or {})
        self.provider.invalidate()
        self.last_msg = ("" if r.get("ok") else "⚠ ") + (r.get("message") or name)
        try:
            self.icon.notify(self.last_msg[:200], "agents-balancer")
        except Exception:  # noqa: BLE001 - notifications are best effort on every backend
            pass
        self.refresh()

    def _toggle_away(self, *_):
        self._act("set_away_mode", {"on": not model.away_active(self.snap or {})})

    def _open(self, *_):
        open_app(self.server.url)

    def _quit(self, *_):
        self._stop.set()
        self.icon.stop()

    # ---------- menu ----------
    def _menu(self):
        P = self.pystray
        Item, sep = P.MenuItem, P.Menu.SEPARATOR
        snap = self.snap
        info = lambda text: Item(text, None, enabled=False)  # noqa: E731
        items = [info(model.status_line(snap)), info(model.gate_line(snap)), sep]
        lims = model.limit_lines(snap)
        items += [info(t) for t in lims] or [info("limits: no data")]
        tops = model.top_session_lines(snap)
        items += [sep] + ([info(t) for t in tops] or [info("no live sessions")])
        if self.last_msg:
            items += [sep, info(self.last_msg[:80])]
        items += [sep,
                  Item("Run saved work now", self._toggle_away, checked=lambda _: model.away_active(self.snap or {})),
                  Item("Open agents-balancer…", self._open, default=True),
                  Item("Pause all heavy work", lambda *_: self._act("pause_all")),
                  Item("Resume", lambda *_: self._act("resume_all")),
                  sep,
                  Item("Quit", self._quit)]
        return P.Menu(*items)

    def refresh(self):
        try:
            self.snap = self.provider()
        except Exception as e:  # noqa: BLE001 - keep the icon alive while modules are missing
            self.snap = None
            self.last_msg = f"snapshot failed: {e}"
        image, menu = render_icon(self.snap), self._menu()
        tooltip, title = model.status_line(self.snap), model.title_text(self.snap)
        on_main(lambda: self._apply(image, menu, tooltip, title))

    def _apply(self, image, menu, tooltip, title) -> None:
        """Runs on the GUI thread: AppKit menus must not be rebuilt from a worker thread."""
        for attr, value in (("icon", image), ("menu", menu), ("title", tooltip)):
            try:
                setattr(self.icon, attr, value)
            except Exception:  # noqa: BLE001 - a failed cosmetic update must not kill the tray
                pass
        if self.show_title:
            try:  # macOS: text next to the icon; pystray has no API for it (darwin backend internals)
                self.icon._status_item.button().setTitle_(title)
            except Exception:  # noqa: BLE001
                pass

    def _loop(self, icon):
        icon.visible = True
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(REFRESH_S)

    def run(self) -> int:
        self.server.start()
        print(f"agents-balancer dashboard: {self.server.url}", flush=True)
        try:
            self.icon.run(setup=lambda icon: threading.Thread(target=self._loop, args=(icon,), daemon=True).start())
        finally:
            self._stop.set()
            self.server.stop()
        return 0


def run(cfg: dict, show_title: bool = True) -> int:
    try:
        import pystray  # noqa: F401
        import PIL  # noqa: F401
    except ImportError:
        print(f"agents-balancer tray needs pystray and Pillow: {INSTALL_HINT}", file=sys.stderr)
        return 2
    return Tray(cfg, show_title=show_title).run()
