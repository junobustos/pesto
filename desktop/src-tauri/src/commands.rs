use crate::profiles::{validate, write_secret, DesktopState, Profile, ProfileInput};
use crate::{classify_transport, Transport};
use reqwest::{Client, Method, Url};
use serde::Serialize;
use serde_json::Value;
use std::collections::HashMap;
use std::path::Path;
use std::time::Duration;
use tauri::State;

#[derive(Serialize)]
pub struct ProfileSaved {
    profile: Profile,
    key_persisted: bool,
    keychain_unavailable: bool,
}

#[derive(Serialize)]
pub struct Connected {
    profile: Profile,
    tenant: Value,
    keychain_unavailable: bool,
}

fn lookup(state: &DesktopState, id: &str) -> Result<Profile, String> {
    state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?
        .profiles
        .iter()
        .find(|p| p.id == id)
        .cloned()
        .ok_or_else(|| "Profile not found".into())
}

fn http_client(profile: &Profile) -> Result<Client, String> {
    let mut builder = Client::builder()
        .timeout(Duration::from_secs(600))
        .connect_timeout(Duration::from_secs(10))
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none());
    if let Some(path) = &profile.ca_cert_path {
        let data = std::fs::read(path).map_err(|_| "Cannot read the profile CA certificate")?;
        let cert = reqwest::Certificate::from_pem(&data).map_err(|_| "Invalid CA certificate")?;
        builder = builder.add_root_certificate(cert);
    }
    builder
        .build()
        .map_err(|_| "Cannot initialize HTTPS client".into())
}

fn network_error(error: &reqwest::Error) -> String {
    if error.is_timeout() {
        return "Connection timed out; the server or tailnet peer may be offline".into();
    }
    let detail = error.to_string().to_lowercase();
    if detail.contains("dns") || detail.contains("resolve") || detail.contains("name or service") {
        return "Cannot resolve the server name".into();
    }
    if detail.contains("certificate") || detail.contains("tls") || detail.contains("ssl") {
        return "TLS verification failed; check the server certificate and profile CA".into();
    }
    "Cannot connect to the server".into()
}

fn redact_secret(value: &mut Value, key: &str) {
    match value {
        Value::String(s) => *s = s.replace(key, "[redacted]"),
        Value::Array(values) => values.iter_mut().for_each(|v| redact_secret(v, key)),
        Value::Object(map) => {
            let old = std::mem::take(map);
            for (name, mut item) in old {
                redact_secret(&mut item, key);
                map.insert(name.replace(key, "[redacted]"), item);
            }
        }
        _ => (),
    }
}

async fn decode(response: reqwest::Response, key: &str) -> Result<Value, String> {
    let status = response.status();
    if status == reqwest::StatusCode::UNAUTHORIZED {
        return Err("API key rejected (401)".into());
    }
    let body = response
        .text()
        .await
        .map_err(|_| "Could not read the server response")?;
    if !status.is_success() {
        let detail = serde_json::from_str::<Value>(&body)
            .ok()
            .and_then(|v| v.get("detail").cloned());
        let suffix = detail.map(|v| v.to_string().replace(key, "[redacted]"));
        return Err(match suffix {
            Some(d) => format!("Server returned {status}: {d}"),
            None => format!("Server returned {status}"),
        });
    }
    if body.is_empty() {
        return Ok(Value::Null);
    }
    let mut result: Value =
        serde_json::from_str(&body).map_err(|_| "Server returned invalid JSON")?;
    redact_secret(&mut result, key);
    Ok(result)
}

#[tauri::command]
pub fn list_profiles(state: State<'_, DesktopState>) -> Result<Vec<Profile>, String> {
    Ok(state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?
        .profiles
        .clone())
}

#[tauri::command]
pub fn save_profile(
    state: State<'_, DesktopState>,
    input: ProfileInput,
    api_key: Option<String>,
) -> Result<ProfileSaved, String> {
    let profile = validate(input)?;
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    if let Some(old) = data.profiles.iter().find(|p| p.id == profile.id) {
        if old.base_url != profile.base_url {
            return Err("Create a new profile to use a different server URL".into());
        }
    }
    if api_key
        .as_ref()
        .is_some_and(|k| !k.starts_with("lk_") || k.len() > 512)
    {
        return Err("Enter a valid Pesto API key".into());
    }
    let mut profiles = data.profiles.clone();
    if let Some(existing) = profiles.iter_mut().find(|p| p.id == profile.id) {
        *existing = profile.clone();
    } else {
        profiles.push(profile.clone());
    }
    state.save(&profiles)?;
    data.profiles = profiles;
    let mut persisted = false;
    let mut unavailable = false;
    if let Some(key) = api_key.filter(|k| !k.is_empty()) {
        // A keychain failure never writes a plaintext fallback.
        match state.secrets.set(&profile.id, &key) {
            Ok(()) => {
                persisted = true;
                data.session_only.remove(&profile.id);
            }
            Err(_) => {
                unavailable = true;
                data.session_only.insert(profile.id.clone());
            }
        }
        data.session_keys.insert(profile.id.clone(), key);
    }
    Ok(ProfileSaved {
        profile,
        key_persisted: persisted,
        keychain_unavailable: unavailable,
    })
}

#[tauri::command]
pub fn forget_key(state: State<'_, DesktopState>, profile_id: String) -> Result<(), String> {
    lookup(&state, &profile_id)?;
    let removal = state.secrets.delete(&profile_id);
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    data.session_keys.remove(&profile_id);
    data.session_only.remove(&profile_id);
    if data.active.as_deref() == Some(&profile_id) {
        data.active = None;
    }
    removal
}

#[tauri::command]
pub fn delete_profile(state: State<'_, DesktopState>, profile_id: String) -> Result<(), String> {
    lookup(&state, &profile_id)?;
    state.secrets.delete(&profile_id)?;
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    let profiles: Vec<_> = data
        .profiles
        .iter()
        .filter(|p| p.id != profile_id)
        .cloned()
        .collect();
    state.save(&profiles)?;
    data.profiles = profiles;
    data.session_keys.remove(&profile_id);
    if data.active.as_deref() == Some(&profile_id) {
        data.active = None;
    }
    Ok(())
}

#[tauri::command]
pub async fn connect(
    state: State<'_, DesktopState>,
    profile_id: String,
    api_key: Option<String>,
) -> Result<Connected, String> {
    let profile = lookup(&state, &profile_id)?;
    if classify_transport(&profile.base_url).map_err(str::to_owned)?
        == Transport::RequiresAcknowledgement
        && !profile.allow_unencrypted
    {
        return Err("Confirm that this HTTP connection is unencrypted".into());
    }
    let (cached, session_only) = {
        let data = state
            .inner
            .lock()
            .map_err(|_| "Profile state unavailable")?;
        (
            data.session_keys.get(&profile_id).cloned(),
            data.session_only.contains(&profile_id),
        )
    };
    let supplied = api_key.filter(|s| !s.is_empty());
    let (key, unavailable) = if let Some(key) = supplied {
        (key, true)
    } else if let Some(key) = cached {
        (key, session_only)
    } else {
        match state.secrets.get(&profile_id) {
            Ok(Some(key)) => (key, false),
            Ok(None) => return Err("Enter an API key for this profile".into()),
            Err(_) => {
                return Err("OS keychain unavailable; enter an API key for this session".into())
            }
        }
    };
    if !key.starts_with("lk_") || key.len() > 512 {
        return Err("Enter a valid Pesto API key".into());
    }
    let client = http_client(&profile)?;
    let health = client
        .get(format!("{}/health", profile.base_url))
        .timeout(Duration::from_secs(15))
        .send()
        .await
        .map_err(|e| network_error(&e))?;
    if !health.status().is_success() {
        return Err(format!("Health check returned {}", health.status()));
    }
    let response = client
        .get(format!("{}/tenant", profile.base_url))
        .timeout(Duration::from_secs(15))
        .header("X-API-Key", &key)
        .send()
        .await
        .map_err(|e| network_error(&e))?;
    let tenant = decode(response, &key).await?;
    let mut data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    data.session_keys.insert(profile_id.clone(), key);
    if unavailable {
        data.session_only.insert(profile_id.clone());
    }
    data.active = Some(profile_id);
    Ok(Connected {
        profile,
        tenant,
        keychain_unavailable: unavailable,
    })
}

#[tauri::command]
pub fn disconnect(state: State<'_, DesktopState>) -> Result<(), String> {
    state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?
        .active = None;
    Ok(())
}

fn authenticated_request(
    client: &Client,
    method: Method,
    url: Url,
    key: &str,
    body: Option<&Value>,
) -> Result<reqwest::Request, String> {
    let mut request = client.request(method, url).header("X-API-Key", key);
    if let Some(body) = body {
        request = request.json(body);
    }
    request
        .build()
        .map_err(|_| "Cannot build API request".into())
}

fn percent_decode(value: &str) -> Option<String> {
    let bytes = value.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' {
            if index + 2 >= bytes.len() {
                return None;
            }
            let hex = std::str::from_utf8(&bytes[index + 1..index + 3]).ok()?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            index += 3;
        } else if bytes[index].is_ascii() {
            out.push(bytes[index]);
            index += 1;
        } else {
            return None;
        }
    }
    String::from_utf8(out).ok()
}

fn agent_segment(value: &str) -> bool {
    if value.is_empty() || value.len() > 768 || value == "." || value == ".." {
        return false;
    }
    if !value.bytes().all(|byte| byte.is_ascii_graphic()) {
        return false;
    }
    let decoded = match percent_decode(value) {
        Some(text) => text,
        None => return false,
    };
    !decoded.is_empty()
        && decoded.len() <= 255
        && decoded != "."
        && decoded != ".."
        && !decoded
            .chars()
            .any(|ch| ch.is_control() || matches!(ch, '/' | '\\' | '?' | '#'))
}

fn allowed_api_path(method: &str, path: &str) -> bool {
    let exact = match method {
        "GET" => matches!(
            path,
            "/health"
                | "/tenant"
                | "/keys"
                | "/agents"
                | "/namespaces"
                | "/dream/runs"
                | "/memories"
                | "/memories/search"
                | "/topics"
                | "/topics/lookup"
                | "/viz/graph"
                | "/viz/add-events"
                | "/viz/pending"
                | "/status"
        ),
        "POST" => matches!(
            path,
            "/memories"
                | "/keys"
                | "/namespaces"
                | "/topics"
                | "/topics/pin"
                | "/topics/lookup/rebuild"
                | "/relations"
                | "/dream"
                | "/viz/search-explain"
        ),
        "PUT" => path == "/topics/lookup/gist",
        "PATCH" => path == "/topics/lookup",
        "DELETE" => path == "/topics/pin",
        _ => false,
    };
    if exact {
        return true;
    }
    let parts: Vec<_> = path.split('/').collect();
    let id = |value: &str| !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit());
    let uuid = |value: &str| uuid::Uuid::parse_str(value).is_ok();
    match parts.as_slice() {
        ["", "keys", key] => method == "DELETE" && id(key),
        ["", "memories", memory] => method == "DELETE" && id(memory),
        ["", "memories", memory, "trace"] => method == "GET" && id(memory),
        ["", "memories", memory, "receipt"] => method == "GET" && id(memory),
        ["", "memories", memory, "restore"] => method == "POST" && id(memory),
        ["", "memories", memory, "undelete"] => method == "POST" && id(memory),
        ["", "memories", memory, "purge"] => method == "POST" && id(memory),
        ["", "memories", "supersede", "undo"] => method == "POST",
        ["", "memories", memory, "pin"] => matches!(method, "POST" | "DELETE") && id(memory),
        ["", "namespaces", namespace] => method == "DELETE" && uuid(namespace),
        ["", "namespaces", namespace, "agents"] => {
            matches!(method, "GET" | "POST") && uuid(namespace)
        }
        ["", "namespaces", namespace, "agents", agent] => {
            method == "DELETE" && uuid(namespace) && agent_segment(agent)
        }
        ["", "dream", "runs", run] => method == "GET" && uuid(run),
        ["", "agents", agent] => method == "DELETE" && agent_segment(agent),
        _ => false,
    }
}

pub(crate) fn active_connection(state: &DesktopState) -> Result<(Profile, String), String> {
    let data = state
        .inner
        .lock()
        .map_err(|_| "Profile state unavailable")?;
    let id = data.active.as_ref().ok_or("Connect to a server first")?;
    let profile = data
        .profiles
        .iter()
        .find(|p| &p.id == id)
        .cloned()
        .ok_or("Profile not found")?;
    let key = data
        .session_keys
        .get(id)
        .cloned()
        .ok_or("Connect to a server first")?;
    Ok((profile, key))
}

#[tauri::command]
pub async fn api_request(
    state: State<'_, DesktopState>,
    method: String,
    path: String,
    query: HashMap<String, Value>,
    json_body: Option<Value>,
) -> Result<Value, String> {
    let (profile, key) = active_connection(&state)?;
    if !path.starts_with('/')
        || path.starts_with("//")
        || path.contains('\\')
        || path.contains('?')
        || path.contains('#')
    {
        return Err("Invalid API path".into());
    }
    if !allowed_api_path(&method, &path) {
        return Err("Unsupported API route".into());
    }
    let method = match method.as_str() {
        "GET" => Method::GET,
        "POST" => Method::POST,
        "PUT" => Method::PUT,
        "PATCH" => Method::PATCH,
        "DELETE" => Method::DELETE,
        _ => return Err("Unsupported request method".into()),
    };
    let base = Url::parse(&format!("{}/", profile.base_url)).map_err(|_| "Invalid server URL")?;
    let mut url = base.join(&path).map_err(|_| "Invalid API path")?;
    if url.origin() != base.origin() {
        return Err("Invalid API path".into());
    }
    {
        let mut pairs = url.query_pairs_mut();
        for (name, value) in query {
            match value {
                Value::Null => (),
                Value::String(s) => {
                    pairs.append_pair(&name, &s);
                }
                Value::Bool(b) => {
                    pairs.append_pair(&name, &b.to_string());
                }
                Value::Number(n) => {
                    pairs.append_pair(&name, &n.to_string());
                }
                _ => return Err("Invalid query parameter".into()),
            }
        }
    }
    let client = http_client(&profile)?;
    let request = authenticated_request(&client, method, url, &key, json_body.as_ref())?;
    let response = client
        .execute(request)
        .await
        .map_err(|e| network_error(&e))?;
    decode(response, &key).await
}

#[tauri::command]
pub async fn upload_wiki(
    state: State<'_, DesktopState>,
    folder: String,
    operation: String,
    namespace_id: Option<String>,
    agent_id: Option<String>,
    lenient: bool,
    dry_run: bool,
) -> Result<Value, String> {
    let (profile, key) = active_connection(&state)?;
    let path = match operation.as_str() {
        "validate" => "/wiki/validate",
        "import" => "/wiki/import",
        _ => return Err("Invalid wiki operation".into()),
    };
    if operation == "import"
        && namespace_id
            .as_deref()
            .and_then(|v| uuid::Uuid::parse_str(v).ok())
            .is_none()
    {
        return Err("Choose a namespace for import".into());
    }
    let bytes =
        tauri::async_runtime::spawn_blocking(move || crate::archive::pack_wiki(Path::new(&folder)))
            .await
            .map_err(|_| "Could not pack wiki folder")??;
    let file = reqwest::multipart::Part::bytes(bytes)
        .file_name("wiki.tar.gz")
        .mime_str("application/gzip")
        .map_err(|_| "Cannot prepare wiki archive")?;
    let mut form = reqwest::multipart::Form::new()
        .part("archive", file)
        .text("lenient", lenient.to_string())
        .text("dry_run", dry_run.to_string());
    if let Some(id) = namespace_id {
        form = form.text("namespace_id", id);
    }
    if let Some(id) = agent_id.filter(|s| !s.is_empty()) {
        form = form.text("agent_id", id);
    }
    let response = http_client(&profile)?
        .post(format!("{}{}", profile.base_url, path))
        .header("X-API-Key", &key)
        .multipart(form)
        .send()
        .await
        .map_err(|e| network_error(&e))?;
    decode(response, &key).await
}

#[tauri::command]
pub fn save_secret_file(path: String, secret: String) -> Result<(), String> {
    if !secret.starts_with("lk_") || secret.len() > 512 {
        return Err("Invalid API key".into());
    }
    write_secret(Path::new(&path), &secret)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn request_adds_key_header_without_putting_it_in_url() {
        let client = Client::new();
        let url = Url::parse("http://127.0.0.1:8080/tenant").unwrap();
        let request =
            authenticated_request(&client, Method::GET, url, "lk_synthetic", None).unwrap();
        assert_eq!(request.headers()["X-API-Key"], "lk_synthetic");
        assert!(!request.url().as_str().contains("lk_synthetic"));
    }

    #[test]
    fn server_response_cannot_echo_stored_key_to_webview() {
        let mut body = serde_json::json!({"message": "echo lk_secret", "lk_secret": ["lk_secret"]});
        redact_secret(&mut body, "lk_secret");
        assert!(!body.to_string().contains("lk_secret"));
    }

    #[test]
    fn request_routes_are_narrowly_scoped() {
        assert!(allowed_api_path("POST", "/memories"));
        assert!(allowed_api_path("GET", "/keys"));
        assert!(allowed_api_path("GET", "/dream/runs"));
        assert!(allowed_api_path("DELETE", "/agents/fixture"));
        assert!(!allowed_api_path("DELETE", "/agents/%2e%2e"));
        assert!(!allowed_api_path("GET", "/agents/fixture"));
        assert!(!allowed_api_path("DELETE", "/memories"));
        assert!(allowed_api_path("DELETE", "/keys/42"));
        assert!(allowed_api_path(
            "DELETE",
            "/namespaces/11111111-1111-4111-8111-111111111111/agents/fixture"
        ));
        assert!(allowed_api_path(
            "DELETE",
            "/namespaces/11111111-1111-4111-8111-111111111111/agents/Meeting%20notes"
        ));
        assert!(!allowed_api_path(
            "DELETE",
            "/namespaces/11111111-1111-4111-8111-111111111111/agents/%2e%2e"
        ));
        assert!(!allowed_api_path(
            "POST",
            "/namespaces/11111111-1111-4111-8111-111111111111/agents/fixture"
        ));
        assert!(allowed_api_path("PUT", "/topics/lookup/gist"));
        assert!(allowed_api_path("GET", "/memories/12/receipt"));
        assert!(allowed_api_path("POST", "/memories/12/restore"));
        assert!(allowed_api_path("POST", "/memories/12/undelete"));
        assert!(allowed_api_path("POST", "/memories/supersede/undo"));
        assert!(!allowed_api_path("GET", "/memories/supersede/undo"));
        assert!(!allowed_api_path("GET", "/admin"));
        assert!(!allowed_api_path("GET", "/keys/42"));
        assert!(!allowed_api_path("DELETE", "/memories"));
        assert!(!allowed_api_path("GET", "//example.com/keys"));
    }
}
