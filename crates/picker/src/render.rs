use crate::State;
use gtk::glib;
use gtk::{
    gdk,
    graphene::{Point, Rect},
    gsk,
    prelude::*,
    subclass::prelude::*,
    Snapshot,
};
use std::{
    cell::{OnceCell, RefCell},
    rc::Weak,
};

mod imp {
    use super::*;
    #[derive(Default)]
    pub struct Canvas {
        pub(super) state: RefCell<Weak<State>>,
    }
    #[gtk::glib::object_subclass]
    impl ObjectSubclass for Canvas {
        const NAME: &'static str = "HyprQuickPaperCarouselCanvas";
        type Type = super::Canvas;
        type ParentType = gtk::Widget;
    }
    impl ObjectImpl for Canvas {}
    impl WidgetImpl for Canvas {
        fn measure(&self, _: gtk::Orientation, _: i32) -> (i32, i32, i32, i32) {
            (1, 1, -1, -1)
        }
        fn size_allocate(&self, w: i32, h: i32, _: i32) {
            if let Some(state) = self.state.borrow().upgrade() {
                state.resize(w, h);
            }
        }
        fn snapshot(&self, s: &Snapshot) {
            if let Some(state) = self.state.borrow().upgrade() {
                draw(&state, s);
            }
        }
    }
}
gtk::glib::wrapper! {
    pub struct Canvas(ObjectSubclass<imp::Canvas>) @extends gtk::Widget, @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}
impl Canvas {
    pub(crate) fn bind(&self, state: Weak<State>) {
        self.imp().state.replace(state);
    }
}

#[derive(Clone, Copy, PartialEq)]
pub struct Layout {
    pub width: f64,
    pub height: f64,
    pub tile: f64,
    pub step: f64,
    pub y: f64,
    pub h: f64,
    pub shear: f64,
    pub expand: f64,
    pub vertical: f64,
    pub count: i32,
    pub border: gdk::RGBA,
}
impl Layout {
    pub fn new(w: i32, h: i32, c: &serde_json::Value) -> Self {
        let get = |k: &str, d: f64| c[k].as_f64().unwrap_or(d);
        let count = (get("number_of_pictures", 7.) as i32).max(1);
        let tile = (w as f64 / count as f64 - 10.).max(1.);
        let available = h as f64 - 64.;
        let panel = get("panel_height", 500.).min(available).max(1.);
        Self {
            width: w as f64,
            height: h as f64,
            tile,
            step: tile + get("spacing", 4.),
            y: 96. + (available - 64. - panel) / 2.,
            h: panel,
            shear: get("shear", 0.3).abs(),
            expand: get("horizontal_scale", 1.6) - 1.,
            vertical: get("vertical_scale", 1.1) - 1.,
            count,
            border: gdk::RGBA::parse(c["border_color"].as_str().unwrap_or("#4B4B50"))
                .unwrap_or_else(|_| gdk::RGBA::parse("#C27B63").unwrap()),
        }
    }
    pub fn target(&self, i: f64) -> f64 {
        i * self.step + self.tile / 2. - self.width / 2.
    }
    pub fn mask_size(&self, image_width: Option<i32>) -> (i32, i32) {
        let mut width = (self.tile + self.shear * self.h).ceil() as i32;
        // Matching parity keeps a centered 1:1 crop on whole source pixels.
        // When budgeting without an image, reserve the extra column.
        if self.shear != 0. && image_width.is_none_or(|iw| iw % 2 != width % 2) {
            width += 1;
        }
        (width, self.h.ceil() as i32)
    }
    pub fn mask_inset(&self, width: i32) -> f64 {
        if self.shear == 0. {
            0.
        } else {
            (width as f64 - (self.tile + self.shear * self.h)) / 2.
        }
    }
}
pub struct Card {
    pub image: Option<gdk::Texture>,
    pub mask: Option<gdk::Texture>,
    node: OnceCell<gsk::TextureScaleNode>,
}
impl Card {
    pub fn new(image: gdk::Texture, mask: Option<gdk::Texture>) -> Self {
        Self {
            image: Some(image),
            mask,
            node: OnceCell::new(),
        }
    }
}
fn rect(x: f64, y: f64, w: f64, h: f64) -> Rect {
    Rect::new(x as f32, y as f32, w as f32, h as f32)
}
fn point(x: f64, y: f64) -> Point {
    Point::new(x as f32, y as f32)
}
pub(super) const SIDE_RADIUS: f64 = 1.5;

// Both Cairo and GSK use the same perpendicular gradient. The transparent
// margin on either side lets the alpha ramp straddle the actual edge.
pub(super) fn edge_ramp(width: f64, shear: f64, radius: f64) -> (f64, f64, [f64; 4]) {
    let margin = radius.max(1.);
    let span = width + 2. * margin;
    let radius = radius.min(width / 2.);
    let outer = (margin - radius) / span;
    let inner = (margin + radius) / span;
    (
        margin,
        span / (1. + shear * shear),
        [outer, inner, 1. - inner, 1. - outer],
    )
}

fn band(s: &Snapshot, (x, y, w, h): (f64, f64, f64, f64), k: f64, color: gdk::RGBA, radius: f64) {
    let (margin, dx, [a, b, c, d]) = edge_ramp(w, k, radius);
    let mut alpha = color;
    alpha.set_alpha(0.);
    let x = x - margin;
    let bottom = y + h;
    let stops = [(a, alpha), (b, color), (c, color), (d, alpha)]
        .map(|(t, c)| gsk::ColorStop::new(t as f32, c));
    s.append_linear_gradient(
        &rect(x, y, w + 2. * margin + k * h, h),
        &point(x, bottom),
        &point(x + dx, bottom + k * dx),
        &stops,
    );
}

#[derive(Clone, Copy)]
struct RenderOptions {
    cache_node: bool,
    animate_on_gpu: bool,
}

fn draw(st: &State, s: &Snapshot) {
    let list = st.visible.borrow();
    if list.is_empty() {
        return;
    }
    let g = st.layout.get();
    let m = st.motion.borrow();
    let vk = gtk::minor_version() >= 24
        && st
            .window
            .renderer()
            .is_some_and(|r| r.type_().name() == "GskVulkanRenderer");
    let native_scale = st.window.surface().is_some_and(|surf| surf.scale() == 1.);
    let gpu = vk && native_scale;
    let options = RenderOptions {
        cache_node: gpu,
        animate_on_gpu: gpu && m.last.is_some(),
    };
    let cards = st.cards.borrow();
    let radius = g.count / 2 + 2;
    let center = m.selection.pos.floor() as i32;
    for i in center - radius..=center + radius {
        let d = i as f64 - m.selection.pos;
        let x = i as f64 * g.step - m.x.pos + d.clamp(-1., 1.) * (g.tile * g.expand / 2.);
        if x > g.width + g.tile * 0.25 || x + g.tile < -g.tile * 0.25 {
            continue;
        }
        let idx = list[i.rem_euclid(list.len() as i32) as usize];
        let Some(card) = cards.get(&idx) else {
            continue;
        };
        tile(
            s,
            card,
            g,
            x,
            d.abs(),
            i == m.selection.pos.round_ties_even() as i32,
            options,
        );
    }
}

fn tile(s: &Snapshot, c: &Card, g: Layout, x: f64, d: f64, selected: bool, options: RenderOptions) {
    use gsk::ScalingFilter::Linear;
    let p = (1. - d).max(0.);
    let w = g.tile * (1. + g.expand * p);
    let h = g.h * (1. + g.vertical * p);
    let shear = g.shear * h;
    let start = x + g.tile / 2. - w / 2.;
    let top = g.y + g.h / 2. - h / 2.;
    let left = start - shear / 2.;
    let right = start + w - shear / 2.;
    let cw = w + shear;
    if let Some(mask) = c.mask.as_ref().filter(|_| p <= 1e-6) {
        // Apply the fractional offset once, when sampling the cached texture.
        let left = left - g.mask_inset(mask.width());
        let bounds = |x, y| {
            if g.shear == 0. {
                rect(x, y, cw, h)
            } else {
                rect(x, y, mask.width() as f64, mask.height() as f64)
            }
        };
        if options.cache_node && p == 0. {
            let node = c
                .node
                .get_or_init(|| gsk::TextureScaleNode::new(mask, &bounds(0., 0.), Linear));
            s.save();
            s.translate(&point(left, top));
            s.append_node(node);
            s.restore();
        } else {
            s.append_scaled_texture(mask, Linear, &bounds(left, top));
        }
        return;
    }
    let Some(t) = c.image.as_ref() else { return };
    let (iw, ih) = (t.width() as f64, t.height() as f64);
    let scale = (cw / iw).max(h / ih);
    let bounds = rect(
        left + (cw - iw * scale) / 2.,
        top + (h - ih * scale) / 2.,
        iw * scale,
        ih * scale,
    );
    let inset = 2. * 1f64.hypot(g.shear);
    if options.animate_on_gpu
        && d < 1.
        && w > 1.
        && h > 1.
        && (!selected
            || (g.border.alpha() == 1.
                && matches!(
                    t.format(),
                    gdk::MemoryFormat::R8g8b8 | gdk::MemoryFormat::B8g8r8
                )
                && w > 2. * inset + 1.
                && h > 5.))
    {
        let (mut x, mut y, mut width, mut height) = (left, top, w, h);
        if selected {
            let offset = inset + g.shear * 2.;
            band(
                s,
                (x - offset, y - 2., width + 2. * inset, height + 4.),
                g.shear,
                g.border,
                0.25,
            );
            x += offset;
            y += 2.;
            width -= 2. * inset;
            height -= 4.;
        }
        s.push_mask(gsk::MaskMode::Alpha);
        let radius = if selected || g.shear == 0. {
            0.25
        } else {
            SIDE_RADIUS
        };
        band(s, (x, y, width, height), g.shear, gdk::RGBA::WHITE, radius);
        s.pop();
        s.append_scaled_texture(t, Linear, &bounds);
        s.pop();
        return;
    }
    let path = gsk::PathBuilder::new();
    path.move_to((left + shear) as f32, top as f32);
    path.line_to((right + shear) as f32, top as f32);
    path.line_to(right as f32, (top + h) as f32);
    path.line_to(left as f32, (top + h) as f32);
    path.close();
    let path = path.to_path();
    s.push_fill(&path, gsk::FillRule::Winding);
    s.append_scaled_texture(t, Linear, &bounds);
    s.pop();
    if selected {
        s.append_stroke(&path, &gsk::Stroke::new(4.), &g.border);
    }
}
