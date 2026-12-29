mod apply;
mod catalog;
mod color;
mod config;
mod images;
mod loading;
mod motion;
mod navigation;
mod panel;
mod render;
mod shortcut;
use catalog::Wall;
use gtk::{gdk, gio, glib, prelude::*};
use motion::Motion;
use render::{Canvas, Card, Layout};
use serde_json::Value;
use std::{
    cell::{Cell, RefCell},
    collections::{HashMap, HashSet, VecDeque},
    path::PathBuf,
    process::Command,
    rc::Rc,
    time::Duration,
};
use unicode_normalization::{char::is_combining_mark, UnicodeNormalization};

struct State {
    app: gtk::Application,
    window: gtk::ApplicationWindow,
    area: Canvas,
    stack: gtk::Stack,
    bar: gtk::Box,
    style: gtk::CssProvider,
    config: RefCell<Value>,
    path: PathBuf,
    cache: PathBuf,
    walls: Vec<Wall>,
    meta: RefCell<Value>,
    visible: RefCell<Vec<usize>>,
    active: RefCell<String>,
    search: Cell<bool>,
    search_names: std::cell::OnceCell<Vec<String>>,
    search_id: RefCell<Option<glib::SourceId>>,
    motion: RefCell<Motion>,
    layout: Cell<Layout>,
    fps: f64,
    selected: Cell<i32>,
    ticking: Cell<bool>,
    cards: RefCell<HashMap<usize, Card>>,
    queue: RefCell<VecDeque<usize>>,
    loading: RefCell<HashSet<usize>>,
    failed: RefCell<HashSet<usize>>,
    release: RefCell<Option<glib::SourceId>>,
    epoch: Cell<u64>,
    opening: Cell<bool>,
    busy: Cell<bool>,
    monitor: RefCell<Option<gio::FileMonitor>>,
    first_idle: Cell<bool>,
    press: Cell<Option<(f64, f64)>>,
    drag: Cell<Option<f64>>,
}
fn norm(s: &str) -> String {
    s.trim()
        .to_lowercase()
        .nfkd()
        .filter(|&c| !is_combining_mark(c))
        .collect()
}
fn dimensions(c: &Value) -> (i32, i32) {
    let w = gdk::Display::default()
        .and_then(|d| d.monitors().item(0))
        .and_then(|m| m.downcast::<gdk::Monitor>().ok())
        .map_or(1920, |m| m.geometry().width());
    (
        w,
        (128.
            + c["panel_height"].as_f64().unwrap_or(500.)
                * c["vertical_scale"].as_f64().unwrap_or(1.1))
        .ceil() as i32,
    )
}
fn css(provider: &gtk::CssProvider, c: &Value) {
    let opacity =
        |key: &str, default: f64| c[key].as_f64().unwrap_or(default).clamp(0., 100.).trunc() / 100.;
    provider.load_from_string(&format!(".color-filter {{background-color:rgba(57,58,58,{:.2});}} .settings-view {{background-color:rgba(34,34,34,{:.2});}}",opacity("filter_opacity",60.),opacity("settings_opacity",95.)));
}
impl State {
    fn create(app: &gtk::Application, path: PathBuf, config: Value, cache: PathBuf) -> Rc<Self> {
        let display = gdk::Display::default().unwrap();
        for source in [
            include_str!("../ui/color_filter.css"),
            include_str!("../ui/settings.css"),
            include_str!("../ui/window.css"),
        ] {
            let css = gtk::CssProvider::new();
            css.load_from_string(source);
            gtk::style_context_add_provider_for_display(
                &display,
                &css,
                gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
            );
        }
        let style = gtk::CssProvider::new();
        css(&style, &config);
        gtk::style_context_add_provider_for_display(
            &display,
            &style,
            gtk::STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
        );
        let (w, h) = dimensions(&config);
        let layout = Layout::new(w, h, &config);
        let window = gtk::ApplicationWindow::builder()
            .application(app)
            .title("HyprQuickPaper GNOME")
            .decorated(false)
            .resizable(false)
            .default_width(w)
            .default_height(h)
            .build();
        window.set_focus_visible(false);
        window.add_css_class("hyprquickpaper-window");
        let area: Canvas = glib::Object::new();
        area.set_focusable(true);
        area.set_hexpand(true);
        area.set_vexpand(true);
        area.set_size_request(1, 1);
        let bar = gtk::Box::new(gtk::Orientation::Horizontal, 12);
        bar.add_css_class("color-filter");
        bar.set_halign(gtk::Align::Center);
        bar.set_valign(gtk::Align::Start);
        bar.set_margin_top(16);
        let overlay = gtk::Overlay::new();
        overlay.add_css_class("hyprquickpaper-overlay");
        overlay.set_child(Some(&area));
        overlay.add_overlay(&bar);
        let stack = gtk::Stack::builder()
            .transition_type(gtk::StackTransitionType::SlideLeftRight)
            .transition_duration(160)
            .hexpand(true)
            .vexpand(true)
            .build();
        stack.add_named(&overlay, Some("picker"));
        window.set_child(Some(&stack));
        let walls = catalog::discover(&config, &cache);
        let meta = catalog::read_json(&cache.join("metadata.json"));
        let initial = if walls.is_empty() {
            0
        } else {
            layout.count / 2
        };
        let selected = initial % walls.len().max(1) as i32;
        let fps = config["max_fps"].as_f64().unwrap_or(0.).clamp(0., 240.);
        let state = Rc::new(Self {
            app: app.clone(),
            window,
            area,
            stack,
            style,
            bar,
            path,
            cache,
            config: config.into(),
            visible: (0..walls.len()).collect::<Vec<_>>().into(),
            walls,
            meta: meta.into(),
            active: Default::default(),
            search: false.into(),
            search_names: Default::default(),
            search_id: Default::default(),
            layout: layout.into(),
            motion: Motion::at(initial as usize).into(),
            selected: selected.into(),
            fps,
            ticking: false.into(),
            cards: Default::default(),
            queue: Default::default(),
            loading: Default::default(),
            failed: Default::default(),
            epoch: 0.into(),
            opening: true.into(),
            busy: false.into(),
            release: Default::default(),
            monitor: Default::default(),
            first_idle: true.into(),
            press: None.into(),
            drag: None.into(),
        });
        state.area.bind(Rc::downgrade(&state));
        state.inputs();
        state.toolbar();
        state.settings();
        state.plan(true);
        let weak = Rc::downgrade(&state);
        glib::timeout_add_local_once(Duration::from_millis(220), move || {
            if let Some(s) = weak.upgrade() {
                s.present()
            }
        });
        state
    }

    fn present(self: &Rc<Self>) {
        if !self.opening.replace(false) {
            return;
        }
        self.window.present();
        self.area.grab_focus();
        if !self.visible.borrow().is_empty() {
            self.center();
        }
        if catalog::stale(&self.walls, &self.meta.borrow()) {
            self.refresh_cache();
        }
    }
    fn apply(self: &Rc<Self>) {
        let list = self.visible.borrow();
        if list.is_empty() || self.busy.replace(true) {
            return;
        }
        let w = self.walls[list[self.selected.get() as usize % list.len()]].clone();
        self.queue.borrow_mut().clear();
        self.window.set_visible(false);
        gtk::prelude::WidgetExt::unrealize(&self.window);
        let s = self.clone();
        glib::spawn_future_local(async move {
            match gio::spawn_blocking(move || apply::set(w).map_err(|e| e.to_string())).await {
                Ok(Ok(())) => s.app.quit(),
                err => {
                    eprintln!("Cannot apply wallpaper: {err:?}");
                    s.busy.set(false);
                    s.plan(true);
                    s.window.present();
                }
            }
        });
    }
}
fn main() -> glib::ExitCode {
    if std::env::var_os("GSK_CACHE_TIMEOUT").is_none() {
        std::env::set_var("GSK_CACHE_TIMEOUT", "1");
    }
    let op = std::env::args().nth(1);
    if matches!(
        op.as_deref(),
        Some("--install-shortcut" | "--remove-shortcut")
    ) {
        let binding = (op.as_deref() == Some("--install-shortcut"))
            .then(|| std::env::args().nth(2).unwrap_or_default());
        return match shortcut::configure(binding.as_deref()) {
            Ok(()) => glib::ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("Cannot configure GNOME shortcut: {e}");
                glib::ExitCode::FAILURE
            }
        };
    }
    let path = config::path();
    if op.as_deref() == Some("--init") {
        if let Err(error) = config::init(&path) {
            eprintln!("Cannot initialize {}: {error}", path.display());
            return glib::ExitCode::FAILURE;
        }
        return glib::ExitCode::SUCCESS;
    }
    let config = catalog::read_json(&path);
    let cache = match config::validate(&config) {
        Ok(cache) => cache,
        Err(e) => {
            eprintln!("{}: {e}", path.display());
            return glib::ExitCode::FAILURE;
        }
    };
    if op.as_deref() == Some("--cache") {
        if let Err(e) = catalog::build(&config, &cache, std::env::args().skip(2).collect()) {
            eprintln!("{e}");
            return glib::ExitCode::FAILURE;
        }
        return glib::ExitCode::SUCCESS;
    }
    let app = gtk::Application::builder()
        .application_id(hqp_protocol::PICKER)
        .build();
    let slot = RefCell::new(None::<Rc<State>>);
    app.connect_activate(move |app| {
        if let Some(s) = slot.borrow().as_ref() {
            if !s.busy.get() {
                s.window.present();
            }
            return;
        }
        slot.replace(Some(State::create(
            app,
            path.clone(),
            config.clone(),
            cache.clone(),
        )));
    });
    app.run()
}
