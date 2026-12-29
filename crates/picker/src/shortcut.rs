use crate::catalog::Result;
use gtk::{gio, glib, prelude::*};

const KEYS: &str = "org.gnome.settings-daemon.plugins.media-keys";
const CUSTOM: &str = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding";
const LIST: &str = "custom-keybindings";
const NAME: &str = "HyprQuickPaper GNOME";

fn free_path(paths: &[String]) -> String {
    let base = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings";
    (0..)
        .map(|i| format!("{base}/custom{i}/"))
        .find(|p| !paths.contains(p))
        .unwrap()
}

pub fn configure(binding: Option<&str>) -> Result<()> {
    let schemas = gio::SettingsSchemaSource::default().ok_or("GSettings unavailable")?;
    if [KEYS, CUSTOM]
        .iter()
        .any(|s| schemas.lookup(s, true).is_none())
    {
        return Err("GNOME custom shortcut schemas unavailable".into());
    }
    let settings = gio::Settings::new(KEYS);
    let exe = std::env::current_exe()?;
    let command = glib::shell_quote(&exe)
        .into_string()
        .map_err(|_| "Invalid installation path")?;
    let existing: Vec<String> = settings.strv(LIST).iter().map(|s| s.to_string()).collect();
    let mut paths = Vec::new();
    let mut selected = None;
    for path in &existing {
        let key = gio::Settings::with_path(CUSTOM, path);
        let cmd = key.string("command");
        let owned = cmd == command || cmd.as_str() == exe.to_string_lossy();
        if !owned && (binding.is_none() || key.string("name") != NAME) {
            paths.push(path.clone());
        } else if binding.is_some() && selected.is_none() {
            selected = Some(path.clone());
            paths.push(path.clone());
        } else if owned {
            for field in ["name", "command", "binding"] {
                key.reset(field);
            }
        }
    }
    if let Some(accel) = binding {
        let path = selected.unwrap_or_else(|| {
            let p = free_path(&existing);
            paths.push(p.clone());
            p
        });
        let key = gio::Settings::with_path(CUSTOM, &path);
        key.delay();
        key.set_string("name", NAME)?;
        key.set_string("command", &command)?;
        if !accel.is_empty() || key.string("binding").is_empty() {
            key.set_string("binding", if accel.is_empty() { "<Super>w" } else { accel })?;
        }
        key.apply();
        println!("Shortcut: {}", key.string("binding"));
    }
    if existing != paths {
        settings.set_strv(LIST, paths.iter().map(String::as_str).collect::<Vec<_>>())?;
    }
    gio::Settings::sync();
    Ok(())
}

#[test]
fn preserves_non_contiguous_shortcuts() {
    let p = free_path(&[]);
    assert!(p.ends_with("/custom0/"));
    let next = free_path(&[p.clone(), p.replace("custom0", "custom2")]);
    assert!(next.ends_with("/custom1/"));
}
