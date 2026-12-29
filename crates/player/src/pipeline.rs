use super::*;
pub(super) struct Stream {
    pub(super) file: PathBuf,
    pub(super) pipe: gst::Element,
    pub(super) sink: gst::Element,
    pub(super) paint: Option<gdk::Paintable>,
    pub(super) decoder: Decoder,
    pub(super) _watch: gst::bus::BusWatchGuard,
    pub(super) first: Cell<Option<glib::SignalHandlerId>>,
    pub(super) loops: Cell<u64>,
}
impl Stream {
    pub(super) fn stats(&self) -> String {
        let caps = self
            .sink
            .static_pad("sink")
            .and_then(|p| p.current_caps())
            .map_or_else(|| "waiting".into(), |c| c.to_string());
        format!(
            "decoder={} loops={} file={} output={} position_ms={} caps={} stats={}",
            self.decoder.chain().0,
            self.loops.get(),
            self.file.display(),
            if self.paint.is_none() {
                "waylandsink"
            } else {
                "gtk4paintablesink"
            },
            self.pipe
                .query_position::<gst::ClockTime>()
                .map_or(0, |p| p.mseconds()),
            caps,
            self.sink.property::<gst::Structure>("stats")
        )
    }
}
impl Drop for Stream {
    fn drop(&mut self) {
        if let (Some(id), Some(p)) = (self.first.take(), &self.paint) {
            p.disconnect(id)
        }
        let _ = self.pipe.set_state(gst::State::Null);
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Decoder {
    Hardware,
    Software,
    Automatic,
}
impl Decoder {
    pub(super) fn choose(mode: Option<&str>, available: bool) -> Result<Self> {
        match mode {
            Some("cpu") => Ok(Self::Software),
            Some("direct") if !available => Err("VA-API H.264 unavailable".into()),
            None | Some("direct") if available => Ok(Self::Hardware),
            None => Ok(Self::Software),
            _ => Err("HQP_DECODER must be direct or cpu".into()),
        }
    }
    pub(super) fn chain(self) -> (&'static str, &'static str) {
        match self {
            Self::Hardware => ("vah264dec", "vah264dec"),
            Self::Automatic => ("decodebin", "videoconvert"),
            Self::Software => ("openh264dec", "openh264dec ! videoconvert"),
        }
    }
}
pub(super) fn create(
    path: &Path,
    mode: Decoder,
    direct: bool,
) -> Result<(gst::Element, gst::Element)> {
    let (_, middle) = mode.chain();
    let target = if direct {
        "video/x-raw(memory:DMABuf),format=DMA_DRM ! waylandsink"
    } else {
        "gtk4paintablesink"
    };
    let pipeline = if mode == Decoder::Automatic {
        format!("filesrc name=input ! decodebin name=decode decode. ! video/x-raw ! {middle} ! {target} name=out sync=true enable-last-sample=false")
    } else {
        format!("filesrc name=input ! qtdemux name=demux demux.video_0 ! h264parse ! {middle} ! {target} name=out sync=true enable-last-sample=false")
    };
    let pipe = gst::parse::launch(&pipeline).map_err(|e| e.to_string())?;
    let bin = pipe.downcast_ref::<gst::Bin>().ok_or("Missing pipeline")?;
    bin.by_name("input")
        .ok_or("Missing filesrc")?
        .set_property("location", path.to_str().ok_or("Not UTF-8")?);
    let sink = bin.by_name("out").ok_or("Missing video sink")?;
    Ok((pipe, sink))
}

fn parse_colorimetry(value: &str) -> Option<(u8, u8, u8, u8)> {
    match value {
        "bt709" => Some((2, 3, 5, 1)),
        "bt601" => Some((2, 4, 16, 4)),
        "smpte240m" => Some((2, 5, 6, 5)),
        "sRGB" => Some((1, 1, 7, 1)),
        "bt2020" => Some((2, 6, 12, 6)),
        "bt2020-10" => Some((2, 6, 11, 6)),
        "bt2100-pq" => Some((2, 6, 14, 6)),
        "bt2100-hlg" => Some((2, 6, 15, 6)),
        _ => {
            let mut parts = value.split(':');
            let r = parts.next()?.parse().ok()?;
            let m = parts.next()?.parse().ok()?;
            let t = parts.next()?.parse().ok()?;
            let p = parts.next()?.parse().ok()?;
            parts.next().is_none().then_some((r, m, t, p))
        }
    }
}

fn is_rgb_structure(s: &gst::StructureRef) -> bool {
    match s.get::<&str>("format").ok() {
        Some("DMA_DRM") => s
            .get::<&str>("drm-format")
            .ok()
            .and_then(|v| v.split(':').next())
            .is_some_and(|fourcc| {
                matches!(
                    fourcc,
                    "AR24"
                        | "AB24"
                        | "XR24"
                        | "XB24"
                        | "RG16"
                        | "BG16"
                        | "AR30"
                        | "AB30"
                        | "XR30"
                        | "XB30"
                        | "AB48"
                        | "XB48"
                        | "AB4H"
                        | "XB4H"
                )
            }),
        Some(fmt) => matches!(
            fmt,
            "RGBA" | "BGRA" | "ARGB" | "ABGR" | "RGBx" | "BGRx" | "xRGB" | "xBGR" | "RGB" | "BGR"
        ),
        None => false,
    }
}

// Normalize SDR video transfer functions (such as BT.709/BT.601 camera OETF) to
// sRGB so neither Mutter nor GTK4 lifts shadows and desaturates SDR wallpapers,
// while preserving the source YUV range/matrix and leaving HDR untouched.
pub(super) fn sdr_colorimetry(s: &gst::StructureRef) -> Option<String> {
    let height = s.get::<i32>("height").ok()?;
    let (range, matrix, transfer, primaries) = match s.get::<&str>("colorimetry").ok() {
        Some(raw) => parse_colorimetry(raw)?,
        None => (0, 0, 0, 0),
    };
    if !matches!(transfer, 0 | 4 | 5 | 6 | 7 | 16) || !matches!(primaries, 0..=5) {
        return None;
    }
    if is_rgb_structure(s) || matrix == 1 {
        if !matches!(matrix, 0 | 1) {
            return None;
        }
        return match range {
            0 | 1 => Some("sRGB".into()),
            2 => Some("2:1:7:1".into()),
            _ => None,
        };
    }
    let range = match range {
        1 => 1,
        0 | 2 => 2,
        _ => return None,
    };
    let matrix = match matrix {
        2..=4 => matrix,
        0 => {
            if height >= 720 {
                3
            } else {
                4
            }
        }
        _ => return None,
    };
    Some(format!("{range}:{matrix}:7:1"))
}

pub(super) fn rewrite_caps_colorimetry(
    event: &gst::Event,
    caps: &gst::CapsRef,
    target: &str,
) -> Option<gst::Event> {
    if caps
        .structure(0)
        .and_then(|s| s.get::<&str>("colorimetry").ok())
        == Some(target)
    {
        return None;
    }
    let mut updated = caps.to_owned();
    updated
        .make_mut()
        .structure_mut(0)?
        .set("colorimetry", target);
    Some(
        gst::event::Caps::builder(&updated)
            .seqnum(event.seqnum())
            .build(),
    )
}

pub(super) fn normalize_sink_color(sink: &gst::Element) -> Result<()> {
    let pad = sink.static_pad("sink").ok_or("Missing video sink pad")?;
    pad.add_probe(gst::PadProbeType::EVENT_DOWNSTREAM, move |_, info| {
        let replacement = match info.data {
            Some(gst::PadProbeData::Event(ref e)) => match e.view() {
                gst::EventView::Caps(caps) => caps
                    .caps()
                    .structure(0)
                    .and_then(sdr_colorimetry)
                    .and_then(|target| rewrite_caps_colorimetry(e, caps.caps(), &target)),
                _ => None,
            },
            _ => None,
        };
        if let Some(new_event) = replacement {
            info.data = Some(gst::PadProbeData::Event(new_event));
        }
        gst::PadProbeReturn::Ok
    })
    .ok_or("Cannot normalize video colorimetry")?;
    Ok(())
}

pub(super) fn iso_container(path: &Path) -> bool {
    path.extension()
        .and_then(|s| s.to_str())
        .is_some_and(|ext| {
            ["mp4", "m4v", "mov"]
                .iter()
                .any(|s| ext.eq_ignore_ascii_case(s))
        })
}

#[cfg(test)]
mod tests {
    use super::{sdr_colorimetry, Decoder};
    #[test]
    fn choose_acceleration() {
        assert_eq!(Decoder::choose(None, true).unwrap(), Decoder::Hardware);
        assert_eq!(Decoder::choose(None, false).unwrap(), Decoder::Software);
        assert_eq!(
            Decoder::choose(Some("cpu"), true).unwrap(),
            Decoder::Software
        );
    }
    #[test]
    fn explicit_profile_requires_support() {
        assert!(Decoder::choose(Some("direct"), false).is_err());
        assert!(Decoder::choose(Some("unknown"), true).is_err());
    }
    #[test]
    fn directly_link_hardware_decoder() {
        let (name, chain) = Decoder::Hardware.chain();
        assert_eq!(name, chain);
        assert_eq!(name, "vah264dec");
    }
    #[test]
    fn normalize_sdr_and_preserve_hdr() {
        gst::init().unwrap();
        let mut s = gst::Structure::builder("video/x-raw")
            .field("format", "DMA_DRM")
            .field("drm-format", "NV12:0x0100000000000002")
            .field("width", 1920i32)
            .field("height", 1080i32)
            .build();
        assert_eq!(sdr_colorimetry(&s).as_deref(), Some("2:3:7:1"));
        s.set("colorimetry", "bt709");
        assert_eq!(sdr_colorimetry(&s).as_deref(), Some("2:3:7:1"));
        s.set("colorimetry", "1:3:5:1");
        assert_eq!(sdr_colorimetry(&s).as_deref(), Some("1:3:7:1"));
        s.set("colorimetry", "bt601");
        assert_eq!(sdr_colorimetry(&s).as_deref(), Some("2:4:7:1"));
        s.set("colorimetry", "1:4:5:4");
        assert_eq!(sdr_colorimetry(&s).as_deref(), Some("1:4:7:1"));
        s.set("colorimetry", "bt2100-pq");
        assert_eq!(sdr_colorimetry(&s), None);
        s.set("colorimetry", "bt2100-hlg");
        assert_eq!(sdr_colorimetry(&s), None);
        s.set("colorimetry", "bt2020");
        assert_eq!(sdr_colorimetry(&s), None);

        let sd = gst::Structure::builder("video/x-raw")
            .field("format", "NV12")
            .field("width", 640i32)
            .field("height", 480i32)
            .build();
        assert_eq!(sdr_colorimetry(&sd).as_deref(), Some("2:4:7:1"));

        let rgb = gst::Structure::builder("video/x-raw")
            .field("format", "BGRA")
            .field("width", 1920i32)
            .field("height", 1080i32)
            .field("colorimetry", "1:1:5:1")
            .build();
        assert_eq!(sdr_colorimetry(&rgb).as_deref(), Some("sRGB"));
    }
}
