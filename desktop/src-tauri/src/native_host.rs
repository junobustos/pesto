//! Native Pesto host: Postgres, the Python server, and llama.cpp, with no Docker.

use crate::host::HostProgress;
use reqwest::Client;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;
use tauri::{AppHandle, Manager};

const PYTHON_RELEASE: &str = "20261215";

pub fn data_dir() -> Result<PathBuf, String> {
    if let Ok(override_dir) = std::env::var("PESTO_NATIVE_HOME") {
        if !override_dir.is_empty() {
            return Ok(PathBuf::from(override_dir));
        }
    }
    let home = home_dir()?;
    if cfg!(target_os = "macos") {
        Ok(home.join("Library/Application Support/Pesto"))
    } else {
        let xdg = std::env::var("XDG_DATA_HOME").unwrap_or_default();
        if xdg.is_empty() {
            Ok(home.join(".local/share/pesto"))
        } else {
            Ok(PathBuf::from(xdg).join("pesto"))
        }
    }
}

fn home_dir() -> Result<PathBuf, String> {
    for key in ["HOME", "USERPROFILE"] {
        if let Ok(value) = std::env::var(key) {
            if !value.is_empty() {
                return Ok(PathBuf::from(value));
            }
        }
    }
    Err("Cannot find the home directory.".into())
}

pub fn installed() -> bool {
    data_dir()
        .ok()
        .map(|root| root.join("native/runtime/pgsql/bin/postgres").is_file())
        .unwrap_or(false)
}

fn python_asset() -> Result<(&'static str, &'static str), String> {
    let arch = std::env::consts::ARCH;
    if cfg!(target_os = "macos") && arch == "aarch64" {
        Ok((
            "cpython-3.13.18+20261215-aarch64-apple-darwin-install_only_stripped.tar.gz",
            "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8",
        ))
    } else if cfg!(target_os = "macos") && arch == "x86_64" {
        Ok((
            "cpython-3.13.18+20261215-x86_64-apple-darwin-install_only_stripped.tar.gz",
            "f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0",
        ))
    } else if cfg!(target_os = "linux") && arch == "x86_64" {
        Ok((
            "cpython-3.13.18+20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
            "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
        ))
    } else {
        Err("This computer cannot run the native Pesto host yet.".into())
    }
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let output = Command::new("sha256sum")
        .arg(path)
        .output()
        .or_else(|_| {
            Command::new("shasum")
                .args(["-a", "256"])
                .arg(path)
                .output()
        })
        .map_err(|_| "Cannot check a downloaded file.")?;
    if !output.status.success() {
        return Err("Cannot check a downloaded file.".into());
    }
    let text = String::from_utf8_lossy(&output.stdout);
    let hash = text.split_whitespace().next().ok_or("Checksum failed.")?;
    if hash.len() != 64 {
        return Err("Checksum failed.".into());
    }
    Ok(hash.to_string())
}

async fn download(url: &str, dest: &Path, expected: &str) -> Result<(), String> {
    if dest.is_file() && sha256_file(dest)? == expected {
        return Ok(());
    }
    if let Some(parent) = dest.parent() {
        fs::create_dir_all(parent).map_err(|_| "Cannot prepare the Pesto folder.")?;
    }
    let client = Client::builder()
        .timeout(Duration::from_secs(600))
        .https_only(true)
        .build()
        .map_err(|_| "Cannot download Pesto files.")?;
    let bytes = client
        .get(url)
        .send()
        .await
        .map_err(|_| "Cannot download Pesto files.")?
        .error_for_status()
        .map_err(|_| "Cannot download Pesto files.")?
        .bytes()
        .await
        .map_err(|_| "Cannot download Pesto files.")?;
    let tmp = dest.with_extension("part");
    fs::write(&tmp, &bytes).map_err(|_| "Cannot save a downloaded file.")?;
    if sha256_file(&tmp)? != expected {
        let _ = fs::remove_file(&tmp);
        return Err("A downloaded file failed its checksum.".into());
    }
    fs::rename(&tmp, dest).map_err(|_| "Cannot save a downloaded file.")?;
    Ok(())
}

fn extract_tar_gz(archive: &Path, dest: &Path) -> Result<(), String> {
    fs::create_dir_all(dest).map_err(|_| "Cannot unpack Pesto files.")?;
    let file = File::open(archive).map_err(|_| "Cannot unpack Pesto files.")?;
    let decoder = flate2::read::GzDecoder::new(file);
    let mut tar = tar::Archive::new(decoder);
    tar.unpack(dest)
        .map_err(|_| "Cannot unpack Pesto files.".to_string())
}

fn runtime_python() -> Result<PathBuf, String> {
    Ok(data_dir()?.join("native/runtime/python/bin/python3"))
}

async fn ensure_bootstrap_python(progress: &HostProgress) -> Result<PathBuf, String> {
    let python = runtime_python()?;
    if python.is_file() {
        return Ok(python);
    }
    progress.observe("Downloading the Pesto runtime.");
    let (asset, digest) = python_asset()?;
    let cache = data_dir()?.join("native/cache").join(asset);
    let url = format!(
        "https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{asset}"
    );
    download(&url, &cache, digest).await?;
    let dest = data_dir()?.join("native/runtime/python");
    if dest.exists() {
        fs::remove_dir_all(&dest).map_err(|_| "Cannot unpack the Pesto runtime.")?;
    }
    let unpack = data_dir()?.join("native/runtime/python-unpack");
    if unpack.exists() {
        fs::remove_dir_all(&unpack).ok();
    }
    extract_tar_gz(&cache, &unpack)?;
    let extracted = fs::read_dir(&unpack)
        .map_err(|_| "Cannot unpack the Pesto runtime.")?
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .find(|path| path.is_dir())
        .ok_or("Cannot unpack the Pesto runtime.")?;
    fs::rename(&extracted, &dest).map_err(|_| "Cannot unpack the Pesto runtime.")?;
    let _ = fs::remove_dir_all(&unpack);
    if python.is_file() {
        Ok(python)
    } else {
        Err("Cannot unpack the Pesto runtime.".into())
    }
}

fn helper_script(app: &AppHandle) -> Result<PathBuf, String> {
    let bundled = app
        .path()
        .resource_dir()
        .ok()
        .map(|dir| dir.join("native/native_host.py"));
    if let Some(path) = bundled {
        if path.is_file() {
            return Ok(path);
        }
    }
    let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../scripts/native_host.py");
    if repo.is_file() {
        return Ok(repo);
    }
    Err("This copy of Pesto cannot set up a local host. Reinstall the app.".into())
}

fn source_root(app: &AppHandle) -> Result<PathBuf, String> {
    if let Ok(dir) = app.path().resource_dir() {
        let archive = dir.join("host/pesto-source.tar.gz");
        if archive.is_file() {
            let dest = data_dir()?.join("native/src");
            if !dest.join("alembic.ini").is_file() {
                fs::create_dir_all(&dest).map_err(|_| "Cannot unpack Pesto.")?;
                extract_tar_gz(&archive, &dest)?;
            }
            return Ok(dest);
        }
    }
    let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    if repo.join("alembic.ini").is_file() {
        return Ok(repo);
    }
    Err("This copy of Pesto cannot set up a local host. Reinstall the app.".into())
}

fn run_helper(
    python: &Path,
    script: &Path,
    command: &str,
    source: &Path,
    progress: Option<&HostProgress>,
) -> Result<(), String> {
    let mut child = Command::new(python)
        .arg("-u")
        .arg(script)
        .arg(command)
        .env("PESTO_NATIVE_SOURCE", source)
        .env(
            "PESTO_NATIVE_HOME",
            data_dir().unwrap_or_else(|_| PathBuf::from(".")),
        )
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| "Pesto did not start. Try again.")?;
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let progress_out = progress.cloned();
    let out = std::thread::spawn(move || stream(stdout, progress_out));
    let progress_err = progress.cloned();
    let err = std::thread::spawn(move || stream(stderr, progress_err));
    let status = child
        .wait()
        .map_err(|_| "Pesto did not start. Try again.")?;
    let _ = out.join();
    let _ = err.join();
    if status.success() {
        Ok(())
    } else {
        Err(progress
            .and_then(HostProgress::failure)
            .unwrap_or_else(|| "Pesto did not start. Try again.".into()))
    }
}

fn stream(pipe: Option<impl std::io::Read>, progress: Option<HostProgress>) {
    let Some(pipe) = pipe else {
        return;
    };
    for line in BufReader::new(pipe).lines().map_while(Result::ok) {
        if let Some(progress) = &progress {
            progress.observe(&line);
        }
    }
}

pub async fn prepare_and_start(app: &AppHandle, progress: &HostProgress) -> Result<(), String> {
    progress.observe("Setting up Pesto on this computer.");
    let python = ensure_bootstrap_python(progress).await?;
    let script = helper_script(app)?;
    let source = source_root(app)?;
    let tracked = progress.clone();
    tauri::async_runtime::spawn_blocking(move || {
        run_helper(&python, &script, "start", &source, Some(&tracked))
    })
    .await
    .map_err(|_| "Pesto did not start. Try again.")?
}

pub async fn start_installed(app: &AppHandle, progress: &HostProgress) -> Result<(), String> {
    prepare_and_start(app, progress).await
}

pub fn stop() -> Result<(), String> {
    let python = runtime_python()?;
    let script = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../scripts/native_host.py");
    let source = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    if python.is_file() && script.is_file() {
        run_helper(&python, &script, "stop", &source, None)?;
    }
    Ok(())
}

pub async fn reset(app: &AppHandle, progress: &HostProgress) -> Result<(), String> {
    progress.observe("Removing Pesto from this computer.");
    let python = runtime_python().unwrap_or_else(|_| PathBuf::from("python3"));
    let script = helper_script(app)?;
    let source = source_root(app).unwrap_or_else(|_| PathBuf::from("."));
    let tracked = progress.clone();
    tauri::async_runtime::spawn_blocking(move || {
        if python.is_file() {
            run_helper(&python, &script, "reset", &source, Some(&tracked))
        } else {
            let native = data_dir()?.join("native");
            if native.exists() {
                fs::remove_dir_all(native).map_err(|_| "Could not remove Pesto.")?;
            }
            Ok(())
        }
    })
    .await
    .map_err(|_| "Could not remove Pesto.")?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_asset_is_pinned_for_this_build() {
        let asset = python_asset();
        if cfg!(any(
            all(target_os = "macos", target_arch = "aarch64"),
            all(target_os = "macos", target_arch = "x86_64"),
            all(target_os = "linux", target_arch = "x86_64")
        )) {
            let (name, digest) = asset.unwrap();
            assert!(name.contains("3.13.18"));
            assert_eq!(digest.len(), 64);
        } else {
            assert!(asset.is_err());
        }
    }
}
