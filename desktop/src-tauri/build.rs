use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::SystemTime;

const ARCHIVE_PATHS: &[&str] = &[
    "Dockerfile",
    ".dockerignore",
    "docker-compose.yml",
    "pyproject.toml",
    "pdm.lock",
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "alembic.ini",
    "src",
    "pesto_server",
    "migrations",
    "scripts",
    "third_party",
];

fn main() {
    let manifest = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap());
    let repo = manifest.join("../..");
    watch_inputs(&repo);
    if let Err(error) = stage_host_bundle(&repo, &manifest.join("host-bundle")) {
        panic!("host bundle was not staged: {error}");
    }
    tauri_build::build();
}

fn watch_inputs(repo: &Path) {
    println!("cargo:rerun-if-changed=build.rs");
    for rel in ARCHIVE_PATHS {
        println!("cargo:rerun-if-changed={}", repo.join(rel).display());
    }
    for rel in [
        "scripts/install-host.sh",
        "scripts/install-host.ps1",
        "scripts/ensure-runtime.sh",
        "scripts/ensure-runtime.ps1",
        "scripts/uninstall-host.sh",
        "scripts/uninstall-host.ps1",
    ] {
        println!("cargo:rerun-if-changed={}", repo.join(rel).display());
    }
    let git = repo.join(".git");
    if git.is_file() {
        println!("cargo:rerun-if-changed={}", git.display());
    }
    println!("cargo:rerun-if-changed={}", git.join("HEAD").display());
    println!(
        "cargo:rerun-if-changed={}",
        git.join("refs/heads").display()
    );
    for candidate in cli_candidates(repo) {
        println!("cargo:rerun-if-changed={}", candidate.display());
    }
}

fn stage_host_bundle(repo: &Path, out: &Path) -> Result<(), String> {
    std::fs::create_dir_all(out).map_err(|error| error.to_string())?;
    let archive = out.join("pesto-source.tar.gz");
    let status = Command::new("git")
        .current_dir(repo)
        .args(["archive", "--format=tar.gz", "--output"])
        .arg(&archive)
        .arg("HEAD")
        .args(ARCHIVE_PATHS)
        .status()
        .map_err(|error| error.to_string())?;
    if !status.success() {
        return Err("git archive failed".into());
    }
    for name in [
        "install-host.sh",
        "install-host.ps1",
        "ensure-runtime.sh",
        "ensure-runtime.ps1",
        "uninstall-host.sh",
        "uninstall-host.ps1",
    ] {
        std::fs::copy(repo.join("scripts").join(name), out.join(name))
            .map_err(|error| error.to_string())?;
    }
    for name in ["pesto-cli-linux-x86_64", "pesto-cli-macos-universal"] {
        let _ = std::fs::remove_file(out.join(name));
    }
    if let Some(cli) = cli_binary(repo) {
        if cli_matches_tree(repo, &cli) {
            let asset = if cfg!(target_os = "macos") {
                "pesto-cli-macos-universal"
            } else {
                "pesto-cli-linux-x86_64"
            };
            std::fs::copy(&cli, out.join(asset)).map_err(|error| error.to_string())?;
        }
    }
    let mut sums = String::new();
    for name in [
        "pesto-source.tar.gz",
        "pesto-cli-linux-x86_64",
        "pesto-cli-macos-universal",
    ] {
        let path = out.join(name);
        if path.is_file() {
            let hash = sha256(&path)?;
            sums.push_str(&format!("{hash}  {name}\n"));
        }
    }
    std::fs::write(out.join("SHA256SUMS"), sums).map_err(|error| error.to_string())?;
    Ok(())
}

fn cli_candidates(repo: &Path) -> Vec<PathBuf> {
    vec![
        repo.join("dist-macos/pesto-cli-macos-universal"),
        repo.join("cli/target/release/pesto"),
        repo.join("cli/target/aarch64-apple-darwin/release/pesto"),
        repo.join("cli/target/x86_64-apple-darwin/release/pesto"),
    ]
}

fn cli_binary(repo: &Path) -> Option<PathBuf> {
    cli_candidates(repo).into_iter().find(|path| path.is_file())
}

fn cli_matches_tree(repo: &Path, cli: &Path) -> bool {
    let Ok(modified) = cli.metadata().and_then(|meta| meta.modified()) else {
        return false;
    };
    !ARCHIVE_PATHS
        .iter()
        .any(|rel| path_newer_than(&repo.join(rel), modified))
}

fn path_newer_than(path: &Path, than: SystemTime) -> bool {
    let Ok(meta) = path.metadata() else {
        return false;
    };
    if meta.modified().ok().is_some_and(|time| time > than) {
        return true;
    }
    if !meta.is_dir() {
        return false;
    }
    let Ok(entries) = std::fs::read_dir(path) else {
        return false;
    };
    entries
        .flatten()
        .any(|entry| path_newer_than(&entry.path(), than))
}

fn sha256(path: &Path) -> Result<String, String> {
    let output = Command::new("sha256sum")
        .arg(path)
        .output()
        .or_else(|_| {
            Command::new("shasum")
                .args(["-a", "256"])
                .arg(path)
                .output()
        })
        .map_err(|error| error.to_string())?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).trim().to_string());
    }
    let text = String::from_utf8_lossy(&output.stdout);
    let hash = text.split_whitespace().next().ok_or("checksum failed")?;
    if hash.len() != 64 {
        return Err("checksum failed".into());
    }
    Ok(hash.to_string())
}
