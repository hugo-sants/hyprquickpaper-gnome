use crate::render::Layout;
use gtk::{cairo, gdk, gdk_pixbuf::Pixbuf, glib, prelude::*};
use std::{
    fs,
    io::Write,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

fn digest(data: &[u8]) -> blake2b_simd::Hash {
    blake2b_simd::Params::new().hash_length(32).hash(data)
}
pub fn stamp(file: &Path) -> Option<[i64; 4]> {
    let m = file.metadata().ok()?;
    Some([
        m.mtime() * 1_000_000_000 + m.mtime_nsec(),
        m.len() as i64,
        m.dev() as i64,
        m.ino() as i64,
    ])
}

fn cached(path: &Path, len: usize) -> Option<glib::Bytes> {
    if path.metadata().ok()?.len() != len as u64 + 32 {
        return None;
    }
    let bytes = fs::read(path).ok()?;
    if bytes.len() != len + 32 || digest(&bytes[32..]).as_bytes() != &bytes[..32] {
        return None;
    }
    Some(glib::Bytes::from_bytes(
        &glib::Bytes::from_owned(bytes),
        32..,
    ))
}

pub fn store(path: PathBuf, bytes: glib::Bytes) -> std::io::Result<()> {
    let dir = path.parent().unwrap();
    fs::create_dir_all(dir)?;
    let lock = fs::File::options()
        .create(true)
        .append(true)
        .open(dir.join(".lock"))?;
    if lock.try_lock().is_err() {
        return Ok(());
    }
    let mut files = Vec::new();
    let mut total = bytes.len() + 32;
    for f in fs::read_dir(dir)?.flatten() {
        let p = f.path();
        if p != path && p.extension().is_some_and(|x| x == "raw") && f.file_type()?.is_file() {
            let m = f.metadata()?;
            total += m.len() as usize;
            files.push((m.modified()?, p, m.len() as usize))
        }
    }
    files.sort_unstable();
    for (_, p, n) in files {
        if total <= 32 * 1024 * 1024 {
            break;
        }
        fs::remove_file(p)?;
        total -= n;
    }
    let tmp = dir.join(format!(".tmp-{}", std::process::id()));
    let mut stream = fs::File::create_new(&tmp)?;
    let r = stream
        .write_all(digest(&bytes).as_bytes())
        .and_then(|_| stream.write_all(&bytes))
        .and_then(|_| fs::rename(&tmp, path));
    if r.is_err() {
        let _ = fs::remove_file(tmp);
    }
    r
}

fn pixels(path: &Path, g: Layout) -> Option<glib::Bytes> {
    let p = Pixbuf::from_file(path).ok()?;
    let (w, h) = g.mask_size();
    let mut surface = cairo::ImageSurface::create(cairo::Format::ARgb32, w, h).ok()?;
    let offset = g.h * g.shear;
    let cw = g.tile + offset;
    let (iw, ih) = (p.width() as f64, p.height() as f64);
    let scale = (cw / iw).max(g.h / ih);
    {
        let ctx = cairo::Context::new(&surface).ok()?;
        ctx.move_to(offset, 0.);
        ctx.line_to(cw, 0.);
        ctx.line_to(g.tile, g.h);
        ctx.line_to(0., g.h);
        ctx.close_path();
        ctx.clip();
        ctx.translate((cw - iw * scale) / 2., (g.h - ih * scale) / 2.);
        ctx.scale(scale, scale);
        ctx.set_source_pixbuf(&p, 0., 0.);
        ctx.source().set_filter(cairo::Filter::Nearest);
        ctx.paint().ok()?;
    }
    let data = surface.data().ok()?.to_vec();
    Some(glib::Bytes::from_owned(data))
}

pub type Loaded = (
    gdk::Texture,
    Option<gdk::Texture>,
    Option<(PathBuf, glib::Bytes)>,
);
pub fn load(path: &Path, g: Layout) -> Option<Loaded> {
    let initial = stamp(path)?;
    let image = gdk::Texture::from_filename(path).ok()?;
    let (w, h) = g.mask_size();
    let key = format!(
        "rust-mask-v1:{:?}:{:?}:{}:{}:{}:{w}:{h}",
        path,
        initial,
        g.tile.to_bits(),
        g.h.to_bits(),
        g.shear.to_bits()
    );
    let dest = path
        .parent()?
        .join(".masks-rs")
        .join(format!("{}.raw", digest(key.as_bytes()).to_hex()));
    let mut pending = None;
    let persisted = std::env::var_os("HYPRQUICKPAPER_MASK_CACHE").is_none_or(|x| x != "0");
    let bytes = if persisted {
        cached(&dest, (w * h * 4) as usize)
    } else {
        None
    };
    let mask = bytes
        .or_else(|| {
            let data = pixels(path, g)?;
            if persisted {
                pending = Some((dest, data.clone()));
            }
            Some(data)
        })
        .map(|data| {
            let fmt = if cfg!(target_endian = "little") {
                gdk::MemoryFormat::B8g8r8a8Premultiplied
            } else {
                gdk::MemoryFormat::A8r8g8b8Premultiplied
            };
            gdk::MemoryTexture::new(w, h, fmt, &data, w as usize * 4).upcast()
        });
    (stamp(path) == Some(initial)).then_some((image, mask, pending))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn damaged_mask_is_never_displayed() {
        let dir = std::env::temp_dir().join(format!("mask-{}", glib::uuid_string_random()));
        let file = dir.join("a.raw");
        store(file.clone(), glib::Bytes::from_static(b"rgba")).unwrap();
        assert_eq!(cached(&file, 4).unwrap().as_ref(), b"rgba");
        assert!(cached(&file, 3).is_none());
        fs::write(&file, [0; 36]).unwrap();
        assert!(cached(&file, 4).is_none());
        fs::remove_dir_all(dir).unwrap();
    }
}
