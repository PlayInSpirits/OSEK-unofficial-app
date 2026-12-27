use reqwest::blocking::Client;
use semver::Version;
use serde::{Deserialize, Serialize};
use std::error::Error;
use std::fs;
use std::io::{self, Read};
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};
use std::time::Duration;

const REPO: &str = "PlayInSpirits/OSEK-unofficial-app";
const LINUX_PREFIX: &str = "OSEK-Linux-v";
const RELEASE_PREFIX: &str = "OSEK-v";
const MAX_ARCHIVE_SIZE: u64 = 500 * 1024 * 1024;

#[derive(Deserialize)]
struct GithubRelease {
    tag_name: String,
    draft: bool,
    prerelease: bool,
    assets: Vec<Asset>,
}

#[derive(Deserialize)]
struct Asset {
    name: String,
    state: String,
    size: u64,
    digest: Option<String>,
}

#[derive(Deserialize, Serialize, Debug)]
pub struct Release {
    pub version: Version,
    pub url: String,
    #[serde(default)]
    tag: String,
    size: u64,
    digest: String,
}

pub fn check(installed: &Version) -> Result<Option<Release>, Box<dyn Error>> {
    let client = Client::builder()
        .https_only(true)
        .timeout(Duration::from_secs(12))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("OSEK-Linux")
        .build()?;
    let response = client
        .get(format!("https://api.github.com/repos/{REPO}/releases"))
        .query(&[("per_page", 100)])
        .header("Accept", "application/vnd.github+json")
        .send()?
        .error_for_status()?;
    Ok(latest(&response.json::<Vec<GithubRelease>>()?, installed))
}

fn release_version(tag: &str) -> Option<Version> {
    if let Some(raw) = tag.strip_prefix(LINUX_PREFIX) {
        return raw.parse().ok();
    }
    let raw = tag.strip_prefix(RELEASE_PREFIX)?;
    raw.parse().or_else(|_| format!("{raw}.0").parse()).ok()
}

fn linux_asset_name(version: &Version) -> String {
    format!("{LINUX_PREFIX}{version}-x86_64.tar.gz")
}

fn latest(releases: &[GithubRelease], installed: &Version) -> Option<Release> {
    releases
        .iter()
        .filter(|release| !release.draft && !release.prerelease)
        .filter_map(|release| {
            let tag = &release.tag_name;
            let version = release_version(tag)?;
            if &version <= installed || !version.pre.is_empty() || !version.build.is_empty() {
                return None;
            }

            let asset_name = linux_asset_name(&version);
            let asset = release.assets.iter().find(|asset| {
                asset.name == asset_name
                    && asset.state == "uploaded"
                    && (1..=MAX_ARCHIVE_SIZE).contains(&asset.size)
            })?;
            let digest = asset.digest.as_deref()?.strip_prefix("sha256:")?;
            if digest.len() != 64 || !digest.bytes().all(|byte| byte.is_ascii_hexdigit()) {
                return None;
            }
            Some(Release {
                version,
                url: format!("https://github.com/{REPO}/releases/tag/{tag}"),
                tag: tag.clone(),
                size: asset.size,
                digest: digest.to_ascii_lowercase(),
            })
        })
        .max_by(|first, second| first.version.cmp(&second.version))
}

impl Release {
    fn archive(&self, directory: &Path) -> PathBuf {
        directory.join(linux_asset_name(&self.version))
    }

    pub fn download(&self, directory: &Path) -> Result<(), Box<dyn Error>> {
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(directory)?;
        let target = self.archive(directory);
        if crate::install::digest_matches(&target, self.size, &self.digest)? {
            return Ok(());
        }
        let tag = if self.tag.is_empty() {
            format!("{LINUX_PREFIX}{}", self.version)
        } else {
            self.tag.clone()
        };
        if release_version(&tag).as_ref() != Some(&self.version) {
            return Err("Linux update tag does not match the release version".into());
        }
        let asset_name = linux_asset_name(&self.version);
        let client = Client::builder()
            .https_only(true)
            .timeout(Duration::from_secs(180))
            .redirect(reqwest::redirect::Policy::limited(5))
            .user_agent("OSEK-Linux")
            .build()?;
        let response = client
            .get(format!(
                "https://github.com/{REPO}/releases/download/{tag}/{asset_name}"
            ))
            .send()?
            .error_for_status()?;
        let mut temporary = tempfile::NamedTempFile::new_in(directory)?;
        if self.size > MAX_ARCHIVE_SIZE
            || io::copy(&mut response.take(self.size + 1), &mut temporary)? != self.size
            || !crate::install::digest_matches(temporary.path(), self.size, &self.digest)?
        {
            return Err("invalid Linux update archive checksum or size".into());
        }
        temporary.persist(target)?;
        Ok(())
    }

    pub fn install(
        &self,
        cache: &Path,
        executable: &Path,
        pid: i32,
        error_file: &Path,
    ) -> Result<(), Box<dyn Error>> {
        let archive = self.archive(cache);
        if self.size > MAX_ARCHIVE_SIZE
            || !crate::install::digest_matches(&archive, self.size, &self.digest)?
        {
            return Err("Linux update archive has not been verified".into());
        }
        crate::install::replace(
            &archive,
            executable,
            &self.version.to_string(),
            pid,
            error_file,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selects_only_a_newer_stable_linux_release_with_a_ready_asset() {
        let mut releases = Vec::new();
        for (tag_name, name, state, draft, prerelease) in [
            (
                "OSEK-v0.90",
                "OSEK-Remastered-v0.90.zip",
                "uploaded",
                false,
                false,
            ),
            (
                "OSEK-Linux-v9.0.0",
                "OSEK-Linux-v9.0.0-x86_64.tar.gz",
                "uploaded",
                false,
                true,
            ),
            (
                "OSEK-Linux-v8.0.0",
                "OSEK-Linux-v8.0.0-x86_64.tar.gz",
                "uploaded",
                true,
                false,
            ),
            (
                "OSEK-Linux-v7.0.0-rc.1",
                "OSEK-Linux-v7.0.0-rc.1-x86_64.tar.gz",
                "uploaded",
                false,
                false,
            ),
            (
                "OSEK-Linux-v6.0.0",
                "OSEK-Linux-v6.0.0-x86_64.tar.gz",
                "new",
                false,
                false,
            ),
            (
                "OSEK-Linux-v5.0.0",
                "OSEK-Remastered-Windows.zip",
                "uploaded",
                false,
                false,
            ),
            (
                "OSEK-Linux-v0.2.0",
                "OSEK-Linux-v0.2.0-x86_64.tar.gz",
                "uploaded",
                false,
                false,
            ),
            (
                "OSEK-Linux-v0.10.0",
                "OSEK-Linux-v0.10.0-x86_64.tar.gz",
                "uploaded",
                false,
                false,
            ),
        ] {
            releases.push(GithubRelease {
                tag_name: tag_name.into(),
                draft,
                prerelease,
                assets: vec![Asset {
                    name: name.into(),
                    state: state.into(),
                    size: 100,
                    digest: Some(format!("sha256:{}", "a".repeat(64))),
                }],
            });
        }
        let release = latest(&releases, &Version::new(0, 1, 0)).unwrap();
        assert_eq!(release.version, Version::new(0, 10, 0));
        assert!(release.url.ends_with("/OSEK-Linux-v0.10.0"));
        assert!(latest(&releases, &release.version).is_none());
        releases.push(GithubRelease {
            tag_name: "OSEK-v0.85".into(),
            draft: false,
            prerelease: false,
            assets: vec![
                Asset {
                    name: "OSEK-Windows-v0.85.zip".into(),
                    state: "uploaded".into(),
                    size: 12,
                    digest: Some(format!("sha256:{}", "b".repeat(64))),
                },
                Asset {
                    name: "OSEK-Linux-v0.85.0-x86_64.tar.gz".into(),
                    state: "uploaded".into(),
                    size: 34,
                    digest: Some(format!("sha256:{}", "c".repeat(64))),
                },
            ],
        });
        let release = latest(&releases, &release.version).unwrap();
        assert_eq!(release.version, Version::new(0, 85, 0));
        assert_eq!(release.tag, "OSEK-v0.85");
        assert_eq!(release.size, 34);
        let mut next = releases.pop().unwrap();
        next.tag_name = "OSEK-v1.61".into();
        next.assets[1].name = "OSEK-Linux-v1.61.0-x86_64.tar.gz".into();
        for minor in [6, 51] {
            let update = latest(std::slice::from_ref(&next), &Version::new(1, minor, 0)).unwrap();
            assert_eq!(update.version, Version::new(1, 61, 0));
        }
        assert!(latest(&[next], &Version::new(1, 61, 0)).is_none());
    }
}
