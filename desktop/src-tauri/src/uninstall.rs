//! Planning helpers for removing Pesto from this computer.
//!
//! The regular flow never names the container runtime. Tests cover keep vs
//! delete, path layout from v0.1.1 and v0.1.2, and the runtime-ownership check.

use crate::host::HostProgress;
use crate::profiles::DesktopState;
use serde::Serialize;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use tauri::{AppHandle, Manager, State};

pub const PROJECT: &str = "pesto-host";
pub const IMAGE_REPO: &str = "ghcr.io/junobustos/pesto-host";
pub const APP_ID: &str = "app.pesto.desktop";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MemoryChoice {
    Keep,
    Delete,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct UninstallPaths {
    pub home: PathBuf,
    pub share: PathBuf,
    pub host_root: PathBuf,
    pub compose_file: PathBuf,
    pub runtime: PathBuf,
    pub config: PathBuf,
    pub host_key: PathBuf,
    pub app_config: PathBuf,
    pub user_bin: PathBuf,
    pub system_bin: PathBuf,
}

pub fn paths_for(home: &Path, system_bin: &Path, app_config: &Path) -> UninstallPaths {
    let share = home.join(".local/share/pesto");
    UninstallPaths {
        home: home.to_path_buf(),
        host_root: share.join("host"),
        compose_file: share.join("host/src/docker-compose.yml"),
        runtime: share.join("runtime"),
        share,
        config: home.join(".config/pesto"),
        host_key: home.join(".config/pesto/host-api-key"),
        app_config: app_config.to_path_buf(),
        user_bin: home.join(".local/bin"),
        system_bin: system_bin.to_path_buf(),
    }
}

pub fn macos_app_config(home: &Path) -> PathBuf {
    home.join("Library/Application Support").join(APP_ID)
}

pub fn compose_down_args(compose_file: &Path, memories: MemoryChoice) -> Vec<String> {
    let mut args = vec![
        "compose".into(),
        "-p".into(),
        PROJECT.into(),
        "-f".into(),
        compose_file.display().to_string(),
        "down".into(),
    ];
    if memories == MemoryChoice::Delete {
        args.push("-v".into());
    }
    args
}

pub fn volume_allowed(name: &str) -> bool {
    safe_token(name) && name.starts_with("pesto-host_")
}

pub fn image_allowed(name: &str) -> bool {
    let trimmed = name.trim();
    trimmed == IMAGE_REPO
        || trimmed.starts_with(&format!("{IMAGE_REPO}:"))
        || trimmed.starts_with(&format!("{IMAGE_REPO}@"))
}

pub fn pesto_host_script_is_pesto(contents: &str) -> bool {
    contents.contains("installed Pesto host") && contents.contains("pesto-host")
}

pub fn pesto_cli_is_pesto(help_or_version: &str) -> bool {
    let lower = help_or_version.to_lowercase();
    lower.contains("pesto client") || lower.starts_with("pesto ")
}

pub fn runtime_owned(
    marker: Option<&str>,
    pesto_colima: bool,
    colima_on_path_from_pesto_runtime: bool,
) -> bool {
    matches!(marker, Some("pesto") | Some("colima") | Some("owned"))
        || pesto_colima
        || colima_on_path_from_pesto_runtime
}

pub fn should_remove_colima_vm(owned: bool, memories: MemoryChoice) -> bool {
    owned && memories == MemoryChoice::Delete
}

pub fn user_sentence(phase: &str) -> &'static str {
    match phase {
        "confirm" => "Uninstall Pesto from this computer?",
        "keep" => "Keep my memories",
        "delete" => "Delete my memories too",
        "delete-warn" => "Deleting memories is permanent. This cannot be undone.",
        "progress" => "Getting things ready",
        "removing" => "Removing Pesto",
        "done" => "Pesto is removed from this computer.",
        "windows-runtime" => {
            "If you do not use the helper Pesto set up for anything else, you can remove it from Settings."
        }
        "linux-last" => "Move the Pesto app to the trash, or remove the Pesto package.",
        "windows-last" => "Remove Pesto from Apps in Settings.",
        _ => "Pesto could not finish uninstalling. Try again.",
    }
}

pub fn user_text_is_plain(text: &str) -> bool {
    let lower = text.to_lowercase();
    !lower.contains("docker")
        && !lower.contains("wsl")
        && !lower.contains("sudo")
        && !lower.contains("compose")
        && !lower.contains("lk_")
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UninstallDone {
    pub sentence: String,
    pub last_step: Option<String>,
}

#[tauri::command]
pub fn uninstall_copy() -> serde_json::Value {
    serde_json::json!({
        "confirm": user_sentence("confirm"),
        "keep": user_sentence("keep"),
        "delete": user_sentence("delete"),
        "deleteWarn": user_sentence("delete-warn"),
        "progress": user_sentence("progress"),
        "removing": user_sentence("removing"),
        "done": user_sentence("done"),
    })
}

pub fn confirm_uninstall(confirmed: bool) -> Result<(), String> {
    if confirmed {
        Ok(())
    } else {
        Err("Uninstall Pesto from this computer?".into())
    }
}

fn helper_name() -> &'static str {
    if cfg!(windows) {
        "uninstall-host.ps1"
    } else {
        "uninstall-host.sh"
    }
}

fn helper_command(script: &Path, delete_memories: bool) -> (String, Vec<String>) {
    if cfg!(windows) {
        let mut args = vec![
            "-NoProfile".into(),
            "-ExecutionPolicy".into(),
            "Bypass".into(),
            "-File".into(),
            script.display().to_string(),
            "-FromApp".into(),
        ];
        if delete_memories {
            args.push("-DeleteMemories".into());
        }
        ("powershell.exe".into(), args)
    } else {
        let mut args = vec![script.display().to_string(), "--from-app".into()];
        if delete_memories {
            args.push("--delete-memories".into());
        }
        ("/bin/sh".into(), args)
    }
}

fn find_helper(app: &AppHandle) -> Result<PathBuf, String> {
    if let Ok(dir) = app.path().resource_dir() {
        let bundled = dir.join("host").join(helper_name());
        if bundled.is_file() {
            return Ok(bundled);
        }
    }
    if let Ok(home) = home_dir() {
        let installed = home
            .join(".local/share/pesto/host/src/scripts")
            .join(helper_name());
        if installed.is_file() {
            return Ok(installed);
        }
    }
    Err("Pesto could not finish uninstalling. Try again.".into())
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

fn run_helper(script: &Path, delete_memories: bool, progress: &HostProgress) -> Result<(), String> {
    let (program, args) = helper_command(script, delete_memories);
    let mut command = Command::new(program);
    command
        .args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Ok(log) = setup_log_path() {
        command.env("PESTO_SETUP_LOG", log);
    }
    command.env("PESTO_UNINSTALL_ASSUME_YES", "1");
    let output = command
        .output()
        .map_err(|_| "Pesto could not finish uninstalling. Try again.".to_string())?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let stderr = String::from_utf8_lossy(&output.stderr);
    for line in stdout.lines().chain(stderr.lines()) {
        append_setup_log(line);
        progress.observe(line);
    }
    if output.status.success() {
        Ok(())
    } else {
        Err("Pesto could not finish uninstalling. Try again.".into())
    }
}

fn setup_log_path() -> Result<PathBuf, String> {
    Ok(std::env::temp_dir().join("pesto-uninstall.log"))
}

fn append_setup_log(line: &str) {
    if let Ok(path) = setup_log_path() {
        let _ = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .and_then(|mut file| {
                use std::io::Write;
                writeln!(file, "{line}")
            });
    }
}

fn forget_secrets(state: &DesktopState) {
    if let Ok(data) = state.inner.lock() {
        for profile in &data.profiles {
            let _ = state.secrets.delete(&profile.id);
        }
    }
    let _ = keyring::Entry::new("pesto-cli", "default").and_then(|entry| entry.delete_credential());
}

fn remove_app_config(app: &AppHandle) {
    if let Ok(dir) = app.path().app_config_dir() {
        let _ = std::fs::remove_dir_all(dir);
    }
}

fn last_step() -> Option<String> {
    if cfg!(windows) {
        Some(format!(
            "{} {}",
            user_sentence("windows-runtime"),
            user_sentence("windows-last")
        ))
    } else if cfg!(target_os = "linux") {
        Some(user_sentence("linux-last").into())
    } else {
        None
    }
}

fn trash_running_app() {
    if !cfg!(target_os = "macos") {
        return;
    }
    let Ok(exe) = std::env::current_exe() else {
        return;
    };
    let Some(app) = exe
        .parent()
        .and_then(Path::parent)
        .and_then(Path::parent)
        .map(Path::to_path_buf)
    else {
        return;
    };
    if app.extension().and_then(|ext| ext.to_str()) != Some("app") {
        return;
    }
    if let Ok(home) = home_dir() {
        let trash = home.join(".Trash");
        let _ = std::fs::create_dir_all(&trash);
        let dest = trash.join("Pesto.app");
        let _ = std::fs::rename(&app, dest);
    }
}

#[tauri::command]
pub async fn uninstall_pesto(
    confirmed: bool,
    delete_memories: bool,
    app: AppHandle,
    state: State<'_, DesktopState>,
    progress: State<'_, HostProgress>,
) -> Result<UninstallDone, String> {
    confirm_uninstall(confirmed)?;
    progress.begin("Getting things ready")?;
    let helper = find_helper(&app)?;
    let tracked = (*progress).clone();
    let ran = tauri::async_runtime::spawn_blocking(move || {
        run_helper(&helper, delete_memories, &tracked)
    })
    .await
    .unwrap_or_else(|_| Err("Pesto could not finish uninstalling. Try again.".into()));
    if let Err(error) = ran {
        progress.finish();
        return Err(error);
    }
    forget_secrets(&state);
    remove_app_config(&app);
    progress.observe("pesto-uninstall: done");
    let done = UninstallDone {
        sentence: user_sentence("done").into(),
        last_step: last_step(),
    };
    trash_running_app();
    progress.finish();
    if cfg!(target_os = "macos") {
        app.exit(0);
    }
    Ok(done)
}

fn safe_token(value: &str) -> bool {
    !value.is_empty()
        && value.len() < 200
        && !value.starts_with('-')
        && value
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '_' | '-' | '.' | '/' | ':'))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn v011_and_v012_paths_are_under_the_home_folder() {
        let home = Path::new("/Users/example");
        let paths = paths_for(home, Path::new("/usr/local/bin"), &macos_app_config(home));
        assert_eq!(
            paths.compose_file,
            PathBuf::from("/Users/example/.local/share/pesto/host/src/docker-compose.yml")
        );
        assert_eq!(paths.config, PathBuf::from("/Users/example/.config/pesto"));
        assert_eq!(
            paths.host_key,
            PathBuf::from("/Users/example/.config/pesto/host-api-key")
        );
        assert_eq!(
            paths.app_config,
            PathBuf::from("/Users/example/Library/Application Support/app.pesto.desktop")
        );
        assert_eq!(
            paths.runtime,
            PathBuf::from("/Users/example/.local/share/pesto/runtime")
        );
        assert_eq!(PROJECT, "pesto-host");
    }

    #[test]
    fn keep_memories_does_not_pass_volume_flag() {
        let compose = Path::new("/Users/example/.local/share/pesto/host/src/docker-compose.yml");
        let keep = compose_down_args(compose, MemoryChoice::Keep);
        assert_eq!(
            keep,
            vec![
                "compose",
                "-p",
                "pesto-host",
                "-f",
                compose.to_str().unwrap(),
                "down"
            ]
        );
        assert!(!keep.iter().any(|arg| arg == "-v"));
        let delete = compose_down_args(compose, MemoryChoice::Delete);
        assert!(delete.iter().any(|arg| arg == "-v"));
        assert!(delete.iter().any(|arg| arg == "pesto-host"));
        assert!(!delete.iter().any(|arg| arg.contains("pesto-desktop")));
    }

    #[test]
    fn only_pesto_host_volumes_and_images_are_allowed() {
        assert!(volume_allowed("pesto-host_postgres_data"));
        assert!(volume_allowed("pesto-host_secrets"));
        assert!(!volume_allowed("pesto-desktop_postgres_data"));
        assert!(!volume_allowed("other_data"));
        assert!(!volume_allowed("pesto_postgres_data"));
        assert!(image_allowed("ghcr.io/junobustos/pesto-host:v0.1.2"));
        assert!(image_allowed("ghcr.io/junobustos/pesto-host:latest"));
        assert!(!image_allowed("alpine:latest"));
        assert!(!image_allowed("pgvector/pgvector:pg17"));
        assert!(!image_allowed("ollama/ollama:0.34.0"));
    }

    #[test]
    fn cli_removal_requires_pesto_markers() {
        assert!(pesto_host_script_is_pesto(
            "#!/bin/sh\n# Short commands for an installed Pesto host (project pesto-host).\n"
        ));
        assert!(!pesto_host_script_is_pesto("#!/bin/sh\necho hello\n"));
        assert!(pesto_cli_is_pesto(
            "Pesto client. This computer does not run the server."
        ));
        assert!(pesto_cli_is_pesto("pesto 0.1.2"));
        assert!(!pesto_cli_is_pesto("not-pesto-cli"));
    }

    #[test]
    fn runtime_ownership_detects_pesto_colima_and_keeps_user_colima() {
        assert!(runtime_owned(Some("pesto"), false, false));
        assert!(runtime_owned(None, true, false));
        assert!(runtime_owned(None, false, true));
        assert!(!runtime_owned(None, false, false));
        assert!(!runtime_owned(Some("user"), false, false));
        assert!(should_remove_colima_vm(true, MemoryChoice::Delete));
        assert!(!should_remove_colima_vm(true, MemoryChoice::Keep));
        assert!(!should_remove_colima_vm(false, MemoryChoice::Delete));
    }

    #[test]
    fn user_facing_uninstall_copy_never_names_the_runtime() {
        for phase in [
            "confirm",
            "keep",
            "delete",
            "delete-warn",
            "progress",
            "removing",
            "done",
            "windows-runtime",
            "linux-last",
            "windows-last",
        ] {
            let sentence = user_sentence(phase);
            assert!(user_text_is_plain(sentence), "{sentence}");
        }
        assert_eq!(user_sentence("keep"), "Keep my memories");
        assert_eq!(user_sentence("delete"), "Delete my memories too");
        assert_eq!(user_sentence("progress"), "Getting things ready");
    }
}
