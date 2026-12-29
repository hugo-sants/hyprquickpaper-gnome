use crate::images::stamp;
use gtk::{gdk_pixbuf::Pixbuf, glib};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};
pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
#[derive(Clone, Debug)]
pub struct Wall {
    pub path: PathBuf,
    pub video: bool,
    pub name: String,
    pub thumb: PathBuf,
}

pub fn read_json(p: &Path) -> Value {
    fs::read(p)
        .ok()
        .and_then(|s| serde_json::from_slice(&s).ok())
        .unwrap_or_default()
}
pub fn save(p: &Path, value: &Value) -> Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    let tmp = p.with_file_name(format!(
        ".{}.{}.tmp",
        p.file_name().unwrap().to_string_lossy(),
        std::process::id()
    ));
    let mut stream = fs::File::options()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&tmp)?;
    let r = (|| -> Result<()> {
        serde_json::to_writer_pretty(&mut stream, value)?;
        stream.write_all(b"\n")?;
        if let Ok(m) = p.metadata() {
            stream.set_permissions(m.permissions())?
        }
        stream.sync_all()?;
        fs::rename(&tmp, p)?;
        Ok(())
    })();
    if r.is_err() {
        let _ = fs::remove_file(tmp);
    }
    r
}
pub fn expand(s: &str) -> PathBuf {
    if let Some(t) = s.strip_prefix("~/") {
        glib::home_dir().join(t)
    } else {
        PathBuf::from(s)
    }
}
pub fn videos(c: &Value) -> PathBuf {
    c["video_path"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| c["wallpaper_path"].as_str().filter(|s| !s.is_empty()))
        .map(expand)
        .unwrap_or_default()
}

pub fn discover(c: &Value, cache: &Path) -> Vec<Wall> {
    let mut list = vec![];
    let images = expand(c["wallpaper_path"].as_str().unwrap_or_default());
    let videos = videos(c);
    for (dir, video) in [(images, false), (videos, true)] {
        for entry in fs::read_dir(dir).into_iter().flatten().flatten() {
            let path = entry.path();
            let ext = path
                .extension()
                .unwrap_or_default()
                .to_string_lossy()
                .to_lowercase();
            if !(if video {
                matches!(
                    ext.as_str(),
                    "mp4"
                        | "m4v"
                        | "mkv"
                        | "webm"
                        | "mov"
                        | "avi"
                        | "ogv"
                        | "mpg"
                        | "mpeg"
                        | "ts"
                        | "mts"
                        | "m2ts"
                        | "wmv"
                        | "flv"
                )
            } else {
                matches!(ext.as_str(), "jpg" | "jpeg" | "png")
            }) || !path.is_file()
            {
                continue;
            }
            let name = entry.file_name().to_string_lossy().into_owned();
            let thumb = cache.join(if video {
                format!("{name}.jpg")
            } else {
                name.clone()
            });
            list.push(Wall {
                path,
                video,
                name,
                thumb,
            });
        }
    }
    // A still named movie.mp4.jpg must not overwrite the video thumbnail.
    let image_names: HashSet<_> = list
        .iter()
        .filter(|w| !w.video)
        .map(|w| w.name.clone())
        .collect();
    for wall in list.iter_mut().filter(|w| w.video) {
        if image_names.contains(&format!("{}.jpg", wall.name)) {
            wall.thumb = cache.join(".videos").join(format!("{}.jpg", wall.name));
        }
    }
    list.sort_by_cached_key(|x| (x.name.to_lowercase(), x.path.parent().map(Path::to_owned)));
    list
}
fn current(w: &Wall, m: &Value) -> bool {
    let Some([mt, size, dev, ino]) = stamp(&w.path) else {
        return false;
    };
    let Some([tt, ts, ..]) = stamp(&w.thumb) else {
        return false;
    };
    m["mtime_ns"] == mt
        && m["size"] == size
        && m["device"] == dev
        && m["inode"] == ino
        && m["thumbnail_mtime_ns"] == tt
        && m["thumbnail_size"] == ts
        && ts > 0
        && m["thumbnail_version"] == 3
        && w.path.canonicalize().ok().as_deref().and_then(Path::to_str) == m["source"].as_str()
}
pub fn stale(walls: &[Wall], meta: &Value) -> bool {
    meta.as_object().is_none_or(|m| m.len() != walls.len())
        || walls.iter().any(|w| !current(w, &meta[&w.name]))
}

fn run(cmd: &mut Command, timeout: u64) -> Result<std::process::Output> {
    let mut child = cmd.stdin(Stdio::null()).stdout(Stdio::piped()).spawn()?;
    let start = Instant::now();
    while child.try_wait()?.is_none() {
        if start.elapsed() > Duration::from_secs(timeout) {
            let _ = child.kill();
            let _ = child.wait();
            return Err("decoder timed out".into());
        }
        std::thread::sleep(Duration::from_millis(8));
    }
    let out = child.wait_with_output()?;
    if !out.status.success() {
        return Err("decoder failed".into());
    }
    Ok(out)
}
fn video_timestamp(duration: f64) -> f64 {
    #[allow(
        clippy::approx_constant,
        reason = "Preserves the existing 3.14 divisor so cached video thumbnails stay valid"
    )]
    const DIVISOR: f64 = 3.14;
    (duration / DIVISOR).min((duration - 0.05).max(0.))
}

fn generate(w: &Wall, tmp: &Path) -> Result<Value> {
    let src = w.path.canonicalize()?;
    let original = stamp(&src).ok_or("missing source")?;
    let [t, size, dev, ino] = original;
    let mut timing = None;
    if w.video {
        let duration = run(
            Command::new("ffprobe")
                .args([
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                ])
                .arg(&src),
            15,
        )
        .ok()
        .and_then(|out| String::from_utf8(out.stdout).ok())
        .and_then(|s| s.trim().parse::<f64>().ok())
        .filter(|d| d.is_finite() && *d > 0.);
        timing = duration.map(video_timestamp);
        let seek = format!("{:.3}", timing.unwrap_or(1.));
        run(
            Command::new("ffmpeg")
                .args([
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-threads",
                    "1",
                    "-filter_threads",
                    "1",
                    "-ss",
                    &seek,
                    "-i",
                ])
                .arg(&src)
                .args([
                    "-map",
                    "0:V:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=1000:500:force_original_aspect_ratio=decrease:force_divisible_by=2",
                    "-q:v",
                    "4",
                    "-threads",
                    "1",
                ])
                .arg(tmp),
            60,
        )?;
    } else {
        let pix = Pixbuf::from_file_at_scale(&src, 1000, 500, true)?
            .apply_embedded_orientation()
            .ok_or("orientation")?;
        if w.name.to_lowercase().ends_with(".png") {
            pix.savev(tmp, "png", &[("compression", "6")])?;
        } else {
            pix.savev(tmp, "jpeg", &[("quality", "85")])?;
        }
    }
    if stamp(&src) != Some(original) {
        return Err("image changed while decoding".into());
    }
    if let Some(dir) = w.thumb.parent() {
        fs::create_dir_all(dir)?;
    }
    fs::rename(tmp, &w.thumb)?;
    let (color, group) = crate::color::analyze(&Pixbuf::from_file(&w.thumb)?);
    let [tt, ts, ..] = stamp(&w.thumb).ok_or("missing thumbnail")?;
    let mut val = json!({"source":src,"mtime":t as f64/1e9,"mtime_ns":t,"size":size,"device":dev,"inode":ino,
        "thumbnail_mtime_ns":tt,"thumbnail_size":ts,"thumbnail_version":3,"color_group":group,"dominant_color":color});
    if let Some(time) = timing {
        val["video_timestamp"] = json!(time);
        val["video_timestamp_version"] = json!(1);
    }
    Ok(val)
}

pub fn build(c: &Value, cache: &Path, names: Vec<String>) -> Result<()> {
    fs::create_dir_all(cache)?;
    let lock = fs::File::options()
        .create(true)
        .append(true)
        .open(cache.join(".cache.lock"))?;
    lock.lock()?;
    let mut list = discover(c, cache);
    let path = cache.join("metadata.json");
    let mut meta = read_json(&path);
    if !meta.is_object() {
        meta = json!({})
    }
    let old_len = meta.as_object().unwrap().len();
    let valid: HashSet<_> = list.iter().map(|w| w.name.clone()).collect();
    meta.as_object_mut()
        .unwrap()
        .retain(|k, _| valid.contains(k));
    let mut changed = old_len != meta.as_object().unwrap().len() || !path.is_file();
    list.sort_by_key(|w| {
        names
            .iter()
            .position(|s| s == &w.name)
            .unwrap_or(usize::MAX)
    });
    for w in list {
        if current(&w, &meta[&w.name]) {
            continue;
        }
        let tmp = cache.join(format!(".tmp-{}.jpg", std::process::id()));
        match generate(&w, &tmp) {
            Ok(val) => {
                changed = true;
                meta[w.name] = val;
            }
            Err(e) => {
                let _ = fs::remove_file(tmp);
                eprintln!("{}: {e}", w.name);
            }
        }
    }
    if changed {
        save(&path, &meta)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn video_thumbnail_timestamp() {
        assert_eq!(video_timestamp(314.), 100.);
        assert_eq!(video_timestamp(0.02), 0.);
    }
    #[test]
    fn default_video_dir_matches_wallpaper_dir() {
        let config = json!({"wallpaper_path": "/wallpapers", "video_path": ""});
        assert_eq!(videos(&config), PathBuf::from("/wallpapers"));
        let custom = json!({"wallpaper_path": "/wallpapers", "video_path": "/videos"});
        assert_eq!(videos(&custom), PathBuf::from("/videos"));
    }
    #[test]
    fn discover_and_refresh() {
        let base = std::env::temp_dir().join(format!("hqp-catalog-{}", glib::uuid_string_random()));
        let cache = base.join("cache");
        let input = base.join("collection");
        fs::create_dir_all(&input).unwrap();
        let config = json!({"wallpaper_path":input,"video_path":input});
        let src = input.join("snow.MP4.jpg");
        let png = Pixbuf::new(gtk::gdk_pixbuf::Colorspace::Rgb, false, 8, 32, 20).unwrap();
        png.fill(0x506070ff);
        png.savev(&src, "jpeg", &[("quality", "85")]).unwrap();
        let original = fs::read(&src).unwrap();
        let video = input.join("snow.MP4");
        fs::write(&video, []).unwrap();
        let items = discover(&config, &cache);
        assert_eq!(items.len(), 2);
        assert_ne!(items[0].thumb, items[1].thumb);
        fs::remove_file(video).unwrap();
        build(&config, &cache, vec![]).unwrap();
        let meta = cache.join("metadata.json");
        let walls = discover(&config, &cache);
        assert!(!stale(&walls, &read_json(&meta)));
        let before = (stamp(&meta), stamp(&walls[0].thumb));
        build(&config, &cache, vec![]).unwrap();
        assert_eq!((stamp(&meta), stamp(&walls[0].thumb)), before);
        fs::remove_file(&walls[0].thumb).unwrap();
        assert!(stale(&walls, &read_json(&meta)));
        assert_eq!(fs::read(src).unwrap(), original);
        fs::remove_dir_all(base).unwrap();
    }
}
