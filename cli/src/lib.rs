//! Lite client helpers. The API key never goes into the config file.
pub mod connect;
pub mod uninstall;

use flate2::{write::GzEncoder, Compression};
use serde_json::{json, Value};
use std::fs;
use std::io::Write;
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::time::Duration;
use tar::{Builder, Header};
use url::{Host, Url};

pub const KEYCHAIN_SERVICE: &str = "pesto-cli";
pub const KEYCHAIN_ACCOUNT: &str = "default";
const ARCHIVE_LIMIT: u64 = 25 * 1024 * 1024;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ClientConfig {
    pub base_url: String,
}

pub fn normalize_url(input: &str) -> Result<String, String> {
    let trimmed = input.trim().trim_end_matches('/');
    let url = Url::parse(trimmed)
        .map_err(|_| "Enter a host URL, for example https://computer.tailnet.ts.net".to_string())?;
    if url.scheme() != "https" && url.scheme() != "http" {
        return Err("The host URL must be HTTP or HTTPS".into());
    }
    if !url.username().is_empty() || url.password().is_some() {
        return Err("Do not put the API key in the URL".into());
    }
    if url.host_str().is_none() || url.path() != "/" || url.query().is_some() {
        return Err("The host URL must not contain a path or query".into());
    }
    if url.scheme() == "http" && !plain_http_allowed(&url) {
        return Err(
            "Use HTTPS for this host. Plain HTTP is only allowed for localhost and a tailnet."
                .into(),
        );
    }
    Ok(url.to_string().trim_end_matches('/').to_string())
}

fn plain_http_allowed(url: &Url) -> bool {
    match url.host() {
        Some(Host::Domain(host)) => host == "localhost" || host.ends_with(".ts.net"),
        Some(Host::Ipv4(ip)) => {
            ip == Ipv4Addr::LOCALHOST || (u32::from(ip) & 0xffc0_0000) == 0x6440_0000
        }
        _ => false,
    }
}

pub fn nonempty_agent(agent: Option<&str>) -> Option<String> {
    agent
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_string)
}

pub fn home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn config_path() -> PathBuf {
    home_dir().join(".config").join("pesto").join("client.json")
}

pub fn save_config(path: &Path, config: &ClientConfig) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|_| "Cannot create the Pesto config directory")?;
    }
    let body = json!({ "base_url": config.base_url });
    let text = serde_json::to_string_pretty(&body).map_err(|_| "Cannot encode the host URL")?;
    if text.contains("lk_") {
        return Err("Refusing to write an API key into the config file".into());
    }
    let temp = path.with_extension("json.tmp");
    {
        let mut file = fs::File::create(&temp).map_err(|_| "Cannot write the host URL")?;
        file.write_all(text.as_bytes())
            .and_then(|_| file.sync_all())
            .map_err(|_| "Cannot write the host URL")?;
    }
    fs::rename(&temp, path).map_err(|_| "Cannot save the host URL")?;
    Ok(())
}

pub fn load_config(path: &Path) -> Result<ClientConfig, String> {
    let text = fs::read_to_string(path).map_err(|_| "Run pesto login <url> first".to_string())?;
    let value: Value = serde_json::from_str(&text).map_err(|_| "The saved host URL is invalid")?;
    let base_url = value
        .get("base_url")
        .and_then(Value::as_str)
        .ok_or("The saved host URL is invalid")?;
    Ok(ClientConfig {
        base_url: normalize_url(base_url)?,
    })
}

pub fn memory_body(
    content: &str,
    agent: Option<&str>,
    namespace: Option<&str>,
) -> Result<Value, String> {
    let text = content.trim();
    if text.is_empty() {
        return Err("Enter a memory to send".into());
    }
    let mut body = json!({ "content": text });
    if let Some(agent) = agent.map(str::trim).filter(|s| !s.is_empty()) {
        body["agent_id"] = json!(agent);
    }
    if let Some(namespace) = namespace.map(str::trim).filter(|s| !s.is_empty()) {
        body["namespace_id"] = json!(namespace);
    }
    Ok(body)
}

pub fn health_is_pesto(body: &str) -> bool {
    serde_json::from_str::<Value>(body)
        .ok()
        .and_then(|value| {
            value
                .get("status")
                .and_then(Value::as_str)
                .map(|s| s == "ok")
        })
        .unwrap_or(false)
}

pub fn valid_key(key: &str) -> bool {
    key.starts_with("lk_") && key.len() <= 512 && !key.chars().any(char::is_whitespace)
}

pub fn help_text() -> &'static str {
    "\
Pesto client. This computer does not run the server.

  pesto login <url>                 Save the host URL and read the API key
  pesto connect [--list] [--yes] [--space NAME] [--clear-space] [tool...]
  pesto disconnect <tool>
  pesto uninstall [--dry-run]        Remove this client, its key, and connect entries
  pesto send [--agent ID] [--namespace ID] [text]
  pesto search <query> [--namespace ID] [--limit N]
  pesto namespace create <name> [--read open|grant] [--write open|grant]
  pesto namespace list
  pesto import <wiki-dir> --namespace ID [--agent ID] [--dry-run] [--lenient]
  pesto status                      Check /health and /status on the host
  pesto receipt <id>                Show who wrote a memory and why it changed
  pesto undo archive <id> --reason TEXT
  pesto undo delete <id> --reason TEXT
  pesto undo supersede <newer> <older> --reason TEXT
  pesto purge <id> --reason TEXT    Hard-delete a memory (tenant-admin key)
  pesto version                     Print the client version

The API key is stored in the OS keychain, not in a file."
}

#[derive(Debug, PartialEq, Eq)]
pub struct SearchRequest {
    pub query: String,
    pub namespace_id: Option<String>,
    pub limit: Option<u32>,
}

fn next_value(args: &mut impl Iterator<Item = String>, flag: &str) -> Result<String, String> {
    match args.next() {
        Some(value) if !value.starts_with("--") => Ok(value),
        _ => Err(format!("Pass a value after {flag}")),
    }
}

pub fn parse_search_args<I>(args: I) -> Result<SearchRequest, String>
where
    I: IntoIterator<Item = String>,
{
    let mut namespace_id = None;
    let mut limit = None;
    let mut words = Vec::new();
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--namespace" => {
                namespace_id = Some(next_value(&mut args, "--namespace")?);
            }
            "--limit" => {
                let raw = next_value(&mut args, "--limit")?;
                let parsed: u32 = raw
                    .parse()
                    .map_err(|_| "Pass a positive number after --limit".to_string())?;
                if parsed == 0 {
                    return Err("Pass a positive number after --limit".into());
                }
                limit = Some(parsed);
            }
            other if other.starts_with("--") => return Err(format!("Unknown option {other}")),
            other => words.push(other.to_string()),
        }
    }
    let query = words.join(" ").trim().to_string();
    if query.is_empty() {
        return Err("Usage: pesto search <query> [--namespace ID] [--limit N]".into());
    }
    Ok(SearchRequest {
        query,
        namespace_id,
        limit,
    })
}

pub fn search_params(request: &SearchRequest) -> Vec<(String, String)> {
    let mut pairs = vec![("query".to_string(), request.query.clone())];
    if let Some(namespace) = &request.namespace_id {
        pairs.push(("namespace_id".to_string(), namespace.clone()));
    }
    if let Some(limit) = request.limit {
        pairs.push(("top_k".to_string(), limit.to_string()));
    }
    pairs
}

pub fn format_search_results(body: &str) -> Result<String, String> {
    let value: Value = serde_json::from_str(body)
        .map_err(|_| "The host returned an unexpected search response".to_string())?;
    let rows = value
        .as_array()
        .ok_or("The host returned an unexpected search response")?;
    if rows.is_empty() {
        return Ok("No memories found.".into());
    }
    let lines = rows
        .iter()
        .enumerate()
        .map(|(index, row)| {
            let text = row
                .get("text")
                .and_then(Value::as_str)
                .unwrap_or("(no text)");
            format!("{}. {text}", index + 1)
        })
        .collect::<Vec<_>>();
    Ok(lines.join("\n"))
}

#[derive(Debug, PartialEq, Eq)]
pub struct NamespaceCreate {
    pub name: String,
    pub read_policy: Option<String>,
    pub write_policy: Option<String>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum NamespaceCommand {
    Create(NamespaceCreate),
    List,
}

fn policy(raw: &str, flag: &str) -> Result<String, String> {
    match raw {
        "open" | "grant" => Ok(raw.to_string()),
        _ => Err(format!("{flag} must be open or grant")),
    }
}

pub fn parse_namespace_args<I>(args: I) -> Result<NamespaceCommand, String>
where
    I: IntoIterator<Item = String>,
{
    let mut args = args.into_iter();
    let sub = args.next().ok_or(
        "Usage: pesto namespace create <name> [--read open|grant] [--write open|grant] | pesto namespace list",
    )?;
    match sub.as_str() {
        "list" => {
            if args.next().is_some() {
                return Err("Usage: pesto namespace list".into());
            }
            Ok(NamespaceCommand::List)
        }
        "create" => {
            let mut name = None;
            let mut read_policy = None;
            let mut write_policy = None;
            while let Some(arg) = args.next() {
                match arg.as_str() {
                    "--read" => {
                        let raw = next_value(&mut args, "--read")?;
                        read_policy = Some(policy(&raw, "--read")?);
                    }
                    "--write" => {
                        let raw = next_value(&mut args, "--write")?;
                        write_policy = Some(policy(&raw, "--write")?);
                    }
                    other if other.starts_with("--") => {
                        return Err(format!("Unknown option {other}"));
                    }
                    other => {
                        if name.is_some() {
                            return Err(
                                "Usage: pesto namespace create <name> [--read open|grant] [--write open|grant]"
                                    .into(),
                            );
                        }
                        let trimmed = other.trim();
                        if trimmed.is_empty() {
                            return Err("Enter a namespace name".into());
                        }
                        name = Some(trimmed.to_string());
                    }
                }
            }
            let name = name.ok_or(
                "Usage: pesto namespace create <name> [--read open|grant] [--write open|grant]",
            )?;
            Ok(NamespaceCommand::Create(NamespaceCreate {
                name,
                read_policy,
                write_policy,
            }))
        }
        _ => Err(
            "Usage: pesto namespace create <name> [--read open|grant] [--write open|grant] | pesto namespace list"
                .into(),
        ),
    }
}

pub fn namespace_body(create: &NamespaceCreate) -> Value {
    let mut body = json!({ "name": create.name });
    if let Some(read) = &create.read_policy {
        body["read_policy"] = json!(read);
    }
    if let Some(write) = &create.write_policy {
        body["write_policy"] = json!(write);
    }
    body
}

pub fn format_namespace_created(body: &str) -> Result<String, String> {
    let value: Value = serde_json::from_str(body)
        .map_err(|_| "The host returned an unexpected namespace response".to_string())?;
    let name = value
        .get("name")
        .and_then(Value::as_str)
        .unwrap_or("namespace");
    let id = value
        .get("namespace_id")
        .and_then(Value::as_str)
        .ok_or("The host returned an unexpected namespace response")?;
    let read = value
        .get("read_policy")
        .and_then(Value::as_str)
        .unwrap_or("grant");
    let write = value
        .get("write_policy")
        .and_then(Value::as_str)
        .unwrap_or("grant");
    Ok(format!(
        "Created {name}\nnamespace_id: {id}\nread: {read}\nwrite: {write}"
    ))
}

pub fn format_namespace_list(body: &str) -> Result<String, String> {
    let value: Value = serde_json::from_str(body)
        .map_err(|_| "The host returned an unexpected namespace response".to_string())?;
    let rows = value
        .get("namespaces")
        .and_then(Value::as_array)
        .ok_or("The host returned an unexpected namespace response")?;
    if rows.is_empty() {
        return Ok("No namespaces.".into());
    }
    let lines = rows
        .iter()
        .map(|row| {
            let name = row
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("(unnamed)");
            let id = row
                .get("namespace_id")
                .and_then(Value::as_str)
                .unwrap_or("");
            let read = row
                .get("read_policy")
                .and_then(Value::as_str)
                .unwrap_or("grant");
            let write = row
                .get("write_policy")
                .and_then(Value::as_str)
                .unwrap_or("grant");
            format!("{name}  namespace_id={id}  read={read}  write={write}")
        })
        .collect::<Vec<_>>();
    Ok(lines.join("\n"))
}

fn blocking_client() -> Result<reqwest::blocking::Client, String> {
    reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(120))
        .connect_timeout(Duration::from_secs(10))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "Cannot prepare the HTTP client".into())
}

fn read_http(
    response: reqwest::blocking::Response,
) -> Result<(reqwest::StatusCode, String), String> {
    let status = response.status();
    let body = response
        .text()
        .map_err(|_| "The host did not return a response".to_string())?;
    Ok((status, body))
}

pub fn http_search(base_url: &str, key: &str, request: &SearchRequest) -> Result<String, String> {
    let response = blocking_client()?
        .get(format!("{base_url}/memories/search"))
        .header("X-API-Key", key)
        .query(&search_params(request))
        .send()
        .map_err(|_| "Cannot search the host".to_string())?;
    let (status, body) = read_http(response)?;
    if status.is_success() {
        format_search_results(&body)
    } else {
        Err(host_error(status.as_str(), &body))
    }
}

pub fn http_namespace_create(
    base_url: &str,
    key: &str,
    create: &NamespaceCreate,
) -> Result<String, String> {
    let response = blocking_client()?
        .post(format!("{base_url}/namespaces"))
        .header("X-API-Key", key)
        .json(&namespace_body(create))
        .send()
        .map_err(|_| "Cannot create the namespace".to_string())?;
    let (status, body) = read_http(response)?;
    if status.is_success() {
        format_namespace_created(&body)
    } else {
        Err(host_error(status.as_str(), &body))
    }
}

pub fn http_namespace_list(base_url: &str, key: &str) -> Result<String, String> {
    let response = blocking_client()?
        .get(format!("{base_url}/namespaces"))
        .header("X-API-Key", key)
        .send()
        .map_err(|_| "Cannot list namespaces".to_string())?;
    let (status, body) = read_http(response)?;
    if status.is_success() {
        format_namespace_list(&body)
    } else {
        Err(host_error(status.as_str(), &body))
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum UndoCommand {
    Archive {
        id: u64,
        reason: String,
    },
    Delete {
        id: u64,
        reason: String,
    },
    Supersede {
        newer: u64,
        older: u64,
        reason: String,
    },
}

fn memory_id(raw: &str) -> Result<u64, String> {
    raw.parse::<u64>()
        .map_err(|_| format!("{raw} is not a memory id"))
}

fn take_reason(args: &mut Vec<String>) -> Result<String, String> {
    let index = args
        .iter()
        .position(|arg| arg == "--reason")
        .ok_or("Pass --reason TEXT")?;
    args.remove(index);
    if index >= args.len() || args[index].starts_with("--") {
        return Err("Pass --reason TEXT".into());
    }
    let reason = args.remove(index);
    if reason.trim().is_empty() {
        return Err("Pass --reason TEXT".into());
    }
    Ok(reason)
}

pub fn parse_receipt_args<I>(args: I) -> Result<u64, String>
where
    I: IntoIterator<Item = String>,
{
    let args: Vec<String> = args.into_iter().collect();
    if args.len() != 1 {
        return Err("Usage: pesto receipt <id>".into());
    }
    memory_id(&args[0])
}

pub fn parse_undo_args<I>(args: I) -> Result<UndoCommand, String>
where
    I: IntoIterator<Item = String>,
{
    let mut args: Vec<String> = args.into_iter().collect();
    let reason = take_reason(&mut args)?;
    match args.as_slice() {
        [kind, id] if kind == "archive" => Ok(UndoCommand::Archive {
            id: memory_id(id)?,
            reason,
        }),
        [kind, id] if kind == "delete" => Ok(UndoCommand::Delete {
            id: memory_id(id)?,
            reason,
        }),
        [kind, newer, older] if kind == "supersede" => Ok(UndoCommand::Supersede {
            newer: memory_id(newer)?,
            older: memory_id(older)?,
            reason,
        }),
        _ => Err(
            "Usage: pesto undo archive <id> --reason TEXT | pesto undo delete <id> --reason TEXT | pesto undo supersede <newer> <older> --reason TEXT"
                .into(),
        ),
    }
}

pub fn parse_purge_args<I>(args: I) -> Result<(u64, String), String>
where
    I: IntoIterator<Item = String>,
{
    let mut args: Vec<String> = args.into_iter().collect();
    let reason = take_reason(&mut args)?;
    if args.len() != 1 {
        return Err("Usage: pesto purge <id> --reason TEXT".into());
    }
    Ok((memory_id(&args[0])?, reason))
}

fn text_of(value: &Value) -> String {
    value.as_str().unwrap_or("").trim().to_string()
}

pub fn format_receipt(body: &str) -> Result<String, String> {
    let value: Value = serde_json::from_str(body)
        .map_err(|_| "The host returned an unexpected receipt".to_string())?;
    let id = value.get("id").and_then(Value::as_u64).unwrap_or(0);
    let mut lines = vec![
        format!("Memory {id}"),
        text_of(value.get("text").unwrap_or(&Value::Null)),
    ];
    let agent = text_of(value.get("agent_id").unwrap_or(&Value::Null));
    let key = text_of(value.get("api_key_label").unwrap_or(&Value::Null));
    let mut wrote = format!("Wrote by {agent}");
    if !key.is_empty() {
        wrote.push_str(&format!(", key {key}"));
    }
    let when = text_of(value.get("created_at").unwrap_or(&Value::Null));
    if !when.is_empty() {
        wrote.push_str(&format!(" at {when}"));
    }
    lines.push(wrote);
    let session = text_of(value.get("session_id").unwrap_or(&Value::Null));
    let source = text_of(value.get("source").unwrap_or(&Value::Null));
    if !session.is_empty() || !source.is_empty() {
        lines.push(format!("Session {session}, source {source}"));
    }
    lines.push(String::new());
    lines.push("Replaces".into());
    push_related(&mut lines, value.get("replaces"));
    lines.push("Replaced by".into());
    push_related(&mut lines, value.get("replaced_by"));
    lines.push("Trail".into());
    let events = value.get("events").and_then(Value::as_array);
    if events.map(|items| items.is_empty()).unwrap_or(true) {
        lines.push("- none".into());
    } else if let Some(items) = events {
        for event in items {
            let kind = text_of(event.get("type").unwrap_or(&Value::Null));
            let actor = text_of(event.get("actor_agent").unwrap_or(&Value::Null));
            let reason = text_of(event.get("reason").unwrap_or(&Value::Null));
            let mut row = format!("- {kind}");
            if !actor.is_empty() {
                row.push_str(&format!(" by {actor}"));
            }
            if !reason.is_empty() {
                row.push_str(&format!(": {reason}"));
            }
            lines.push(row);
        }
    }
    Ok(lines.join("\n"))
}

fn push_related(lines: &mut Vec<String>, value: Option<&Value>) {
    let Some(items) = value.and_then(Value::as_array) else {
        lines.push("- none".into());
        return;
    };
    if items.is_empty() {
        lines.push("- none".into());
        return;
    }
    for item in items {
        let id = item.get("id").and_then(Value::as_u64).unwrap_or(0);
        let text = text_of(item.get("text").unwrap_or(&Value::Null));
        lines.push(format!("- {id} {text}"));
        let reason = text_of(item.get("reason").unwrap_or(&Value::Null));
        if !reason.is_empty() {
            lines.push(format!("  {reason}"));
        }
    }
}

fn authed(
    builder: reqwest::blocking::RequestBuilder,
    key: &str,
) -> reqwest::blocking::RequestBuilder {
    builder.header("X-API-Key", key)
}

pub fn http_receipt(base_url: &str, key: &str, memory_id: u64) -> Result<String, String> {
    let response = authed(
        blocking_client()?.get(format!("{base_url}/memories/{memory_id}/receipt")),
        key,
    )
    .send()
    .map_err(|_| "Cannot read the receipt".to_string())?;
    let (status, body) = read_http(response)?;
    if status.is_success() {
        format_receipt(&body)
    } else {
        Err(host_error(status.as_str(), &body))
    }
}

pub fn http_undo(base_url: &str, key: &str, command: &UndoCommand) -> Result<String, String> {
    let (url, body) = match command {
        UndoCommand::Archive { id, reason } => (
            format!("{base_url}/memories/{id}/restore"),
            json!({ "reason": reason }),
        ),
        UndoCommand::Delete { id, reason } => (
            format!("{base_url}/memories/{id}/undelete"),
            json!({ "reason": reason }),
        ),
        UndoCommand::Supersede {
            newer,
            older,
            reason,
        } => (
            format!("{base_url}/memories/supersede/undo"),
            json!({ "newer_id": newer, "older_id": older, "reason": reason }),
        ),
    };
    let response = authed(blocking_client()?.post(url), key)
        .json(&body)
        .send()
        .map_err(|_| "Cannot undo on the host".to_string())?;
    let (status, response_body) = read_http(response)?;
    if status.is_success() {
        Ok(response_body)
    } else {
        Err(host_error(status.as_str(), &response_body))
    }
}

pub fn http_purge(
    base_url: &str,
    key: &str,
    memory_id: u64,
    reason: &str,
) -> Result<String, String> {
    let response = authed(
        blocking_client()?.post(format!("{base_url}/memories/{memory_id}/purge")),
        key,
    )
    .json(&json!({ "reason": reason }))
    .send()
    .map_err(|_| "Cannot purge the memory".to_string())?;
    let (status, body) = read_http(response)?;
    if status.is_success() {
        Ok(body)
    } else {
        Err(host_error(status.as_str(), &body))
    }
}

pub fn import_error(status: &str, body: &str) -> String {
    let parsed = serde_json::from_str::<Value>(body).ok();
    let detail = parsed.as_ref().and_then(|value| value.get("detail"));
    if let Some(text) = detail
        .and_then(Value::as_str)
        .filter(|text| !text.is_empty())
    {
        return format!("The host returned {status}: {text}");
    }
    if let Some(items) = detail
        .and_then(|value| value.get("violations"))
        .and_then(Value::as_array)
    {
        let lines = violation_lines(items);
        if !lines.is_empty() {
            return format!("The host returned {status}:\n{lines}");
        }
    }
    host_error(status, body)
}

fn violation_lines(items: &[Value]) -> String {
    let mut errors = Vec::new();
    let mut others = Vec::new();
    for item in items {
        let path = item.get("path").and_then(Value::as_str).unwrap_or("");
        let line = item.get("line").and_then(Value::as_u64);
        let message = item
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();
        if path.is_empty() && message.is_empty() {
            continue;
        }
        let place = match line {
            Some(number) if !path.is_empty() => format!("{path}:{number}"),
            _ if !path.is_empty() => path.to_string(),
            _ => "wiki".to_string(),
        };
        let problem = if message.is_empty() {
            item.get("rule")
                .and_then(Value::as_str)
                .unwrap_or("invalid")
                .to_string()
        } else {
            message.to_string()
        };
        let rendered = format!("{place}: {problem}");
        if item.get("severity").and_then(Value::as_str) == Some("error") {
            errors.push(rendered);
        } else {
            others.push(rendered);
        }
    }
    if !errors.is_empty() {
        errors.join("\n")
    } else {
        others.join("\n")
    }
}

pub fn host_error(status: &str, body: &str) -> String {
    let detail = serde_json::from_str::<Value>(body)
        .ok()
        .and_then(|value| {
            value
                .get("detail")
                .and_then(Value::as_str)
                .map(str::to_string)
        })
        .filter(|detail| !detail.is_empty());
    match detail {
        Some(detail) => format!("The host returned {status}: {detail}"),
        None => format!("The host returned {status}"),
    }
}

fn skipped(name: &str) -> bool {
    name.starts_with('.')
        || name.eq_ignore_ascii_case("thumbs.db")
        || name.eq_ignore_ascii_case("desktop.ini")
}

pub fn pack_wiki(root: &Path) -> Result<Vec<u8>, String> {
    if !root.is_dir() {
        return Err("The wiki path must be a directory".into());
    }
    let encoder = GzEncoder::new(Vec::new(), Compression::fast());
    let mut archive = Builder::new(encoder);
    let mut total = 0u64;
    visit(root, Path::new(""), &mut archive, &mut total)?;
    let encoder = archive
        .into_inner()
        .map_err(|_| "Cannot finish the wiki archive")?;
    encoder
        .finish()
        .map_err(|_| "Cannot finish the wiki archive".into())
}

fn visit(
    dir: &Path,
    relative: &Path,
    archive: &mut Builder<GzEncoder<Vec<u8>>>,
    total: &mut u64,
) -> Result<(), String> {
    let entries = fs::read_dir(dir).map_err(|_| "Cannot read the wiki directory")?;
    for entry in entries {
        let entry = entry.map_err(|_| "Cannot read the wiki directory")?;
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if skipped(&name) {
            continue;
        }
        let path = entry.path();
        let meta = fs::symlink_metadata(&path).map_err(|_| "Cannot read a wiki item safely")?;
        if meta.file_type().is_symlink() {
            return Err(format!("Refusing to archive a link: {}", path.display()));
        }
        let child = relative.join(entry.file_name());
        if meta.is_dir() {
            visit(&path, &child, archive, total)?;
        } else if meta.is_file() {
            *total = total.saturating_add(meta.len());
            if *total > ARCHIVE_LIMIT {
                return Err("The wiki is larger than 25 MiB".into());
            }
            let mut header = Header::new_gnu();
            header.set_path(&child).map_err(|_| "Invalid wiki path")?;
            header.set_size(meta.len());
            header.set_mode(0o644);
            header.set_cksum();
            let mut file = fs::File::open(&path).map_err(|_| "Cannot read a wiki file")?;
            archive
                .append(&header, &mut file)
                .map_err(|_| "Cannot archive a wiki file")?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_url_rejects_keys_and_paths() {
        assert_eq!(
            normalize_url("https://computer.tailnet.ts.net/").unwrap(),
            "https://computer.tailnet.ts.net"
        );
        assert!(normalize_url("https://user:lk_secret@computer.ts.net").is_err());
        assert!(normalize_url("https://computer.ts.net/playground").is_err());
        assert!(normalize_url("http://127.0.0.1:18080").is_ok());
        assert!(normalize_url("http://localhost:8080").is_ok());
        assert!(normalize_url("http://hp.tailnet.ts.net").is_ok());
        assert!(normalize_url("http://100.64.1.2:18080").is_ok());
        assert!(normalize_url("https://example.com").is_ok());
        assert!(normalize_url("http://192.168.1.20").is_err());
        assert!(normalize_url("http://example.com").is_err());
        assert!(normalize_url("http://100.128.0.1").is_err());
    }

    #[test]
    fn empty_agent_is_not_sent() {
        assert_eq!(nonempty_agent(None), None);
        assert_eq!(nonempty_agent(Some("   ")), None);
        assert_eq!(nonempty_agent(Some("fixture")).as_deref(), Some("fixture"));
    }

    #[test]
    fn config_file_stores_the_url_only() {
        let dir = std::env::temp_dir().join(format!("pesto-cli-{}", uuid_name()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("client.json");
        save_config(
            &path,
            &ClientConfig {
                base_url: "https://computer.tailnet.ts.net".into(),
            },
        )
        .unwrap();
        let text = fs::read_to_string(&path).unwrap();
        assert!(!text.contains("lk_"));
        assert_eq!(
            load_config(&path).unwrap().base_url,
            "https://computer.tailnet.ts.net"
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn memory_and_health_use_the_host_contract() {
        assert_eq!(
            memory_body("  Synthetic note. ", Some("fixture"), None).unwrap()["content"],
            "Synthetic note."
        );
        assert!(memory_body("   ", None, None).is_err());
        assert!(health_is_pesto(r#"{"status":"ok"}"#));
        assert!(!health_is_pesto(r#"{"status":"ready"}"#));
        assert!(valid_key("lk_synthetic"));
        assert!(!valid_key("sk_synthetic"));
    }

    #[test]
    fn wiki_archive_includes_files_and_refuses_links() {
        let dir = std::env::temp_dir().join(format!("pesto-wiki-{}", uuid_name()));
        fs::create_dir_all(dir.join("topic")).unwrap();
        fs::write(dir.join("topic/page.md"), "Synthetic page\n").unwrap();
        let packed = pack_wiki(&dir).unwrap();
        assert!(packed.len() > 20);
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("page.md", dir.join("topic/alias")).unwrap();
            assert!(pack_wiki(&dir).unwrap_err().contains("link"));
        }
        fs::remove_dir_all(dir).unwrap();
    }

    fn uuid_name() -> String {
        use std::time::{SystemTime, UNIX_EPOCH};
        format!(
            "{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        )
    }

    #[test]
    fn help_lists_search_and_namespace_commands() {
        let help = help_text();
        assert!(help.contains("pesto search <query> [--namespace ID] [--limit N]"));
        assert!(
            help.contains("pesto namespace create <name> [--read open|grant] [--write open|grant]")
        );
        assert!(help.contains("pesto namespace list"));
        assert!(help.contains("pesto login <url>"));
        assert!(help
            .contains("pesto connect [--list] [--yes] [--space NAME] [--clear-space] [tool...]"));
        assert!(help.contains("pesto disconnect <tool>"));
        assert!(help.contains("pesto uninstall [--dry-run]"));
        assert!(help.contains("pesto version"));
        assert!(help.contains("pesto send [--agent ID] [--namespace ID] [text]"));
        assert!(help.contains("pesto receipt <id>"));
        assert!(help.contains("pesto undo supersede <newer> <older> --reason TEXT"));
    }

    #[test]
    fn receipt_formats_writer_replacement_and_reason() {
        let body = r#"{
            "id": 12,
            "text": "The hiring freeze at Northwind has been lifted.",
            "agent_id": "clerk",
            "api_key_label": "desk",
            "created_at": "2026-05-02T15:00:00+00:00",
            "session_id": "chat-northwind",
            "source": "rest",
            "replaces": [{"id": 9, "text": "The hiring freeze at Northwind is still in effect.", "reason": "Dream pass: this note updates the same subject, so the older note was archived."}],
            "replaced_by": [],
            "events": [
                {"type": "add", "actor_agent": "clerk", "reason": null},
                {"type": "supersede", "actor_agent": "dream", "reason": "Dream pass: this note updates the same subject, so the older note was archived."}
            ]
        }"#;
        let text = format_receipt(body).unwrap();
        assert!(text.contains("Memory 12"));
        assert!(text.contains("Wrote by clerk, key desk"));
        assert!(text.contains("Session chat-northwind, source rest"));
        assert!(text.contains("hiring freeze at Northwind is still in effect"));
        assert!(text.contains("Replaced by"));
        assert!(text.contains("- supersede by dream:"));
    }

    #[test]
    fn undo_args_require_a_reason() {
        let undo = parse_undo_args([
            "supersede".into(),
            "12".into(),
            "9".into(),
            "--reason".into(),
            "The freeze note was still right.".into(),
        ])
        .unwrap();
        assert_eq!(
            undo,
            UndoCommand::Supersede {
                newer: 12,
                older: 9,
                reason: "The freeze note was still right.".into(),
            }
        );
        assert!(parse_undo_args(["archive".into(), "4".into()]).is_err());
        assert_eq!(parse_receipt_args(["12".into()]).unwrap(), 12);
        assert_eq!(
            parse_purge_args(["4".into(), "--reason".into(), "Remove it.".into()]).unwrap(),
            (4, "Remove it.".into())
        );
    }

    #[test]
    fn search_args_join_the_query_and_map_limit_to_top_k() {
        let request = parse_search_args([
            "--limit".into(),
            "3".into(),
            "where".into(),
            "is".into(),
            "the".into(),
            "notebook".into(),
            "--namespace".into(),
            "ns-1".into(),
        ])
        .unwrap();
        assert_eq!(request.query, "where is the notebook");
        assert_eq!(request.namespace_id.as_deref(), Some("ns-1"));
        assert_eq!(request.limit, Some(3));
        assert_eq!(
            search_params(&request),
            vec![
                ("query".to_string(), "where is the notebook".to_string()),
                ("namespace_id".to_string(), "ns-1".to_string()),
                ("top_k".to_string(), "3".to_string()),
            ]
        );
    }

    #[test]
    fn search_omits_optional_params_and_rejects_a_bad_limit() {
        let request = parse_search_args(["green notebook".into()]).unwrap();
        assert_eq!(
            search_params(&request),
            vec![("query".to_string(), "green notebook".to_string())]
        );
        assert!(parse_search_args(Vec::<String>::new()).is_err());
        assert!(parse_search_args(["--limit".into(), "0".into(), "q".into()]).is_err());
        assert!(parse_search_args(["--limit".into(), "no".into(), "q".into()]).is_err());
        assert!(parse_search_args(["q".into(), "--namespace".into()]).is_err());
    }

    #[test]
    fn search_results_print_numbered_text() {
        let body = r#"[{"id":7,"text":"notebook in the shed","created_at":"2026-01-01T00:00:00"},{"id":8,"text":"green pen"}]"#;
        assert_eq!(
            format_search_results(body).unwrap(),
            "1. notebook in the shed\n2. green pen"
        );
        assert_eq!(format_search_results("[]").unwrap(), "No memories found.");
        assert!(format_search_results(r#"{"detail":"no"}"#).is_err());
    }

    #[test]
    fn namespace_create_sends_only_the_policies_you_set() {
        let created = parse_namespace_args([
            "create".into(),
            "notes".into(),
            "--read".into(),
            "open".into(),
            "--write".into(),
            "grant".into(),
        ])
        .unwrap();
        match created {
            NamespaceCommand::Create(create) => {
                assert_eq!(
                    namespace_body(&create),
                    json!({"name": "notes", "read_policy": "open", "write_policy": "grant"})
                );
            }
            NamespaceCommand::List => panic!("expected create"),
        }
        let defaults = parse_namespace_args(["create".into(), "notes".into()]).unwrap();
        match defaults {
            NamespaceCommand::Create(create) => {
                assert_eq!(namespace_body(&create), json!({"name": "notes"}));
            }
            NamespaceCommand::List => panic!("expected create"),
        }
        assert!(matches!(
            parse_namespace_args(["list".into()]).unwrap(),
            NamespaceCommand::List
        ));
        assert!(parse_namespace_args([
            "create".into(),
            "notes".into(),
            "--read".into(),
            "public".into()
        ])
        .is_err());
        assert!(parse_namespace_args(["create".into()]).is_err());
        assert!(parse_namespace_args(Vec::<String>::new()).is_err());
    }

    #[test]
    fn namespace_responses_print_the_id_and_policies() {
        let created = r#"{"namespace_id":"ns-1","name":"notes","read_policy":"open","write_policy":"grant","agents":[]}"#;
        assert_eq!(
            format_namespace_created(created).unwrap(),
            "Created notes\nnamespace_id: ns-1\nread: open\nwrite: grant"
        );
        let listed = r#"{"namespaces":[{"namespace_id":"ns-1","name":"notes","read_policy":"open","write_policy":"grant"}]}"#;
        assert_eq!(
            format_namespace_list(listed).unwrap(),
            "notes  namespace_id=ns-1  read=open  write=grant"
        );
        assert_eq!(
            format_namespace_list(r#"{"namespaces":[]}"#).unwrap(),
            "No namespaces."
        );
    }

    struct Recorded {
        method: String,
        target: String,
        key: String,
        body: String,
    }

    fn serve(
        status: u16,
        response_body: &'static str,
    ) -> (String, std::sync::Arc<std::sync::Mutex<Option<Recorded>>>) {
        use std::io::{Read, Write};
        use std::net::TcpListener;
        use std::sync::{Arc, Mutex};
        use std::thread;
        use std::time::Duration;

        let recorded = Arc::new(Mutex::new(None));
        let slot = Arc::clone(&recorded);
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let mut buf = Vec::new();
            let mut tmp = [0u8; 2048];
            let mut header_end = None;
            while header_end.is_none() {
                let n = stream.read(&mut tmp).unwrap_or(0);
                if n == 0 {
                    return;
                }
                buf.extend_from_slice(&tmp[..n]);
                header_end = buf.windows(4).position(|w| w == b"\r\n\r\n");
            }
            let split = header_end.unwrap();
            let headers = String::from_utf8_lossy(&buf[..split]).to_string();
            let mut body = buf[split + 4..].to_vec();
            let length = headers.lines().find_map(|line| {
                let (name, value) = line.split_once(':')?;
                if name.eq_ignore_ascii_case("content-length") {
                    value.trim().parse::<usize>().ok()
                } else {
                    None
                }
            });
            if let Some(length) = length {
                while body.len() < length {
                    let n = stream.read(&mut tmp).unwrap_or(0);
                    if n == 0 {
                        break;
                    }
                    body.extend_from_slice(&tmp[..n]);
                }
                body.truncate(length);
            }
            let mut lines = headers.lines();
            let mut parts = lines.next().unwrap_or("").split_whitespace();
            let method = parts.next().unwrap_or("").to_string();
            let target = parts.next().unwrap_or("").to_string();
            let key = headers
                .lines()
                .find_map(|line| {
                    let (name, value) = line.split_once(':')?;
                    name.eq_ignore_ascii_case("x-api-key")
                        .then(|| value.trim().to_string())
                })
                .unwrap_or_default();
            *slot.lock().unwrap() = Some(Recorded {
                method,
                target,
                key,
                body: String::from_utf8_lossy(&body).into_owned(),
            });
            let payload = format!(
                "HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{response_body}",
                response_body.len()
            );
            let _ = stream.write_all(payload.as_bytes());
        });
        (format!("http://127.0.0.1:{port}"), recorded)
    }

    #[test]
    fn search_calls_get_memories_search_with_the_saved_key() {
        let (url, hit) = serve(200, r#"[{"id":1,"text":"shed"}]"#);
        let request = parse_search_args([
            "where is".into(),
            "--namespace".into(),
            "ns-1".into(),
            "--limit".into(),
            "2".into(),
        ])
        .unwrap();
        let text = http_search(&url, "lk_synthetic", &request).unwrap();
        assert_eq!(text, "1. shed");
        let recorded = hit.lock().unwrap().take().unwrap();
        assert_eq!(recorded.method, "GET");
        assert!(recorded.target.starts_with("/memories/search?"));
        assert!(recorded.target.contains("namespace_id=ns-1"));
        assert!(recorded.target.contains("top_k=2"));
        assert!(
            recorded.target.contains("query=where+is")
                || recorded.target.contains("query=where%20is")
        );
        assert_eq!(recorded.key, "lk_synthetic");
    }

    #[test]
    fn namespace_create_and_list_use_the_namespaces_api() {
        let (url, hit) = serve(
            201,
            r#"{"namespace_id":"ns-1","name":"notes","read_policy":"open","write_policy":"grant","agents":[]}"#,
        );
        let NamespaceCommand::Create(create) = parse_namespace_args([
            "create".into(),
            "notes".into(),
            "--read".into(),
            "open".into(),
        ])
        .unwrap() else {
            panic!("expected create");
        };
        let text = http_namespace_create(&url, "lk_synthetic", &create).unwrap();
        assert_eq!(
            text,
            "Created notes\nnamespace_id: ns-1\nread: open\nwrite: grant"
        );
        let recorded = hit.lock().unwrap().take().unwrap();
        assert_eq!(recorded.method, "POST");
        assert_eq!(recorded.target, "/namespaces");
        assert_eq!(recorded.key, "lk_synthetic");
        let sent: Value = serde_json::from_str(&recorded.body).unwrap();
        assert_eq!(sent, json!({"name": "notes", "read_policy": "open"}));

        let (url, hit) = serve(
            200,
            r#"{"namespaces":[{"namespace_id":"ns-1","name":"notes","read_policy":"open","write_policy":"grant"}]}"#,
        );
        assert!(matches!(
            parse_namespace_args(["list".into()]).unwrap(),
            NamespaceCommand::List
        ));
        let text = http_namespace_list(&url, "lk_synthetic").unwrap();
        assert_eq!(text, "notes  namespace_id=ns-1  read=open  write=grant");
        let recorded = hit.lock().unwrap().take().unwrap();
        assert_eq!(recorded.method, "GET");
        assert_eq!(recorded.target, "/namespaces");
        assert_eq!(recorded.key, "lk_synthetic");
    }

    #[test]
    fn import_error_names_the_file_line_and_problem() {
        let body = r#"{"detail":{"okf_version":"0.3","violations":[
            {"path":"log.md","line":2,"rule":"log-date-heading","severity":"error","message":"a log date heading must be ## YYYY-MM-DD"},
            {"path":"index.md","line":1,"rule":"reserved-type","severity":"warning","message":"index.md is not a concept, even when it has a type"}
        ]}}"#;
        let text = import_error("422 Unprocessable Entity", body);
        assert!(text.contains("422 Unprocessable Entity"));
        assert!(text.contains("log.md:2: a log date heading must be ## YYYY-MM-DD"));
        assert!(!text.contains("index.md is not a concept"));
        assert_eq!(
            import_error(
                "422 Unprocessable Entity",
                r#"{"detail":"Invalid or unsafe wiki archive"}"#
            ),
            "The host returned 422 Unprocessable Entity: Invalid or unsafe wiki archive"
        );
    }

    #[test]
    fn host_error_includes_a_string_detail() {
        assert_eq!(
            host_error(
                "409 Conflict",
                r#"{"detail":"Namespace name already exists"}"#
            ),
            "The host returned 409 Conflict: Namespace name already exists"
        );
        assert_eq!(
            host_error("500 Internal Server Error", "nope"),
            "The host returned 500 Internal Server Error"
        );
    }
}
