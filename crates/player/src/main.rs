mod actions;
mod session;
use session::Pause;
mod wayland;
use gst::prelude::*;
use gtk::{gdk, glib, prelude::*};
use std::{
    cell::{Cell, RefCell},
    path::{Path, PathBuf},
    rc::Rc,
    time::Duration,
};

mod pipeline;
mod runtime;
use hqp_protocol::{self as protocol, PLAYER as ID};
use pipeline::{Decoder, Stream};
const FADE: u32 = 360;
type Result<T> = std::result::Result<T, String>;

struct Player {
    win: gtk::ApplicationWindow,
    stack: gtk::Stack,
    pictures: [gtk::Picture; 2],
    visible: Cell<usize>,
    current: RefCell<Option<Stream>>,
    pending: RefCell<Option<Stream>>,
    serial: Cell<u64>,
    active: Cell<u64>,
    paused: Cell<Pause>,
    desktop: bool,
    request: RefCell<Option<String>>,
    timeout: RefCell<Option<glib::SourceId>>,
}
impl Player {
    fn new(app: &gtk::Application, desktop: bool) -> Rc<Self> {
        let win = gtk::ApplicationWindow::builder()
            .application(app)
            .title("HyprQuickPaper • Player")
            .decorated(!desktop)
            .default_width(960)
            .default_height(540)
            .build();
        let stack = gtk::Stack::builder()
            .hexpand(true)
            .vexpand(true)
            .transition_type(if desktop {
                gtk::StackTransitionType::None
            } else {
                gtk::StackTransitionType::Crossfade
            })
            .transition_duration(FADE)
            .build();
        let pictures = std::array::from_fn(|_| {
            let p = gtk::Picture::builder()
                .content_fit(gtk::ContentFit::Cover)
                .can_shrink(true)
                .hexpand(true)
                .vexpand(true)
                .build();
            stack.add_child(&p);
            p
        });
        win.set_child(Some(&stack));
        if desktop {
            if let Some(m) = gtk::prelude::WidgetExt::display(&win)
                .monitors()
                .item(0)
                .and_then(|v| v.downcast::<gdk::Monitor>().ok())
            {
                win.set_resizable(false);
                win.set_size_request(m.geometry().width(), m.geometry().height());
                win.set_default_size(m.geometry().width(), m.geometry().height());
            }
            win.connect_realize(|w| {
                if let Some(s) = w.surface() {
                    s.set_input_region(&gtk::cairo::Region::create())
                }
            });
        }
        let state = Rc::new(Self {
            win,
            stack,
            pictures,
            visible: 0.into(),
            current: Default::default(),
            pending: Default::default(),
            serial: 0.into(),
            active: 0.into(),
            paused: Pause::default().into(),
            desktop,
            request: Default::default(),
            timeout: Default::default(),
        });
        let weak = Rc::downgrade(&state);
        state.stack.connect_transition_running_notify(move |stack| {
            if !stack.is_transition_running() {
                if let Some(s) = weak.upgrade() {
                    s.clear_hidden()
                }
            }
        });
        let weak = Rc::downgrade(&state);
        let events = gtk::EventControllerKey::new();
        events.connect_key_pressed(move |_, key, _, _| {
            let Some(s) = weak.upgrade() else {
                return glib::Propagation::Proceed;
            };
            match key {
                gdk::Key::Escape => s.win.close(),
                gdk::Key::space => {
                    let _ = s.pause(!s.paused.get().manual);
                }
                gdk::Key::F11 => {
                    if s.win.is_fullscreen() {
                        s.win.unfullscreen()
                    } else {
                        s.win.fullscreen()
                    }
                }
                _ => return glib::Propagation::Proceed,
            }
            glib::Propagation::Stop
        });
        state.win.add_controller(events);
        state
    }

    fn cancel_timeout(&self) {
        if let Some(id) = self.timeout.take() {
            id.remove()
        }
    }
    fn clear_hidden(&self) {
        self.pictures[1 - self.visible.get()].set_paintable(gdk::Paintable::NONE)
    }
    fn pause(&self, manual: bool) -> Result<()> {
        self.update_pause(Pause {
            manual,
            ..self.paused.get()
        })
    }
    fn update_pause(&self, pause: Pause) -> Result<()> {
        if self.paused.get().active() != pause.active() {
            if let Some(s) = self.current.borrow().as_ref() {
                s.pipe
                    .set_state(if pause.active() {
                        gst::State::Paused
                    } else {
                        gst::State::Playing
                    })
                    .map_err(|e| e.to_string())?;
            }
        }
        self.paused.set(pause);
        Ok(())
    }
    fn finish(&self, ok: bool) {
        let Some(token) = self.request.take() else {
            return;
        };
        if let Some(bus) = self.win.application().and_then(|app| app.dbus_connection()) {
            let _ = bus.emit_signal(
                Some(protocol::PICKER),
                protocol::OBJECT,
                ID,
                "Result",
                Some(&(token, ok).to_variant()),
            );
        }
    }

    fn request(self: &Rc<Self>, path: &Path, token: Option<String>) -> Result<()> {
        self.cancel_timeout();
        self.pending.take();
        self.finish(false);
        self.request.replace(token);
        let result = self.play(path);
        if result.is_err() {
            self.finish(false);
            if self.current.borrow().is_none() {
                self.close()
            }
        }
        result
    }

    fn failed(self: &Rc<Self>, id: u64, message: String) {
        eprintln!("Playback: {message}");
        if id == self.active.get() {
            self.current.take();
            let idle = self.pending.borrow().is_none();
            if idle {
                self.close()
            }
            return;
        }
        if id != self.serial.get() {
            return;
        }
        self.cancel_timeout();
        let old = self.pending.take();
        if let Some(item) = old {
            let wayland = item.paint.is_none();
            let retry =
                item.decoder == Decoder::Hardware && std::env::var_os("HQP_DECODER").is_none();
            let generic =
                item.decoder != Decoder::Automatic && std::env::var_os("HQP_DECODER").is_none();
            let file = item.file.clone();
            drop(item);
            if wayland && self.open(&file, Decoder::Hardware, false).is_ok() {
                return;
            }
            if retry && self.open(&file, Decoder::Software, false).is_ok() {
                return;
            }
            if generic && self.open(&file, Decoder::Automatic, false).is_ok() {
                return;
            }
        }
        self.finish(false);
        if self.current.borrow().is_none() {
            self.close()
        }
    }
    fn close(&self) {
        self.finish(false);
        self.cancel_timeout();
        self.pending.take();
        self.current.take();
        if let Some(a) = self.win.application() {
            a.quit()
        }
    }
    fn commit(&self, id: u64) {
        if self.serial.get() != id {
            return;
        }
        let Some(s) = self.pending.take() else { return };
        self.cancel_timeout();
        if let (Some(handler), Some(p)) = (s.first.take(), &s.paint) {
            p.disconnect(handler)
        }
        let idx = 1 - self.visible.get();
        let old = self.current.take();
        if let Some(old) = old.as_ref() {
            if let Some(p) = &old.paint {
                if !self.desktop {
                    self.pictures[1 - idx].set_paintable(Some(&p.current_image()));
                }
            }
        }
        self.pictures[idx].set_paintable(s.paint.as_ref());
        self.visible.set(idx);
        self.stack.set_visible_child(&self.pictures[idx]);
        if !self.stack.is_transition_running() {
            self.clear_hidden()
        }
        self.active.set(id);
        if self.paused.get().active() {
            let _ = s.pipe.set_state(gst::State::Paused);
        }
        if !self.win.is_visible() {
            self.win.present()
        }
        if self.desktop {
            if let Some(bus) = self.win.application().and_then(|a| a.dbus_connection()) {
                let _ = bus.emit_signal(
                    Some(protocol::SHELL),
                    protocol::OBJECT,
                    ID,
                    "Ready",
                    Some(&(id,).to_variant()),
                );
            }
            session::remember(&s.file);
        }
        self.current.replace(Some(s));
        drop(old);
        self.finish(true);
    }

    fn play(self: &Rc<Self>, path: &Path) -> Result<()> {
        let request = std::env::var("HQP_DECODER").ok();
        let mode = Decoder::choose(
            request.as_deref(),
            gst::ElementFactory::find("vah264dec").is_some(),
        )?;
        if request.is_none() && !pipeline::iso_container(path) {
            return self.open(path, Decoder::Automatic, false);
        }
        let direct = self.desktop && mode == Decoder::Hardware && wayland::supported(&self.win);
        if direct && self.open(path, mode, true).is_ok() {
            return Ok(());
        }
        let result = self.open(path, mode, false);
        if result.is_err() && request.is_none() {
            if mode == Decoder::Hardware && self.open(path, Decoder::Software, false).is_ok() {
                return Ok(());
            }
            return self.open(path, Decoder::Automatic, false);
        }
        result
    }
    fn open(self: &Rc<Self>, path: &Path, mode: Decoder, direct: bool) -> Result<()> {
        if !path.is_file() {
            return Err("File not found".into());
        }
        let (pipe, sink) = pipeline::create(path, mode, direct)?;
        let paint = if direct {
            wayland::check_input(&sink, self.win.default_size())?;
            wayland::attach(&self.win, &sink)?;
            None
        } else {
            pipeline::normalize_sink_color(&sink)?;
            Some(sink.property::<gdk::Paintable>("paintable"))
        };
        let id = self.serial.get() + 1;
        self.serial.set(id);
        self.cancel_timeout();
        self.pending.take();
        let weak = Rc::downgrade(self);
        let fired = Cell::new(false);
        let handler = paint.as_ref().map(|paint| {
            paint.connect_invalidate_contents(move |p| {
                if p.intrinsic_width() < 1 || p.intrinsic_height() < 1 || fired.replace(true) {
                    return;
                }
                let w = weak.clone();
                glib::idle_add_local_once(move || {
                    if let Some(s) = w.upgrade() {
                        s.commit(id)
                    }
                });
            })
        });
        let weak = Rc::downgrade(self);
        let guard = pipe
            .bus()
            .ok_or("Missing bus")?
            .add_watch_local(move |_, msg| {
                let Some(s) = weak.upgrade() else {
                    return glib::ControlFlow::Break;
                };
                match msg.view() {
                    gst::MessageView::AsyncDone(_) if direct => s.commit(id),
                    gst::MessageView::Application(e)
                        if direct && e.structure().is_some_and(|m| m.name() == "hqp-use-gtk") =>
                    {
                        s.failed(id, "Using GTK for this source".into())
                    }
                    gst::MessageView::Error(e) => {
                        s.failed(id, format!("{} {:?}", e.error(), e.debug()))
                    }
                    gst::MessageView::Eos(_) if s.active.get() == id => {
                        let mut problem = false;
                        if let Some(v) = s.current.borrow().as_ref() {
                            v.loops.set(v.loops.get() + 1);
                            problem = v
                                .pipe
                                .seek_simple(
                                    gst::SeekFlags::FLUSH | gst::SeekFlags::KEY_UNIT,
                                    gst::ClockTime::ZERO,
                                )
                                .is_err();
                        }
                        if problem {
                            s.failed(id, "Loop seek failed".into());
                        }
                    }
                    _ => (),
                }
                glib::ControlFlow::Continue
            })
            .map_err(|e| e.to_string())?;
        self.pending.replace(Some(Stream {
            file: path.into(),
            pipe: pipe.clone(),
            sink,
            paint,
            decoder: mode,
            _watch: guard,
            first: Cell::new(handler),
            loops: 0.into(),
        }));
        let weak = Rc::downgrade(self);
        self.timeout.replace(Some(glib::timeout_add_local_once(
            Duration::from_secs(2),
            move || {
                if let Some(s) = weak.upgrade() {
                    s.timeout.take();
                    s.failed(id, "No decoded frame".into())
                }
            },
        )));
        if pipe.set_state(gst::State::Playing).is_err() {
            self.failed(id, "Cannot start pipeline".into());
        }
        Ok(())
    }
}

fn main() -> glib::ExitCode {
    let arg = std::env::args_os().nth(1);
    let mode = arg.as_ref().and_then(|s| s.to_str());
    if mode == Some("--prepare") {
        runtime::prepare(true);
        return match gst::init() {
            Ok(()) => glib::ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("Cannot prepare GStreamer: {e}");
                glib::ExitCode::FAILURE
            }
        };
    }
    if matches!(mode, Some("desktop" | "restore" | "play")) {
        runtime::prepare(mode != Some("play"));
    }
    let id = if mode == Some("play") {
        "io.github.hugo_sants.HyprQuickPaper.Preview"
    } else {
        ID
    };
    let app = gtk::Application::builder()
        .application_id(id)
        .flags(gio::ApplicationFlags::HANDLES_COMMAND_LINE)
        .build();
    let slot = Rc::new(RefCell::new(None::<Rc<Player>>));
    let shutdown = slot.clone();
    app.connect_shutdown(move |_| {
        if let Some(state) = shutdown.take() {
            state.close()
        }
    });
    actions::register(&app, &slot);
    app.connect_command_line(move |app, cmd| {
        let args = cmd.arguments();
        let op = args.get(1).and_then(|s| s.to_str()).unwrap_or("help");
        let current = slot.borrow().clone();
        let run = || -> Result<()> {
            match op {
                "stop" => {
                    if current.as_ref().is_none_or(|p| p.desktop) {
                        session::clear();
                    }
                    if let Some(p) = current {
                        p.close()
                    }
                }
                "pause" | "resume" => current.ok_or("No player")?.pause(op == "pause")?,
                "status" => {
                    let p = current.ok_or("No player")?;
                    let playing = p.current.borrow();
                    let stream = playing.as_ref().ok_or("Waiting for first frame")?;
                    let paused = p.paused.get();
                    cmd.print_literal(&format!(
                        "paused={} manual={} covered={} {}\n",
                        paused.active(),
                        paused.manual,
                        paused.covered,
                        stream.stats()
                    ));
                }
                "play" | "desktop" | "restore" => {
                    let f = if op == "restore" {
                        if current.is_some() {
                            return Ok(());
                        }
                        let Some(path) = session::read(&protocol::state_file())
                        else {
                            return Ok(());
                        };
                        path
                    } else {
                        cmd.create_file_for_arg(args.get(2).ok_or("Missing video")?)
                            .path()
                            .ok_or("Local file required")?
                    };
                    if !f.is_file() {
                        return Err(format!("File not found: {}", f.display()));
                    }
                    let desktop = op != "play";
                    if desktop && !app.dbus_connection().is_some_and(|bus|protocol::desktop_available(&bus)) {
                        return Err(
                            "Desktop needs a GNOME bridge. Use play for windowed playback.".into(),
                        );
                    }
                    let state = if let Some(s) = current {
                        s
                    } else {
                        gst::init().map_err(|e| e.to_string())?;
                        let s = Player::new(app, desktop);
                        slot.replace(Some(s.clone()));
                        s
                    };
                    if desktop != state.desktop {
                        return Err("Stop the other mode first".into());
                    }
                    if !desktop {
                        state.paused.set(Pause::default());
                    }
                    let token=args.get(3).and_then(|t|t.to_str()).map(str::to_owned);
                    state.request(&f,token)?;
                }
                _ => {
                    return Err(
                        "Usage: hyprquickpaper-player desktop FILE | restore | pause | resume | status | stop | play FILE".into(),
                    )
                }
            };
            Ok(())
        };
        match run() {
            Ok(()) => glib::ExitCode::SUCCESS,
            Err(e) => {
                cmd.printerr_literal(&format!("{e}\n"));
                glib::ExitCode::FAILURE
            }
        }
    });
    app.run()
}
