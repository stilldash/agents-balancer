# Contributing to agents-balancer

Thanks for wanting to help. Bug reports, new harness adapters and fixes are all welcome.

## Before you start

- **Bugs:** open an issue with the bug template; include `agents-balancer status` output.
- **Features and new agent tools:** open an issue first, so we can agree on the shape.
- **Small fixes** (typos, docs, obvious one-liners): just open a pull request.

## Layout

- `src/agents_balancer/` — the Python package: queue, watchdog, harness adapters, CLI, MCP
  server and the panel's local backend (`ui/`, page in `ui/static/panel.html`). Only runtime
  dependency: `psutil`. The pi and OpenCode plugins live in `src/agents_balancer/assets/`.
- `app/` — the desktop app: a small Tauri (Rust) shell with the tray icon and windows. It runs
  the bundled CLI (`app/scripts/build-sidecar.py`, PyInstaller) as `agents-balancer app-server`.
- `.claude-plugin/`, `hooks/`, `commands/`, `bin/` — the Claude Code plugin; `package.json` — the
  pi package. Both are installed straight from the repository, so they stay at its root.
- `assets/` — icons and the demo (`assets/demo/demo.html`, `node assets/demo/render.mjs`).
- `bench/` — the benchmark behind the numbers in the README.
- `site/` — the website (balancer.stilldash.com), plain static files on Cloudflare.
- `docs/architecture.md` — module map and contracts.

## Development

```sh
python -m pip install -e .
python -m unittest discover -s tests           # all platforms
agents-balancer app-server --demo --forever     # the panel with synthetic data: open the "panel" URL it prints
```

Desktop app (needs Rust, Node 22 and the [Tauri prerequisites](https://tauri.app/start/prerequisites/)):

```sh
python app/scripts/build-sidecar.py             # bundled CLI into app/src-tauri/resources/
cd app && npm ci
npx tauri dev                                   # or: npx tauri build
```

## Safety rules for code that touches processes

- The watchdog only ever acts on processes under an agent process tree or a queue lease owner,
  never on the agents themselves, never on anything matching `never_touch`.
- Dry-run is the default. Anything new that can pause or kill must respect `enforce`.
- Tests may only signal processes they started.

## Releases

Every push to `main` (except docs and site changes) builds the desktop app for macOS, Windows and
Linux and publishes GitHub Release `v0.2.<run number>`. If any platform fails, nothing is published.

## Pull requests

- Branch from `main`, one focused change per PR; PRs are squash-merged.
- Run the tests (and `cargo fmt` / `cargo clippy -- -D warnings` for `app/`) before pushing.
- Update `CHANGELOG.md` under **Unreleased** for anything user-visible.
- Platform-specific code must not break the other platforms: CI runs all three.

By contributing you agree to the [Code of Conduct](CODE_OF_CONDUCT.md) and that your
contributions are licensed under the [MIT License](LICENSE).
