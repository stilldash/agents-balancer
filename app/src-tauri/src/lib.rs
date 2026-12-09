//! Agents Balancer desktop app: a tray icon, a popover panel and a Settings window.
//!
//! The app itself holds no logic. It starts the bundled agents-balancer CLI as
//! `agents-balancer app-server`, which prints one JSON line with the local URLs
//! (127.0.0.1, random port, per-run token) and serves the panel, the settings page and
//! the watchdog loop. The backend exits when its stdin closes, so it never
//! outlives the app.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde::Deserialize;
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_positioner::{Position, WindowExt};
use tauri_plugin_updater::UpdaterExt;

const TRAY_ID: &str = "main";
// Menu-bar icons, drawn by app/scripts/tray-icons.py: an eye that watches the machine. calm (looks
// ahead), waiting (looks aside at the queue), away (half closed), alert (red pupil, the only colour).
#[cfg(target_os = "macos")]
mod tray_png {
    // Template images (black + alpha): macOS tints them for light and dark menu bars.
    pub const CALM: &[u8] = include_bytes!("../icons/tray/calm.png");
    pub const WAITING: &[u8] = include_bytes!("../icons/tray/waiting.png");
    pub const AWAY: &[u8] = include_bytes!("../icons/tray/away.png");
    // A template image loses its colour, so the red-pupil icon is a plain image in two inks.
    pub const ALERT: &[u8] = include_bytes!("../icons/tray/alert.png");
    pub const ALERT_ON_DARK: &[u8] = include_bytes!("../icons/tray/alert-white.png");
}
#[cfg(not(target_os = "macos"))]
mod tray_png {
    pub const CALM: &[u8] = include_bytes!("../icons/tray/calm-light.png");
    pub const WAITING: &[u8] = include_bytes!("../icons/tray/waiting-light.png");
    pub const AWAY: &[u8] = include_bytes!("../icons/tray/away-light.png");
    pub const ALERT: &[u8] = include_bytes!("../icons/tray/alert-light.png");
    pub const ALERT_ON_DARK: &[u8] = ALERT;
}
const REOPEN_GUARD: Duration = Duration::from_millis(250);
const PANEL_W: f64 = 380.0;
const PANEL_H: f64 = 640.0;
#[cfg(target_os = "macos")]
const PANEL_RADIUS: f64 = 16.0;
const UPDATE_EVERY: Duration = Duration::from_secs(3600);
/// Opening the panel checks again when the last check is older than this.
const RECHECK_ON_OPEN: Duration = Duration::from_secs(10 * 60);

#[derive(Deserialize, Clone, Default)]
struct Urls {
    url: String,
    panel: String,
}

#[derive(Default)]
struct Backend {
    child: Mutex<Option<Child>>,
    // Held open so the backend sees EOF (and exits) only when the app is gone.
    stdin: Mutex<Option<ChildStdin>>,
    urls: Mutex<Option<Urls>>,
    error: Mutex<Option<String>>,
}

#[derive(Default)]
struct LastBlurHide(Mutex<Option<Instant>>);

/// A newer signed version found on GitHub, offered in the menu and the panel. Nothing downloads
/// until the user clicks; `updating` is set while it downloads and installs.
#[derive(Default)]
struct UpdateOffer(Mutex<Offer>);

#[derive(Default)]
struct Offer {
    update: Option<tauri_plugin_updater::Update>,
    updating: bool,
    checked_at: Option<Instant>,
}

/// The offered version and whether it is installing, for the menu and the panel.
fn offer(app: &AppHandle) -> Option<(String, bool)> {
    let o = app.state::<UpdateOffer>();
    let o = o.0.lock().unwrap();
    o.update.as_ref().map(|u| (u.version.clone(), o.updating))
}

/// The tray menu's "Open at login" item, kept in step when the Settings window changes it.
#[derive(Default)]
struct LoginItem(Mutex<Option<CheckMenuItem<tauri::Wry>>>);

#[derive(Deserialize)]
struct Note {
    title: String,
    text: String,
}

#[derive(Deserialize)]
struct TrayInfo {
    /// Legacy ok / warn / critical, used only when `icon` is missing (older backend).
    state: String,
    /// calm / waiting / away / alert
    #[serde(default)]
    icon: Option<String>,
    tooltip: String,
    #[serde(default)]
    notes: Vec<Note>,
}

impl TrayInfo {
    fn icon_state(&self) -> &str {
        match self.icon.as_deref() {
            Some(s) => s,
            None if self.state == "ok" => "calm",
            None => "waiting",
        }
    }
}

// ------------------------------------------------------------------ backend
fn exe_name() -> &'static str {
    if cfg!(windows) {
        "agents-balancer.exe"
    } else {
        "agents-balancer"
    }
}

/// The CLI to run: $AGENTS_BALANCER_BACKEND, the bundled one, or (debug builds) the source checkout.
fn backend_command(app: &AppHandle) -> Command {
    if let Ok(p) = std::env::var("AGENTS_BALANCER_BACKEND") {
        return Command::new(p);
    }
    if let Ok(dir) = app.path().resource_dir() {
        let bundled = dir.join("backend").join(exe_name());
        if bundled.exists() {
            return Command::new(bundled);
        }
    }
    let src = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../src");
    let mut c = Command::new(if cfg!(windows) { "python" } else { "python3" });
    c.args(["-m", "agents_balancer"]).env("PYTHONPATH", src);
    c
}

fn start_backend(app: &AppHandle) -> Result<Urls, String> {
    let mut cmd = backend_command(app);
    cmd.arg("app-server")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("cannot start the backend: {e}"))?;
    let stdout = child.stdout.take().ok_or("no backend stdout")?;
    let stdin = child.stdin.take();
    let mut line = String::new();
    BufReader::new(stdout)
        .read_line(&mut line)
        .map_err(|e| format!("backend did not answer: {e}"))?;
    let urls: Urls = serde_json::from_str(line.trim())
        .map_err(|e| format!("backend said {:?}: {e}", line.trim()))?;
    let b = app.state::<Backend>();
    *b.child.lock().unwrap() = Some(child);
    *b.stdin.lock().unwrap() = stdin;
    *b.urls.lock().unwrap() = Some(urls.clone());
    Ok(urls)
}

fn stop_backend(app: &AppHandle) {
    let b = app.state::<Backend>();
    b.stdin.lock().unwrap().take(); // EOF: the backend resumes anything it paused and exits
    let child = b.child.lock().unwrap().take();
    if let Some(mut child) = child {
        for _ in 0..30 {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let _ = child.kill();
    }
}

fn base_url(app: &AppHandle) -> Option<String> {
    let urls = app.state::<Backend>().urls.lock().unwrap().clone()?;
    let token = urls.url.split("token=").nth(1)?.to_string();
    let base = urls.url.split("/?").next()?.to_string();
    Some(format!("{base}/api/tray?token={token}"))
}

// ------------------------------------------------------------------ windows
/// The pages ask the app for things by navigating to abapp://<command>: the pages come from the
/// local backend, so this works without exposing Tauri IPC to them. Returns false to cancel.
fn app_link(app: &AppHandle, url: &tauri::Url) -> bool {
    if url.scheme() != "abapp" {
        return true;
    }
    let app = app.clone();
    let on = url.query_pairs().any(|(k, v)| k == "on" && v == "1");
    match url.host_str().unwrap_or_default() {
        "settings" => {
            let h = app.clone();
            let _ = app.run_on_main_thread(move || open_settings_window(&h));
        }
        "login" => set_login(&app, on),
        // First run: open at login, and one notification now so macOS asks about them once, here.
        "onboard" => {
            set_login(&app, true);
            let _ = app
                .notification()
                .builder()
                .title("Agents Balancer is on")
                .body("It tells you here when saved work is done or the Mac runs short of memory.")
                .show();
            stay_out_of_dock(&app);
        }
        "hide" => {
            if let Some(p) = app.get_webview_window("panel") {
                let _ = p.hide();
            }
        }
        "quit" => app.exit(0),
        "update" => install_update(&app),
        _ => {}
    }
    false
}

fn ensure_panel(app: &AppHandle) -> Option<tauri::WebviewWindow> {
    if let Some(w) = app.get_webview_window("panel") {
        return Some(w);
    }
    let url = match app.state::<Backend>().urls.lock().unwrap().clone() {
        Some(u) => WebviewUrl::External(format!("{}&shell=1", u.panel).parse().ok()?),
        None => WebviewUrl::App("index.html".into()),
    };
    let handle = app.clone();
    let builder = WebviewWindowBuilder::new(app, "panel", url)
        .on_navigation(move |u| app_link(&handle, u))
        .title("Agents Balancer")
        .inner_size(PANEL_W, PANEL_H)
        .resizable(false)
        .decorations(false)
        .always_on_top(true)
        .skip_taskbar(true)
        // Tauri's file-drop handler swallows HTML drag and drop; the page reorders projects by dragging.
        .disable_drag_drop_handler()
        .visible(false);
    // macOS: a transparent window behind the system popover material, rounded by AppKit itself, so the
    // corners and the shadow follow one shape like the system's own menu-bar panels.
    #[cfg(target_os = "macos")]
    let builder = builder.transparent(true).shadow(true);
    let w = builder.build().ok()?;
    #[cfg(target_os = "macos")]
    {
        use window_vibrancy::{apply_vibrancy, NSVisualEffectMaterial, NSVisualEffectState};
        let _ = apply_vibrancy(
            &w,
            NSVisualEffectMaterial::Popover,
            Some(NSVisualEffectState::Active),
            Some(PANEL_RADIUS),
        );
    }
    Some(w)
}

/// Settings in their own standard window, as macOS apps do (the panel's gear and the tray menu).
/// A menu-bar app never shows in the Dock. Opening a window or posting a notification can turn the
/// app back into a regular one on macOS, so this is asserted again after each of those.
fn stay_out_of_dock(app: &AppHandle) {
    #[cfg(target_os = "macos")]
    {
        let h = app.clone();
        let _ = app.run_on_main_thread(move || {
            let _ = h.set_activation_policy(tauri::ActivationPolicy::Accessory);
        });
    }
    #[cfg(not(target_os = "macos"))]
    let _ = app;
}

fn open_settings_window(app: &AppHandle) {
    let _guard = DockGuard(app.clone());
    if let Some(p) = app.get_webview_window("panel") {
        let _ = p.hide();
    }
    if let Some(w) = app.get_webview_window("settings") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        return;
    }
    let Some(urls) = app.state::<Backend>().urls.lock().unwrap().clone() else {
        return;
    };
    let Ok(parsed) = format!("{}&shell=1&view=settings", urls.panel).parse() else {
        return;
    };
    let handle = app.clone();
    if let Ok(w) = WebviewWindowBuilder::new(app, "settings", WebviewUrl::External(parsed))
        .on_navigation(move |u| app_link(&handle, u))
        .title("Agents Balancer Settings")
        .inner_size(480.0, 680.0)
        .min_inner_size(420.0, 420.0)
        .minimizable(false)
        .disable_drag_drop_handler()
        .build()
    {
        let _ = w.set_focus();
    }
}

/// Re-asserts the menu-bar-only policy when it goes out of scope.
struct DockGuard(AppHandle);
impl Drop for DockGuard {
    fn drop(&mut self) {
        stay_out_of_dock(&self.0);
    }
}

fn set_login(app: &AppHandle, on: bool) {
    let al = app.autolaunch();
    let _ = if on { al.enable() } else { al.disable() };
    if let Some(item) = app.state::<LoginItem>().0.lock().unwrap().as_ref() {
        let _ = item.set_checked(al.is_enabled().unwrap_or(on));
    }
}

/// Menu items from the tray menu.
fn on_menu(app: &AppHandle, event: MenuEvent) {
    match event.id.as_ref() {
        "open" => show_panel(app),
        "settings" => open_settings_window(app),
        "login" => {
            let on = app.autolaunch().is_enabled().unwrap_or(false);
            set_login(app, !on);
        }
        "quit" => app.exit(0),
        "update" => install_update(app),
        _ => {}
    }
}

/// "Update to X…" on top of a menu while an update is on offer ("Updating…" while it installs).
fn add_update(app: &AppHandle, menu: &Menu<tauri::Wry>) -> tauri::Result<()> {
    if let Some((v, updating)) = offer(app) {
        let (text, enabled) = if updating {
            ("Updating Agents Balancer…".to_string(), false)
        } else {
            (format!("Update to {v}…"), true)
        };
        let item = MenuItem::with_id(app, "update", text, enabled, None::<&str>)?;
        menu.insert(&item, 0)?;
        menu.insert(&PredefinedMenuItem::separator(app)?, 1)?;
    }
    Ok(())
}

/// Checks GitHub for a newer release a minute after start, every hour, and when the panel opens
/// if the last check is over 10 minutes old. A newer signed version is only offered, in the tray
/// menu and the panel; nothing downloads until a click.
fn spawn_updater(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let mut wait = Duration::from_secs(60);
        loop {
            let _ = tauri::async_runtime::spawn_blocking(move || std::thread::sleep(wait)).await;
            wait = UPDATE_EVERY;
            check_update(&app).await;
        }
    });
}

/// Opening the panel: check again unless a check ran recently, so a release that came out
/// after start shows up without waiting for the hourly check.
fn recheck_on_open(app: &AppHandle) {
    let due = app
        .state::<UpdateOffer>()
        .0
        .lock()
        .unwrap()
        .checked_at
        .is_none_or(|t| t.elapsed() > RECHECK_ON_OPEN);
    if due {
        let app = app.clone();
        tauri::async_runtime::spawn(async move { check_update(&app).await });
    }
}

async fn check_update(app: &AppHandle) {
    {
        let o = app.state::<UpdateOffer>();
        let mut o = o.0.lock().unwrap();
        if o.updating {
            return;
        }
        o.checked_at = Some(Instant::now());
    }
    let Ok(updater) = app.updater() else { return };
    let Ok(Some(update)) = updater.check().await else {
        return;
    };
    let is_new = offer(app).is_none_or(|(v, _)| v != update.version);
    app.state::<UpdateOffer>().0.lock().unwrap().update = Some(update);
    if is_new {
        refresh_update_ui(app);
    }
}

/// Rebuild the tray menu and tell the panel after the offer changed.
fn refresh_update_ui(app: &AppHandle) {
    if let (Some(tray), Ok(menu)) = (app.tray_by_id(TRAY_ID), tray_menu(app)) {
        let _ = tray.set_menu(Some(menu));
    }
    tell_panel_about_update(app);
}

/// Menu or panel click: download, install (the updater verifies the signature), restart.
fn install_update(app: &AppHandle) {
    let update = {
        let o = app.state::<UpdateOffer>();
        let mut o = o.0.lock().unwrap();
        if o.updating {
            return;
        }
        let Some(u) = o.update.clone() else { return };
        o.updating = true;
        u
    };
    refresh_update_ui(app);
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        match update.download_and_install(|_, _| {}, || {}).await {
            Ok(()) => {
                stop_backend(&app);
                app.restart();
            }
            Err(e) => {
                eprintln!("agents-balancer: update failed: {e}");
                app.state::<UpdateOffer>().0.lock().unwrap().updating = false;
                refresh_update_ui(&app);
                let _ = app
                    .notification()
                    .builder()
                    .title("Update failed")
                    .body("Try again later.")
                    .show();
            }
        }
    });
}

fn tell_panel_about_update(app: &AppHandle) {
    let Some((v, updating)) = offer(app) else {
        return;
    };
    if let Some(p) = app.get_webview_window("panel") {
        let _ = p.eval(format!(
            "window.abUpdate && window.abUpdate({v:?}, {updating})"
        ));
    }
}

#[cfg(any(target_os = "macos", target_os = "windows"))]
const PANEL_POSITION: Position = Position::TrayCenter;
#[cfg(not(any(target_os = "macos", target_os = "windows")))]
const PANEL_POSITION: Position = Position::TopRight;

fn show_panel(app: &AppHandle) {
    let Some(panel) = ensure_panel(app) else {
        return;
    };
    // Before the first tray click the tray position is unknown: fall back to the top-right corner.
    if panel.as_ref().window().move_window(PANEL_POSITION).is_err() {
        let _ = panel.as_ref().window().move_window(Position::TopRight);
    }
    let _ = panel.show();
    let _ = panel.set_focus();
    tell_panel_about_update(app);
    recheck_on_open(app);
}

fn toggle_panel(app: &AppHandle) {
    if let Some(panel) = app.get_webview_window("panel") {
        if panel.is_visible().unwrap_or(false) {
            let _ = panel.hide();
            return;
        }
    }
    let recently = app
        .state::<LastBlurHide>()
        .0
        .lock()
        .unwrap()
        .is_some_and(|t| t.elapsed() < REOPEN_GUARD);
    if !recently {
        show_panel(app);
    }
}

// ------------------------------------------------------------------ tray
/// Is the menu bar dark? Only asked while the (non-template) alert icon is showing.
#[cfg(target_os = "macos")]
fn menu_bar_dark() -> bool {
    Command::new("defaults")
        .args(["read", "-g", "AppleInterfaceStyle"])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim() == "Dark")
        .unwrap_or(false)
}
#[cfg(not(target_os = "macos"))]
fn menu_bar_dark() -> bool {
    false
}

/// The image for a state, and whether macOS should treat it as a template.
fn icon(state: &str, dark: bool) -> Option<(Image<'static>, bool)> {
    let (bytes, template) = match state {
        "waiting" => (tray_png::WAITING, true),
        "away" => (tray_png::AWAY, true),
        "alert" if dark => (tray_png::ALERT_ON_DARK, false),
        "alert" => (tray_png::ALERT, false),
        _ => (tray_png::CALM, true),
    };
    Image::from_bytes(bytes).ok().map(|i| (i, template))
}

fn set_icon(tray: &TrayIcon, state: &str, dark: bool) {
    if let Some((img, template)) = icon(state, dark) {
        let _ = if template {
            tray.set_icon_templated(Some(img))
        } else {
            tray.set_icon(Some(img))
        };
    }
}

fn tray_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let open = MenuItem::with_id(app, "open", "Open panel", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "Settings…", true, None::<&str>)?;
    let login_on = app.autolaunch().is_enabled().unwrap_or(false);
    let login =
        CheckMenuItem::with_id(app, "login", "Open at login", true, login_on, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit Agents Balancer", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&open, &settings, &sep, &login, &sep, &quit])?;
    add_update(app, &menu)?;
    *app.state::<LoginItem>().0.lock().unwrap() = Some(login);
    Ok(menu)
}

fn init_tray(app: &AppHandle) -> tauri::Result<()> {
    let menu = tray_menu(app)?;
    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .tooltip("Agents Balancer")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray: &TrayIcon, event| {
            tauri_plugin_positioner::on_tray_event(tray.app_handle(), &event);
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                toggle_panel(tray.app_handle());
            }
        });
    if let Some((img, template)) = icon("calm", false) {
        builder = if template {
            builder.icon_templated(img)
        } else {
            builder.icon(img)
        };
    }
    builder.build(app)?;
    Ok(())
}

/// Every few seconds: tray icon and tooltip from /api/tray. No menu-bar title: the icon's shape is the state.
fn spawn_tray_poller(app: AppHandle) {
    std::thread::spawn(move || {
        let mut last: Option<(String, bool)> = None;
        loop {
            std::thread::sleep(Duration::from_secs(4));
            let Some(url) = base_url(&app) else { continue };
            let info: Option<TrayInfo> = ureq::get(&url)
                .timeout(Duration::from_secs(10))
                .call()
                .ok()
                .and_then(|r| r.into_string().ok())
                .and_then(|s| serde_json::from_str(&s).ok());
            let Some(tray) = app.tray_by_id(TRAY_ID) else {
                continue;
            };
            match info {
                Some(i) => {
                    for n in &i.notes {
                        let _ = app
                            .notification()
                            .builder()
                            .title(&n.title)
                            .body(&n.text)
                            .show();
                    }
                    if !i.notes.is_empty() {
                        stay_out_of_dock(&app);
                    }
                    let state = i.icon_state().to_string();
                    let dark = state == "alert" && menu_bar_dark();
                    let now = Some((state, dark));
                    if last != now {
                        if let Some((state, dark)) = &now {
                            set_icon(&tray, state, *dark);
                        }
                        last = now;
                    }
                    let _ = tray.set_tooltip(Some(format!("Agents Balancer — {}", i.tooltip)));
                }
                None => {
                    let err = app.state::<Backend>().error.lock().unwrap().clone();
                    let _ = tray.set_tooltip(Some(format!(
                        "Agents Balancer — backend not running{}",
                        err.map(|e| format!(": {e}")).unwrap_or_default()
                    )));
                }
            }
        }
    });
}

// ------------------------------------------------------------------ commands
#[tauri::command]
fn open_settings(app: AppHandle) {
    open_settings_window(&app);
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    app.exit(0);
}

#[tauri::command]
fn hide_panel(app: AppHandle) {
    if let Some(p) = app.get_webview_window("panel") {
        let _ = p.hide();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_panel(app);
        }))
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec!["--hidden"]),
        ))
        .plugin(tauri_plugin_positioner::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(Backend::default())
        .manage(LastBlurHide::default())
        .manage(LoginItem::default())
        .manage(UpdateOffer::default())
        // The tray menu's items arrive here.
        .on_menu_event(on_menu)
        .on_window_event(|window, event| {
            if window.label() == "panel" {
                if let tauri::WindowEvent::Focused(false) = event {
                    let app = window.app_handle();
                    *app.state::<LastBlurHide>().0.lock().unwrap() = Some(Instant::now());
                    let _ = window.hide();
                }
            }
        })
        .setup(|app| {
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Accessory);
            init_tray(app.handle())?;
            let handle = app.handle().clone();
            std::thread::spawn(move || match start_backend(&handle) {
                Ok(urls) => {
                    if let (Some(p), Ok(u)) =
                        (handle.get_webview_window("panel"), urls.panel.parse())
                    {
                        let _ = p.navigate(u);
                    }
                    // Started at login: stay in the tray. Opened by hand: show what it does.
                    if !std::env::args().any(|a| a == "--hidden") {
                        let h = handle.clone();
                        let _ = handle.run_on_main_thread(move || show_panel(&h));
                    }
                }
                Err(e) => {
                    eprintln!("agents-balancer: {e}");
                    *handle.state::<Backend>().error.lock().unwrap() = Some(e);
                }
            });
            spawn_tray_poller(app.handle().clone());
            spawn_updater(app.handle().clone());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            open_settings,
            quit_app,
            hide_panel
        ])
        .build(tauri::generate_context!())
        .expect("error while building Agents Balancer");
    app.run(|app, event| match event {
        RunEvent::ExitRequested { api, code, .. } => {
            // Closing the Settings window must not quit a tray app.
            if code.is_none() {
                api.prevent_exit();
            }
        }
        // Opening the app again (Finder, Spotlight, Launchpad) shows the panel.
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_panel(app),
        RunEvent::Exit => stop_backend(app),
        _ => {}
    });
}
