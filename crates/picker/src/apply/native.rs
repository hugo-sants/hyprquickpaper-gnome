use super::*;
use hqp_protocol::{action, desktop_available, state_file, EXECUTABLE, OBJECT, PLAYER};
use std::{
    cell::Cell,
    path::Path,
    rc::Rc,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};

pub(super) fn stop(bus: &Bus) -> Result<()> {
    if active(bus, PLAYER)? {
        action(bus, "stop", vec![])?;
    }
    match fs::remove_file(state_file()) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e.into()),
        _ => Ok(()),
    }
}

fn launch(bus: &Bus, path: &Path, token: &str) -> Result<()> {
    if active(bus, PLAYER)? {
        let file = path.to_str().ok_or("Invalid path")?;
        return Ok(action(bus, "change", vec![(file, token).to_variant()])?);
    }
    let mut cmd = Command::new(std::env::current_exe()?.with_file_name(EXECUTABLE));
    cmd.arg("desktop")
        .arg(path)
        .arg(token)
        .stdin(Stdio::null())
        .stdout(Stdio::null());
    // The desktop outlives the picker and must not share its terminal session.
    unsafe {
        cmd.pre_exec(|| {
            if setsid() < 0 {
                Err(std::io::Error::last_os_error())
            } else {
                Ok(())
            }
        });
    }
    let mut child = cmd.spawn()?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

pub(super) fn play(bus: &Bus, path: &Path) -> Result<()> {
    if !desktop_available(bus) {
        return Err("Enable the HyprQuickPaper extension on a single Wayland monitor".into());
    }
    let context = glib::MainContext::new();
    context.with_thread_default(|| -> Result<()> {
        let token = glib::uuid_string_random().to_string();
        let outcome = Rc::new(Cell::new(None));
        let reply = outcome.clone();
        let expected = token.clone();
        let _subscription = bus.subscribe_to_signal(
            Some(PLAYER),
            Some(PLAYER),
            Some("Result"),
            Some(OBJECT),
            None,
            gio::DBusSignalFlags::NONE,
            move |event| {
                if let Some((key, ok)) = event.parameters.get::<(String, bool)>() {
                    if key == expected {
                        reply.set(Some(ok));
                    }
                }
            },
        );
        fade(bus, "VideoFade", (true,).to_variant());
        let result = launch(bus, path, &token).and_then(|_| {
            let expired = Arc::new(AtomicBool::new(false));
            let flag = expired.clone();
            let timer = glib::timeout_source_new(
                Duration::from_secs(9),
                None,
                glib::Priority::DEFAULT,
                move || {
                    flag.store(true, Ordering::Relaxed);
                    glib::ControlFlow::Break
                },
            );
            timer.attach(Some(&context));
            while outcome.get().is_none() && !expired.load(Ordering::Relaxed) {
                context.iteration(true);
            }
            timer.destroy();
            match outcome.get() {
                Some(true) => Ok(()),
                Some(false) => Err("No video frame could be decoded".into()),
                None => {
                    let _ = action(bus, "cancel", vec![token.to_variant()]);
                    Err("Video startup timed out".into())
                }
            }
        });
        if result.is_err() {
            fade(bus, "VideoFade", (false,).to_variant());
        }
        result
    })?
}
