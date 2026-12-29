use super::*;
use gtk::{
    Align, Box as Row, Button, Label,
    Orientation::{Horizontal, Vertical},
};
use serde_json::json;
use std::f64::consts::{FRAC_PI_2, PI};

fn icon(parent: &Row, class: &str, name: &str) -> Button {
    let holder = Row::new(Horizontal, 0);
    holder.set_size_request(32, 32);
    holder.set_halign(Align::Center);
    holder.set_valign(Align::Center);
    let button = Button::new();
    button.set_focusable(false);
    button.set_hexpand(true);
    button.set_vexpand(true);
    button.add_css_class(class);
    if !name.is_empty() {
        let img = gtk::Image::from_icon_name(name);
        if class == "all-button" {
            img.add_css_class("all-icon")
        }
        if class == "search-button" {
            img.add_css_class("search-icon")
        }
        button.set_child(Some(&img));
    }
    holder.append(&button);
    parent.append(&holder);
    button
}

fn swatch(hex: &str) -> gtk::DrawingArea {
    let color = gdk::RGBA::parse(hex).unwrap();
    let drawing = gtk::DrawingArea::builder()
        .content_width(32)
        .content_height(32)
        .hexpand(true)
        .vexpand(true)
        .build();
    drawing.set_draw_func(move |widget, c, w, h| {
        let selected = widget.parent().is_some_and(|p| p.has_css_class("selected"));
        let (x, y) = (w as f64 - 10., h as f64 - 10.);
        c.new_path();
        c.arc(10., 10., 8., PI, 3. * FRAC_PI_2);
        c.arc(x, 10., 8., 3. * FRAC_PI_2, 0.);
        c.arc(x, y, 8., 0., FRAC_PI_2);
        c.arc(10., y, 8., FRAC_PI_2, PI);
        c.close_path();
        c.set_source_rgba(
            color.red() as f64,
            color.green() as f64,
            color.blue() as f64,
            1.,
        );
        if selected {
            let _ = c.fill_preserve();
            c.set_source_rgba(1., 1., 1., 0.95);
            c.set_line_width(1.9);
            let _ = c.stroke();
        } else {
            let _ = c.fill();
        }
    });
    drawing
}
fn section(parent: &Row, name: &str) -> Row {
    let title = Label::new(Some(name));
    title.set_halign(Align::Start);
    title.set_margin_top(4);
    title.add_css_class("settings-section-title");
    parent.append(&title);
    let group = Row::new(Vertical, 0);
    group.add_css_class("settings-group");
    parent.append(&group);
    group
}
fn field(parent: &Row, title: &str, sub: &str) -> Row {
    let row = Row::new(Horizontal, 0);
    row.add_css_class("settings-row");
    let labels = Row::new(Vertical, 1);
    labels.set_hexpand(true);
    for (text, class, wrap) in [
        (title, "settings-row-title", false),
        (sub, "settings-row-subtitle", true),
    ] {
        let label = Label::new(Some(text));
        label.set_xalign(0.);
        label.set_wrap(wrap);
        label.add_css_class(class);
        labels.append(&label);
    }
    row.append(&labels);
    parent.append(&row);
    row
}
fn page(stack: &gtk::Stack, name: &str) -> Row {
    let content = Row::new(Vertical, 16);
    content.add_css_class("settings-content");
    content.set_margin_top(22);
    content.set_margin_start(52);
    content.set_margin_end(52);
    content.set_margin_bottom(28);
    let scrolled = gtk::ScrolledWindow::builder()
        .hexpand(true)
        .vexpand(true)
        .child(&content)
        .hscrollbar_policy(gtk::PolicyType::Never)
        .vscrollbar_policy(gtk::PolicyType::Automatic)
        .build();
    scrolled.add_css_class("settings-scroll");
    stack.add_named(&scrolled, Some(name));
    content
}
type Draft = Rc<RefCell<Value>>;
fn numeric(
    draft: &Draft,
    group: &Row,
    key: &'static str,
    title: &str,
    sub: &str,
    (min, max, step, digits): (f64, f64, f64, usize),
) {
    let row = field(group, title, sub);
    let control = Row::new(Horizontal, 8);
    control.set_valign(Align::Center);
    control.add_css_class("settings-number-control");
    let value = Label::new(None);
    value.set_width_chars(6);
    value.set_xalign(1.);
    value.add_css_class("settings-value");
    value.set_text(&format!(
        "{:.*}",
        digits,
        draft.borrow()[key].as_f64().unwrap_or(min)
    ));
    control.append(&value);
    for (text, delta) in [("−", -step), ("+", step)] {
        let button = Button::with_label(text);
        button.add_css_class("settings-step-button");
        button.set_focusable(false);
        button.set_valign(Align::Center);
        let d = draft.clone();
        let label = value.clone();
        button.connect_clicked(move |_| {
            let val = (d.borrow()[key].as_f64().unwrap_or(min) + delta).clamp(min, max);
            d.borrow_mut()[key] = if digits == 0 {
                json!(val as i32)
            } else {
                json!(val)
            };
            label.set_text(&format!("{val:.digits$}"));
        });
        control.append(&button);
    }
    row.append(&control);
}
fn appearance(stack: &gtk::Stack, draft: &Draft) {
    let content = page(stack, "appearance");
    let layout = section(&content, "Layout");
    numeric(
        draft,
        &layout,
        "number_of_pictures",
        "Visible wallpapers",
        "Number of wallpaper positions shown in the carousel.",
        (3., 15., 1., 0),
    );
    numeric(
        draft,
        &layout,
        "spacing",
        "Spacing",
        "Distance between wallpaper previews.",
        (0., 50., 1., 0),
    );
    numeric(
        draft,
        &layout,
        "shear",
        "Shear",
        "Diagonal perspective applied to the previews.",
        (0., 1., 0.05, 2),
    );
    let scaling = section(&content, "Carousel scaling");
    numeric(
        draft,
        &scaling,
        "horizontal_scale",
        "Horizontal expansion",
        "Additional width applied to the selected wallpaper.",
        (1., 3., 0.05, 2),
    );
    numeric(
        draft,
        &scaling,
        "vertical_scale",
        "Vertical expansion",
        "Additional height applied to the selected wallpaper.",
        (1., 3., 0.05, 2),
    );
    let row = field(
        &section(&content, "Selected wallpaper"),
        "Border color",
        "Color of the selected wallpaper border.",
    );
    let dialog = gtk::ColorDialog::builder().title("Border color").build();
    let color = gtk::ColorDialogButton::new(Some(dialog));
    color.set_valign(Align::Center);
    color.add_css_class("settings-color-button");
    if let Ok(rgba) = gdk::RGBA::parse(draft.borrow()["border_color"].as_str().unwrap_or("#4B4B50"))
    {
        color.set_rgba(&rgba);
    }
    let cfg = draft.clone();
    color.connect_rgba_notify(move |b| {
        cfg.borrow_mut()["border_color"] = Value::String(b.rgba().to_string())
    });
    row.append(&color);
    let alpha = section(&content, "Transparency");
    numeric(
        draft,
        &alpha,
        "filter_opacity",
        "Filter",
        "Controls the opacity of the wallpaper filter.",
        (0., 100., 5., 0),
    );
    numeric(
        draft,
        &alpha,
        "settings_opacity",
        "Settings panel",
        "Controls the opacity of the settings panel.",
        (0., 100., 5., 0),
    );
}
impl State {
    pub fn toolbar(self: &Rc<Self>) {
        while let Some(child) = self.bar.first_child() {
            self.bar.remove(&child);
        }
        let settings = icon(&self.bar, "settings-button", "settings-symbolic");
        settings.set_tooltip_text(Some("Settings"));
        let weak = Rc::downgrade(self);
        settings.connect_clicked(move |_| {
            if let Some(s) = weak.upgrade() {
                s.stack.set_visible_child_name("settings");
            }
        });
        let mut colors = vec![String::new()];
        let meta = self.meta.borrow();
        for w in &self.walls {
            if let Some(v) = meta[&w.name]["color_group"].as_str() {
                if !colors.iter().any(|x| x == v) {
                    colors.push(v.into())
                }
            }
        }
        let current = Rc::new(glib::WeakRef::<Button>::new());
        for group in colors {
            let selected = *self.active.borrow() == group;
            let button = if group.is_empty() {
                icon(&self.bar, "all-button", "view-grid-symbolic")
            } else {
                let b = icon(&self.bar, "color-button", "");
                let hex = crate::color::COLORS
                    .iter()
                    .find(|p| p.0 == group)
                    .map_or("#9E9E9E", |p| p.1);
                b.set_child(Some(&swatch(hex)));
                let mut label = group.clone();
                if let Some(start) = label.get_mut(0..1) {
                    start.make_ascii_uppercase();
                }
                b.set_tooltip_text(Some(&label));
                b
            };
            if selected {
                button.add_css_class("selected");
                current.set(Some(&button));
            }
            let weak = Rc::downgrade(self);
            let selected = current.clone();
            button.connect_clicked(move |button| {
                if let Some(s) = weak.upgrade() {
                    if let Some(old) = selected.upgrade() {
                        old.remove_css_class("selected");
                        if let Some(child) = old.child() {
                            child.queue_draw();
                        }
                    }
                    button.add_css_class("selected");
                    if let Some(child) = button.child() {
                        child.queue_draw();
                    }
                    selected.set(Some(button));
                    s.active.replace(group.clone());
                    s.filter("");
                }
            });
        }
        let search = icon(&self.bar, "search-button", "system-search-symbolic");
        let weak = Rc::downgrade(self);
        search.connect_clicked(move |_| {
            if let Some(s) = weak.upgrade() {
                s.open_search()
            }
        });
    }
    fn open_search(self: &Rc<Self>) {
        self.search.set(true);
        while let Some(child) = self.bar.first_child() {
            self.bar.remove(&child);
        }
        let back = icon(&self.bar, "search-back-button", "go-previous-symbolic");
        let weak = Rc::downgrade(self);
        back.connect_clicked(move |_| {
            if let Some(s) = weak.upgrade() {
                if let Some(timer) = s.search_id.take() {
                    timer.remove()
                }
                s.search.set(false);
                s.toolbar();
                s.filter("");
            }
        });
        let entry = gtk::SearchEntry::builder()
            .hexpand(true)
            .placeholder_text("Search wallpapers")
            .build();
        entry.add_css_class("search-entry");
        let keys = gtk::EventControllerKey::new();
        let weak = Rc::downgrade(self);
        keys.connect_key_pressed(move |_, key, _, _| {
            weak.upgrade()
                .map_or(glib::Propagation::Proceed, |s| s.key(key, true))
        });
        entry.add_controller(keys);
        let weak = Rc::downgrade(self);
        entry.connect_changed(move |e| {
            if let Some(s) = weak.upgrade() {
                if let Some(timer) = s.search_id.take() {
                    timer.remove()
                }
                let q = e.text();
                let w = Rc::downgrade(&s);
                s.search_id.replace(Some(glib::timeout_add_local_once(
                    Duration::from_millis(150),
                    move || {
                        if let Some(s) = w.upgrade() {
                            s.search_id.take();
                            s.filter(&q)
                        }
                    },
                )));
            }
        });
        let weak = Rc::downgrade(self);
        entry.connect_activate(move |e| {
            if let Some(s) = weak.upgrade() {
                if let Some(timer) = s.search_id.take() {
                    timer.remove()
                }
                s.filter(&e.text());
            }
        });
        self.bar.append(&entry);
        entry.grab_focus();
    }

    fn commit_settings(self: &Rc<Self>, c: &Value) {
        if self.config.borrow().eq(c) {
            return;
        }
        let (w, h) = dimensions(c);
        if let Err(e) = catalog::save(&self.path, c) {
            eprintln!("Cannot save settings: {e}");
            return;
        }
        self.config.replace(c.clone());
        css(&self.style, c);
        self.window.set_default_size(w, h);
        self.resize(w, h);
        self.area.queue_draw();
    }
    pub fn settings(self: &Rc<Self>) {
        let draft = Rc::new(RefCell::new(self.config.borrow().clone()));
        let view = Row::new(Vertical, 0);
        view.add_css_class("settings-view");
        view.set_size_request(640, 575);
        view.set_halign(Align::Center);
        view.set_valign(Align::Center);
        let header = Row::new(Horizontal, 0);
        header.add_css_class("settings-header");
        header.set_margin_top(12);
        header.set_margin_start(12);
        header.set_margin_end(12);
        let tabs = Row::new(Horizontal, 2);
        tabs.add_css_class("settings-tabs");
        tabs.set_halign(Align::Center);
        tabs.set_hexpand(true);
        let pages = gtk::Stack::builder()
            .transition_type(gtk::StackTransitionType::Crossfade)
            .transition_duration(140)
            .hexpand(true)
            .vexpand(true)
            .build();
        pages.add_css_class("settings-stack");
        let general = page(&pages, "general");
        appearance(&pages, &draft);
        pages.set_visible_child_name("appearance");
        let mut first = None;
        for (name, icon, text) in [
            ("general", "settings-symbolic", "General"),
            ("appearance", "applications-graphics-symbolic", "Appearance"),
        ] {
            let button = gtk::ToggleButton::new();
            button.add_css_class("settings-tab");
            button.set_focusable(false);
            let content = Row::new(Horizontal, 6);
            content.append(&gtk::Image::from_icon_name(icon));
            content.append(&Label::new(Some(text)));
            button.set_child(Some(&content));
            button.set_group(first.as_ref());
            if first.is_none() {
                first = Some(button.clone())
            }
            button.set_active(name == "appearance");
            let p = pages.downgrade();
            button.connect_toggled(move |b| {
                if b.is_active() {
                    if let Some(p) = p.upgrade() {
                        p.set_visible_child_name(name)
                    }
                }
            });
            tabs.append(&button);
        }
        let close = Button::new();
        close.add_css_class("settings-close-button");
        close.set_valign(Align::Center);
        close.set_focusable(false);
        close.set_tooltip_text(Some("Close settings"));
        close.set_child(Some(&gtk::Image::from_icon_name("window-close-symbolic")));
        let weak = Rc::downgrade(self);
        let d = draft.clone();
        close.connect_clicked(move |_| {
            if let Some(s) = weak.upgrade() {
                s.commit_settings(&d.borrow());
                s.stack.set_visible_child_name("picker");
                s.area.grab_focus();
            }
        });
        let key = gtk::EventControllerKey::new();
        let c = close.downgrade();
        key.connect_key_pressed(move |_, key, _, _| {
            if key == gdk::Key::Escape {
                if let Some(b) = c.upgrade() {
                    b.emit_clicked()
                }
                return glib::Propagation::Stop;
            }
            glib::Propagation::Proceed
        });
        view.add_controller(key);
        header.append(&tabs);
        header.append(&close);
        view.append(&header);
        view.append(&pages);
        for (group, name, hint, val) in [
            (
                "Wallpaper",
                "Wallpaper directory",
                "Directory used as the wallpaper source.",
                draft.borrow()["wallpaper_path"].as_str().unwrap_or(""),
            ),
            (
                "Keyboard",
                "Open picker",
                "Keyboard shortcut used to open the wallpaper picker.",
                "Super+W",
            ),
        ] {
            let row = field(&section(&general, group), name, hint);
            let value = Label::new(Some(val));
            value.add_css_class("settings-value");
            row.append(&value);
        }
        let row = field(
            &section(&general, "Settings"),
            "Reset settings",
            "Restore all appearance settings to their default values.",
        );
        let reset = Button::with_label("Reset");
        reset.add_css_class("settings-reset-button");
        reset.set_valign(Align::Center);
        reset.set_focusable(false);
        row.append(&reset);
        let weak = Rc::downgrade(self);
        let p = pages.downgrade();
        reset.connect_clicked(move|_|if let (Some(s),Some(p))=(weak.upgrade(),p.upgrade()){
            let defaults=json!({"number_of_pictures":7,"panel_height":500,"spacing":4,"shear":0.3,"horizontal_scale":1.6,"vertical_scale":1.1,
                "border_color":"#4B4B50","filter_opacity":60,"settings_opacity":95});
            draft.borrow_mut().as_object_mut().unwrap().extend(defaults.as_object().unwrap().clone());
            s.commit_settings(&draft.borrow());
            if let Some(child)=p.child_by_name("appearance"){p.remove(&child)}
            appearance(&p,&draft);
        });
        self.stack.add_named(&view, Some("settings"));
    }
}
