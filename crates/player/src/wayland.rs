use super::*;
use glib::translate::from_glib_full;
use gtk::prelude::WidgetExt;
use std::ffi::c_void;
type Handle = *mut c_void;
#[link(name = "gtk-4")]
extern "C" {
    fn gdk_wayland_display_query_registry(
        display: *mut gdk::ffi::GdkDisplay,
        interface: *const std::ffi::c_char,
    ) -> i32;
    fn gdk_wayland_display_get_wl_display(display: *mut gdk::ffi::GdkDisplay) -> Handle;
    fn gdk_wayland_surface_get_wl_surface(surface: *mut gdk::ffi::GdkSurface) -> Handle;
}
#[link(
    name = "libgstwayland-1.0.so.0",
    kind = "dylib",
    modifiers = "+verbatim"
)]
extern "C" {
    fn gst_wl_display_handle_context_new(display: Handle) -> *mut gst::ffi::GstContext;
}
#[link(name = "libgstvideo-1.0.so.0", kind = "dylib", modifiers = "+verbatim")]
extern "C" {
    fn gst_video_overlay_set_window_handle(overlay: Handle, handle: usize);
    fn gst_video_overlay_set_render_rectangle(
        overlay: Handle,
        x: i32,
        y: i32,
        w: i32,
        h: i32,
    ) -> i32;
}
pub fn supported(win: &gtk::ApplicationWindow) -> bool {
    let display = WidgetExt::display(win);
    // These interfaces are required for shared NV12 buffers, cropping and SDR color.
    display.type_().name() == "GdkWaylandDisplay"
        && [
            c"wl_subcompositor",
            c"wp_viewporter",
            c"zwp_linux_dmabuf_v1",
            c"wp_color_representation_manager_v1",
        ]
        .iter()
        .all(|interface| unsafe {
            gdk_wayland_display_query_registry(display.as_ptr(), interface.as_ptr()) != 0
        })
        && gst::ElementFactory::find("waylandsink").is_some()
}

pub fn attach(win: &gtk::ApplicationWindow, sink: &gst::Element) -> Result<()> {
    let display = WidgetExt::display(win);
    if display.type_().name() != "GdkWaylandDisplay" {
        return Err("Expected a Wayland display".into());
    }
    WidgetExt::realize(win);
    let surface = win.surface().ok_or("No window surface")?;
    let (width, height) = win.default_size();
    let ptr = sink.as_ptr().cast();
    // GDK owns the display and surface. All sinks stop before the window is released.
    unsafe {
        let native = gdk_wayland_display_get_wl_display(display.as_ptr());
        let wl = gdk_wayland_surface_get_wl_surface(surface.as_ptr());
        if native.is_null() || wl.is_null() || width <= 0 || height <= 0 {
            return Err("Incomplete Wayland surface".into());
        }
        let context: gst::Context = from_glib_full(gst_wl_display_handle_context_new(native));
        sink.set_context(&context);
        gst_video_overlay_set_window_handle(ptr, wl as usize);
        if gst_video_overlay_set_render_rectangle(ptr, 0, 0, width, height) == 0 {
            return Err("Wayland viewport unavailable".into());
        }
    }
    Ok(())
}

fn compatible(s: &gst::StructureRef, (w, h): (i32, i32)) -> Option<String> {
    let (Ok(width), Ok(height)) = (s.get::<i32>("width"), s.get::<i32>("height")) else {
        return None;
    };
    let par = s
        .get::<gst::Fraction>("pixel-aspect-ratio")
        .unwrap_or(gst::Fraction::new(1, 1));
    let nv12 = s
        .get::<&str>("drm-format")
        .is_ok_and(|v| v.split(':').next() == Some("NV12"));
    if !nv12
        || w <= 0
        || h <= 0
        || i64::from(width) * i64::from(h) != i64::from(height) * i64::from(w)
        || par != gst::Fraction::new(1, 1)
    {
        return None;
    }
    pipeline::sdr_colorimetry(s)
}

pub fn check_input(sink: &gst::Element, size: (i32, i32)) -> Result<()> {
    let pad = sink.static_pad("sink").ok_or("Missing color pad")?;
    pad.add_probe(gst::PadProbeType::EVENT_DOWNSTREAM, move |pad, info| {
        let outcome = match info.data {
            Some(gst::PadProbeData::Event(ref e)) => match e.view() {
                gst::EventView::Caps(caps) => {
                    match caps.caps().structure(0).and_then(|s| compatible(s, size)) {
                        Some(target) => {
                            Ok(pipeline::rewrite_caps_colorimetry(e, caps.caps(), &target))
                        }
                        None => Err(()),
                    }
                }
                _ => Ok(None),
            },
            _ => Ok(None),
        };
        match outcome {
            Ok(Some(new_event)) => {
                info.data = Some(gst::PadProbeData::Event(new_event));
                gst::PadProbeReturn::Ok
            }
            Ok(None) => gst::PadProbeReturn::Ok,
            Err(()) => {
                if let Some(element) = pad.parent_element() {
                    let _ = element.post_message(gst::message::Application::new(
                        gst::Structure::new_empty("hqp-use-gtk"),
                    ));
                }
                gst::PadProbeReturn::Drop
            }
        }
    })
    .ok_or("Cannot validate DMA-BUF caps")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_crop_and_color() {
        gst::init().unwrap();
        let mut s = gst::Structure::builder("video/x-raw")
            .field("format", "DMA_DRM")
            .field("width", 3840i32)
            .field("height", 2160i32)
            .field("drm-format", "NV12:0x0100000000000002")
            .build();
        assert_eq!(compatible(&s, (1920, 1080)).as_deref(), Some("2:3:7:1"));
        assert!(compatible(&s, (1280, 1024)).is_none());
        s.set("colorimetry", "bt2100-pq");
        assert!(compatible(&s, (1920, 1080)).is_none());
        s.set("colorimetry", "bt709");
        assert_eq!(compatible(&s, (1920, 1080)).as_deref(), Some("2:3:7:1"));
        s.set("colorimetry", "1:3:5:1");
        assert_eq!(compatible(&s, (1920, 1080)).as_deref(), Some("1:3:7:1"));
        s.set("colorimetry", "bt601");
        assert_eq!(compatible(&s, (1920, 1080)).as_deref(), Some("2:4:7:1"));
        s.set("pixel-aspect-ratio", gst::Fraction::new(4, 3));
        assert!(compatible(&s, (1920, 1080)).is_none());
        s.set("pixel-aspect-ratio", gst::Fraction::new(1, 1));
        s.set("drm-format", "P010");
        assert!(compatible(&s, (1920, 1080)).is_none());
    }
}
