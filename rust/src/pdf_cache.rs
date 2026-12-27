use std::fs::{self, File};
use std::io::{self, Read, Write};
#[cfg(unix)]
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};

const MAX_PDF_SIZE: u64 = 35 * 1024 * 1024;
const HEADER: &[u8] = b"%PDF-";

fn cache_file(directory: &Path, key: &str) -> io::Result<PathBuf> {
    if key.len() != 64 || !key.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid PDF cache key",
        ));
    }
    Ok(directory.join(format!("{key}.pdf")))
}

pub fn read(directory: &Path, key: &str) -> io::Result<Option<Vec<u8>>> {
    let path = cache_file(directory, key)?;
    let file = match File::open(path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error),
    };
    let mut bytes = Vec::new();
    file.take(MAX_PDF_SIZE + 1).read_to_end(&mut bytes)?;
    Ok((bytes.starts_with(HEADER) && bytes.len() as u64 <= MAX_PDF_SIZE).then_some(bytes))
}

pub fn store(directory: &Path, key: &str, mut bytes: impl Read) -> io::Result<()> {
    let path = cache_file(directory, key)?;
    let mut header = [0; HEADER.len()];
    bytes.read_exact(&mut header)?;
    if header != HEADER {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid PDF header",
        ));
    }
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    builder.mode(0o700);
    builder.create(directory)?;
    let mut file = tempfile::NamedTempFile::new_in(directory)?;
    file.write_all(&header)?;
    let remaining = MAX_PDF_SIZE - HEADER.len() as u64;
    if io::copy(&mut bytes.take(remaining + 1), &mut file)? > remaining {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "PDF exceeds size limit",
        ));
    }
    file.persist(path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(unix)]
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn stores_pdf_privately_and_preserves_existing_file_on_failure() {
        let parent = tempfile::tempdir().unwrap();
        let directory = parent.path().join("pdf");
        let key = "a".repeat(64);
        assert!(read(&directory, &key).unwrap().is_none());
        store(&directory, &key, &b"%PDF-good"[..]).unwrap();
        assert!(store(&directory, &key, &b"<html>"[..]).is_err());
        assert!(store(&directory, "../outside", &b"%PDF-good"[..]).is_err());
        assert_eq!(read(&directory, &key).unwrap().unwrap(), b"%PDF-good");
        #[cfg(unix)]
        {
            let file = cache_file(&directory, &key).unwrap();
            assert_eq!(fs::metadata(file).unwrap().permissions().mode() & 0o077, 0);
        }
    }
}
