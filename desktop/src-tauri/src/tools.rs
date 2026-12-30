//! Connect local AI tools from the desktop app.
//!
//! Uses the same connect, disconnect, and status logic as `pesto connect`.

use crate::commands::active_connection;
use crate::profiles::DesktopState;
use pesto::connect::{
    connect_tool, desktop_app_tools, disconnect_tool, tool_connected, tool_installed,
    tool_status_label, ConnectPaths, ToolId,
};
use serde::Serialize;
use tauri::State;

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AiToolStatus {
    pub id: String,
    pub name: String,
    pub status: String,
    pub installed: bool,
    pub connected: bool,
    pub config_path: String,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AiToolChange {
    pub id: String,
    pub name: String,
    pub status: String,
    pub restart: Option<String>,
    pub config_path: String,
}

fn parse_app_tool(raw: &str) -> Result<ToolId, String> {
    let tool = ToolId::parse(raw)?;
    if desktop_app_tools().contains(&tool) {
        Ok(tool)
    } else {
        Err("Choose Claude Code, Claude Desktop, Cursor, or Codex.".into())
    }
}

fn config_path_for(tool: ToolId, paths: &ConnectPaths) -> String {
    match tool {
        ToolId::ClaudeCode => paths.claude_json.display().to_string(),
        ToolId::ClaudeDesktop => paths.claude_desktop.display().to_string(),
        ToolId::Cursor => paths.cursor_mcp.display().to_string(),
        ToolId::Codex => paths.codex_toml.display().to_string(),
        ToolId::GrokBot => paths.grok_bot_snippet().display().to_string(),
        ToolId::Generic => paths.generic_snippet().display().to_string(),
    }
}

pub fn list_tools_at(paths: &ConnectPaths) -> Vec<AiToolStatus> {
    desktop_app_tools()
        .into_iter()
        .map(|tool| AiToolStatus {
            id: tool.as_str().into(),
            name: tool.display_name().into(),
            status: tool_status_label(tool, paths).into(),
            installed: tool_installed(tool, paths),
            connected: tool_connected(tool, paths),
            config_path: config_path_for(tool, paths),
        })
        .collect()
}

pub fn connect_tool_at(
    tool: ToolId,
    paths: &ConnectPaths,
    base_url: &str,
    admin_key: &str,
) -> Result<AiToolChange, String> {
    let outcome = connect_tool(tool, paths, base_url, admin_key, None, false)?;
    Ok(AiToolChange {
        id: tool.as_str().into(),
        name: tool.display_name().into(),
        status: tool_status_label(tool, paths).into(),
        restart: outcome.restart.map(str::to_string),
        config_path: outcome.path.display().to_string(),
    })
}

pub fn disconnect_tool_at(tool: ToolId, paths: &ConnectPaths) -> Result<AiToolChange, String> {
    if disconnect_tool(tool, paths)? {
        Ok(AiToolChange {
            id: tool.as_str().into(),
            name: tool.display_name().into(),
            status: tool_status_label(tool, paths).into(),
            restart: restart_sentence_after_disconnect(tool),
            config_path: config_path_for(tool, paths),
        })
    } else {
        Err(format!("{} is not connected.", tool.display_name()))
    }
}

fn restart_sentence_after_disconnect(tool: ToolId) -> Option<String> {
    pesto::connect::restart_sentence(tool)
        .map(|sentence| sentence.replace("to start using Pesto.", "to finish disconnecting Pesto."))
}

fn plain_connect_error(error: String) -> String {
    let lower = error.to_lowercase();
    if lower.contains("tenant-admin") {
        "This key cannot connect tools. Use the main key for this host.".into()
    } else if lower.contains("mcp") {
        "Pesto wrote the connection, but the tool could not be checked. Try again.".into()
    } else {
        error
    }
}

#[tauri::command]
pub fn list_ai_tools() -> Result<Vec<AiToolStatus>, String> {
    Ok(list_tools_at(&ConnectPaths::from_env()))
}

#[tauri::command]
pub async fn connect_ai_tool(
    state: State<'_, DesktopState>,
    tool: String,
) -> Result<AiToolChange, String> {
    let tool = parse_app_tool(&tool)?;
    let (profile, key) = active_connection(&state)?;
    let base_url = profile.base_url.clone();
    tauri::async_runtime::spawn_blocking(move || {
        connect_tool_at(tool, &ConnectPaths::from_env(), &base_url, &key)
            .map_err(plain_connect_error)
    })
    .await
    .map_err(|_| "Could not connect that tool. Try again.".to_string())?
}

#[tauri::command]
pub fn disconnect_ai_tool(tool: String) -> Result<AiToolChange, String> {
    disconnect_tool_at(parse_app_tool(&tool)?, &ConnectPaths::from_env())
}

pub fn tool_download_url(tool: ToolId) -> Result<&'static str, String> {
    match tool {
        ToolId::ClaudeCode => Ok("https://code.claude.com/docs/en/setup"),
        ToolId::ClaudeDesktop => Ok("https://claude.ai/download"),
        ToolId::Cursor => Ok("https://cursor.com/download"),
        ToolId::Codex => Ok("https://developers.openai.com/codex/cli"),
        ToolId::GrokBot | ToolId::Generic => {
            Err("Choose Claude Code, Claude Desktop, Cursor, or Codex.".into())
        }
    }
}

fn open_url(url: &str) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = std::process::Command::new("open");
        command.arg(url);
        command
    };
    #[cfg(target_os = "windows")]
    let mut command = {
        let mut command = std::process::Command::new("cmd");
        command.args(["/C", "start", "", url]);
        command
    };
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let mut command = {
        let mut command = std::process::Command::new("xdg-open");
        command.arg(url);
        command
    };
    command
        .spawn()
        .map(|_| ())
        .map_err(|_| "Could not open the download page.".to_string())
}

#[tauri::command]
pub fn open_tool_page(tool: String) -> Result<(), String> {
    open_url(tool_download_url(parse_app_tool(&tool)?)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use pesto::connect::{apply_tool_config, json_has_pesto, merge_json_mcp_servers, McpTarget};
    use serde_json::Value;
    use std::fs;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::thread;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    fn temp_paths() -> ConnectPaths {
        let dir = std::env::temp_dir().join(format!(
            "pesto-desktop-tools-{}-{}",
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

    fn serve_connect_host() -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        thread::spawn(move || {
            for _ in 0..32 {
                let Ok((mut stream, _)) = listener.accept() else {
                    break;
                };
                stream
                    .set_read_timeout(Some(Duration::from_secs(5)))
                    .unwrap();
                let mut buf = [0u8; 4096];
                let n = stream.read(&mut buf).unwrap_or(0);
                let request = String::from_utf8_lossy(&buf[..n]);
                let (status, body) = if request.starts_with("GET /tenant") {
                    (
                        "200 OK",
                        r#"{"tenant_id":"local","agent_id":null,"key_scope":"tenant"}"#,
                    )
                } else if request.starts_with("POST /keys") {
                    ("200 OK", r#"{"api_key":"lk_tool_key"}"#)
                } else if request.starts_with("POST /mcp") {
                    (
                        "200 OK",
                        r#"{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05"}}"#,
                    )
                } else {
                    ("404 Not Found", r#"{"detail":"missing"}"#)
                };
                let payload = format!(
                    "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(payload.as_bytes());
            }
        });
        format!("http://127.0.0.1:{port}")
    }

    #[test]
    fn status_reports_mixed_install_and_connection_states() {
        let paths = temp_paths();
        fs::create_dir_all(paths.home.join(".cursor")).unwrap();
        fs::write(
            &paths.cursor_mcp,
            r#"{"mcpServers":{"pesto":{"url":"http://127.0.0.1:18080/mcp/"}}}"#,
        )
        .unwrap();
        fs::create_dir_all(paths.home.join(".claude")).unwrap();
        let rows = list_tools_at(&paths);
        let by_id = |id: &str| rows.iter().find(|row| row.id == id).unwrap();
        assert_eq!(by_id("cursor").status, "Connected");
        assert_eq!(by_id("claude-code").status, "Not connected");
        assert_eq!(by_id("codex").status, "Not installed");
        assert_eq!(by_id("claude-desktop").status, "Not installed");
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[test]
    fn connect_and_disconnect_keep_other_entries() {
        let paths = temp_paths();
        fs::write(
            &paths.claude_json,
            r#"{"mcpServers":{"keep":{"type":"http","url":"https://example.com/mcp"}},"projects":{}}"#,
        )
        .unwrap();
        fs::create_dir_all(paths.cursor_mcp.parent().unwrap()).unwrap();
        fs::write(
            &paths.cursor_mcp,
            r#"{"mcpServers":{"linear":{"url":"https://mcp.linear.app/sse"}}}"#,
        )
        .unwrap();
        fs::create_dir_all(paths.claude_desktop.parent().unwrap()).unwrap();
        fs::write(
            &paths.claude_desktop,
            r#"{"mcpServers":{"filesystem":{"command":"npx","args":["-y","files"]}}}"#,
        )
        .unwrap();
        fs::create_dir_all(paths.codex_toml.parent().unwrap()).unwrap();
        fs::write(
            &paths.codex_toml,
            "model = \"gpt-5.4\"\n\n[mcp_servers.docs]\nurl = \"https://mcp.example.com/mcp\"\n",
        )
        .unwrap();

        let host = serve_connect_host();
        for tool in desktop_app_tools() {
            let change = connect_tool_at(tool, &paths, &host, "lk_admin_key").unwrap();
            assert_eq!(change.status, "Connected");
            assert!(change.restart.unwrap().contains("Restart"));
        }

        let claude: Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_json).unwrap()).unwrap();
        assert_eq!(
            claude["mcpServers"]["keep"]["url"],
            "https://example.com/mcp"
        );
        assert!(claude["projects"].is_object());
        assert!(json_has_pesto(
            &fs::read_to_string(&paths.claude_json).unwrap()
        ));

        let cursor: Value =
            serde_json::from_str(&fs::read_to_string(&paths.cursor_mcp).unwrap()).unwrap();
        assert_eq!(
            cursor["mcpServers"]["linear"]["url"],
            "https://mcp.linear.app/sse"
        );

        let desktop = fs::read_to_string(&paths.claude_desktop).unwrap();
        let desktop_json: Value = serde_json::from_str(&desktop).unwrap();
        assert_eq!(desktop_json["mcpServers"]["filesystem"]["command"], "npx");
        assert!(desktop_json["mcpServers"]["pesto"].get("url").is_none());
        assert!(desktop_json["mcpServers"]["pesto"].get("type").is_none());

        let codex = fs::read_to_string(&paths.codex_toml).unwrap();
        assert!(codex.contains("model = \"gpt-5.4\""));
        assert!(codex.contains("[mcp_servers.docs]"));
        assert!(codex.contains("[mcp_servers.pesto]"));

        for tool in desktop_app_tools() {
            disconnect_tool_at(tool, &paths).unwrap();
        }
        let claude_after: Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_json).unwrap()).unwrap();
        assert!(claude_after["mcpServers"].get("pesto").is_none());
        assert_eq!(
            claude_after["mcpServers"]["keep"]["url"],
            "https://example.com/mcp"
        );
        let cursor_after: Value =
            serde_json::from_str(&fs::read_to_string(&paths.cursor_mcp).unwrap()).unwrap();
        assert!(cursor_after["mcpServers"].get("pesto").is_none());
        assert_eq!(
            cursor_after["mcpServers"]["linear"]["url"],
            "https://mcp.linear.app/sse"
        );
        let desktop_after: Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_desktop).unwrap()).unwrap();
        assert!(desktop_after["mcpServers"].get("pesto").is_none());
        assert_eq!(desktop_after["mcpServers"]["filesystem"]["command"], "npx");
        let codex_after = fs::read_to_string(&paths.codex_toml).unwrap();
        assert!(!codex_after.contains("[mcp_servers.pesto]"));
        assert!(codex_after.contains("[mcp_servers.docs]"));
        fs::remove_dir_all(&paths.home).unwrap();
    }

    #[test]
    fn download_pages_are_limited_to_the_four_tools() {
        assert_eq!(
            tool_download_url(ToolId::ClaudeCode).unwrap(),
            "https://code.claude.com/docs/en/setup"
        );
        assert_eq!(
            tool_download_url(ToolId::ClaudeDesktop).unwrap(),
            "https://claude.ai/download"
        );
        assert_eq!(
            tool_download_url(ToolId::Cursor).unwrap(),
            "https://cursor.com/download"
        );
        assert_eq!(
            tool_download_url(ToolId::Codex).unwrap(),
            "https://developers.openai.com/codex/cli"
        );
        assert!(tool_download_url(ToolId::Generic).is_err());
    }

    #[test]
    fn apply_still_keeps_unrelated_json_servers() {
        let merged = merge_json_mcp_servers(
            r#"{"mcpServers":{"other":{"command":"npx"}}}"#,
            serde_json::json!({"url":"http://127.0.0.1:18080/mcp/"}),
        )
        .unwrap();
        assert!(merged.contains("other"));
        let paths = temp_paths();
        apply_tool_config(ToolId::Cursor, &paths, &sample_target()).unwrap();
        assert!(tool_connected(ToolId::Cursor, &paths));
        fs::remove_dir_all(&paths.home).unwrap();
    }
}
