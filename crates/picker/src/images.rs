use crate::render::{edge_ramp, Layout, SIDE_RADIUS};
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
    let (w, h) = g.mask_size(Some(p.width()));
    let surface = cairo::ImageSurface::create(cairo::Format::ARgb32, w, h).ok()?;
    let inset = g.mask_inset(w);
    let cw = g.tile + g.h * g.shear;
    let (iw, ih) = (p.width() as f64, p.height() as f64);
    let scale = (cw / iw).max(g.h / ih);
    {
        let ctx = cairo::Context::new(&surface).ok()?;
        ctx.translate(inset + (cw - iw * scale) / 2., (g.h - ih * scale) / 2.);
        ctx.scale(scale, scale);
        ctx.set_source_pixbuf(&p, 0., 0.);
        let source = ctx.source();
        source.set_extend(cairo::Extend::Pad);
        source.set_filter(cairo::Filter::Bilinear);
        ctx.identity_matrix();
        if g.shear == 0. {
            ctx.rectangle(0., 0., g.tile, g.h);
            ctx.fill().ok()?;
        } else {
            let (margin, dx, [a, b, c, d]) = edge_ramp(g.tile, g.shear, SIDE_RADIUS);
            let start = inset - margin;
            let mask = cairo::LinearGradient::new(start, g.h, start + dx, g.h + g.shear * dx);
            for (stop, alpha) in [(a, 0.), (b, 1.), (c, 1.), (d, 0.)] {
                mask.add_color_stop_rgba(stop, 1., 1., 1., alpha);
            }
            ctx.mask(&mask).ok()?;
        }
    }
    Some(glib::Bytes::from_owned(surface.take_data().ok()?))
}

pub type Loaded = (
    gdk::Texture,
    Option<gdk::Texture>,
    Option<(PathBuf, glib::Bytes)>,
);
pub fn load(path: &Path, g: Layout) -> Option<Loaded> {
    let initial = stamp(path)?;
    let image = gdk::Texture::from_filename(path).ok()?;
    let (w, h) = g.mask_size(Some(image.width()));
    let key = format!(
        "rust-mask-v3:{:?}:{:?}:{}:{}:{}:{w}:{h}",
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
    fn diagonal_coverage_preserves_width_and_softens_only_edges() {
        let path = std::env::temp_dir().join(format!("tile-{}.png", glib::uuid_string_random()));
        let white = Pixbuf::new(gtk::gdk_pixbuf::Colorspace::Rgb, false, 8, 8, 8).unwrap();
        white.fill(0xffffffff);
        white.savev(&path, "png", &[]).unwrap();
        let g = Layout::new(1920, 678, &serde_json::json!({"shear": 0.3}));
        let pixels = pixels(&path, g);
        fs::remove_file(path).unwrap();
        let data = pixels.unwrap();
        let (w, h) = g.mask_size(Some(white.width()));
        let alpha = if cfg!(target_endian = "little") { 3 } else { 0 };
        for y in 6..h - 6 {
            let row = &data[(y * w * 4) as usize..((y + 1) * w * 4) as usize];
            let left = g.mask_inset(w) + (g.h - y as f64 - 0.5) * g.shear;
            let mut coverage = 0.;
            for (x, &a) in row[alpha..].iter().step_by(4).enumerate() {
                let pos = x as f64 + 0.5 - left;
                let expected = (0.5 + pos.min(g.tile - pos) / (2. * SIDE_RADIUS)).clamp(0., 1.);
                let actual = f64::from(a) / 255.;
                assert!((actual - expected).abs() < 0.01);
                coverage += actual;
            }
            assert!((coverage - g.tile).abs() < 0.02);
        }
    }

    #[test]
    fn native_crop_keeps_detail_until_composition() {
        let path = std::env::temp_dir().join(format!("step-{}.png", glib::uuid_string_random()));
        let image = Pixbuf::new(gtk::gdk_pixbuf::Colorspace::Rgb, false, 8, 888, 500).unwrap();
        image.fill(0x000000ff);
        image.new_subpixbuf(444, 0, 444, 500).fill(0xffffffff);
        image.savev(&path, "png", &[]).unwrap();
        let g = Layout::new(1852, 678, &serde_json::json!({"shear": 0.3}));
        let data = pixels(&path, g);
        fs::remove_file(path).unwrap();
        let data = data.unwrap();
        let (w, h) = g.mask_size(Some(image.width()));
        assert_eq!(w % 2, 0);
        let x = w / 2;
        let sample = |column| data[((h / 2 * w + column) * 4 + 1) as usize];
        assert_eq!(sample(x - 1), 0);
        assert_eq!(sample(x), 255);
        for width in [888, 889] {
            for screen in [1852, 1920] {
                let layout = Layout::new(screen, 678, &serde_json::json!({"shear": 0.3}));
                let (w, _) = layout.mask_size(Some(width));
                assert_eq!((width - w) % 2, 0);
                assert!(w <= layout.mask_size(None).0);
                let crop = (w - width) as f64 / 2. - layout.mask_inset(w);
                let ideal = (layout.tile + layout.h * layout.shear - width as f64) / 2.;
                assert!((crop - ideal).abs() < 1e-6);
            }
        }
    }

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
