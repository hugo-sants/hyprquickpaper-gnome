use gtk::gdk_pixbuf::Pixbuf;

pub const COLORS: [(&str, &str); 9] = [
    ("red", "#E53935"),
    ("orange", "#FB8C00"),
    ("yellow", "#FDD835"),
    ("green", "#43A047"),
    ("cyan", "#00ACC1"),
    ("blue", "#1E88E5"),
    ("purple", "#8E24AA"),
    ("pink", "#D81B60"),
    ("gray", "#9E9E9E"),
];
type Triple = [f64; 3];
fn lab(rgb: [u8; 3]) -> Triple {
    let [r, g, b] = rgb.map(|v| {
        let x = v as f64 / 255.;
        if x <= 0.04045 {
            x / 12.92
        } else {
            ((x + 0.055) / 1.055).powf(2.4)
        }
    });
    let [x, y, z] = [
        (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047,
        r * 0.2126729 + g * 0.7151522 + b * 0.072175,
        (r * 0.0193339 + g * 0.119192 + b * 0.9503041) / 1.08883,
    ]
    .map(|x| {
        let d = 6_f64 / 29.;
        if x > d.powi(3) {
            x.powf(1. / 3.)
        } else {
            x / (3. * d * d) + 4. / 29.
        }
    });
    [116. * y - 16., 500. * (x - y), 200. * (y - z)]
}
fn distance(a: Triple, b: Triple) -> f64 {
    (a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2) + (a[2] - b[2]).powi(2)
}
fn chroma(t: Triple) -> f64 {
    (t[1] * t[1] + t[2] * t[2]).sqrt()
}
fn classify(rgb: [u8; 3]) -> &'static str {
    let c = lab(rgb);
    let l = c[0];
    if chroma(c)
        < (if l < 15. {
            4.
        } else if l < 30. {
            6.
        } else if l < 70. {
            9.
        } else {
            11.
        })
    {
        return "gray";
    }
    let mut best = (f64::INFINITY, "gray");
    for &(name, hex) in &COLORS[..8] {
        let color =
            std::array::from_fn(|i| u8::from_str_radix(&hex[i * 2 + 1..i * 2 + 3], 16).unwrap());
        let d = distance(c, lab(color));
        if d < best.0 {
            best = (d, name)
        }
    }
    best.1
}
struct Sample {
    rgb: [u8; 3],
    lab: Triple,
    weight: f64,
    neutral: bool,
}
fn strongest(items: &[Sample], score: impl Fn(&Sample) -> f64) -> Triple {
    let mut best = (-1., [0.; 3]);
    for s in items {
        let v = score(s);
        if v > best.0 {
            best = (v, s.lab)
        }
    }
    best.1
}
fn dominant(samples: &[Sample]) -> [u8; 3] {
    let n = samples.len();
    let count = samples.iter().filter(|s| !s.neutral).count();
    if count * 100 < 8 * n {
        return std::array::from_fn(|i| {
            (samples
                .iter()
                .filter(|s| s.neutral)
                .map(|s| s.rgb[i] as f64)
                .sum::<f64>()
                / (n - count) as f64)
                .round_ties_even() as u8
        });
    }
    let mut centers = vec![strongest(samples, |s| s.weight)];
    while centers.len() < (n / 100).clamp(3, 7) {
        centers.push(strongest(samples, |s| {
            centers
                .iter()
                .map(|&c| distance(s.lab, c))
                .fold(f64::INFINITY, f64::min)
                * s.weight
        }));
    }
    let mut groups = vec![Vec::new(); centers.len()];
    for _ in 0..10 {
        for g in &mut groups {
            g.clear()
        }
        for s in samples {
            let idx = (0..centers.len())
                .min_by(|&a, &b| {
                    distance(s.lab, centers[a]).total_cmp(&distance(s.lab, centers[b]))
                })
                .unwrap();
            groups[idx].push(s);
        }
        let prev = centers.clone();
        for (g, c) in groups.iter().zip(centers.iter_mut()) {
            if g.is_empty() {
                continue;
            }
            let total = g.iter().map(|s| s.weight).sum::<f64>();
            *c =
                std::array::from_fn(|i| g.iter().map(|s| s.lab[i] * s.weight).sum::<f64>() / total);
        }
        if prev == centers {
            break;
        }
    }
    let mut best = (0., 0);
    for (idx, g) in groups.iter().enumerate() {
        let area = g.iter().filter(|s| !s.neutral).count();
        let score = area as f64 * (0.75 + 0.25 * (chroma(centers[idx]) / 50.).min(1.));
        if score > best.0 {
            best = (score, idx)
        }
    }
    let good = groups[best.1].iter().filter(|s| !s.neutral);
    let sum = good.clone().map(|s| s.weight).sum::<f64>();
    std::array::from_fn(|i| {
        (good
            .clone()
            .map(|s| s.rgb[i] as f64 * s.weight)
            .sum::<f64>()
            / sum)
            .round_ties_even() as u8
    })
}
pub fn analyze(img: &Pixbuf) -> (String, &'static str) {
    let px = img.read_pixel_bytes();
    let (w, h) = (img.width() as usize, img.height() as usize);
    let mut samples = Vec::new();
    for y in (0..h).step_by((h / 48).max(1)) {
        for x in (0..w).step_by((w / 48).max(1)) {
            let off = y * img.rowstride() as usize + x * img.n_channels() as usize;
            let rgb = px[off..off + 3].try_into().unwrap();
            let lab = lab(rgb);
            let (l, c) = (lab[0], chroma(lab));
            let neutral = l < 10.
                || c < (if l < 25. {
                    5.
                } else if l < 70. {
                    8.
                } else {
                    10.
                });
            samples.push(Sample {
                rgb,
                lab,
                neutral,
                weight: if neutral {
                    0.08
                } else {
                    (0.35 + c / 30.).min(1.)
                },
            });
        }
    }
    let [r, g, b] = dominant(&samples);
    (format!("#{r:02X}{g:02X}{b:02X}"), classify([r, g, b]))
}

#[test]
fn palette_and_neutral_groups() {
    for (name, hex) in COLORS {
        let rgb =
            std::array::from_fn(|i| u8::from_str_radix(&hex[1 + i * 2..3 + i * 2], 16).unwrap());
        assert_eq!(classify(rgb), name);
    }
    for value in [0, 63, 128, 192, 255] {
        assert_eq!(classify([value; 3]), "gray");
    }
}
