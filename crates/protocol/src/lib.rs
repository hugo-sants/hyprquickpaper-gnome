use gio::{
    glib::{self, variant::ToVariant},
    DBusCallFlags, DBusConnection,
};

pub const PLAYER: &str = "io.github.hugo_sants.HyprQuickPaper.Player";
pub const OBJECT: &str = "/io/github/hugo_sants/HyprQuickPaper/Player";
pub const PICKER: &str = "wallpaper.picker";
pub const SHELL: &str = "org.gnome.Shell";
pub const DATA_DIR: &str = "hyprquickpaper-gnome";
pub const EXECUTABLE: &str = "hyprquickpaper-player";

pub fn state_file() -> std::path::PathBuf {
    glib::user_state_dir().join(DATA_DIR).join("last-video")
}

pub fn desktop_available(bus: &DBusConnection) -> bool {
    bus.call_sync(
        Some(SHELL),
        "/org/gnome/Shell/Extensions/HyprQuickPaper",
        "org.gnome.Shell.Extensions.HyprQuickPaper",
        "CanPlay",
        None,
        Some(glib::VariantTy::new("(b)").unwrap()),
        DBusCallFlags::NO_AUTO_START,
        1500,
        gio::Cancellable::NONE,
    )
    .is_ok_and(|r| r.child_get::<bool>(0))
}

pub fn action(
    bus: &DBusConnection,
    name: &str,
    params: Vec<glib::Variant>,
) -> Result<(), glib::Error> {
    let options = std::collections::HashMap::<String, glib::Variant>::new();
    bus.call_sync(
        Some(PLAYER),
        OBJECT,
        "org.gtk.Actions",
        "Activate",
        Some(&(name, params, options).to_variant()),
        None,
        DBusCallFlags::NO_AUTO_START,
        2000,
        gio::Cancellable::NONE,
    )?;
    Ok(())
}
