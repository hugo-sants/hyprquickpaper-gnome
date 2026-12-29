use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    process::{Command, Output},
};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let dir = std::env::temp_dir().join(format!("hqp-cli-{}", gtk::glib::uuid_string_random()));
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }
    fn run(&self, argument: &str) -> Output {
        Command::new(env!("CARGO_BIN_EXE_hyprquickpaper"))
            .env_clear()
            .env("HOME", &self.0)
            .env("XDG_CONFIG_HOME", self.0.join("config"))
            .env("XDG_CACHE_HOME", self.0.join("cache"))
            .env("XDG_DATA_HOME", self.0.join("data"))
            .env("HYPRQUICKPAPER_CONFIG", self.0.join("config.json"))
            .arg(argument)
            .output()
            .unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn upgrade_and_cache_without_a_display() {
    let f = Fixture::new();
    let file = f.0.join("config.json");
    let pics = f.0.join("Meus papéis");
    let legacy = json!({"wallpaper_path":pics,"filter_opacity":73,"custom_field":true});
    fs::write(&file, legacy.to_string()).unwrap();
    assert!(f.run("--init").status.success());
    let saved: Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
    for (key, value) in legacy.as_object().unwrap() {
        assert_eq!(&saved[key], value);
    }
    assert_eq!(saved["video_path"], "");
    assert!(pics.is_dir());
    assert!(f.run("--cache").status.success());
    assert!(f
        .0
        .join("cache/hyprquickpaper/thumbs/metadata.json")
        .is_file());
}

#[test]
fn never_rewrite_invalid_configuration() {
    let f = Fixture::new();
    let file = f.0.join("config.json");
    let malformed = b"{";
    fs::write(&file, malformed).unwrap();
    for arg in ["--init", "--cache"] {
        assert!(!f.run(arg).status.success());
        assert_eq!(fs::read(&file).unwrap(), malformed);
    }
}
