mod dashboard;
#[cfg(target_os = "linux")]
mod install;
mod pdf_cache;
#[cfg(target_os = "linux")]
mod releases;
mod sdo_pages;

use std::error::Error;
use std::io::{self, Read};
use std::path::Path;

fn main() -> Result<(), Box<dyn Error>> {
    let arguments: Vec<_> = std::env::args().skip(1).collect();
    match arguments.as_slice() {
        [command]
            if matches!(
                command.as_str(),
                "parse-courses" | "parse-events" | "parse-profile" | "parse-login-token"
            ) =>
        {
            let mut source = String::new();
            io::stdin().lock().read_to_string(&mut source)?;
            let output = io::stdout().lock();
            match command.as_str() {
                "parse-courses" => serde_json::to_writer(output, &sdo_pages::courses(&source))?,
                "parse-events" => serde_json::to_writer(output, &sdo_pages::events(&source))?,
                "parse-profile" => serde_json::to_writer(output, &sdo_pages::profile(&source)?)?,
                _ => serde_json::to_writer(output, &sdo_pages::login_token(&source))?,
            }
        }
        [command] if matches!(command.as_str(), "parse-deadlines" | "parse-notifications") => {
            let source = serde_json::from_reader(io::stdin().lock())?;
            let output = io::stdout().lock();
            if command == "parse-deadlines" {
                serde_json::to_writer(output, &dashboard::deadlines(&source))?;
            } else {
                serde_json::to_writer(output, &dashboard::notifications(&source)?)?;
            }
        }
        #[cfg(target_os = "linux")]
        [command, installed] if command == "check-release" => {
            let release = releases::check(&installed.parse()?)?;
            serde_json::to_writer(io::stdout().lock(), &release)?;
        }
        #[cfg(target_os = "linux")]
        [command, directory] if command == "download-release" => {
            let release: releases::Release = serde_json::from_reader(io::stdin().lock())?;
            release.download(Path::new(directory))?;
        }
        #[cfg(target_os = "linux")]
        [command, cache, executable, pid, error_file] if command == "install-release" => {
            let release: releases::Release = serde_json::from_reader(io::stdin().lock())?;
            release.install(
                Path::new(cache),
                Path::new(executable),
                pid.parse()?,
                Path::new(error_file),
            )?;
        }
        [command, directory, key] if command == "read-pdf" => {
            if let Some(pdf) = pdf_cache::read(Path::new(directory), key)? {
                use io::Write;
                io::stdout().lock().write_all(&pdf)?;
            }
        }
        [command, directory, key] if command == "store-pdf" => {
            pdf_cache::store(Path::new(directory), key, io::stdin().lock())?;
        }
        _ => return Err("invalid osek-linux-core command".into()),
    }
    Ok(())
}
