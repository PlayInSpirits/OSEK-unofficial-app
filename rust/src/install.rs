use flate2::read::GzDecoder;
use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::{CWD, FlockOperation, RenameFlags, flock, renameat_with};
use rustix::process::{Pid, PidfdFlags, pidfd_open};
use sha2::{Digest, Sha256};
use std::error::Error;
use std::fs::{self, File};
use std::io::{self, BufReader, Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Component, Path};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const MAX_UNPACKED_SIZE: u64 = 2 * 1024 * 1024 * 1024;
const BUNDLE: &str = "OSEK-Linux";

pub fn digest_matches(path: &Path, size: u64, expected: &str) -> io::Result<bool> {
    let file = match File::open(path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(error) => return Err(error),
    };
    if file.metadata()?.len() != size {
        return Ok(false);
    }
    let mut hash = Sha256::new();
    let count = io::copy(&mut BufReader::new(file).take(size + 1), &mut hash)?;
    Ok(count == size && format!("{:x}", hash.finalize()) == expected)
}

fn prepare(
    archive: &Path,
    directory: &Path,
    version: &str,
) -> Result<tempfile::TempDir, Box<dyn Error>> {
    let stage = tempfile::Builder::new()
        .prefix(".osek-update-")
        .tempdir_in(directory)?;
    let mut tar = tar::Archive::new(GzDecoder::new(File::open(archive)?));
    let mut unpacked = 0u64;
    for (index, entry) in tar.entries()?.enumerate() {
        let mut entry = entry?;
        let kind = entry.header().entry_type();
        let path = entry.path()?;
        let mut components = path.components();
        if index >= 150_000
            || components.next() != Some(Component::Normal(BUNDLE.as_ref()))
            || !components.all(|part| matches!(part, Component::Normal(_)))
            || !(kind.is_file() || kind.is_dir())
        {
            return Err("unexpected update archive entry".into());
        }
        unpacked = unpacked
            .checked_add(entry.size())
            .ok_or("archive size overflow")?;
        if unpacked > MAX_UNPACKED_SIZE || !entry.unpack_in(stage.path())? {
            return Err("update archive exceeds limits".into());
        }
    }
    let bundle = stage.path().join(BUNDLE);
    let exe = bundle.join(BUNDLE);
    let mut magic = [0; 4];
    File::open(exe)?.read_exact(&mut magic)?;
    let embedded = fs::read_to_string(bundle.join("_internal/web/version.txt"))?;
    if magic != *b"\x7fELF" || embedded.trim() != version {
        return Err("unexpected Linux update binary or version".into());
    }
    if fs::metadata(bundle.join(BUNDLE))?.permissions().mode() & 0o111 == 0 {
        return Err("Linux update executable has no execute permission".into());
    }
    Ok(stage)
}

fn exchange(first: &Path, second: &Path) -> io::Result<()> {
    renameat_with(CWD, first, CWD, second, RenameFlags::EXCHANGE)?;
    Ok(())
}

fn restart(executable: &Path) -> Command {
    let mut process = Command::new(executable);
    process
        .current_dir(executable.parent().unwrap())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .env("PYINSTALLER_RESET_ENVIRONMENT", "1")
        .env_remove("OSEK_UPDATE_READY");
    process
}

fn activate(
    stage: tempfile::TempDir,
    target: &Path,
    error_file: &Path,
) -> Result<(), Box<dyn Error>> {
    let replacement = stage.path().join(BUNDLE);
    let executable = target.join(BUNDLE);
    let ready = stage.path().join("started");
    if let Err(error) = exchange(&replacement, target) {
        let _ = fs::write(
            error_file,
            "Не удалось заменить папку приложения. Повторите попытку.",
        );
        let _ = restart(&executable).spawn();
        return Err(error.into());
    }
    let launched = restart(&executable)
        .env("OSEK_UPDATE_READY", &ready)
        .spawn();
    if let Ok(mut child) = launched {
        let deadline = Instant::now() + Duration::from_secs(25);
        loop {
            match child.try_wait() {
                Ok(None) if ready.is_file() => return Ok(()),
                Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(100)),
                _ => break,
            }
        }
        let _ = child.kill();
        let _ = child.wait();
    }
    if let Err(error) = exchange(&replacement, target) {
        let backup = stage.keep();
        let _ = fs::write(
            error_file,
            format!(
                "Не удалось автоматически восстановить прежнюю версию. Резервная копия: {}",
                backup.join(BUNDLE).display()
            ),
        );
        return Err(error.into());
    }
    let _ = fs::write(
        error_file,
        "Новая версия не запустилась. Прежняя версия восстановлена. Можно повторить установку.",
    );
    restart(&executable).spawn()?;
    Ok(())
}

pub fn replace(
    archive: &Path,
    executable: &Path,
    version: &str,
    pid: i32,
    error_file: &Path,
) -> Result<(), Box<dyn Error>> {
    let executable = executable.canonicalize()?;
    let target = executable
        .parent()
        .ok_or("missing installation directory")?;
    let parent = target.parent().ok_or("missing installation parent")?;
    if executable.file_name() != Some(BUNDLE.as_ref())
        || !target.join("_internal/web/version.txt").is_file()
    {
        return Err("unrecognized OSEK Linux installation".into());
    }
    for entry in target.read_dir()? {
        let entry = entry?;
        if !matches!(entry.file_name().to_str(), Some(BUNDLE | "_internal"))
            || entry.file_type()?.is_symlink()
        {
            return Err(
                "the OSEK Linux installation folder contains unrelated files or links".into(),
            );
        }
    }
    let current = File::open(target)?;
    flock(&current, FlockOperation::NonBlockingLockExclusive)?;
    let process = pidfd_open(
        Pid::from_raw(pid).ok_or("invalid process ID")?,
        PidfdFlags::empty(),
    )?;
    let stage = prepare(archive, parent, version)?;
    match fs::remove_file(error_file) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    {
        let mut output = io::stdout().lock();
        writeln!(output, "ready")?;
        output.flush()?;
    }
    let mut fds = [PollFd::new(&process, PollFlags::IN)];
    let timeout = Timespec {
        tv_sec: 30,
        tv_nsec: 0,
    };
    let result = (|| {
        if poll(&mut fds, Some(&timeout))? == 0 {
            return Err("OSEK Linux did not exit for the update".into());
        }
        activate(stage, target, error_file)
    })();
    if result.is_err() && !error_file.exists() {
        let _ = fs::write(error_file, "Установка не завершилась. Повторите попытку.");
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::{Compression, write::GzEncoder};

    #[test]
    fn checks_digest_and_prepares_a_replacement() {
        let directory = tempfile::tempdir().unwrap();
        let archive = directory.path().join("update.tar.gz");
        let mut tar = tar::Builder::new(GzEncoder::new(
            File::create(&archive).unwrap(),
            Compression::fast(),
        ));
        for (path, data) in [
            (format!("{BUNDLE}/{BUNDLE}"), &b"\x7fELFexample"[..]),
            (
                format!("{BUNDLE}/_internal/web/version.txt"),
                &b"1.2.3\n"[..],
            ),
        ] {
            let mut header = tar::Header::new_gnu();
            header.set_mode(0o755);
            header.set_size(data.len() as u64);
            tar.append_data(&mut header, path, data).unwrap();
        }
        tar.into_inner().unwrap().finish().unwrap();
        let bytes = fs::read(&archive).unwrap();
        let digest = format!("{:x}", Sha256::digest(&bytes));
        assert!(digest_matches(&archive, bytes.len() as u64, &digest).unwrap());
        assert!(!digest_matches(&archive, bytes.len() as u64, "wrong").unwrap());
        assert!(prepare(&archive, directory.path(), "1.2.4").is_err());
        let staged = prepare(&archive, directory.path(), "1.2.3").unwrap();
        let target = directory.path().join("current-install");
        fs::create_dir(&target).unwrap();
        fs::write(target.join("old"), b"previous").unwrap();
        exchange(&staged.path().join(BUNDLE), &target).unwrap();
        assert!(target.join(BUNDLE).is_file());
        exchange(&staged.path().join(BUNDLE), &target).unwrap();
        assert_eq!(fs::read(target.join("old")).unwrap(), b"previous");
    }

    #[test]
    fn failed_launch_restores_the_original_installation() {
        let directory = tempfile::tempdir().unwrap();
        let target = directory.path().join("installed");
        let stage = tempfile::tempdir_in(directory.path()).unwrap();
        let replacement = stage.path().join(BUNDLE);
        fs::create_dir(&target).unwrap();
        fs::create_dir(&replacement).unwrap();
        fs::copy("/bin/true", target.join(BUNDLE)).unwrap();
        fs::copy("/bin/false", replacement.join(BUNDLE)).unwrap();
        let original = fs::read(target.join(BUNDLE)).unwrap();
        let error_file = directory.path().join("failed");
        activate(stage, &target, &error_file).unwrap();
        assert_eq!(fs::read(target.join(BUNDLE)).unwrap(), original);
        assert!(
            fs::read_to_string(error_file)
                .unwrap()
                .contains("восстановлена")
        );
    }
}
