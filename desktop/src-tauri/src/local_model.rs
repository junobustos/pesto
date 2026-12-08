//! Narrow, local-only bridge to the bundled llama.cpp helper.
use crate::profiles::{DesktopState, Profile};
use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::Instant;
use tauri::{Manager, State};
use url::{Host, Url};

#[derive(Deserialize)]
pub struct ModelRequest {
    action: String,
    method: Option<String>,
    path: Option<String>,
    url: Option<String>,
    sha256: Option<String>,
    alias: Option<String>,
    port: Option<u16>,
    ctx: Option<u32>,
    threads: Option<u32>,
    docker: Option<bool>,
}

fn local(profile: &Profile) -> bool {
    profile.kind == "local"
        && Url::parse(&profile.base_url).is_ok_and(|url| match url.host() {
            Some(Host::Domain(host)) => host == "localhost",
            Some(Host::Ipv4(ip)) => ip.is_loopback(),
            Some(Host::Ipv6(ip)) => ip.is_loopback(),
            _ => false,
        })
}

fn arguments(request: ModelRequest) -> Result<Vec<String>, String> {
    let mut args = vec![request.action.clone()];
    match request.action.as_str() {
        "install" => {
            let method = request.method.as_deref().unwrap_or("auto");
            if !["auto", "release", "apt", "brew", "source"].contains(&method) {
                return Err("Invalid installation method".into());
            }
            args.extend(["--method".into(), method.into()]);
        }
        "fetch-model" => {
            let url = request.url.ok_or("Enter an HTTPS model URL")?;
            let parsed = Url::parse(&url).map_err(|_| "Invalid model URL")?;
            if parsed.scheme() != "https"
                || url.chars().any(char::is_control)
                || !parsed.username().is_empty()
                || parsed.password().is_some()
            {
                return Err("Model URL must be HTTPS without embedded credentials".into());
            }
            args.extend(["--url".into(), url]);
            if let Some(sha) = request.sha256.filter(|s| !s.is_empty()) {
                if sha.len() != 64 || !sha.bytes().all(|b| b.is_ascii_hexdigit()) {
                    return Err("Invalid SHA-256".into());
                }
                args.extend(["--sha256".into(), sha]);
            }
        }
        "use-model" | "serve" => {
            let path = request
                .path
                .filter(|s| !s.is_empty())
                .ok_or("Choose a model file")?;
            args.extend([
                if request.action == "serve" {
                    "--model"
                } else {
                    "--path"
                }
                .into(),
                path,
            ]);
            if request.action == "serve" {
                if let Some(alias) = request.alias.filter(|s| !s.is_empty()) {
                    args.extend(["--alias".into(), alias]);
                }
                for (name, value) in [
                    ("--port", request.port.map(u32::from)),
                    ("--ctx", request.ctx),
                    ("--threads", request.threads),
                ] {
                    if let Some(value) = value {
                        args.extend([name.into(), value.to_string()]);
                    }
                }
            }
        }
        "env" => {
            if request.docker.unwrap_or(false) {
                args.push("--docker".into());
            }
        }
        "status" | "stop" => (),
        _ => return Err("Unsupported model action".into()),
    }
    Ok(args)
}

const OUTPUT_LIMIT: usize = 256 * 1024;
const LINE_LIMIT: usize = 8192;

#[derive(Clone, Default)]
pub struct ModelProgress(Arc<Mutex<Progress>>);

#[derive(Default)]
struct Progress {
    active: bool,
    method: String,
    started: Option<Instant>,
    output: String,
}

#[derive(Serialize)]
pub struct ProgressSnapshot {
    active: bool,
    method: String,
    elapsed_seconds: u64,
    output: String,
}

impl ModelProgress {
    fn begin(&self, method: String) -> Result<(), String> {
        let mut current = self.0.lock().map_err(|_| "Model progress unavailable")?;
        if current.active {
            return Err("Another model operation is running".into());
        }
        *current = Progress {
            active: true,
            method,
            started: Some(Instant::now()),
            output: String::new(),
        };
        Ok(())
    }
    fn append(&self, line: &str) {
        if let Ok(mut current) = self.0.lock() {
            let remaining = OUTPUT_LIMIT.saturating_sub(current.output.len());
            if remaining == 0 {
                return;
            }
            let end = line.floor_char_boundary(remaining.min(line.len()));
            current.output.push_str(&line[..end]);
        }
    }
    fn finish(&self) -> String {
        match self.0.lock() {
            Ok(mut current) => {
                current.active = false;
                current.output.clone()
            }
            Err(_) => String::new(),
        }
    }
    fn snapshot(&self) -> Result<ProgressSnapshot, String> {
        let current = self.0.lock().map_err(|_| "Model progress unavailable")?;
        Ok(ProgressSnapshot {
            active: current.active,
            method: current.method.clone(),
            elapsed_seconds: current
                .started
                .map(|start| start.elapsed().as_secs())
                .unwrap_or(0),
            output: current.output.clone(),
        })
    }
}

fn find_python_with<F>(candidates: &[PathBuf], mut probe: F) -> Result<PathBuf, String>
where
    F: FnMut(&Path) -> bool,
{
    candidates
        .iter()
        .find(|path| probe(path))
        .cloned()
        .ok_or_else(|| "Python 3.10 or newer is required".into())
}

fn python_version_supported(version: &str) -> bool {
    let mut parts = version.trim().split('.');
    match (
        parts.next().and_then(|p| p.parse::<u32>().ok()),
        parts.next().and_then(|p| p.parse::<u32>().ok()),
    ) {
        (Some(major), Some(minor)) => (major, minor) >= (3, 10),
        _ => false,
    }
}

fn find_python() -> Result<PathBuf, String> {
    let candidates = [
        PathBuf::from("/opt/homebrew/bin/python3"),
        PathBuf::from("/usr/local/bin/python3"),
        PathBuf::from("python3"),
    ];
    find_python_with(&candidates, |path| {
        #[cfg(target_os = "macos")]
        {
            // The system shim can open an installation prompt when the
            // Command Line Tools are absent; avoid invoking it in that case.
            let resolved = if path == Path::new("python3") {
                std::env::var_os("PATH").and_then(|value| {
                    std::env::split_paths(&value)
                        .map(|dir| dir.join("python3"))
                        .find(|candidate| candidate.is_file())
                })
            } else {
                Some(path.to_path_buf())
            };
            if resolved.as_deref() == Some(Path::new("/usr/bin/python3"))
                && !Command::new("/usr/bin/xcode-select")
                    .arg("-p")
                    .output()
                    .is_ok_and(|output| output.status.success())
            {
                return false;
            }
        }
        Command::new(path)
            .args(["-c", "import sys; print('%d.%d' % sys.version_info[:2])"])
            .output()
            .ok()
            .filter(|out| out.status.success())
            .is_some_and(|out| python_version_supported(&String::from_utf8_lossy(&out.stdout)))
    })
}

// Suppress URLs, including signed query strings, before sending helper output
// to the WebView. Long lines are dropped rather than split across redaction.
fn safe_line(line: &str) -> String {
    line.split_inclusive(char::is_whitespace)
        .map(|part| {
            let token = part.trim_end_matches(char::is_whitespace);
            if token.contains("://") {
                format!("[URL]{}", &part[token.len()..])
            } else {
                part.to_owned()
            }
        })
        .collect()
}

fn stream_output<R: Read>(stream: R, progress: ModelProgress, redact: bool) {
    let mut reader = BufReader::new(stream);
    loop {
        let mut line = Vec::new();
        let size = match (&mut reader)
            .take((LINE_LIMIT + 1) as u64)
            .read_until(b'\n', &mut line)
        {
            Ok(size) => size,
            Err(_) => break,
        };
        if size == 0 {
            break;
        }
        if size > LINE_LIMIT && !line.ends_with(b"\n") {
            loop {
                let buffer = match reader.fill_buf() {
                    Ok(buffer) => buffer,
                    Err(_) => return,
                };
                if buffer.is_empty() {
                    break;
                }
                let end = buffer.iter().position(|b| *b == b'\n');
                let consumed = end.map_or(buffer.len(), |index| index + 1);
                reader.consume(consumed);
                if end.is_some() {
                    break;
                }
            }
            progress.append("[Long output line omitted]\n");
        } else {
            let text = String::from_utf8_lossy(&line);
            if redact {
                progress.append(&safe_line(&text));
            } else {
                progress.append(&text);
            }
        }
    }
}

fn execute_with(
    script: &Path,
    args: &[String],
    python: &Path,
    progress: Option<ModelProgress>,
) -> Result<String, String> {
    let mut command = Command::new(python);
    command.arg("-u").arg(script).args(args);
    let redact = progress.is_some();
    let progress = progress.unwrap_or_default();
    let mut child = command
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| "Cannot run Python 3")?;
    let stdout = child.stdout.take().ok_or("Cannot read model output")?;
    let stderr = child.stderr.take().ok_or("Cannot read model output")?;
    let out_progress = progress.clone();
    let out = std::thread::spawn(move || stream_output(stdout, out_progress, redact));
    let err_progress = progress.clone();
    let err = std::thread::spawn(move || stream_output(stderr, err_progress, redact));
    let status = child.wait().map_err(|_| "Model helper failed")?;
    let _ = out.join();
    let _ = err.join();
    let result = progress.finish();
    if status.success() {
        Ok(result)
    } else {
        Err(if result.is_empty() {
            "Model helper failed".into()
        } else {
            result
        })
    }
}

#[cfg(test)]
fn execute(script: &Path, args: &[String]) -> Result<String, String> {
    execute_with(script, args, &find_python()?, None)
}

fn require_local(state: &DesktopState) -> Result<(), String> {
    let data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    let id = data
        .active
        .as_ref()
        .ok_or("Connect to a local server first")?;
    let profile = data
        .profiles
        .iter()
        .find(|p| &p.id == id)
        .ok_or("Profile not found")?;
    if !local(profile) {
        return Err("Local model management requires a local profile".into());
    }
    Ok(())
}

#[tauri::command]
pub fn local_model_progress(
    state: State<'_, DesktopState>,
    progress: State<'_, ModelProgress>,
) -> Result<ProgressSnapshot, String> {
    require_local(&state)?;
    progress.snapshot()
}

#[tauri::command]
pub async fn local_model_command(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    progress: State<'_, ModelProgress>,
    request: ModelRequest,
) -> Result<String, String> {
    require_local(&state)?;
    let label = if request.action == "install" {
        format!("install ({})", request.method.as_deref().unwrap_or("auto"))
    } else {
        request.action.clone()
    };
    let tracked = !matches!(request.action.as_str(), "status" | "env");
    let args = arguments(request)?;
    let script = app
        .path()
        .resource_dir()
        .map_err(|_| "Cannot find bundled model helper")?
        .join("llama/llama_cpp.py");
    let python = tauri::async_runtime::spawn_blocking(find_python)
        .await
        .map_err(|_| "Python lookup failed")??;
    let progress = if tracked {
        progress.begin(label)?;
        Some(progress.inner().clone())
    } else {
        None
    };
    let cleanup = progress.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        execute_with(&script, &args, &python, progress)
    })
    .await
    .map_err(|_| "Model helper task failed");
    if let Some(progress) = cleanup {
        progress.finish();
    }
    result?
}

#[cfg(test)]
mod tests {
    use super::*;
    fn profile(url: &str, kind: &str) -> Profile {
        Profile {
            id: "id".into(),
            name: "test".into(),
            base_url: url.into(),
            kind: kind.into(),
            ca_cert_path: None,
            allow_unencrypted: false,
        }
    }
    #[test]
    fn local_only_even_if_remote_profile_claims_local() {
        assert!(local(&profile("http://127.0.0.1:8080", "local")));
        assert!(!local(&profile("https://server.ts.net", "local")));
        assert!(!local(&profile("http://localhost:8080", "tailnet")));
    }
    #[test]
    fn executes_mock_helper_with_literal_arguments() {
        let root = std::env::temp_dir().join(format!("pesto-model-test-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        let script = root.join("mock.py");
        std::fs::write(
            &script,
            "import json, sys\nprint(json.dumps(sys.argv[1:]))\n",
        )
        .unwrap();
        let output = execute(&script, &["serve".into(), "literal;not-a-shell".into()]).unwrap();
        assert!(output.contains("literal;not-a-shell"));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn chooses_first_supported_python_and_rejects_old_versions() {
        let paths = [
            PathBuf::from("homebrew"),
            PathBuf::from("local"),
            PathBuf::from("path"),
        ];
        let mut checked = Vec::new();
        let found = find_python_with(&paths, |path| {
            checked.push(path.to_path_buf());
            path == Path::new("local")
        })
        .unwrap();
        assert_eq!(found, PathBuf::from("local"));
        assert_eq!(checked, paths[..2]);
        assert!(!python_version_supported("3.8"));
        assert!(python_version_supported("3.10"));
        assert!(python_version_supported("3.13\n"));
        assert!(!python_version_supported("not a version"));
        assert_eq!(
            find_python_with(&paths, |_| false).unwrap_err(),
            "Python 3.10 or newer is required"
        );
    }

    #[test]
    fn helper_check_action_is_not_allowed() {
        let request: ModelRequest =
            serde_json::from_value(serde_json::json!({"action":"check"})).unwrap();
        assert!(arguments(request).is_err());
    }

    #[test]
    fn streams_progress_before_exit_and_redacts_urls() {
        let root = std::env::temp_dir().join(format!("pesto-stream-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        let script = root.join("mock.py");
        std::fs::write(&script, "import sys,time\nprint('Trying release', flush=True)\ntime.sleep(0.4)\nprint('https://example.test/private?token=synthetic', file=sys.stderr, flush=True)\n").unwrap();
        let progress = ModelProgress::default();
        progress.begin("install (auto)".into()).unwrap();
        let handle_progress = progress.clone();
        let handle = std::thread::spawn(move || {
            execute_with(&script, &[], &find_python().unwrap(), Some(handle_progress)).unwrap()
        });
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        while !progress
            .snapshot()
            .unwrap()
            .output
            .contains("Trying release")
            && Instant::now() < deadline
        {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        assert!(progress.snapshot().unwrap().active);
        assert!(progress
            .snapshot()
            .unwrap()
            .output
            .contains("Trying release"));
        let output = handle.join().unwrap();
        assert!(output.contains("[URL]"));
        assert!(!output.contains("synthetic"));
        assert!(!progress.snapshot().unwrap().active);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn progress_is_bounded_to_256_kib() {
        let progress = ModelProgress::default();
        progress.begin("install".into()).unwrap();
        progress.append(&"x".repeat(OUTPUT_LIMIT + 1024));
        assert_eq!(progress.snapshot().unwrap().output.len(), OUTPUT_LIMIT);
    }

    #[test]
    fn environment_output_preserves_local_url() {
        let root = std::env::temp_dir().join(format!("pesto-env-test-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        let script = root.join("mock.py");
        std::fs::write(
            &script,
            "print('PESTO_LLM_BASE_URL=http://127.0.0.1:8081/v1')\n",
        )
        .unwrap();
        let output = execute(&script, &[]).unwrap();
        assert!(output.contains("http://127.0.0.1:8081/v1"));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn helper_actions_are_whitelisted_and_no_sudo_is_added() {
        let request: ModelRequest =
            serde_json::from_value(serde_json::json!({"action":"install","method":"apt"})).unwrap();
        assert_eq!(
            arguments(request).unwrap(),
            vec!["install", "--method", "apt"]
        );
        let request: ModelRequest =
            serde_json::from_value(serde_json::json!({"action":"arbitrary"})).unwrap();
        assert!(arguments(request).is_err());
    }
}
