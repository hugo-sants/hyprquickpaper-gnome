mod native;
use crate::catalog::{Result, Wall};
use gtk::{
    gio::{self, DBusCallFlags as Flags, DBusConnection as Bus},
    glib,
    prelude::*,
};
use std::{
    fs,
    os::unix::process::CommandExt,
    process::{Command, Stdio},
    time::Duration,
};
const DBUS: &str = "org.freedesktop.DBus";
fn query(bus: &Bus, method: &str, name: &str) -> Result<glib::Variant> {
    Ok(bus.call_sync(
        Some(DBUS),
        "/org/freedesktop/DBus",
        DBUS,
        method,
        Some(&(name,).to_variant()),
        None,
        Flags::NO_AUTO_START,
        3000,
        gio::Cancellable::NONE,
    )?)
}
fn active(bus: &Bus, name: &str) -> Result<bool> {
    Ok(query(bus, "NameHasOwner", name)?.child_get(0))
}
fn fade(bus: &Bus, signal: &str, arg: glib::Variant) {
    let _ = bus.emit_signal(
        Some("org.gnome.Shell"),
        "/wallpaper/picker",
        "wallpaper.picker",
        signal,
        Some(&arg),
    );
}

unsafe extern "C" {
    fn setsid() -> i32;
}
pub fn set(w: Wall) -> Result<()> {
    let actual = w.path.canonicalize()?;
    let bus = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE)?;
    if !w.video {
        let uri = gio::File::for_path(&w.path).uri();
        let s = gio::Settings::new("org.gnome.desktop.background");
        s.delay();
        for key in ["picture-uri", "picture-uri-dark"] {
            s.set_string(key, &uri)?;
        }
        fade(&bus, "StaticFade", (uri.as_str(),).to_variant());
        if let Err(e) = native::stop(&bus) {
            fade(&bus, "StaticFade", ("",).to_variant());
            return Err(e);
        }
        s.apply();
        gio::Settings::sync();
        return Ok(());
    }
    native::play(&bus, &actual)
}
