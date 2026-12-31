//! One-click install and connect for the single host on this computer.
//!
//! The host is Docker Compose project `pesto-host` on 127.0.0.1:18080.
//! Install runs the bundled installer. It never deletes volumes.
//! Start fresh is the only path that removes that project and its volumes.

use crate::profiles::{validate, DesktopState, ProfileInput};
use reqwest::Client;
use serde::Serialize;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, State};

const PROJECT: &str = "pesto-host";
const HOST_URL: &str = "http://127.0.0.1:18080";
const CHECKOUT_URL: &str = "http://127.0.0.1:8080";
const PROJECT_LABEL: &str = "label=com.docker.compose.project=pesto-host";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DockerStatus {
    Ready,
    Missing,
    Stopped,
    Denied,
    NoCompose,
}

pub fn docker_message(status: DockerStatus) -> Option<&'static str> {
    match status {
        DockerStatus::Ready => None,
        DockerStatus::Missing => Some("Pesto is not set up on this computer yet."),
        DockerStatus::Stopped => {
            Some("Pesto is installed on this computer, but it is not running.")
        }
        DockerStatus::Denied => {
            Some("Pesto needs permission to finish setup. Try again and allow the prompt.")
        }
        DockerStatus::NoCompose => Some("Pesto could not finish setup. Try again."),
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LocalHostProbe {
    pub state: String,
    pub base_url: Option<String>,
    pub sentence: String,
    pub can_connect: bool,
    pub can_install: bool,
    pub can_reset: bool,
}

pub fn project_ps_args() -> Vec<String> {
    vec![
        "ps".into(),
        "-a".into(),
        "--filter".into(),
        PROJECT_LABEL.into(),
        "--format".into(),
        "{{.Status}}".into(),
    ]
}

pub fn classify_local_host(
    health_18080: bool,
    health_8080: bool,
    container_status: &[String],
    docker: DockerStatus,
) -> LocalHostProbe {
    let installed = container_status.iter().any(|line| !line.trim().is_empty());
    if health_18080 {
        return probe(
            "running",
            Some(HOST_URL),
            "Pesto is running on this computer.",
            true,
            false,
            installed,
        );
    }
    if health_8080 {
        return probe(
            "running",
            Some(CHECKOUT_URL),
            "Pesto is running on this computer.",
            true,
            false,
            installed,
        );
    }
    if installed {
        return probe(
            "stopped",
            Some(HOST_URL),
            "Pesto is installed on this computer, but it is not running.",
            true,
            false,
            true,
        );
    }
    match docker {
        DockerStatus::Missing => probe(
            "docker_missing",
            None,
            docker_message(DockerStatus::Missing).unwrap(),
            false,
            true,
            false,
        ),
        DockerStatus::Stopped | DockerStatus::Denied => probe(
            "docker_stopped",
            None,
            docker_message(docker).unwrap(),
            false,
            true,
            false,
        ),
        DockerStatus::NoCompose => probe(
            "docker_stopped",
            None,
            docker_message(DockerStatus::NoCompose).unwrap(),
            false,
            true,
            false,
        ),
        DockerStatus::Ready => probe(
            "absent",
            None,
            "Pesto is not set up on this computer yet.",
            false,
            true,
            false,
        ),
    }
}

fn probe(
    state: &str,
    base_url: Option<&str>,
    sentence: &str,
    can_connect: bool,
    can_install: bool,
    can_reset: bool,
) -> LocalHostProbe {
    LocalHostProbe {
        state: state.into(),
        base_url: base_url.map(str::to_string),
        sentence: sentence.into(),
        can_connect,
        can_install,
        can_reset,
    }
}

pub fn reset_args(compose_file: &Path) -> Vec<String> {
    vec![
        "compose".into(),
        "-p".into(),
        PROJECT.into(),
        "-f".into(),
        compose_file.display().to_string(),
        "down".into(),
        "-v".into(),
    ]
}

/// Start containers that already exist. No compose file, so Compose defaults
/// cannot move the host to port 8080 or switch its model.
pub fn start_args() -> Vec<String> {
    vec![
        "compose".into(),
        "-p".into(),
        PROJECT.into(),
        "start".into(),
    ]
}

pub fn container_start_args(ids: &[String]) -> Result<Vec<String>, String> {
    if ids.is_empty() || ids.iter().any(|id| !container_id_allowed(id)) {
        return Err("No host is installed on this computer.".into());
    }
    let mut args = vec!["start".into()];
    args.extend(ids.iter().cloned());
    Ok(args)
}

pub fn install_command(script: &Path) -> (String, Vec<String>) {
    if cfg!(windows) {
        (
            "powershell.exe".into(),
            vec![
                "-NoProfile".into(),
                "-ExecutionPolicy".into(),
                "Bypass".into(),
                "-File".into(),
                script.display().to_string(),
            ],
        )
    } else {
        ("/bin/sh".into(), vec![script.display().to_string()])
    }
}

pub fn child_env(assets: &Path, skip_cli: bool) -> Vec<(String, String)> {
    let mut env = Vec::new();
    for key in [
        "HOME",
        "USER",
        "LOGNAME",
        "TMPDIR",
        "TMP",
        "TEMP",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "SystemRoot",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "XDG_RUNTIME_DIR",
    ] {
        if let Ok(value) = std::env::var(key) {
            if !value.contains('\n') && !value.contains('\0') {
                env.push((key.to_string(), value));
            }
        }
    }
    if let Ok(docker_host) = std::env::var("DOCKER_HOST") {
        if let Some(value) = sanitized_docker_host(&docker_host) {
            env.push(("DOCKER_HOST".into(), value));
        }
    }
    if let Ok(context) = std::env::var("DOCKER_CONTEXT") {
        if let Some(value) = sanitized_docker_context(&context) {
            env.push(("DOCKER_CONTEXT".into(), value));
        }
    }
    if let Ok(config) = std::env::var("DOCKER_CONFIG") {
        if let Some(value) = sanitized_docker_config(&config) {
            env.push(("DOCKER_CONFIG".into(), value));
        }
    }
    env.push(("PATH".into(), augmented_path()));
    env.push((
        "PESTO_LOCAL_ASSETS".into(),
        assets.to_string_lossy().into_owned(),
    ));
    env.push(("PESTO_HOST_FROM_APP".into(), "1".into()));
    if let Ok(log) = setup_log_path() {
        env.push(("PESTO_SETUP_LOG".into(), log.to_string_lossy().into_owned()));
    }
    env.push(("PESTO_COMPOSE_PROJECT".into(), PROJECT.into()));
    env.push(("PESTO_PORT".into(), "18080".into()));
    if skip_cli {
        env.push(("PESTO_HOST_SKIP_CLI".into(), "1".into()));
    }
    env
}

pub fn sanitized_docker_host(value: &str) -> Option<String> {
    let allowed = (value.starts_with("unix://")
        || value.starts_with("tcp://")
        || value.starts_with("npipe://"))
        && value.chars().all(|ch| ch.is_ascii_graphic());
    if allowed {
        Some(value.to_string())
    } else {
        None
    }
}

pub fn sanitized_docker_context(value: &str) -> Option<String> {
    if !value.is_empty()
        && value.len() < 128
        && value
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | '.'))
    {
        Some(value.to_string())
    } else {
        None
    }
}

pub fn sanitized_docker_config(value: &str) -> Option<String> {
    if !value.is_empty() && !value.contains('\n') && !value.contains('\0') && !value.contains("lk_")
    {
        Some(value.to_string())
    } else {
        None
    }
}

pub fn docker_candidate_dirs(home: Option<&Path>) -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Some(home) = home {
        dirs.push(home.join(".docker/bin"));
        dirs.push(home.join(".orbstack/bin"));
        dirs.push(home.join(".local/share/pesto/runtime/bin"));
        dirs.push(home.join(".local/bin"));
    }
    for dir in ["/usr/local/bin", "/opt/homebrew/bin", "/usr/bin"] {
        dirs.push(PathBuf::from(dir));
    }
    dirs
}

fn home_for_docker() -> Option<PathBuf> {
    for key in ["HOME", "USERPROFILE"] {
        if let Ok(value) = std::env::var(key) {
            if !value.is_empty() {
                return Some(PathBuf::from(value));
            }
        }
    }
    None
}

fn augmented_path() -> String {
    let base = std::env::var("PATH").unwrap_or_default();
    let prefix: Vec<String> = docker_candidate_dirs(home_for_docker().as_deref())
        .into_iter()
        .filter(|dir| dir.join(docker_file_name()).is_file())
        .map(|dir| dir.display().to_string())
        .collect();
    if prefix.is_empty() {
        base
    } else if cfg!(windows) {
        format!("{};{base}", prefix.join(";"))
    } else {
        format!("{}:{base}", prefix.join(":"))
    }
}

fn docker_file_name() -> &'static str {
    if cfg!(windows) {
        "docker.exe"
    } else {
        "docker"
    }
}

pub fn docker_bin() -> String {
    for dir in docker_candidate_dirs(home_for_docker().as_deref()) {
        let candidate = dir.join(docker_file_name());
        if candidate.is_file() {
            return candidate.display().to_string();
        }
    }
    docker_file_name().into()
}

fn installer_name() -> &'static str {
    if cfg!(windows) {
        "install-host.ps1"
    } else {
        "install-host.sh"
    }
}

fn cli_asset_name() -> Option<&'static str> {
    if cfg!(windows) {
        None
    } else if cfg!(target_os = "macos") {
        Some("pesto-cli-macos-universal")
    } else {
        Some("pesto-cli-linux-x86_64")
    }
}

pub fn confirm_reset(confirmed: bool) -> Result<(), String> {
    if confirmed {
        Ok(())
    } else {
        Err("This deletes the memories on this computer's host. It cannot be undone.".into())
    }
}

pub fn failure_sentence(text: &str) -> String {
    let lower = text.to_lowercase();
    if lower.contains("permission denied") && lower.contains("docker") {
        return docker_message(DockerStatus::Denied).unwrap().into();
    }
    if lower.contains("not installed") && lower.contains("docker") {
        return docker_message(DockerStatus::Missing).unwrap().into();
    }
    if lower.contains("missing compose")
        || (lower.contains("compose") && lower.contains("not available"))
    {
        return docker_message(DockerStatus::NoCompose).unwrap().into();
    }
    if lower.contains("docker")
        && (lower.contains("not running")
            || lower.contains("isn't running")
            || lower.contains("cannot connect"))
    {
        return docker_message(DockerStatus::Stopped).unwrap().into();
    }
    if lower.contains("did not become ready") || lower.contains("did not start") {
        return "The host did not become ready. Try again.".into();
    }
    crate::setup::friendly_error(text)
}

pub fn public_sentence(line: &str) -> Option<String> {
    let trimmed = line.trim();
    let lower = trimmed.to_lowercase();
    if trimmed.is_empty()
        || lower.contains("lk_")
        || lower.contains("api key")
        || lower.contains("docker compose")
        || lower.contains("sudo ")
        || lower.contains("apt ")
        || lower.contains("apt-get")
    {
        return None;
    }
    if lower.contains("under 10 gib") {
        return Some("This computer has under 10 GiB of memory. Using the smaller model.".into());
    }
    if lower.starts_with("starting the host") && lower.contains("several minutes") {
        return Some("Installing the host. The first build can take several minutes.".into());
    }
    if lower == "starting the host." {
        return Some("Starting the host.".into());
    }
    if lower.starts_with("pesto-setup: downloading") || lower.contains("ghcr.io/") {
        return Some("Downloading Pesto".into());
    }
    if lower.starts_with("pulling ") {
        return Some("Downloading the local model. The first download is large.".into());
    }
    if lower.contains("host is ready") {
        return Some("The host is ready.".into());
    }
    if lower.starts_with("skipping the model") {
        return Some("Skipping the model download.".into());
    }
    if lower.starts_with("removing the host") {
        return Some("Removing the host on this computer.".into());
    }
    if lower.starts_with("pesto-uninstall: getting-ready") || lower == "getting things ready" {
        return Some("Getting things ready".into());
    }
    if lower.starts_with("pesto-uninstall: removing") || lower == "removing pesto" {
        return Some("Removing Pesto".into());
    }
    if lower.starts_with("pesto-uninstall: done") || lower.contains("pesto is removed") {
        return Some("Pesto is removed from this computer.".into());
    }
    if let Some(phase) = crate::setup::phase_from_line(trimmed) {
        return Some(crate::setup::step_sentence(phase).into());
    }
    if lower.contains("could not finish setup") || lower.contains("could not start") {
        return Some(crate::setup::friendly_error(trimmed));
    }
    if lower.contains("did not become ready") {
        return Some("The host did not become ready. Try again.".into());
    }
    None
}

#[derive(Clone, Default)]
pub struct HostProgress(Arc<Mutex<Progress>>);

#[derive(Default)]
struct Progress {
    active: bool,
    sentence: String,
    failure: Option<String>,
    started: Option<Instant>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct HostSnapshot {
    pub active: bool,
    pub sentence: String,
    pub elapsed_seconds: u64,
}

impl HostProgress {
    pub fn begin(&self, sentence: impl Into<String>) -> Result<(), String> {
        let mut current = self.0.lock().map_err(|_| "Host install is unavailable")?;
        if current.active {
            return Err("The host install is already running.".into());
        }
        *current = Progress {
            active: true,
            sentence: safe_sentence(&sentence.into()),
            failure: None,
            started: Some(Instant::now()),
        };
        Ok(())
    }

    pub fn observe(&self, line: &str) {
        let Some(sentence) = public_sentence(line) else {
            if line.to_lowercase().contains("lk_") {
                if let Ok(mut current) = self.0.lock() {
                    current.failure = Some("The host did not install. Try again.".into());
                }
            }
            return;
        };
        if let Ok(mut current) = self.0.lock() {
            if sentence.contains("did not")
                || sentence.contains("not installed")
                || sentence.contains("not running")
            {
                current.failure = Some(sentence.clone());
            }
            current.sentence = sentence;
        }
    }

    pub fn fail_with(&self, sentence: &str) {
        if let Ok(mut current) = self.0.lock() {
            let sentence = safe_sentence(sentence);
            current.failure = Some(sentence.clone());
            current.sentence = sentence;
        }
    }

    pub fn finish(&self) -> String {
        match self.0.lock() {
            Ok(mut current) => {
                current.active = false;
                current.sentence.clone()
            }
            Err(_) => String::new(),
        }
    }

    pub fn failure(&self) -> Option<String> {
        self.0
            .lock()
            .ok()
            .and_then(|current| current.failure.clone())
    }

    pub fn snapshot(&self) -> Result<HostSnapshot, String> {
        let current = self.0.lock().map_err(|_| "Host install is unavailable")?;
        Ok(HostSnapshot {
            active: current.active,
            sentence: safe_sentence(&current.sentence),
            elapsed_seconds: current
                .started
                .map(|start| start.elapsed().as_secs())
                .unwrap_or(0),
        })
    }
}

fn safe_sentence(sentence: &str) -> String {
    if public_sentence(sentence).is_none()
        && (sentence.to_lowercase().contains("lk_")
            || sentence.to_lowercase().contains("docker compose")
            || sentence.to_lowercase().contains("api key"))
    {
        return "Installing the host. The first build can take several minutes.".into();
    }
    sentence.trim().to_string()
}

trait Runner {
    fn status(&self, program: &str, args: &[String]) -> Result<bool, String>;
    fn output(&self, program: &str, args: &[String]) -> Result<String, String>;
    fn run(
        &self,
        program: &str,
        args: &[String],
        env: &[(String, String)],
        progress: Option<&HostProgress>,
    ) -> Result<(), String>;
}

struct ProcessRunner;

impl Runner for ProcessRunner {
    fn status(&self, program: &str, args: &[String]) -> Result<bool, String> {
        match Command::new(program)
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
        {
            Ok(status) => Ok(status.success()),
            Err(_) => Err("missing".into()),
        }
    }

    fn output(&self, program: &str, args: &[String]) -> Result<String, String> {
        let output = Command::new(program)
            .args(args)
            .stdin(Stdio::null())
            .output()
            .map_err(|_| "missing".to_string())?;
        if output.status.success() {
            Ok(String::from_utf8_lossy(&output.stdout).into_owned())
        } else {
            let stderr = String::from_utf8_lossy(&output.stderr);
            Err(failure_sentence(&stderr))
        }
    }

    fn run(
        &self,
        program: &str,
        args: &[String],
        env: &[(String, String)],
        progress: Option<&HostProgress>,
    ) -> Result<(), String> {
        let mut command = Command::new(program);
        command
            .args(args)
            .env_clear()
            .envs(env.iter().cloned())
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = command
            .spawn()
            .map_err(|_| failure_sentence(&format!("could not run {program}")))?;
        let stdout = child.stdout.take();
        let stderr = child.stderr.take();
        let progress_out = progress.cloned();
        let out = std::thread::spawn(move || stream(stdout, progress_out));
        let progress_err = progress.cloned();
        let err = std::thread::spawn(move || stream(stderr, progress_err));
        let status = child
            .wait()
            .map_err(|_| "The host did not install. Try again.")?;
        let _ = out.join();
        let _ = err.join();
        if status.success() {
            Ok(())
        } else {
            Err(progress
                .and_then(HostProgress::failure)
                .unwrap_or_else(|| "Pesto could not finish setup. Try again.".into()))
        }
    }
}

fn stream(pipe: Option<impl std::io::Read>, progress: Option<HostProgress>) {
    let Some(pipe) = pipe else {
        return;
    };
    let reader = std::io::BufReader::new(pipe);
    for line in std::io::BufRead::lines(reader) {
        let Ok(line) = line else {
            break;
        };
        if let Some(progress) = &progress {
            progress.observe(&line);
        }
    }
}

fn docker_status(runner: &impl Runner) -> DockerStatus {
    let docker = docker_bin();
    match runner.status(&docker, &["info".into()]) {
        Err(_) => DockerStatus::Missing,
        Ok(false) => DockerStatus::Stopped,
        Ok(true) => match runner.status(&docker, &["compose".into(), "version".into()]) {
            Ok(true) => DockerStatus::Ready,
            _ => DockerStatus::NoCompose,
        },
    }
}

fn safe_token(value: &str) -> bool {
    !value.is_empty()
        && value.len() < 200
        && !value.starts_with('-')
        && value
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '_' | '-' | '.'))
}

pub fn volume_allowed(name: &str) -> bool {
    safe_token(name) && name.starts_with("pesto-host_")
}

fn container_id_allowed(value: &str) -> bool {
    !value.is_empty() && value.len() <= 64 && value.chars().all(|ch| ch.is_ascii_hexdigit())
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

fn compose_file() -> Result<PathBuf, String> {
    Ok(home_dir()?.join(".local/share/pesto/host/src/docker-compose.yml"))
}

fn host_key_file() -> Result<PathBuf, String> {
    Ok(home_dir()?.join(".config/pesto/host-api-key"))
}

fn read_key_file() -> Result<String, String> {
    let path = host_key_file()?;
    let text = std::fs::read_to_string(&path)
        .map_err(|_| "This app does not have a key for this host.")?;
    let key = text.trim();
    if !key.starts_with("lk_") || key.len() > 512 || key.chars().any(char::is_whitespace) {
        return Err("This app does not have a key for this host.".into());
    }
    Ok(key.to_string())
}

pub fn remember_host_key(
    state: &DesktopState,
    base_url: &str,
    key: &str,
) -> Result<String, String> {
    if !key.starts_with("lk_") || key.len() > 512 || key.chars().any(char::is_whitespace) {
        return Err("This app does not have a key for this host.".into());
    }
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    let existing = data
        .profiles
        .iter()
        .find(|profile| profile.base_url == base_url)
        .cloned();
    let profile = if let Some(profile) = existing {
        profile
    } else {
        let profile = validate(ProfileInput {
            id: None,
            name: "This computer".into(),
            base_url: base_url.into(),
            kind: "local".into(),
            ca_cert_path: None,
            allow_unencrypted: false,
        })?;
        let mut profiles = data.profiles.clone();
        profiles.push(profile.clone());
        drop(data);
        state.save(&profiles)?;
        data = state
            .inner
            .lock()
            .map_err(|_| "Profile state unavailable")?;
        data.profiles = profiles;
        profile
    };
    match state.secrets.set(&profile.id, key) {
        Ok(()) => {
            data.session_only.remove(&profile.id);
        }
        Err(_) => {
            data.session_only.insert(profile.id.clone());
        }
    }
    data.session_keys
        .insert(profile.id.clone(), key.to_string());
    Ok(profile.id)
}

fn forget_host_key(state: &DesktopState) -> Result<(), String> {
    if let Ok(path) = host_key_file() {
        if path.is_file() {
            std::fs::remove_file(&path).map_err(|_| "Could not remove the saved host key.")?;
        }
    }
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    let ids: Vec<String> = data
        .profiles
        .iter()
        .filter(|profile| profile.base_url == HOST_URL)
        .map(|profile| profile.id.clone())
        .collect();
    for id in ids {
        let _ = state.secrets.delete(&id);
        data.session_keys.remove(&id);
        data.session_only.remove(&id);
    }
    Ok(())
}

fn import_saved_key(state: &DesktopState, profile_id: &str, replace: bool) -> Result<(), String> {
    {
        let data = state
            .inner
            .lock()
            .map_err(|_| "Profile state unavailable")?;
        if data.profiles.iter().all(|profile| profile.id != profile_id) {
            return Err("Profile not found".into());
        }
        let stored =
            data.session_keys.contains_key(profile_id) || state.secrets.get(profile_id)?.is_some();
        if stored && !replace {
            return Ok(());
        }
    }
    let key = read_key_file()?;
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    match state.secrets.set(profile_id, &key) {
        Ok(()) => {
            data.session_only.remove(profile_id);
        }
        Err(_) => {
            data.session_only.insert(profile_id.to_string());
        }
    }
    data.session_keys.insert(profile_id.to_string(), key);
    Ok(())
}

fn runtime_helper_name() -> &'static str {
    if cfg!(windows) {
        "ensure-runtime.ps1"
    } else {
        "ensure-runtime.sh"
    }
}

fn assets_ready(dir: &Path) -> bool {
    dir.join(installer_name()).is_file()
        && dir.join(runtime_helper_name()).is_file()
        && dir.join("pesto-source.tar.gz").is_file()
        && dir.join("SHA256SUMS").is_file()
}

fn runtime_command(script: &Path) -> (String, Vec<String>) {
    if cfg!(windows) {
        (
            "powershell.exe".into(),
            vec![
                "-NoProfile".into(),
                "-ExecutionPolicy".into(),
                "Bypass".into(),
                "-File".into(),
                script.display().to_string(),
            ],
        )
    } else {
        ("/bin/sh".into(), vec![script.display().to_string()])
    }
}

fn ensure_runtime<R: Runner>(
    runner: &R,
    progress: Option<&HostProgress>,
    assets: Option<&Path>,
) -> Result<(), String> {
    if docker_status(runner) == DockerStatus::Ready {
        return Ok(());
    }
    if let Some(progress) = progress {
        progress.observe("pesto-setup: getting-ready");
    }
    let helper = if let Some(assets) = assets {
        assets.join(runtime_helper_name())
    } else if let Ok(home) = home_dir() {
        home.join(".local/share/pesto/host/src/scripts")
            .join(runtime_helper_name())
    } else {
        return Err("Pesto could not finish setup. Try again.".into());
    };
    if !helper.is_file() {
        return Err("Pesto could not finish setup. Try again.".into());
    }
    let mut env = child_env(assets.unwrap_or(Path::new(".")), true);
    if !cfg!(windows) {
        env.push(("PESTO_RUNTIME_PKEXEC".into(), "1".into()));
    }
    if let Ok(log) = setup_log_path() {
        env.push(("PESTO_SETUP_LOG".into(), log.to_string_lossy().into_owned()));
    }
    let (program, args) = runtime_command(&helper);
    runner.run(&program, &args, &env, progress)
}

fn setup_log_path() -> Result<PathBuf, String> {
    let dir = home_dir()?.join(".local/share/pesto");
    std::fs::create_dir_all(&dir).map_err(|_| "Pesto could not finish setup. Try again.")?;
    Ok(dir.join("setup.log"))
}

pub fn read_setup_log() -> String {
    let setup = setup_log_path()
        .ok()
        .and_then(|path| std::fs::read_to_string(path).ok())
        .unwrap_or_default();
    if !setup.trim().is_empty() {
        return setup;
    }
    std::fs::read_to_string(std::env::temp_dir().join("pesto-uninstall.log")).unwrap_or_default()
}

fn bundled_assets(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .resource_dir()
        .map_err(|_| "This copy of Pesto cannot install a host. Reinstall the app.")?
        .join("host");
    if assets_ready(&dir) {
        Ok(dir)
    } else {
        Err("This copy of Pesto cannot install a host. Reinstall the app.".into())
    }
}

fn require_docker(runner: &impl Runner) -> Result<(), String> {
    match docker_status(runner) {
        DockerStatus::Ready => Ok(()),
        other => Err(docker_message(other).unwrap().into()),
    }
}

fn wipe<R: Runner>(runner: &R) -> Result<(), String> {
    require_docker(runner)?;
    let docker = docker_bin();
    let compose = compose_file()?;
    if compose.is_file() {
        return runner.run(&docker, &reset_args(&compose), &docker_env(), None);
    }
    let listed = runner.output(
        &docker,
        &[
            "ps".into(),
            "-aq".into(),
            "--filter".into(),
            PROJECT_LABEL.into(),
        ],
    )?;
    let ids: Vec<String> = listed
        .lines()
        .map(str::trim)
        .filter(|line| container_id_allowed(line))
        .map(str::to_string)
        .collect();
    if !ids.is_empty() {
        let mut args = vec!["rm".into(), "-f".into()];
        args.extend(ids);
        runner.run(&docker, &args, &docker_env(), None)?;
    }
    let volumes = runner.output(
        &docker,
        &[
            "volume".into(),
            "ls".into(),
            "-q".into(),
            "--filter".into(),
            PROJECT_LABEL.into(),
        ],
    )?;
    let names: Vec<String> = volumes
        .lines()
        .map(str::trim)
        .filter(|line| volume_allowed(line))
        .map(str::to_string)
        .collect();
    if !names.is_empty() {
        let mut args = vec!["volume".into(), "rm".into()];
        args.extend(names);
        runner.run(&docker, &args, &docker_env(), None)?;
    }
    Ok(())
}

fn docker_env() -> Vec<(String, String)> {
    child_env(Path::new("."), true)
        .into_iter()
        .filter(|(key, _)| {
            matches!(
                key.as_str(),
                "PATH"
                    | "HOME"
                    | "USER"
                    | "DOCKER_HOST"
                    | "DOCKER_CONTEXT"
                    | "DOCKER_CONFIG"
                    | "XDG_RUNTIME_DIR"
                    | "USERPROFILE"
            )
        })
        .collect()
}

fn run_installer<R: Runner>(
    runner: &R,
    progress: &HostProgress,
    assets: &Path,
) -> Result<(), String> {
    if !assets_ready(assets) {
        return Err("This copy of Pesto cannot install a host. Reinstall the app.".into());
    }
    ensure_runtime(runner, Some(progress), Some(assets))?;
    let skip = match cli_asset_name() {
        None => true,
        Some(name) => !assets.join(name).is_file(),
    };
    let script = assets.join(installer_name());
    let env = child_env(assets, skip);
    let (program, args) = install_command(&script);
    runner.run(&program, &args, &env, Some(progress))
}

fn start_command_is_safe(args: &[String]) -> bool {
    !args.iter().any(|arg| {
        matches!(
            arg.as_str(),
            "up" | "--build" | "down" | "-v" | "-f" | "--force-recreate"
        ) || arg.contains("docker-compose")
            || arg.contains("PESTO_PORT")
            || arg.contains("PESTO_LLM")
    })
}

fn start_installed<R: Runner>(runner: &R, progress: &HostProgress) -> Result<(), String> {
    ensure_runtime(runner, Some(progress), None)?;
    require_docker(runner)?;
    progress.observe("pesto-setup: starting");
    let docker = docker_bin();
    let args = start_args();
    if !start_command_is_safe(&args) {
        return Err("The host did not start. Try again.".into());
    }
    if runner
        .run(&docker, &args, &docker_env(), Some(progress))
        .is_ok()
    {
        return Ok(());
    }
    let listed = runner.output(
        &docker,
        &[
            "ps".into(),
            "-aq".into(),
            "--filter".into(),
            PROJECT_LABEL.into(),
        ],
    )?;
    let ids: Vec<String> = listed
        .lines()
        .map(str::trim)
        .filter(|line| container_id_allowed(line))
        .map(str::to_string)
        .collect();
    let start = container_start_args(&ids)?;
    if !start_command_is_safe(&start) {
        return Err("The host did not start. Try again.".into());
    }
    runner.run(&docker, &start, &docker_env(), Some(progress))
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct InstallDone {
    pub profile_id: String,
    pub base_url: String,
}

fn finish_install(state: &DesktopState, key: &str) -> Result<InstallDone, String> {
    let profile_id = remember_host_key(state, HOST_URL, key)?;
    Ok(InstallDone {
        profile_id,
        base_url: HOST_URL.into(),
    })
}

async fn health_ok(base: &str) -> bool {
    let Ok(client) = Client::builder()
        .timeout(Duration::from_secs(2))
        .connect_timeout(Duration::from_secs(1))
        .no_proxy()
        .build()
    else {
        return false;
    };
    let Ok(response) = client.get(format!("{base}/health")).send().await else {
        return false;
    };
    if !response.status().is_success() {
        return false;
    }
    response
        .text()
        .await
        .ok()
        .is_some_and(|body| body.contains("\"ok\""))
}

async fn pause_for_health() {
    let _ = tauri::async_runtime::spawn_blocking(|| {
        std::thread::sleep(Duration::from_secs(2));
    })
    .await;
}

async fn wait_until_healthy(progress: HostProgress) -> Result<String, String> {
    for _ in 0..90 {
        if health_ok(HOST_URL).await {
            progress.observe("Pesto host is ready on this computer.");
            return Ok(HOST_URL.into());
        }
        if health_ok(CHECKOUT_URL).await {
            progress.observe("Pesto host is ready on this computer.");
            return Ok(CHECKOUT_URL.into());
        }
        pause_for_health().await;
    }
    Err("The host did not become ready. Try again.".into())
}

#[tauri::command]
pub async fn probe_local_host() -> Result<LocalHostProbe, String> {
    let health_18080 = health_ok(HOST_URL).await;
    let health_8080 = if health_18080 {
        false
    } else {
        health_ok(CHECKOUT_URL).await
    };
    let (docker, lines) = tauri::async_runtime::spawn_blocking(|| {
        let runner = ProcessRunner;
        let docker = docker_status(&runner);
        let lines = if docker == DockerStatus::Ready {
            runner
                .output(&docker_bin(), &project_ps_args())
                .unwrap_or_default()
        } else {
            String::new()
        };
        (docker, lines)
    })
    .await
    .map_err(|_| "Could not check this computer.".to_string())?;
    let statuses: Vec<String> = lines
        .lines()
        .map(|line| line.trim().to_string())
        .filter(|line| !line.is_empty())
        .collect();
    Ok(classify_local_host(
        health_18080,
        health_8080,
        &statuses,
        docker,
    ))
}

#[tauri::command]
pub fn host_install_progress(progress: State<'_, HostProgress>) -> Result<HostSnapshot, String> {
    progress.snapshot()
}

#[tauri::command]
pub fn setup_details() -> String {
    read_setup_log()
}

#[tauri::command]
pub async fn ensure_pesto_running(progress: State<'_, HostProgress>) -> Result<String, String> {
    start_local_host(progress).await
}

fn local_host_profile(state: &DesktopState, profile_id: &str) -> Result<(), String> {
    let data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    let profile = data
        .profiles
        .iter()
        .find(|profile| profile.id == profile_id)
        .ok_or("Profile not found")?;
    if profile.base_url == HOST_URL || profile.base_url == CHECKOUT_URL {
        Ok(())
    } else {
        Err("This key import is only for a host on this computer.".into())
    }
}

#[tauri::command]
pub fn use_installed_host_key(
    state: State<'_, DesktopState>,
    profile_id: String,
    replace: bool,
) -> Result<(), String> {
    local_host_profile(&state, &profile_id)?;
    import_saved_key(&state, &profile_id, replace)
}

#[tauri::command]
pub async fn install_host(
    app: AppHandle,
    state: State<'_, DesktopState>,
    progress: State<'_, HostProgress>,
) -> Result<InstallDone, String> {
    run_install(app, &state, &progress, false).await
}

#[tauri::command]
pub async fn reset_local_host(
    confirmed: bool,
    app: AppHandle,
    state: State<'_, DesktopState>,
    progress: State<'_, HostProgress>,
) -> Result<InstallDone, String> {
    confirm_reset(confirmed)?;
    run_install(app, &state, &progress, true).await
}

async fn run_install(
    app: AppHandle,
    state: &DesktopState,
    progress: &HostProgress,
    reset: bool,
) -> Result<InstallDone, String> {
    let opening = if reset {
        "Removing the host on this computer."
    } else {
        "Getting things ready"
    };
    progress.begin(opening)?;
    let tracked = progress.clone();
    let wiped = tauri::async_runtime::spawn_blocking(move || {
        if reset {
            tracked.observe("Removing the host on this computer.");
            wipe(&ProcessRunner)
        } else {
            Ok(())
        }
    })
    .await;
    if let Err(error) = wiped.unwrap_or_else(|_| Err("The host did not install. Try again.".into()))
    {
        progress.finish();
        return Err(safe_sentence(&error));
    }
    // Drop the previous host key before the installer writes a new one.
    if reset {
        if let Err(error) = forget_host_key(state) {
            progress.finish();
            return Err(error);
        }
    }
    let tracked = progress.clone();
    let installed = tauri::async_runtime::spawn_blocking(move || {
        let assets = bundled_assets(&app)?;
        run_installer(&ProcessRunner, &tracked, &assets)?;
        read_key_file()
    })
    .await;
    let key = match installed {
        Ok(Ok(key)) => key,
        Ok(Err(error)) => {
            progress.finish();
            return Err(safe_sentence(&error));
        }
        Err(_) => {
            progress.finish();
            return Err("The host did not install. Try again.".into());
        }
    };
    let done = finish_install(state, &key);
    progress.finish();
    done
}

#[tauri::command]
pub async fn start_local_host(progress: State<'_, HostProgress>) -> Result<String, String> {
    progress.begin("Starting Pesto")?;
    let tracked = (*progress).clone();
    let started =
        tauri::async_runtime::spawn_blocking(move || start_installed(&ProcessRunner, &tracked))
            .await;
    let started = match started {
        Ok(result) => result,
        Err(_) => Err("The host did not start. Try again.".into()),
    };
    if let Err(error) = started {
        progress.fail_with(&safe_sentence(&error));
        progress.finish();
        return Err(safe_sentence(&error));
    }
    let healthy = wait_until_healthy((*progress).clone()).await;
    progress.finish();
    healthy
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::profiles::SecretStore;
    use std::collections::HashMap;
    use std::sync::Mutex as StdMutex;

    static ENV_LOCK: StdMutex<()> = StdMutex::new(());

    struct EnvRestore {
        key: &'static str,
        previous: Option<String>,
    }

    impl EnvRestore {
        fn set(key: &'static str, value: &Path) -> Self {
            let previous = std::env::var(key).ok();
            std::env::set_var(key, value);
            Self { key, previous }
        }
    }

    impl Drop for EnvRestore {
        fn drop(&mut self) {
            match &self.previous {
                Some(value) => std::env::set_var(self.key, value),
                None => std::env::remove_var(self.key),
            }
        }
    }

    #[derive(Clone, Default)]
    struct MockSecrets(Arc<StdMutex<HashMap<String, String>>>);
    impl SecretStore for MockSecrets {
        fn set(&self, id: &str, value: &str) -> Result<(), String> {
            self.0.lock().unwrap().insert(id.into(), value.into());
            Ok(())
        }
        fn get(&self, id: &str) -> Result<Option<String>, String> {
            Ok(self.0.lock().unwrap().get(id).cloned())
        }
        fn delete(&self, id: &str) -> Result<(), String> {
            self.0.lock().unwrap().remove(id);
            Ok(())
        }
    }

    struct FakeRunner {
        log: StdMutex<Vec<Vec<String>>>,
        info_ok: bool,
        compose_ok: bool,
        ps: String,
        volumes: String,
        fail_run: bool,
        fail_compose: bool,
    }

    impl FakeRunner {
        fn ready() -> Self {
            Self {
                log: StdMutex::new(Vec::new()),
                info_ok: true,
                compose_ok: true,
                ps: String::new(),
                volumes: String::new(),
                fail_run: false,
                fail_compose: false,
            }
        }
    }

    impl Runner for FakeRunner {
        fn status(&self, _program: &str, args: &[String]) -> Result<bool, String> {
            self.log.lock().unwrap().push(args.to_vec());
            if args.first().map(String::as_str) == Some("info") {
                if self.info_ok {
                    Ok(true)
                } else {
                    Ok(false)
                }
            } else if args.first().map(String::as_str) == Some("compose") {
                Ok(self.compose_ok)
            } else {
                Err("missing".into())
            }
        }
        fn output(&self, _program: &str, args: &[String]) -> Result<String, String> {
            self.log.lock().unwrap().push(args.to_vec());
            if args.first().map(String::as_str) == Some("volume") {
                Ok(self.volumes.clone())
            } else {
                Ok(self.ps.clone())
            }
        }
        fn run(
            &self,
            _program: &str,
            args: &[String],
            _env: &[(String, String)],
            progress: Option<&HostProgress>,
        ) -> Result<(), String> {
            self.log.lock().unwrap().push(args.to_vec());
            if let Some(progress) = progress {
                progress.observe("Starting the host. The first build can take several minutes.");
                progress.observe("API key: lk_synthetic_host_test");
                progress.observe("docker compose up --build -d");
            }
            if self.fail_compose && args.first().map(String::as_str) == Some("compose") {
                return Err("compose start failed".into());
            }
            if self.fail_run {
                Err("Pesto could not finish setup. Try again.".into())
            } else {
                Ok(())
            }
        }
    }

    #[test]
    fn a_live_port_without_pesto_host_cannot_be_reset() {
        let found = classify_local_host(true, false, &[], DockerStatus::Ready);
        assert!(found.can_connect);
        assert!(!found.can_install);
        assert!(!found.can_reset);
        assert_eq!(found.base_url.as_deref(), Some(HOST_URL));
    }

    #[test]
    fn running_host_offers_connect_and_not_install() {
        let found = classify_local_host(true, true, &["Up 2 minutes".into()], DockerStatus::Ready);
        assert_eq!(found.state, "running");
        assert_eq!(found.base_url.as_deref(), Some(HOST_URL));
        assert!(found.can_connect);
        assert!(!found.can_install);
        assert!(found.can_reset);
        assert!(found.sentence.contains("running"));
    }

    #[test]
    fn checkout_port_is_one_host_and_is_not_reset() {
        let found = classify_local_host(false, true, &[], DockerStatus::Ready);
        assert_eq!(found.base_url.as_deref(), Some(CHECKOUT_URL));
        assert!(found.can_connect);
        assert!(!found.can_install);
        assert!(!found.can_reset);
    }

    #[test]
    fn stopped_pesto_host_is_not_a_second_install() {
        let found = classify_local_host(
            false,
            false,
            &["Exited (0) 3 hours ago".into()],
            DockerStatus::Ready,
        );
        assert_eq!(found.state, "stopped");
        assert!(found.can_connect);
        assert!(!found.can_install);
        assert!(found.can_reset);
        assert!(found.sentence.contains("not running"));
    }

    #[test]
    fn absent_host_offers_install_only() {
        let found = classify_local_host(false, false, &[], DockerStatus::Ready);
        assert_eq!(found.state, "absent");
        assert!(found.can_install);
        assert!(!found.can_connect);
        assert!(!found.can_reset);
        assert_eq!(found.sentence, "Pesto is not set up on this computer yet.");
    }

    #[test]
    fn docker_messages_are_plain_sentences() {
        for status in [
            DockerStatus::Missing,
            DockerStatus::Stopped,
            DockerStatus::Denied,
            DockerStatus::NoCompose,
        ] {
            let message = docker_message(status).unwrap();
            let lower = message.to_lowercase();
            assert!(!lower.contains("docker"), "{message}");
            assert!(!lower.contains("sudo"));
            assert!(!lower.contains("apt"));
            assert!(!lower.contains("python"));
            assert!(!lower.contains("lk_"));
        }
    }

    #[test]
    fn project_lookup_ignores_other_compose_projects() {
        let args = project_ps_args();
        let joined = args.join(" ");
        assert!(joined.contains("pesto-host"));
        assert!(!joined.contains("pesto-desktop"));
        assert!(!args.iter().any(|arg| arg == "down" || arg == "-v"));
    }

    #[test]
    fn reset_removes_only_pesto_host_volumes() {
        let compose = Path::new("/tmp/pesto-host-compose.yml");
        let args = reset_args(compose);
        assert_eq!(
            args,
            [
                "compose",
                "-p",
                "pesto-host",
                "-f",
                &compose.display().to_string(),
                "down",
                "-v"
            ]
            .into_iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>()
        );
        assert!(!args.iter().any(|arg| arg.contains("pesto-desktop")));
        let start = start_args();
        assert_eq!(
            start,
            vec!["compose", "-p", "pesto-host", "start"]
                .into_iter()
                .map(str::to_string)
                .collect::<Vec<_>>()
        );
        assert!(start_command_is_safe(&start));
        assert!(!start.iter().any(|arg| {
            arg == "up" || arg == "-f" || arg == "--build" || arg == "down" || arg == "-v"
        }));
        assert!(container_start_args(&["abc123".into(), "not-an-id".into()]).is_err());
        assert_eq!(
            container_start_args(&["abc123".into()]).unwrap(),
            vec!["start", "abc123"]
        );
        assert!(volume_allowed("pesto-host_postgres_data"));
        assert!(!volume_allowed("pesto-desktop_postgres_data"));
        assert!(!volume_allowed("-v"));
    }

    #[test]
    fn wipe_without_compose_file_skips_unrelated_volumes() {
        let runner = FakeRunner {
            ps: "abc123\nnot an id\n".into(),
            volumes: "pesto-host_postgres_data\npesto-desktop_postgres_data\n-v\n".into(),
            ..FakeRunner::ready()
        };
        // Hold this for the whole mutation so another test cannot observe HOME.
        let _env = ENV_LOCK.lock().unwrap();
        let root = std::env::temp_dir().join(format!("pesto-wipe-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        let _home = EnvRestore::set("HOME", &root);
        let result = wipe(&runner);
        assert!(result.is_ok(), "{result:?}");
        let log = runner.log.lock().unwrap().clone();
        let rm = log
            .iter()
            .find(|args| args.first().map(String::as_str) == Some("rm"));
        assert_eq!(rm, Some(&vec!["rm".into(), "-f".into(), "abc123".into()]));
        let volume_rm = log
            .iter()
            .find(|args| {
                args.first().map(String::as_str) == Some("volume")
                    && args.get(1).map(String::as_str) == Some("rm")
            })
            .cloned()
            .unwrap();
        assert!(volume_rm.contains(&"pesto-host_postgres_data".to_string()));
        assert!(!volume_rm
            .iter()
            .any(|arg| arg.contains("pesto-desktop") || arg == "-v"));
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn install_command_is_not_a_shell_string() {
        let script = Path::new("/opt/pesto/install-host.sh");
        let (program, args) = install_command(script);
        assert_eq!(program, "/bin/sh");
        assert_eq!(args, vec![script.display().to_string()]);
        assert!(!args.iter().any(|arg| arg == "-c" || arg.contains("down")));
        let env = child_env(Path::new("/opt/pesto/host"), true);
        let project = env
            .iter()
            .find(|(key, _)| key == "PESTO_COMPOSE_PROJECT")
            .map(|(_, value)| value.as_str());
        assert_eq!(project, Some("pesto-host"));
        assert!(env
            .iter()
            .any(|(key, value)| key == "PESTO_HOST_FROM_APP" && value == "1"));
        assert!(env
            .iter()
            .any(|(key, value)| key == "PESTO_LOCAL_ASSETS" && value == "/opt/pesto/host"));
        assert!(env.iter().any(|(key, _)| key == "PESTO_HOST_SKIP_CLI"));
        assert!(!env
            .iter()
            .any(|(key, _)| key == "GITHUB_TOKEN" || key == "GH_TOKEN"));
        assert!(!env
            .iter()
            .any(|(_, value)| value.contains("lk_") || value.contains("down")));
    }

    #[test]
    fn progress_never_keeps_a_key_or_a_command() {
        let progress = HostProgress::default();
        progress.begin("Installing the host.").unwrap();
        progress.observe("API key: lk_synthetic_host_test");
        progress.observe("docker compose up --build -d");
        progress.observe("sudo apt-get install -y docker.io");
        progress.observe("Starting the host. The first build can take several minutes.");
        let snapshot = progress.snapshot().unwrap();
        assert_eq!(
            snapshot.sentence,
            "Installing the host. The first build can take several minutes."
        );
        assert!(!snapshot.sentence.contains("lk_"));
        assert!(!snapshot.sentence.contains("docker compose"));
        let leaked = failure_sentence("API key: lk_synthetic_host_test\ndocker compose down -v");
        assert!(!leaked.contains("lk_"));
        assert!(!leaked.contains("docker compose"));
        assert!(!leaked.contains("down"));
    }

    #[test]
    fn saved_key_is_stored_and_absent_from_the_result() {
        let root = std::env::temp_dir().join(format!("pesto-host-key-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        let secrets = MockSecrets::default();
        let state =
            DesktopState::open(root.join("profiles.json"), Box::new(secrets.clone())).unwrap();
        let key = "lk_synthetic_host_test";
        let done = finish_install(&state, key).unwrap();
        let encoded = serde_json::to_string(&done).unwrap();
        assert!(!encoded.contains("lk_"));
        assert_eq!(done.base_url, HOST_URL);
        assert_eq!(secrets.get(&done.profile_id).unwrap().as_deref(), Some(key));
        let metadata = std::fs::read_to_string(root.join("profiles.json")).unwrap();
        assert!(!metadata.contains("lk_"));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn installer_output_is_reduced_to_a_sentence_before_it_is_stored() {
        let runner = FakeRunner::ready();
        let progress = HostProgress::default();
        progress
            .begin("Installing the host. The first build can take several minutes.")
            .unwrap();
        let root = std::env::temp_dir().join(format!("pesto-assets-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join("install-host.sh"), "#!/bin/sh\n").unwrap();
        std::fs::write(root.join("ensure-runtime.sh"), "#!/bin/sh\n").unwrap();
        std::fs::write(root.join("pesto-source.tar.gz"), b"source").unwrap();
        std::fs::write(root.join("SHA256SUMS"), b"abc  pesto-source.tar.gz\n").unwrap();
        run_installer(&runner, &progress, &root).unwrap();
        let snapshot = progress.snapshot().unwrap();
        assert!(!snapshot.sentence.contains("lk_"));
        assert!(!snapshot.sentence.contains("docker compose"));
        assert!(snapshot.sentence.contains("first build"));
        let log = runner.log.lock().unwrap().clone();
        assert!(log
            .iter()
            .any(|args| args.len() == 1 && args[0].ends_with("install-host.sh")));
        assert!(!log.iter().any(|args| args
            .iter()
            .any(|arg| arg == "-c" || arg == "down" || arg.contains("pesto-desktop"))));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn reset_confirmation_is_required_before_any_volume_delete() {
        let refused = confirm_reset(false).unwrap_err();
        assert!(refused.contains("deletes the memories"));
        assert!(refused.contains("cannot be undone") || refused.contains("Confirm"));
        assert!(confirm_reset(true).is_ok());
        assert!(!reset_args(Path::new("docker-compose.yml"))
            .iter()
            .any(|arg| arg.contains("pesto-desktop")));
    }

    #[test]
    fn start_does_not_recreate_containers_or_pass_a_compose_file() {
        let runner = FakeRunner::ready();
        let progress = HostProgress::default();
        progress.begin("Starting the host.").unwrap();
        start_installed(&runner, &progress).unwrap();
        let log = runner.log.lock().unwrap().clone();
        let start = log
            .iter()
            .find(|args| {
                args.iter().any(|arg| arg == "pesto-host") && args.iter().any(|arg| arg == "start")
            })
            .cloned()
            .unwrap();
        assert_eq!(
            start,
            vec!["compose", "-p", "pesto-host", "start"]
                .into_iter()
                .map(str::to_string)
                .collect::<Vec<_>>()
        );
        assert!(start_command_is_safe(&start));

        let fallback = FakeRunner {
            fail_compose: true,
            ps: "abc123\npesto-desktop\n-v\n".into(),
            ..FakeRunner::ready()
        };
        let progress = HostProgress::default();
        progress.begin("Starting the host.").unwrap();
        start_installed(&fallback, &progress).unwrap();
        let log = fallback.log.lock().unwrap().clone();
        let docker_start = log
            .iter()
            .find(|args| args.first().map(String::as_str) == Some("start"))
            .cloned()
            .unwrap();
        assert_eq!(
            docker_start,
            vec!["start".to_string(), "abc123".to_string()]
        );
        assert!(!log.iter().any(|args| {
            args.iter().any(|arg| {
                arg == "up" || arg == "-f" || arg.contains("pesto-desktop") || arg.contains("-v")
            })
        }));
    }

    #[test]
    fn docker_search_includes_desktop_and_orbstack_bins() {
        let home = Path::new("/Users/person");
        let dirs = docker_candidate_dirs(Some(home));
        assert!(dirs.iter().any(|dir| dir.ends_with(".docker/bin")));
        assert!(dirs.iter().any(|dir| dir.ends_with(".orbstack/bin")));
        assert!(dirs
            .iter()
            .any(|dir| dir.ends_with(".local/share/pesto/runtime/bin")));
        assert!(dirs.iter().any(|dir| dir == Path::new("/usr/local/bin")));
        assert!(sanitized_docker_context("desktop-linux").is_some());
        assert!(sanitized_docker_context("name with space").is_none());
        assert!(sanitized_docker_config("/Users/person/.docker").is_some());
        assert!(sanitized_docker_config("lk_synthetic").is_none());
    }

    #[test]
    fn saved_host_key_import_rejects_a_remote_profile() {
        let root = std::env::temp_dir().join(format!("pesto-local-key-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        let secrets = MockSecrets::default();
        let state =
            DesktopState::open(root.join("profiles.json"), Box::new(secrets.clone())).unwrap();
        let local = validate(ProfileInput {
            id: None,
            name: "This computer".into(),
            base_url: HOST_URL.into(),
            kind: "local".into(),
            ca_cert_path: None,
            allow_unencrypted: false,
        })
        .unwrap();
        let remote = validate(ProfileInput {
            id: None,
            name: "Other".into(),
            base_url: "https://host.example.ts.net".into(),
            kind: "tailnet".into(),
            ca_cert_path: None,
            allow_unencrypted: false,
        })
        .unwrap();
        state.save(&[local.clone(), remote.clone()]).unwrap();
        {
            let mut data = state.inner.lock().unwrap();
            data.profiles = vec![local.clone(), remote.clone()];
        }
        assert!(local_host_profile(&state, &local.id).is_ok());
        assert!(local_host_profile(&state, &remote.id).is_err());
        std::fs::remove_dir_all(root).unwrap();
    }
}
