use crate::catalog::{expand, save, Result};
use gtk::glib;
use serde_json::Value;
use std::{
    env, fs,
    path::{Path, PathBuf},
};

pub fn path() -> PathBuf {
    if let Some(file) = env::var_os("HYPRQUICKPAPER_CONFIG") {
        return file.into();
    }
    if let Ok(exe) = env::current_exe() {
        let local = exe.with_file_name("config.json");
        if local.is_file() {
            return local;
        }
    }
    glib::user_data_dir()
        .join(hqp_protocol::DATA_DIR)
        .join("config.json")
}

pub fn init(path: &Path) -> Result<()> {
    let mut config: Value = serde_json::from_str(include_str!("../../../config.example.json"))?;
    if path.exists() {
        let installed: Value = serde_json::from_slice(&fs::read(path)?)?;
        config.as_object_mut().unwrap().extend(
            installed
                .as_object()
                .ok_or("Expected a configuration object")?
                .clone(),
        );
    }
    if let Some(dir) = env::var_os("HQP_WALLPAPERS").filter(|v| !v.is_empty()) {
        config["wallpaper_path"] = serde_json::to_value(PathBuf::from(dir))?;
    }
    if let Some(dir) = env::var_os("HQP_VIDEOS").filter(|v| !v.is_empty()) {
        config["video_path"] = serde_json::to_value(PathBuf::from(dir))?;
    }
    if config["wallpaper_path"].as_str().is_none_or(str::is_empty) {
        let base = glib::user_special_dir(glib::UserDirectory::Pictures)
            .unwrap_or_else(|| glib::home_dir().join("Pictures"));
        config["wallpaper_path"] = serde_json::to_value(base.join("Wallpapers"))?;
    }
    if config["cache_path"].as_str().is_none_or(str::is_empty) {
        config["cache_path"] =
            serde_json::to_value(glib::user_cache_dir().join("hyprquickpaper/thumbs"))?;
    }
    let cache = validate(&config)?;
    fs::create_dir_all(expand(config["wallpaper_path"].as_str().unwrap()))?;
    let video_dir = crate::catalog::videos(&config);
    if !video_dir.as_os_str().is_empty() {
        fs::create_dir_all(video_dir)?;
    }
    fs::create_dir_all(cache)?;
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    save(path, &config)
}

pub fn validate(c: &Value) -> Result<PathBuf> {
    let cache = expand(
        c["cache_path"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("Configure cache_path or run --init")?,
    );
    if !cache.is_absolute() {
        return Err("cache_path must be absolute".into());
    }
    if c["wallpaper_path"].as_str().is_none_or(str::is_empty) {
        return Err("Configure wallpaper_path or run --init".into());
    }
    let images = expand(c["wallpaper_path"].as_str().unwrap());
    for src in [images, crate::catalog::videos(c)] {
        if src == cache
            || cache
                .canonicalize()
                .is_ok_and(|actual| src.canonicalize().is_ok_and(|p| p == actual))
        {
            return Err("Use a separate thumbnail cache directory".into());
        }
    }
    Ok(cache)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn keep_originals_out_of_cache() {
        let mut c = json!({"wallpaper_path":"/wallpapers","cache_path":"/wallpapers"});
        assert!(validate(&c).is_err());
        c["cache_path"] = json!("/thumbs");
        assert!(validate(&c).is_ok());
        c["video_path"] = json!("/thumbs");
        assert!(validate(&c).is_err());
    }
}
