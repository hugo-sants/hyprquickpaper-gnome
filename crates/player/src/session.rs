use hqp_protocol::state_file;
use std::fs;
use std::io;
use std::io::Write;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

pub fn read(state: &Path) -> Option<PathBuf> {
    let bytes = fs::read(state).ok()?;
    let path = Path::new(std::ffi::OsStr::from_bytes(&bytes));
    (path.is_absolute() && path.is_file()).then(|| path.to_owned())
}

fn store(state: &Path, video: &Path) -> io::Result<()> {
    if !video.is_absolute() {
        return Err(io::Error::from(io::ErrorKind::InvalidInput));
    }
    if fs::read(state).is_ok_and(|old| old == video.as_os_str().as_bytes()) {
        return Ok(());
    }
    fs::create_dir_all(state.parent().unwrap())?;
    let tmp = state.with_extension(format!("new-{}", std::process::id()));
    let mut f = fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&tmp)?;
    let result = f
        .write_all(video.as_os_str().as_bytes())
        .and_then(|_| fs::rename(&tmp, state));
    if result.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    result
}

pub fn remember(video: &Path) {
    if let Err(err) = store(&state_file(), video) {
        eprintln!("Cannot remember video: {err}");
    }
}

pub fn clear() {
    if let Err(err) = fs::remove_file(state_file()) {
        if err.kind() != io::ErrorKind::NotFound {
            eprintln!("Cannot clear video: {err}");
        }
    }
}

#[derive(Default, Clone, Copy, PartialEq, Debug)]
pub struct Pause {
    pub manual: bool,
    pub covered: bool,
}

impl Pause {
    pub fn active(self) -> bool {
        self.manual || self.covered
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unchanged_missing_and_invalid_video() {
        let work = std::env::temp_dir().join(format!("hqp-state-{}", std::process::id()));
        fs::create_dir(&work).unwrap();
        let state = work.join("last-video");
        let video = work.join("teste com espaços.mp4");
        assert!(read(&state).is_none());
        assert!(store(&state, Path::new("relative.mp4")).is_err());
        fs::write(&video, []).unwrap();
        store(&state, &video).unwrap();
        let t = fs::metadata(&state).unwrap().modified().unwrap();
        store(&state, &video).unwrap();
        assert_eq!(read(&state).unwrap(), video);
        assert_eq!(fs::metadata(&state).unwrap().modified().unwrap(), t);
        fs::remove_file(&video).unwrap();
        assert!(read(&state).is_none());
        fs::remove_file(state).unwrap();
        fs::remove_dir(work).unwrap();
    }
    #[test]
    fn restore_only_automatic_pause() {
        for manual in [false, true] {
            let mut p = Pause {
                manual,
                covered: true,
            };
            assert!(p.active());
            p.covered = false;
            assert_eq!(p.active(), manual);
        }
    }
}
