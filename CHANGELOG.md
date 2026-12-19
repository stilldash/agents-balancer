# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed

- Removed the duplicate Gemini toggle from Settings → Agents (Antigravity covers it in the UI; Gemini CLI hooks remain available via `agents-balancer install --only gemini`).
- Idle sessions are now called Standby. The line under Now reads like a section header: "Standby · 8 sessions · 3.3 GB" with
  a chevron that opens the list and one "Free 2.1 GB" button that says how much memory it frees.
- Pause and Resume on a running task are small icons instead of buttons. The Later button on waiting work is gone: drag the session to Night instead.

- Updates no longer download by themselves. When a newer signed release exists, the tray menu shows
  "Update to X…" and the panel shows "Version X is available. Update"; one click downloads, verifies,
  installs and restarts the app.
- The app checks for a new release every hour instead of every 6 hours, and again when you open the
  panel if the last check is over 10 minutes old, so a release that came out after the app started
  shows up right away.

### Fixed

- Hermes: attribute subprocess memory, CPU and heavy work per session (via `HERMES_SESSION_ID` /
  `HERMES_SESSION_CHAT_ID` and project `cwd`) instead of lumping shared `Hermes.app` + gateway
  memory onto one arbitrary chat with `(app)`; show each working session's own RAM in Now and
  reserve `(app)` only for genuinely unattributable shared runtime memory (like Antigravity).
- Standby only lists sessions that can actually be unloaded individually (`claude-code`), hiding non-freeable `0 MB` Antigravity rows, and Now labels shared Antigravity hub memory with `(app)`.
- Make `Queue.try_acquire` idempotent when the same tool call ID dispatches `PreToolUse` twice (prevents self-deadlock on duplicate hook invocations in Antigravity).
- Antigravity: release stale/canceled tool leases on follow-up `PreInvocation` when `PostToolUse` was skipped (e.g. canceled turn or server restart).

### Added

- Hermes Agent (`hermes`) support: session discovery from `$HERMES_HOME/state.db` and
  `runtime/active_sessions.json` (skipping subagent and cron rows), live Hermes Desktop and gateway
  hub attachment with `(app)` shared-runtime memory labelling and `never_touch` protection, native
  plugin installer (`$HERMES_HOME/plugins/agents-balancer` via `hermes plugins enable` / `disable`)
  with turn tracking (`pre_llm_call` / `on_session_end`) and heavy tool gating (`pre_tool_call` /
  `post_tool_call`), onboarding detection, and a Settings toggle and badge in the panel.

- Kimi Code CLI (`kimi`), Qwen Code (`qwen`), and GLM / ZCode (`zai`) support (experimental): session
  discovery, process detection, hook handling and installers (`~/.kimi-code/config.toml` `[[hooks]]`,
  `~/.qwen/settings.json`, `~/.zcode/cli/config.json`), onboarding, and Settings toggles/badges.

- Antigravity support: session discovery (transcripts, `<USER_REQUEST>` titles,
  `conversation_summaries.db` workspace/title metadata, and `presence/*.lock`), live hub attachment
  without double-counting memory, `never_touch` protection for `Antigravity Helper` and
  `language_server`, hook installer for `~/.gemini/config/hooks.json` (`PreToolUse`, `PostToolUse`,
  `PreInvocation`, `Stop`, plus `call_mcp_tool`), and a Settings toggle and badge in the panel.

- Night: drag a working session from Now onto the Night section. The whole
  session stops now (SIGSTOP of the agent and everything it started) and carries on by itself when
  the night window starts; Wake now brings it back early. `agents-balancer night <id>`, `--wake`, `--list`.
- Night window in Settings → Night and away (default 01:00–07:00). Run Later work at night too makes
  work marked Later start inside it even while you are at the Mac.

- Free idle Claude sessions: the panel lists idle sessions with their memory; **Free** ends one session's
  Claude Code process, or the ones you tick, without archiving it. The Claude desktop app keeps its chat,
  section and pin and loads it again when opened. Sessions that work, wait for an answer or run something
  are never freed. Optional automatic freeing (off by default): sessions quiet for a set time, while
  memory is short, skipping pinned and on-screen ones and a never-free list. `agents-balancer unload`.
- Learned demands: while a heavy command holds a lease, the queue samples the peak memory (physical footprint)
  of the processes the call started; when it ends normally the peak is stored per command (rule + project
  folder + executable and script name) in `demands.json`. After 2 runs the command's `mem_gb` becomes the
  largest of its last 5 peaks × 1.25, clamped to [0.25 GB, 2 × the rule's `mem_gb`]. Runs the watchdog paused
  or killed, and leases that expired or lost their owner, are not learned. `agents-balancer status` lists
  learned demands (`--json`: `learned_demands`), `classify` shows the demand a call would get. Switch:
  `general.learn_demands` (on by default).
- Disk screen in the panel (tap the Disk free tile, or Free up space in the alert): what uses the disk (projects, system and apps, build
  caches, other), when it fills up at the current rate, and what is safe to clear (Xcode DerivedData,
  Rust `target/` untouched for 14+ days, npm/uv/pip/Homebrew caches, unused iOS simulators). Anything a
  live session or a running build uses is kept and listed with the reason. Clearing only moves folders
  to the Trash. `agents-balancer disk [--json]`, `agents-balancer disk clean <id>...`; panel actions
  `disk_clean`, `disk_scan` and `disk_cleanup_agent` (opens Claude Code to suggest more, asking first).
- Test data: everything the balancer records stays on the computer. Settings → Test data → Share test
  packs the last 7 days (machine samples, queue and pause events, load-test results; home folder and
  user name replaced) and sends it to the developer address; "Send automatically" does it once a day.
  `agents-balancer share` does the same from the command line, `agents-balancer receive` collects shares.
- Dashboard "Today": a chart of memory pressure and swap with the times you were away, numbered slow patches with what ran and what the balancer did, "Worth closing" for processes left by ended sessions (Close all), and a day summary. The snapshot's `today` holds the day's memory and swap timeline, the times you were away,
  numbered slow patches with what was running and what the balancer did, a one-line headline, a footer
  with task and wait counts, and leftovers worth closing (dev servers, browser automation servers and test
  runners an ended agent session left behind) with a `close_leftovers` action. Away mode changes are now
  logged. `agents-balancer today [--json]` prints the same.

### Added
- Updates install themselves: a minute after start and every 6 hours the app checks the latest GitHub
  release, downloads and verifies the signed update in the background, then offers "Restart to Update"
  in the tray menu and a Restart now link in the panel. Releases publish `latest.json` once the
  `TAURI_SIGNING_PRIVATE_KEY` secret is set.

### Removed
- Leftovers from before the desktop app: the `dashboard`, `app` and `tray` commands with the old
  dashboard page, the pystray tray and the pywebview window (the `tray` and `app` extras are gone),
  `--with-tray`, the `night` command (use `away`), the `statusline` pass-through, `install.sh` /
  `uninstall.sh` (use `agents-balancer install`), the `integrations/` copies of the pi and OpenCode
  plugins (the pi package now points at `src/agents_balancer/assets/pi/`), and the first benchmark
  series. An old tray autostart entry is still removed by `uninstall`; `night` priorities in config
  are still read as `later`.

### Fixed
- A finished Python tool call (rule `python-gen`) could keep its slot for as long as the agent kept
  running Python, including the hook waiting for its next heavy command, so the queue stalled until the
  agent exited. A soft-released lease now only waits for processes started during its own call, and never
  for the balancer's own processes.
- The benchmark now drives every command through the real Claude Code hook with the default rules and
  capacity (it used to wrap commands with hand-picked demands), includes heavy commands the rules don't
  recognize, and records how loaded the machine was at the start. A fake agent no longer holds its
  one-Blender lock while its hook waits for a slot, which had stalled every other agent's Blender.
- Updates for macOS: the three release builds each rewrote `latest.json` at the same time, so a
  release could list only one platform (0.2.28 listed only Linux). It is now written once, after all
  builds, from the signed bundles.

### Changed
- README and site rebuilt for release: a demo (four agents start heavy work at once, without and with
  the balancer) as a GIF in the README and a video on the site, real panel screenshots from demo data,
  benchmark numbers up front, and the site in neutral grays like the app. The demo is
  `assets/demo/demo.html`; `node assets/demo/render.mjs` renders it. Demo data now includes the last
  30 minutes and a day for Today.
- Panel header: a Pause button pauses all heavy work in one click (it turns into Resume while anything
  is paused), and the gear opens Settings directly. No more gear menu: ⌘Q quits, and Quit stays in the
  menu-bar icon's menu. Sessions now come right after the tiles, with Today at the bottom.
- Charts in the panel: Memory, Processor and Swap tiles show the last 30 minutes (a smooth line with a
  soft gradient for memory and swap, bars for the processor), Disk free has a usage bar, and Today draws
  memory in use and swap as smooth lines with the times you were away along the bottom.
- No Dock icon again: the app is a menu-bar-only app from launch (LSUIElement) and stays one after opening
  Settings, the gear menu or a notification.
- The panel is drawn on the system popover material, rounded by macOS, so its corners and shadow match.
- One panel and a Settings window, as menu-bar apps do on the Mac. The separate dashboard window is gone
  from the app: Today (a small memory and swap chart, tap for the numbered slow patches), Left behind
  (processes from ended sessions, Close all) and closing quiet idle sessions moved into the panel. The
  gear opens a menu with Settings… (its own window), Pause all heavy work and Quit; the tray menu has
  Open panel, Settings…, Open at login and Quit. Settings gains Open at login. The panel's corners are 16 pt.
- First run is one Start button: it connects every agent found on the Mac, turns on pausing when memory
  runs out, opens the app at login and asks about notifications once. After that nothing asks again.
- Notifications come from Agents Balancer itself while the app runs (hooks hand them to the app), not
  from Script Editor. The cleanup agent opens in Terminal without asking to control Terminal.
- Closing quiet sessions and leftovers takes one click (chats stay saved; only processes of ended or idle
  sessions are touched).
- "Working" (panel and dashboard) lists every session that is working right now, not only ones running
  something heavy. Claude Code turns are tracked from the prompt to Stop; other agents count while they
  hold work, write to their transcript or use the processor.
- Priority is a High / Normal / Low switch on working sessions, replacing the session/project drop-down.
- Panel follows the design: project load in group headers, "next" / "2nd" on waiting work, work saved for
  later in its own "While you're away" zone, and "Close N idle sessions" when memory is tight.
- Settings has Limits: hold heavy work above N% memory, sessions with heavy work at once, disk warning.

- The dashboard is grouped by session: one card per working session (title, project, agent, CPU and
  memory, priority, Pause) with its tasks inside. Many processes of one kind show as one task with a
  count (Python ×14) and open into a list with each process's CPU and memory. Idle and recent
  sessions are listed below; machine tiles and slot use sit on the left.

### Fixed
- A heavy process started through an interpreter is named by its script ("whisper part1.wav", "Speech transcription"), not by a cut-off interpreter path ("Py"); panel rows say which session they belong to.
- Dragging projects to reorder them works in the app (Tauri's file-drop handler no longer eats it).
- A session holds its place under the session ceiling only while it has work and 5 minutes after,
  not for as long as the agent runs. Notes written with heredocs are not classified as builds.
- Readable names: `npm ci` shows as Installing packages, an agent's headless Chrome as Browser (Chrome).

### Removed

- Removed token usage, subscription limits, the Claude status line tap and the morning report.
  `agents-balancer usage`, `limits` and `report` and the `balancer_report` MCP tool are gone, and
  sessions no longer carry token counts. Connecting Claude Code again takes an old status line tap
  out and puts your own status line back; until then `agents-balancer statusline --chain` only
  passes through to it.

### Changed

- Codex, Gemini CLI, Cursor and OpenCode can be connected in Settings, like Claude Code and pi: their
  heavy shell commands wait for a slot too. `agents-balancer install --only codex,gemini,cursor,opencode`.
- The pi chip says pi and has the pi logo. On macOS the panel has rounded corners.
- Agents show their real logos (Claude, Codex, Gemini, Cursor, OpenCode, Kimi, Z.ai, Hermes;
  from lobe-icons, MIT) instead of letters. Kimi, Z.ai and Hermes are listed as coming soon.
- New app icon: the menu-bar eye on a graphite tile, ochre pupil. The panel logo and the site match.
- Panel footer is four small icon buttons: dashboard, one pause/resume toggle, settings, quit.
  The duplicate settings gear and the ⋯ menu are gone.
- Neutral look that follows the macOS accent colour (blue by default); meters are grey.
- Much lighter in the background: the menu-bar icon no longer rescans session transcripts every
  4 s; slow parts are cached for 15-60 s (idle CPU about 0.4%, 1.5% with the panel open).
- Rust builds (`cargo build/check/clippy/test`, `tauri build/dev`) run one at a time on Macs with
  24 GB or less; JS test runners, `tsc` and package installs wait for a CPU slot too.
- No new heavy work starts while swap grew more than 1.5 GB in the last 10 minutes.
- Settings has **Pause heavy work when memory runs out** (off by default). The panel says when no
  agent is connected or the watchdog only watches, instead of looking calm.

- No more night window. Work marked **Later** (the `later` level; `night` still works as its old
  name) starts when you step away: the screen locks or you are idle for 15 min, set in Settings.
  One notification when all of it is done. `agents-balancer away on|off|auto` replaces `night`.
- Drag projects in the panel to choose which goes first; the order breaks ties inside a priority
  level. **Later** / **Run now** on a waiting row moves work that is already queued.

- Redesigned menu-bar panel: memory pressure, processor, swap (with its 10-minute trend) and disk
  as four tiles; one "Now" list of heavy work grouped by project, each row with the agent that
  started it and a readable name ("Rust build", "Xcode tests"); idle sessions folded into one
  line; agents are connected from Settings with one toggle each; quit and other rare actions
  live in a ⋯ menu. Neutral macOS colours with a graphite accent, light and dark.
- **Open dashboard** works again: the page asks the app through an `abapp://` link instead of
  Tauri IPC, and outside the app the backend opens the dashboard in the default browser.

### Added

- Desktop app for macOS, Windows and Linux: a tray / menu-bar icon that opens a panel with
  memory, the heavy-work queue, every live agent session and subscription limits, plus the full
  dashboard window. Installers on every push to `main`.
- **Connect** and **Disconnect** in the panel install or remove the Claude Code hooks and the pi
  extension, pointing at the CLI bundled inside the app.
- `agents-balancer loadtest`: fake agents compete for heavy-work slots through the real queue,
  with a safety stop; also a button in the panel.
- `agents-balancer app-server`, the backend the desktop app runs (dashboard, panel, watchdog loop).
- Website at balancer.stilldash.com.
- New icon: a seesaw with one heavy disc balanced against two light ones; in the menu bar the
  beam tilts while work is waiting.
- `--version`.

## [0.2.0]

- Queue with priorities and a night window, watchdog (dry-run by default), harness adapters for
  Claude Code, Codex, pi, Orca, OpenCode, Gemini CLI and Cursor, usage and limits, MCP server,
  tray and dashboard, morning report, optional ssh offload. macOS, Linux and Windows.
