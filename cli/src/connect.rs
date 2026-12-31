//! Connect Pesto memory to local AI tools over MCP.
use crate::{health_is_pesto, home_dir, valid_key};
use serde_json::{json, Map, Value};
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;
use toml_edit::{value, DocumentMut, Item, Table};

pub const SERVER_NAME: &str = "pesto";
pub const NAMESPACE_HEADER: &str = "X-Pesto-Namespace";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ToolId {
    ClaudeCode,
    ClaudeDesktop,
    Codex,
    Cursor,
    GrokBot,
    Generic,
}

impl ToolId {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "claude-code" | "claude" | "claude_code" => Ok(Self::ClaudeCode),
            "claude-desktop" | "claude_desktop" => Ok(Self::ClaudeDesktop),
            "codex" | "openai-codex" => Ok(Self::Codex),
            "cursor" => Ok(Self::Cursor),
            "grok-bot" | "grok" | "grok_bot" => Ok(Self::GrokBot),
            "generic" | "mcp" => Ok(Self::Generic),
            other => Err(format!(
                "Unknown tool {other}. Use claude-code, claude-desktop, codex, cursor, grok-bot, or generic."
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::ClaudeCode => "claude-code",
            Self::ClaudeDesktop => "claude-desktop",
            Self::Codex => "codex",
            Self::Cursor => "cursor",
            Self::GrokBot => "grok-bot",
            Self::Generic => "generic",
        }
    }

    pub fn display_name(self) -> &'static str {
        match self {
            Self::ClaudeCode => "Claude Code",
            Self::ClaudeDesktop => "Claude Desktop",
            Self::Codex => "Codex",
            Self::Cursor => "Cursor",
            Self::GrokBot => "Grok Bot",
            Self::Generic => "Other apps",
        }
    }

    pub fn agent_id(self) -> &'static str {
        self.as_str()
    }

    pub fn writes_local_config(self) -> bool {
        matches!(
            self,
            Self::ClaudeCode | Self::ClaudeDesktop | Self::Codex | Self::Cursor
        )
    }
}

pub fn desktop_app_tools() -> [ToolId; 4] {
    [
        ToolId::ClaudeCode,
        ToolId::ClaudeDesktop,
        ToolId::Cursor,
        ToolId::Codex,
    ]
}

pub fn restart_sentence(tool: ToolId) -> Option<&'static str> {
    match tool {
        ToolId::ClaudeCode => Some("Restart Claude Code to start using Pesto."),
        ToolId::ClaudeDesktop => Some("Restart Claude Desktop to start using Pesto."),
        ToolId::Cursor => Some("Restart Cursor to start using Pesto."),
        ToolId::Codex => Some("Restart Codex to start using Pesto."),
        ToolId::GrokBot | ToolId::Generic => None,
    }
}

#[derive(Clone, Debug)]
pub struct ConnectPaths {
    pub home: PathBuf,
    pub claude_json: PathBuf,
    pub claude_desktop: PathBuf,
    pub codex_toml: PathBuf,
    pub cursor_mcp: PathBuf,
    pub pesto_dir: PathBuf,
}

pub fn claude_desktop_config_path(home: &Path) -> PathBuf {
    #[cfg(target_os = "macos")]
    {
        home.join("Library")
            .join("Application Support")
            .join("Claude")
            .join("claude_desktop_config.json")
    }
    #[cfg(target_os = "windows")]
    {
        std::env::var_os("APPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join("AppData").join("Roaming"))
            .join("Claude")
            .join("claude_desktop_config.json")
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        home.join(".config")
            .join("Claude")
            .join("claude_desktop_config.json")
    }
}

impl ConnectPaths {
    pub fn from_env() -> Self {
        let home = home_dir();
        let claude_json = std::env::var_os("CLAUDE_CONFIG_DIR")
            .map(PathBuf::from)
            .map(|dir| dir.join(".claude.json"))
            .unwrap_or_else(|| home.join(".claude.json"));
        let codex_home = std::env::var_os("CODEX_HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".codex"));
        Self {
            claude_json,
            claude_desktop: claude_desktop_config_path(&home),
            codex_toml: codex_home.join("config.toml"),
            cursor_mcp: home.join(".cursor").join("mcp.json"),
            pesto_dir: home.join(".config").join("pesto"),
            home,
        }
    }

    pub fn generic_snippet(&self) -> PathBuf {
        self.pesto_dir.join("mcp-generic.json")
    }

    pub fn grok_bot_snippet(&self) -> PathBuf {
        self.pesto_dir.join("mcp-grok-bot.json")
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct McpTarget {
    pub url: String,
    pub api_key: String,
    pub namespace_id: Option<String>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ConnectArgs {
    pub list: bool,
    pub yes: bool,
    pub space: Option<String>,
    pub clear_space: bool,
    pub tools: Vec<ToolId>,
}

pub fn parse_connect_args<I>(args: I) -> Result<ConnectArgs, String>
where
    I: IntoIterator<Item = String>,
{
    let mut parsed = ConnectArgs::default();
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--list" => parsed.list = true,
            "--yes" | "-y" => parsed.yes = true,
            "--space" => {
                let name = args
                    .next()
                    .filter(|value| !value.starts_with("--"))
                    .ok_or("Pass a Space name after --space")?;
                let trimmed = name.trim();
                if trimmed.is_empty() {
                    return Err("Pass a Space name after --space".into());
                }
                parsed.space = Some(trimmed.to_string());
            }
            "--clear-space" => parsed.clear_space = true,
            other if other.starts_with("--") => {
                return Err(format!("Unknown option {other}"));
            }
            other => parsed.tools.push(ToolId::parse(other)?),
        }
    }
    if parsed.space.is_some() && parsed.clear_space {
        return Err("Pass either --space NAME or --clear-space".into());
    }
    Ok(parsed)
}

pub fn parse_disconnect_args<I>(args: I) -> Result<ToolId, String>
where
    I: IntoIterator<Item = String>,
{
    let args: Vec<String> = args.into_iter().collect();
    if args.len() != 1 {
        return Err("Usage: pesto disconnect <tool>".into());
    }
    ToolId::parse(&args[0])
}

pub fn mcp_url(base_url: &str) -> String {
    format!("{}/mcp/", base_url.trim_end_matches('/'))
}

pub fn redact_secrets(text: &str) -> String {
    text.split_whitespace()
        .map(|word| {
            if word.contains("lk_") {
                "[redacted]"
            } else {
                word
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

pub fn command_on_path(name: &str) -> bool {
    let Some(paths) = std::env::var_os("PATH") else {
        return false;
    };
    std::env::split_paths(&paths).any(|dir| {
        let candidate = dir.join(name);
        candidate.is_file()
            || candidate.with_extension("exe").is_file()
            || candidate.with_extension("cmd").is_file()
    })
}

pub fn tool_installed(tool: ToolId, paths: &ConnectPaths) -> bool {
    match tool {
        ToolId::ClaudeCode => {
            command_on_path("claude")
                || paths.claude_json.is_file()
                || paths.home.join(".claude").is_dir()
        }
        ToolId::ClaudeDesktop => claude_desktop_installed(paths),
        ToolId::Codex => {
            command_on_path("codex")
                || paths.codex_toml.is_file()
                || paths.codex_toml.parent().is_some_and(Path::is_dir)
        }
        ToolId::Cursor => {
            command_on_path("cursor")
                || paths.cursor_mcp.is_file()
                || paths.home.join(".cursor").is_dir()
        }
        ToolId::GrokBot | ToolId::Generic => true,
    }
}

fn claude_desktop_installed(paths: &ConnectPaths) -> bool {
    let present =
        paths.claude_desktop.is_file() || paths.claude_desktop.parent().is_some_and(Path::is_dir);
    #[cfg(target_os = "macos")]
    {
        present
            || Path::new("/Applications/Claude.app").is_dir()
            || paths.home.join("Applications").join("Claude.app").is_dir()
    }
    #[cfg(not(target_os = "macos"))]
    {
        present
    }
}

pub fn detected_writable_tools(paths: &ConnectPaths) -> Vec<ToolId> {
    [
        ToolId::ClaudeCode,
        ToolId::ClaudeDesktop,
        ToolId::Codex,
        ToolId::Cursor,
    ]
    .into_iter()
    .filter(|tool| tool_installed(*tool, paths))
    .collect()
}

fn pesto_headers(target: &McpTarget) -> Map<String, Value> {
    let mut headers = Map::new();
    headers.insert("X-API-Key".into(), json!(target.api_key));
    if let Some(namespace_id) = &target.namespace_id {
        headers.insert(NAMESPACE_HEADER.into(), json!(namespace_id));
    }
    headers
}

pub fn claude_entry(target: &McpTarget) -> Value {
    json!({
        "type": "http",
        "url": target.url,
        "headers": pesto_headers(target),
    })
}

pub fn cursor_entry(target: &McpTarget) -> Value {
    json!({
        "url": target.url,
        "headers": pesto_headers(target),
    })
}

/// Claude Desktop only launches local programs from its config file.
/// An HTTP `url` entry can crash the app or wipe other servers, so Pesto
/// writes a stdio bridge and never writes `url` or `type`.
pub fn claude_desktop_entry(target: &McpTarget) -> Value {
    let mut args = vec![
        json!("-y"),
        json!("mcp-remote"),
        json!(target.url),
        json!("--header"),
        json!("X-API-Key:${PESTO_API_KEY}"),
    ];
    let mut env = Map::new();
    env.insert("PESTO_API_KEY".into(), json!(target.api_key));
    if let Some(namespace_id) = &target.namespace_id {
        args.push(json!("--header"));
        args.push(json!("X-Pesto-Namespace:${PESTO_NAMESPACE}"));
        env.insert("PESTO_NAMESPACE".into(), json!(namespace_id));
    }
    json!({
        "command": "npx",
        "args": args,
        "env": env,
    })
}

pub fn generic_snippet(target: &McpTarget) -> Value {
    json!({
        "mcpServers": {
            SERVER_NAME: cursor_entry(target),
        }
    })
}

pub fn merge_json_mcp_servers(existing: &str, entry: Value) -> Result<String, String> {
    let mut root = if existing.trim().is_empty() {
        json!({})
    } else {
        serde_json::from_str::<Value>(existing)
            .map_err(|_| "The existing MCP config is not valid JSON".to_string())?
    };
    let object = root
        .as_object_mut()
        .ok_or("The existing MCP config must be a JSON object")?;
    let servers = object.entry("mcpServers").or_insert_with(|| json!({}));
    let servers = servers
        .as_object_mut()
        .ok_or("mcpServers must be a JSON object")?;
    servers.insert(SERVER_NAME.into(), entry);
    serde_json::to_string_pretty(&root).map_err(|_| "Cannot encode the MCP config".into())
}

pub fn remove_json_mcp_server(existing: &str) -> Result<Option<String>, String> {
    if existing.trim().is_empty() {
        return Ok(None);
    }
    let mut root: Value = serde_json::from_str(existing)
        .map_err(|_| "The existing MCP config is not valid JSON".to_string())?;
    let Some(object) = root.as_object_mut() else {
        return Err("The existing MCP config must be a JSON object".into());
    };
    let Some(servers) = object.get_mut("mcpServers") else {
        return Ok(None);
    };
    let Some(servers) = servers.as_object_mut() else {
        return Err("mcpServers must be a JSON object".into());
    };
    if servers.remove(SERVER_NAME).is_none() {
        return Ok(None);
    }
    serde_json::to_string_pretty(&root)
        .map(Some)
        .map_err(|_| "Cannot encode the MCP config".into())
}

pub fn json_pesto_key(existing: &str) -> Option<String> {
    let root: Value = serde_json::from_str(existing).ok()?;
    let server = root.get("mcpServers")?.get(SERVER_NAME)?;
    if let Some(key) = server
        .get("headers")
        .and_then(|headers| headers.get("X-API-Key"))
        .and_then(Value::as_str)
    {
        return valid_key(key).then(|| key.to_string());
    }
    let key = server.get("env")?.get("PESTO_API_KEY")?.as_str()?;
    valid_key(key).then(|| key.to_string())
}

pub fn json_pesto_namespace(existing: &str) -> Option<String> {
    let root: Value = serde_json::from_str(existing).ok()?;
    let server = root.get("mcpServers")?.get(SERVER_NAME)?;
    if let Some(namespace) = server
        .get("headers")
        .and_then(|headers| headers.get(NAMESPACE_HEADER))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
    {
        return Some(namespace.to_string());
    }
    let namespace = server.get("env")?.get("PESTO_NAMESPACE")?.as_str()?.trim();
    (!namespace.is_empty()).then(|| namespace.to_string())
}

pub fn json_has_pesto(existing: &str) -> bool {
    serde_json::from_str::<Value>(existing)
        .ok()
        .and_then(|root| root.get("mcpServers")?.get(SERVER_NAME).cloned())
        .is_some()
}

pub fn merge_claude_user_config(existing: &str, entry: Value) -> Result<String, String> {
    merge_json_mcp_servers(existing, entry)
}

pub fn merge_codex_config(existing: &str, target: &McpTarget) -> Result<String, String> {
    let mut doc = if existing.trim().is_empty() {
        DocumentMut::new()
    } else {
        existing
            .parse::<DocumentMut>()
            .map_err(|_| "The existing Codex config is not valid TOML".to_string())?
    };
    if !doc.as_table().contains_key("mcp_servers") {
        doc["mcp_servers"] = Item::Table(Table::new());
    }
    let servers = doc["mcp_servers"]
        .as_table_mut()
        .ok_or("mcp_servers must be a TOML table")?;
    servers.set_implicit(true);
    let mut server = Table::new();
    server["url"] = value(target.url.as_str());
    let mut headers = Table::new();
    headers.set_implicit(false);
    headers["X-API-Key"] = value(target.api_key.as_str());
    if let Some(namespace_id) = &target.namespace_id {
        headers[NAMESPACE_HEADER] = value(namespace_id.as_str());
    }
    server["http_headers"] = Item::Table(headers);
    servers.insert(SERVER_NAME, Item::Table(server));
    Ok(doc.to_string())
}

pub fn remove_codex_server(existing: &str) -> Result<Option<String>, String> {
    if existing.trim().is_empty() {
        return Ok(None);
    }
    let mut doc = existing
        .parse::<DocumentMut>()
        .map_err(|_| "The existing Codex config is not valid TOML".to_string())?;
    let Some(servers) = doc.get_mut("mcp_servers").and_then(Item::as_table_mut) else {
        return Ok(None);
    };
    if servers.remove(SERVER_NAME).is_none() {
        return Ok(None);
    }
    Ok(Some(doc.to_string()))
}

pub fn codex_pesto_key(existing: &str) -> Option<String> {
    let doc = existing.parse::<DocumentMut>().ok()?;
    let key = doc
        .get("mcp_servers")?
        .get(SERVER_NAME)?
        .get("http_headers")?
        .get("X-API-Key")?
        .as_str()?;
    valid_key(key).then(|| key.to_string())
}

pub fn codex_pesto_namespace(existing: &str) -> Option<String> {
    let doc = existing.parse::<DocumentMut>().ok()?;
    let namespace = doc
        .get("mcp_servers")?
        .get(SERVER_NAME)?
        .get("http_headers")?
        .get(NAMESPACE_HEADER)?
        .as_str()?
        .trim();
    (!namespace.is_empty()).then(|| namespace.to_string())
}

pub fn codex_has_pesto(existing: &str) -> bool {
    existing
        .parse::<DocumentMut>()
        .ok()
        .and_then(|doc| doc.get("mcp_servers")?.get(SERVER_NAME).cloned())
        .is_some()
}

pub fn backup_path(path: &Path) -> PathBuf {
    let mut backup = path.as_os_str().to_os_string();
    backup.push(".pesto-backup");
    PathBuf::from(backup)
}

pub fn resolve_config_path(path: &Path) -> Result<PathBuf, String> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.file_type().is_symlink() => fs::canonicalize(path)
            .map_err(|_| format!("Cannot resolve the config symlink at {}", path.display())),
        _ => Ok(path.to_path_buf()),
    }
}

fn create_private_file(path: &Path) -> Result<fs::File, String> {
    let _ = fs::remove_file(path);
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options
        .open(path)
        .map_err(|_| format!("Cannot write {}", path.display()))
}

pub fn write_private(path: &Path, contents: &str) -> Result<(), String> {
    let path = resolve_config_path(path)?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|_| format!("Cannot create {}", parent.display()))?;
    }
    let temp = path.with_extension("pesto-tmp");
    {
        let mut file = create_private_file(&temp)?;
        file.write_all(contents.as_bytes())
            .and_then(|_| file.sync_all())
            .map_err(|_| format!("Cannot write {}", path.display()))?;
    }
    fs::rename(&temp, &path).map_err(|_| format!("Cannot save {}", path.display()))?;
    Ok(())
}

pub fn backup_existing(path: &Path) -> Result<Option<PathBuf>, String> {
    let path = resolve_config_path(path)?;
    if !path.is_file() {
        return Ok(None);
    }
    let backup = backup_path(&path);
    let contents = fs::read(&path).map_err(|_| format!("Cannot back up {}", path.display()))?;
    {
        let mut file = create_private_file(&backup)?;
        file.write_all(&contents)
            .and_then(|_| file.sync_all())
            .map_err(|_| format!("Cannot back up {}", path.display()))?;
    }
    Ok(Some(backup))
}

fn read_optional(path: &Path) -> Result<String, String> {
    if !path.is_file() {
        return Ok(String::new());
    }
    fs::read_to_string(path).map_err(|_| format!("Cannot read {}", path.display()))
}

pub fn apply_tool_config(
    tool: ToolId,
    paths: &ConnectPaths,
    target: &McpTarget,
) -> Result<PathBuf, String> {
    match tool {
        ToolId::ClaudeCode => {
            let path = resolve_config_path(&paths.claude_json)?;
            let existing = read_optional(&path)?;
            backup_existing(&path)?;
            let merged = merge_claude_user_config(&existing, claude_entry(target))?;
            write_private(&path, &format!("{merged}\n"))?;
            Ok(paths.claude_json.clone())
        }
        ToolId::ClaudeDesktop => {
            let path = resolve_config_path(&paths.claude_desktop)?;
            let existing = read_optional(&path)?;
            backup_existing(&path)?;
            let merged = merge_json_mcp_servers(&existing, claude_desktop_entry(target))?;
            write_private(&path, &format!("{merged}\n"))?;
            Ok(paths.claude_desktop.clone())
        }
        ToolId::Cursor => {
            let path = resolve_config_path(&paths.cursor_mcp)?;
            let existing = read_optional(&path)?;
            backup_existing(&path)?;
            let merged = merge_json_mcp_servers(&existing, cursor_entry(target))?;
            write_private(&path, &format!("{merged}\n"))?;
            Ok(paths.cursor_mcp.clone())
        }
        ToolId::Codex => {
            let path = resolve_config_path(&paths.codex_toml)?;
            let existing = read_optional(&path)?;
            backup_existing(&path)?;
            let merged = merge_codex_config(&existing, target)?;
            write_private(&path, &merged)?;
            Ok(paths.codex_toml.clone())
        }
        ToolId::Generic => {
            let path = paths.generic_snippet();
            backup_existing(&path)?;
            let body = serde_json::to_string_pretty(&generic_snippet(target))
                .map_err(|_| "Cannot encode the MCP snippet")?;
            write_private(&path, &format!("{body}\n"))?;
            Ok(path)
        }
        ToolId::GrokBot => {
            let path = paths.grok_bot_snippet();
            backup_existing(&path)?;
            let body = serde_json::to_string_pretty(&generic_snippet(target))
                .map_err(|_| "Cannot encode the MCP snippet")?;
            write_private(&path, &format!("{body}\n"))?;
            Ok(path)
        }
    }
}

pub fn disconnect_tool(tool: ToolId, paths: &ConnectPaths) -> Result<bool, String> {
    match tool {
        ToolId::ClaudeCode => disconnect_json(&paths.claude_json),
        ToolId::ClaudeDesktop => disconnect_json(&paths.claude_desktop),
        ToolId::Cursor => disconnect_json(&paths.cursor_mcp),
        ToolId::Codex => {
            let path = resolve_config_path(&paths.codex_toml)?;
            let existing = read_optional(&path)?;
            match remove_codex_server(&existing)? {
                Some(updated) => {
                    backup_existing(&path)?;
                    write_private(&path, &updated)?;
                    Ok(true)
                }
                None => Ok(false),
            }
        }
        ToolId::Generic => remove_file_if_present(&paths.generic_snippet()),
        ToolId::GrokBot => remove_file_if_present(&paths.grok_bot_snippet()),
    }
}

fn disconnect_json(path: &Path) -> Result<bool, String> {
    let path = resolve_config_path(path)?;
    let existing = read_optional(&path)?;
    match remove_json_mcp_server(&existing)? {
        Some(updated) => {
            backup_existing(&path)?;
            write_private(&path, &format!("{updated}\n"))?;
            Ok(true)
        }
        None => Ok(false),
    }
}

fn remove_file_if_present(path: &Path) -> Result<bool, String> {
    if !path.is_file() {
        return Ok(false);
    }
    backup_existing(path)?;
    fs::remove_file(path).map_err(|_| format!("Cannot remove {}", path.display()))?;
    Ok(true)
}

pub fn existing_tool_key(tool: ToolId, paths: &ConnectPaths) -> Option<String> {
    match tool {
        ToolId::ClaudeCode => json_pesto_key(&read_optional(&paths.claude_json).ok()?),
        ToolId::ClaudeDesktop => json_pesto_key(&read_optional(&paths.claude_desktop).ok()?),
        ToolId::Cursor => json_pesto_key(&read_optional(&paths.cursor_mcp).ok()?),
        ToolId::Codex => codex_pesto_key(&read_optional(&paths.codex_toml).ok()?),
        ToolId::Generic => json_pesto_key(&read_optional(&paths.generic_snippet()).ok()?),
        ToolId::GrokBot => json_pesto_key(&read_optional(&paths.grok_bot_snippet()).ok()?),
    }
}

pub fn existing_tool_namespace(tool: ToolId, paths: &ConnectPaths) -> Option<String> {
    match tool {
        ToolId::ClaudeCode => json_pesto_namespace(&read_optional(&paths.claude_json).ok()?),
        ToolId::ClaudeDesktop => json_pesto_namespace(&read_optional(&paths.claude_desktop).ok()?),
        ToolId::Cursor => json_pesto_namespace(&read_optional(&paths.cursor_mcp).ok()?),
        ToolId::Codex => codex_pesto_namespace(&read_optional(&paths.codex_toml).ok()?),
        ToolId::Generic => json_pesto_namespace(&read_optional(&paths.generic_snippet()).ok()?),
        ToolId::GrokBot => json_pesto_namespace(&read_optional(&paths.grok_bot_snippet()).ok()?),
    }
}

pub fn choose_namespace(
    existing: Option<String>,
    requested: Option<String>,
    clear: bool,
) -> Option<String> {
    if clear {
        None
    } else {
        requested.or(existing)
    }
}

pub fn key_matches_tool_agent(bound_agent: Option<&str>, tool: ToolId) -> bool {
    bound_agent == Some(tool.agent_id())
}

pub fn key_reusable_for_tool(base_url: &str, key: &str, tool: ToolId) -> bool {
    match tenant_scope(base_url, key) {
        Ok((_, agent)) => key_matches_tool_agent(agent.as_deref(), tool),
        Err(_) => false,
    }
}

pub fn tool_connected(tool: ToolId, paths: &ConnectPaths) -> bool {
    match tool {
        ToolId::ClaudeCode => {
            json_has_pesto(&read_optional(&paths.claude_json).unwrap_or_default())
        }
        ToolId::ClaudeDesktop => {
            json_has_pesto(&read_optional(&paths.claude_desktop).unwrap_or_default())
        }
        ToolId::Cursor => json_has_pesto(&read_optional(&paths.cursor_mcp).unwrap_or_default()),
        ToolId::Codex => codex_has_pesto(&read_optional(&paths.codex_toml).unwrap_or_default()),
        ToolId::Generic => paths.generic_snippet().is_file(),
        ToolId::GrokBot => paths.grok_bot_snippet().is_file(),
    }
}

pub fn redacted_snippet(target: &McpTarget) -> String {
    let mut redacted = target.clone();
    redacted.api_key = "YOUR_PESTO_API_KEY".into();
    serde_json::to_string_pretty(&generic_snippet(&redacted)).unwrap_or_else(|_| "{}".into())
}

pub fn grok_bot_instructions(mcp_url: &str, snippet_path: &Path, space: Option<&str>) -> String {
    let mut lines = vec![
        "Grok Bot has no local MCP config file for this computer.".into(),
        "Add a custom connector:".into(),
        "1. Open Connect apps, then Add a custom connector.".into(),
        "2. Name: pesto".into(),
        "3. Type: Remote HTTPS".into(),
        format!("4. Server URL: {mcp_url}"),
        "5. Add HTTP header X-API-Key using the key stored in:".into(),
        format!("   {}", snippet_path.display()),
        "Grok Bot cannot reach a localhost URL. Publish the host on HTTPS first.".into(),
    ];
    if let Some(space) = space {
        lines.push(format!(
            "Default Space for this connector: {space}. The snippet includes {NAMESPACE_HEADER}."
        ));
    }
    lines.join("\n")
}

fn blocking_client() -> Result<reqwest::blocking::Client, String> {
    reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(30))
        .connect_timeout(Duration::from_secs(10))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "Cannot prepare the HTTP client".into())
}

pub fn host_healthy(base_url: &str) -> Result<(), String> {
    let response = blocking_client()?
        .get(format!("{base_url}/health"))
        .send()
        .map_err(|_| "Cannot reach the host. Check the URL.".to_string())?;
    let body = response.text().unwrap_or_default();
    if health_is_pesto(&body) {
        Ok(())
    } else {
        Err("That URL did not respond as a Pesto host".into())
    }
}

pub fn tenant_scope(base_url: &str, key: &str) -> Result<(String, Option<String>), String> {
    let response = blocking_client()?
        .get(format!("{base_url}/tenant"))
        .header("X-API-Key", key)
        .send()
        .map_err(|_| "Cannot check the API key with the host")?;
    if !response.status().is_success() {
        return Err("The host rejected that API key".into());
    }
    let body: Value = response
        .json()
        .map_err(|_| "The host returned an unexpected tenant response")?;
    let tenant = body
        .get("tenant_id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let agent = body
        .get("agent_id")
        .and_then(Value::as_str)
        .map(str::to_string);
    Ok((tenant, agent))
}

pub fn mint_tool_key(base_url: &str, admin_key: &str, tool: ToolId) -> Result<String, String> {
    let response = blocking_client()?
        .post(format!("{base_url}/keys"))
        .header("X-API-Key", admin_key)
        .json(&json!({
            "label": tool.as_str(),
            "agent_id": tool.agent_id(),
        }))
        .send()
        .map_err(|_| "Cannot mint an API key")?;
    let status = response.status();
    let body = response.text().unwrap_or_default();
    if !status.is_success() {
        return Err(crate::host_error(status.as_str(), &body));
    }
    let parsed: Value =
        serde_json::from_str(&body).map_err(|_| "The host returned an unexpected key response")?;
    let key = parsed
        .get("api_key")
        .and_then(Value::as_str)
        .ok_or("The host returned an unexpected key response")?;
    if !valid_key(key) {
        return Err("The host returned an invalid API key".into());
    }
    Ok(key.to_string())
}

pub fn verify_mcp(base_url: &str, key: &str, namespace_id: Option<&str>) -> Result<(), String> {
    let mut request = blocking_client()?
        .post(mcp_url(base_url))
        .header("X-API-Key", key)
        .header("Content-Type", "application/json")
        .header("Accept", "application/json, text/event-stream")
        .json(&json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": { "name": "pesto-connect", "version": env!("CARGO_PKG_VERSION") }
            }
        }));
    if let Some(namespace_id) = namespace_id {
        request = request.header(NAMESPACE_HEADER, namespace_id);
    }
    let response = request
        .send()
        .map_err(|_| "Cannot reach the MCP endpoint".to_string())?;
    let status = response.status();
    let body = response.text().unwrap_or_default();
    if !status.is_success() {
        return Err(format!("The MCP endpoint returned {status}"));
    }
    if body.contains("protocolVersion") || body.contains("pesto-memory") || body.contains("jsonrpc")
    {
        Ok(())
    } else {
        Err("The MCP endpoint did not complete initialize".into())
    }
}

pub fn resolve_space(
    base_url: &str,
    key: &str,
    name: &str,
) -> Result<(String, String, String), String> {
    let response = blocking_client()?
        .get(format!("{base_url}/namespaces"))
        .header("X-API-Key", key)
        .send()
        .map_err(|_| "Cannot list Spaces".to_string())?;
    let status = response.status();
    let body = response.text().unwrap_or_default();
    if !status.is_success() {
        return Err(crate::host_error(status.as_str(), &body));
    }
    let parsed: Value =
        serde_json::from_str(&body).map_err(|_| "The host returned an unexpected Space list")?;
    let rows = parsed
        .get("namespaces")
        .and_then(Value::as_array)
        .ok_or("The host returned an unexpected Space list")?;
    for row in rows {
        let row_name = row.get("name").and_then(Value::as_str).unwrap_or("");
        if row_name == name {
            let id = row
                .get("namespace_id")
                .and_then(Value::as_str)
                .ok_or("The host returned a Space without an id")?;
            let write = row
                .get("write_policy")
                .and_then(Value::as_str)
                .unwrap_or("grant")
                .to_string();
            return Ok((id.to_string(), row_name.to_string(), write));
        }
    }
    Err(format!("No Space named {name}"))
}

pub fn grant_space_agent(
    base_url: &str,
    admin_key: &str,
    namespace_id: &str,
    agent_id: &str,
) -> Result<(), String> {
    let response = blocking_client()?
        .post(format!("{base_url}/namespaces/{namespace_id}/agents"))
        .header("X-API-Key", admin_key)
        .json(&json!({
            "agent_id": agent_id,
            "can_read": true,
            "can_write": true,
        }))
        .send()
        .map_err(|_| "Cannot grant the Space to this agent".to_string())?;
    if response.status().is_success() {
        Ok(())
    } else {
        let status = response.status();
        let body = response.text().unwrap_or_default();
        Err(crate::host_error(status.as_str(), &body))
    }
}

pub fn read_host_key_file(paths: &ConnectPaths) -> Option<String> {
    let path = paths.pesto_dir.join("host-api-key");
    let text = fs::read_to_string(path).ok()?;
    let key = text.trim().to_string();
    valid_key(&key).then_some(key)
}

pub fn discover_local_host() -> Option<String> {
    for url in ["http://127.0.0.1:18080", "http://127.0.0.1:8080"] {
        if host_healthy(url).is_ok() {
            return Some(url.to_string());
        }
    }
    None
}

pub fn prompt_line(prompt: &str) -> Result<String, String> {
    print!("{prompt}");
    let _ = io::stdout().flush();
    let mut line = String::new();
    io::stdin()
        .read_line(&mut line)
        .map_err(|_| "Cannot read the selection".to_string())?;
    Ok(line.trim().to_string())
}

pub fn pick_tools_interactively(paths: &ConnectPaths) -> Result<Vec<ToolId>, String> {
    let detected = detected_writable_tools(paths);
    println!("Detected tools:");
    let choices = [
        ToolId::ClaudeCode,
        ToolId::ClaudeDesktop,
        ToolId::Codex,
        ToolId::Cursor,
        ToolId::GrokBot,
        ToolId::Generic,
    ];
    for (index, tool) in choices.iter().enumerate() {
        let installed = if tool.writes_local_config() {
            if detected.contains(tool) {
                "installed"
            } else {
                "not found"
            }
        } else if *tool == ToolId::GrokBot {
            "instructions"
        } else {
            "snippet"
        };
        let state = if tool_connected(*tool, paths) {
            "connected"
        } else {
            "not connected"
        };
        println!("  {}. {} ({installed}, {state})", index + 1, tool.as_str());
    }
    let answer = prompt_line("Connect which tools? Numbers, names, or all: ")?;
    if answer.is_empty() {
        return Ok(Vec::new());
    }
    if answer.eq_ignore_ascii_case("all") {
        let mut tools = detected;
        tools.push(ToolId::GrokBot);
        tools.push(ToolId::Generic);
        return Ok(tools);
    }
    let mut selected = Vec::new();
    for part in answer.split(|ch: char| ch == ',' || ch.is_whitespace()) {
        if part.is_empty() {
            continue;
        }
        if let Ok(number) = part.parse::<usize>() {
            let tool = choices
                .get(number.saturating_sub(1))
                .copied()
                .ok_or_else(|| format!("Unknown selection {part}"))?;
            selected.push(tool);
        } else {
            selected.push(ToolId::parse(part)?);
        }
    }
    Ok(selected)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ConnectOutcome {
    pub tool: ToolId,
    pub path: PathBuf,
    pub restart: Option<&'static str>,
}

pub fn connect_tool(
    tool: ToolId,
    paths: &ConnectPaths,
    base_url: &str,
    admin_key: &str,
    space: Option<&(String, String, String)>,
    clear_space: bool,
) -> Result<ConnectOutcome, String> {
    let (_, bound_agent) = tenant_scope(base_url, admin_key)?;
    if bound_agent.is_some() {
        return Err(
            "Connect needs a tenant-admin key so each tool can get its own agent key.".into(),
        );
    }
    let reused =
        existing_tool_key(tool, paths).filter(|key| key_reusable_for_tool(base_url, key, tool));
    let api_key = if let Some(key) = reused {
        key
    } else {
        mint_tool_key(base_url, admin_key, tool)?
    };
    if let Some((namespace_id, _, write_policy)) = space {
        if write_policy != "open" {
            grant_space_agent(base_url, admin_key, namespace_id, tool.agent_id())?;
        }
    }
    let namespace_id = choose_namespace(
        existing_tool_namespace(tool, paths),
        space.map(|(id, _, _)| id.clone()),
        clear_space,
    );
    let target = McpTarget {
        url: mcp_url(base_url),
        api_key: api_key.clone(),
        namespace_id,
    };
    let written = apply_tool_config(tool, paths, &target)?;
    verify_mcp(base_url, &api_key, target.namespace_id.as_deref())?;
    Ok(ConnectOutcome {
        tool,
        path: written,
        restart: restart_sentence(tool),
    })
}

pub fn tool_status_label(tool: ToolId, paths: &ConnectPaths) -> &'static str {
    if tool_connected(tool, paths) {
        "Connected"
    } else if tool.writes_local_config() && !tool_installed(tool, paths) {
        "Not installed"
    } else {
        "Not connected"
    }
}

pub fn format_status_line(tool: ToolId, paths: &ConnectPaths, verified: Option<bool>) -> String {
    let installed = if tool.writes_local_config() {
        if tool_installed(tool, paths) {
            "installed"
        } else {
            "not found"
        }
    } else if tool == ToolId::GrokBot {
        "instructions"
    } else {
        "snippet"
    };
    let connected = if tool_connected(tool, paths) {
        "connected"
    } else {
        "not connected"
    };
    let verify = match verified {
        Some(true) => "  verified",
        Some(false) => "  not verified",
        None => "",
    };
    format!("{:<12} {installed:<13} {connected}{verify}", tool.as_str())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_paths() -> ConnectPaths {
        let dir = std::env::temp_dir().join(format!(
            "pesto-connect-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        ConnectPaths {
            claude_json: dir.join(".claude.json"),
            claude_desktop: dir
                .join(".config")
                .join("Claude")
                .join("claude_desktop_config.json"),
            codex_toml: dir.join(".codex").join("config.toml"),
            cursor_mcp: dir.join(".cursor").join("mcp.json"),
            pesto_dir: dir.join(".config").join("pesto"),
            home: dir,
        }
    }

    fn sample_target() -> McpTarget {
        McpTarget {
            url: "http://127.0.0.1:18080/mcp/".into(),
            api_key: "lk_synthetic".into(),
            namespace_id: None,
        }
    }

    #[test]
    fn parse_connect_flags_and_tools() {
        let parsed = parse_connect_args([
            "claude-code".into(),
            "codex".into(),
            "--yes".into(),
            "--space".into(),
            "notes".into(),
        ])
        .unwrap();
        assert!(parsed.yes);
        assert_eq!(parsed.space.as_deref(), Some("notes"));
        assert_eq!(parsed.tools, vec![ToolId::ClaudeCode, ToolId::Codex]);
        assert!(parse_connect_args(["--list".into()]).unwrap().list);
        assert!(parse_disconnect_args(["cursor".into()]).is_ok());
        assert_eq!(
            ToolId::parse("claude-desktop").unwrap(),
            ToolId::ClaudeDesktop
        );
        assert!(parse_disconnect_args(Vec::<String>::new()).is_err());
        assert!(
            parse_connect_args(["--clear-space".into()])
                .unwrap()
                .clear_space
        );
        assert!(
            parse_connect_args(["--space".into(), "notes".into(), "--clear-space".into()]).is_err()
        );
    }

    #[test]
    fn claude_merge_keeps_other_servers_and_sets_http_type() {
        let existing = r#"{
          "numStartups": 4,
          "mcpServers": {
            "other": { "type": "stdio", "command": "npx", "args": ["-y", "other-mcp"] }
          },
          "projects": { "/tmp/demo": { "allowedTools": [] } }
        }"#;
        let merged = merge_claude_user_config(existing, claude_entry(&sample_target())).unwrap();
        let value: Value = serde_json::from_str(&merged).unwrap();
        assert_eq!(value["numStartups"], 4);
        assert_eq!(value["mcpServers"]["other"]["command"], "npx");
        assert_eq!(value["mcpServers"]["pesto"]["type"], "http");
        assert_eq!(
            value["mcpServers"]["pesto"]["url"],
            "http://127.0.0.1:18080/mcp/"
        );
        assert_eq!(
            value["mcpServers"]["pesto"]["headers"]["X-API-Key"],
            "lk_synthetic"
        );
        assert!(value["projects"]["/tmp/demo"].is_object());
    }

    #[test]
    fn cursor_merge_keeps_other_servers() {
        let existing = r#"{
          "mcpServers": {
            "linear": { "url": "https://mcp.linear.app/sse", "headers": { "Authorization": "Bearer tok" } }
          }
        }"#;
        let merged = merge_json_mcp_servers(existing, cursor_entry(&sample_target())).unwrap();
        let value: Value = serde_json::from_str(&merged).unwrap();
        assert_eq!(
            value["mcpServers"]["linear"]["url"],
            "https://mcp.linear.app/sse"
        );
        assert!(value["mcpServers"]["pesto"]["url"]
            .as_str()
            .unwrap()
            .ends_with("/mcp/"));
        assert!(value["mcpServers"]["pesto"].get("type").is_none());
    }

    #[test]
    fn codex_merge_keeps_other_tables_and_writes_http_headers() {
        let existing = r#"
model = "gpt-5.4"

[mcp_servers.docs]
url = "https://mcp.example.com/mcp"
bearer_token_env_var = "DOCS_TOKEN"
"#;
        let merged = merge_codex_config(existing, &sample_target()).unwrap();
        assert!(merged.contains("model = \"gpt-5.4\""));
        assert!(merged.contains("[mcp_servers.docs]"));
        assert!(merged.contains("bearer_token_env_var = \"DOCS_TOKEN\""));
        assert!(merged.contains("[mcp_servers.pesto]"));
        assert!(merged.contains("url = \"http://127.0.0.1:18080/mcp/\""));
        assert!(merged.contains("X-API-Key"));
        let again = merge_codex_config(&merged, &sample_target()).unwrap();
        assert_eq!(again.matches("[mcp_servers.pesto]").count(), 1);
    }

    #[test]
    fn merge_is_idempotent_and_disconnect_removes_only_pesto() {
        let paths = temp_paths();
        let target = sample_target();
        fs::write(
            &paths.claude_json,
            r#"{"mcpServers":{"keep":{"type":"http","url":"https://example.com/mcp"}}}"#,
        )
        .unwrap();
        apply_tool_config(ToolId::ClaudeCode, &paths, &target).unwrap();
        apply_tool_config(ToolId::ClaudeCode, &paths, &target).unwrap();
        let text = fs::read_to_string(&paths.claude_json).unwrap();
        let value: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(value["mcpServers"].as_object().unwrap().len(), 2);
        assert!(disconnect_tool(ToolId::ClaudeCode, &paths).unwrap());
        apply_tool_config(ToolId::Codex, &paths, &target).unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &target).unwrap();
        apply_tool_config(ToolId::ClaudeDesktop, &paths, &target).unwrap();
        assert!(disconnect_tool(ToolId::Codex, &paths).unwrap());
        assert!(disconnect_tool(ToolId::Cursor, &paths).unwrap());
        assert!(disconnect_tool(ToolId::ClaudeDesktop, &paths).unwrap());
        assert!(!codex_has_pesto(
            &fs::read_to_string(&paths.codex_toml).unwrap_or_default()
        ));
        assert!(!json_has_pesto(
            &fs::read_to_string(&paths.cursor_mcp).unwrap_or_default()
        ));
        let after: Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_json).unwrap()).unwrap();
        assert!(after["mcpServers"].get("pesto").is_none());
        assert_eq!(
            after["mcpServers"]["keep"]["url"],
            "https://example.com/mcp"
        );
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[test]
    fn backup_copies_the_previous_file() {
        let paths = temp_paths();
        fs::create_dir_all(paths.cursor_mcp.parent().unwrap()).unwrap();
        fs::write(&paths.cursor_mcp, "{\"mcpServers\":{}}\n").unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &sample_target()).unwrap();
        let backup = backup_path(&paths.cursor_mcp);
        assert!(backup.is_file());
        assert_eq!(
            fs::read_to_string(&backup).unwrap(),
            "{\"mcpServers\":{}}\n"
        );
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[test]
    fn space_header_is_written_when_requested() {
        let mut target = sample_target();
        target.namespace_id = Some("11111111-1111-1111-1111-111111111111".into());
        let merged = merge_json_mcp_servers("{}", cursor_entry(&target)).unwrap();
        assert!(merged.contains(NAMESPACE_HEADER));
        let toml = merge_codex_config("", &target).unwrap();
        assert!(toml.contains(NAMESPACE_HEADER));
    }

    #[test]
    fn redacted_snippet_hides_the_key() {
        let text = redacted_snippet(&sample_target());
        assert!(!text.contains("lk_synthetic"));
        assert!(text.contains("YOUR_PESTO_API_KEY"));
        let grok = grok_bot_instructions(
            "https://host.example/mcp/",
            Path::new("/tmp/mcp-grok-bot.json"),
            Some("notes"),
        );
        assert!(grok.contains("Add a custom connector"));
        assert!(!grok.contains("lk_"));
    }

    #[test]
    fn existing_key_is_read_back_for_reuse() {
        let paths = temp_paths();
        apply_tool_config(ToolId::ClaudeCode, &paths, &sample_target()).unwrap();
        apply_tool_config(ToolId::ClaudeDesktop, &paths, &sample_target()).unwrap();
        apply_tool_config(ToolId::Codex, &paths, &sample_target()).unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &sample_target()).unwrap();
        assert_eq!(
            existing_tool_key(ToolId::ClaudeCode, &paths).as_deref(),
            Some("lk_synthetic")
        );
        assert_eq!(
            existing_tool_key(ToolId::ClaudeDesktop, &paths).as_deref(),
            Some("lk_synthetic")
        );
        assert_eq!(
            existing_tool_key(ToolId::Codex, &paths).as_deref(),
            Some("lk_synthetic")
        );
        assert_eq!(
            existing_tool_key(ToolId::Cursor, &paths).as_deref(),
            Some("lk_synthetic")
        );
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[cfg(unix)]
    fn unix_mode(path: &Path) -> u32 {
        use std::os::unix::fs::PermissionsExt;
        fs::metadata(path).unwrap().permissions().mode() & 0o777
    }

    #[test]
    fn private_writes_and_backups_are_owner_only() {
        let paths = temp_paths();
        apply_tool_config(ToolId::Generic, &paths, &sample_target()).unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &sample_target()).unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &sample_target()).unwrap();
        #[cfg(unix)]
        {
            assert_eq!(unix_mode(&paths.generic_snippet()), 0o600);
            assert_eq!(unix_mode(&paths.cursor_mcp), 0o600);
            assert_eq!(unix_mode(&backup_path(&paths.cursor_mcp)), 0o600);
        }
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[test]
    fn rerun_without_space_keeps_the_existing_default() {
        let existing = Some("11111111-1111-1111-1111-111111111111".into());
        assert_eq!(
            choose_namespace(existing.clone(), None, false).as_deref(),
            Some("11111111-1111-1111-1111-111111111111")
        );
        assert_eq!(
            choose_namespace(
                existing.clone(),
                Some("22222222-2222-2222-2222-222222222222".into()),
                false
            )
            .as_deref(),
            Some("22222222-2222-2222-2222-222222222222")
        );
        assert_eq!(choose_namespace(existing, None, true), None);

        let paths = temp_paths();
        let mut target = sample_target();
        target.namespace_id = Some("11111111-1111-1111-1111-111111111111".into());
        apply_tool_config(ToolId::ClaudeCode, &paths, &target).unwrap();
        apply_tool_config(ToolId::Codex, &paths, &target).unwrap();
        assert_eq!(
            existing_tool_namespace(ToolId::ClaudeCode, &paths).as_deref(),
            Some("11111111-1111-1111-1111-111111111111")
        );
        assert_eq!(
            existing_tool_namespace(ToolId::Codex, &paths).as_deref(),
            Some("11111111-1111-1111-1111-111111111111")
        );
        fs::remove_dir_all(&paths.home).unwrap();
    }

    fn serve_tenant(agent_id: Option<&str>) -> String {
        use std::io::{Read, Write};
        use std::net::TcpListener;
        use std::thread;
        use std::time::Duration;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let agent = agent_id.map(str::to_string);
        thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let mut buf = [0u8; 2048];
            let _ = stream.read(&mut buf);
            let body = match agent {
                Some(agent) => {
                    format!(r#"{{"tenant_id":"local","agent_id":"{agent}","key_scope":"agent"}}"#)
                }
                None => r#"{"tenant_id":"local","agent_id":null,"key_scope":"tenant"}"#.into(),
            };
            let payload = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(payload.as_bytes());
        });
        format!("http://127.0.0.1:{port}")
    }

    #[test]
    fn reuse_requires_the_tool_agent_binding() {
        assert!(key_matches_tool_agent(Some("cursor"), ToolId::Cursor));
        assert!(!key_matches_tool_agent(Some("codex"), ToolId::Cursor));
        assert!(!key_matches_tool_agent(None, ToolId::Cursor));

        let matching = serve_tenant(Some("cursor"));
        assert!(key_reusable_for_tool(
            &matching,
            "lk_synthetic",
            ToolId::Cursor
        ));

        let other = serve_tenant(Some("codex"));
        assert!(!key_reusable_for_tool(
            &other,
            "lk_synthetic",
            ToolId::Cursor
        ));

        let admin = serve_tenant(None);
        assert!(!key_reusable_for_tool(
            &admin,
            "lk_synthetic",
            ToolId::Cursor
        ));
    }

    #[cfg(unix)]
    #[test]
    fn rewrite_follows_a_symlinked_config() {
        let paths = temp_paths();
        let target = paths.home.join("real-mcp.json");
        fs::write(&target, "{\"mcpServers\":{}}\n").unwrap();
        fs::create_dir_all(paths.cursor_mcp.parent().unwrap()).unwrap();
        std::os::unix::fs::symlink(&target, &paths.cursor_mcp).unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &sample_target()).unwrap();
        assert!(fs::symlink_metadata(&paths.cursor_mcp)
            .unwrap()
            .file_type()
            .is_symlink());
        let written = fs::read_to_string(&target).unwrap();
        assert!(written.contains("lk_synthetic"));
        assert!(json_has_pesto(&written));
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[test]
    fn claude_desktop_merge_keeps_other_servers_and_never_writes_http_fields() {
        let existing = r#"{
          "mcpServers": {
            "filesystem": { "command": "npx", "args": ["-y", "files"] }
          }
        }"#;
        let merged =
            merge_json_mcp_servers(existing, claude_desktop_entry(&sample_target())).unwrap();
        let value: Value = serde_json::from_str(&merged).unwrap();
        assert_eq!(value["mcpServers"]["filesystem"]["command"], "npx");
        assert_eq!(value["mcpServers"]["pesto"]["command"], "npx");
        assert!(value["mcpServers"]["pesto"].get("url").is_none());
        assert!(value["mcpServers"]["pesto"].get("type").is_none());
        assert_eq!(
            value["mcpServers"]["pesto"]["env"]["PESTO_API_KEY"],
            "lk_synthetic"
        );
        let paths = temp_paths();
        fs::create_dir_all(paths.claude_desktop.parent().unwrap()).unwrap();
        fs::write(&paths.claude_desktop, existing).unwrap();
        apply_tool_config(ToolId::ClaudeDesktop, &paths, &sample_target()).unwrap();
        let written = fs::read_to_string(&paths.claude_desktop).unwrap();
        assert!(written.contains("filesystem"));
        assert!(!written.contains("\"url\""));
        assert!(disconnect_tool(ToolId::ClaudeDesktop, &paths).unwrap());
        let after: Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_desktop).unwrap()).unwrap();
        assert!(after["mcpServers"].get("pesto").is_none());
        assert_eq!(after["mcpServers"]["filesystem"]["command"], "npx");
        fs::remove_dir_all(&paths.home).unwrap();
    }
}
