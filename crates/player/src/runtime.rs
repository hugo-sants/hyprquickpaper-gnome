use gtk::glib;
use std::{env, fs, path::PathBuf};

// Run before GTK/GStreamer create threads. Never change the picker's renderer.
pub fn prepare(desktop: bool) {
    if desktop && env::var_os("GSK_RENDERER").is_none() {
        env::set_var("GSK_RENDERER", "cairo");
    }
    if env::var_os("LIBVA_DRIVERS_PATH").is_some()
        || env::var_os("LIBVA_DRIVER_NAME").is_some()
        || env::var_os("GST_REGISTRY").is_some()
        || env::var("HQP_DECODER").as_deref() == Ok("cpu")
        || !std::path::Path::new("/etc/fedora-release").is_file()
        || !fs::read_to_string("/sys/class/drm/renderD128/device/vendor")
            .is_ok_and(|v| v.trim() == "0x8086")
    {
        return;
    }
    // Fedora's codec-limited Intel driver may not advertise H.264. Only consider
    // system-installed runtimes. Their plugin registry must stay private.
    let root = PathBuf::from("/var/lib/flatpak/runtime/org.freedesktop.Platform.VAAPI.Intel")
        .join(env::consts::ARCH);
    let Ok(entries) = root.read_dir() else { return };
    let mut branches: Vec<_> = entries.flatten().map(|e| e.path()).collect();
    branches.sort();
    for branch in branches.into_iter().rev() {
        let Ok(deployment) = branch.join("active").canonicalize() else {
            continue;
        };
        let files = deployment.join("files");
        if !files.join("iHD_drv_video.so").is_file() {
            continue;
        }
        let cache = glib::user_cache_dir().join("hyprquickpaper");
        if fs::create_dir_all(&cache).is_err() {
            return;
        }
        env::set_var("LIBVA_DRIVERS_PATH", files);
        env::set_var("LIBVA_DRIVER_NAME", "iHD");
        env::set_var("GST_REGISTRY", cache.join("gst-intel.bin"));
        return;
    }
}
