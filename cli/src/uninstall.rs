//! Remove a client-only Pesto install from this computer.
//!
//! Disconnect reuses the same tool cleanup as `pesto disconnect`. Host files
//! and other apps' settings stay in place.

use crate::connect::{disconnect_tool, tool_connected, ConnectPaths, ToolId};
use crate::{config_path, home_dir, KEYCHAIN_ACCOUNT, KEYCHAIN_SERVICE};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const TOOLS: [ToolId; 6] = [
    ToolId::ClaudeCode,
    ToolId::ClaudeDesktop,
    ToolId::Codex,
    ToolId::Cursor,
    ToolId::Generic,
    ToolId::GrokBot,
];

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct UninstallPlan {
    pub dry_run: bool,
}

pub fn parse_uninstall_args<I>(args: I) -> Result<UninstallPlan, String>
where
    I: IntoIterator<Item = String>,
{
    let mut plan = UninstallPlan::default();
    for arg in args {
        match arg.as_str() {
            "--dry-run" => plan.dry_run = true,
            other => {
                return Err(format!(
                    "Unknown option {other}. Usage: pesto uninstall [--dry-run]"
                ))
            }
        }
    }
    Ok(plan)
}

pub fn pesto_cli_is_pesto(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    let help = Command::new(path)
        .arg("--help")
        .output()
        .ok()
        .map(|out| {
            String::from_utf8_lossy(&out.stdout).into_owned()
                + &String::from_utf8_lossy(&out.stderr)
        })
        .unwrap_or_default();
    let version = Command::new(path)
        .arg("version")
        .output()
        .ok()
        .map(|out| String::from_utf8_lossy(&out.stdout).into_owned())
        .unwrap_or_default();
    help.contains("Pesto client") || version.trim().starts_with("pesto ")
}

pub fn cli_candidates(home: &Path, current: Option<&Path>) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    if let Some(current) = current {
        paths.push(current.to_path_buf());
    }
    paths.push(home.join(".local/bin/pesto"));
    paths.push(PathBuf::from("/usr/local/bin/pesto"));
    paths
}

pub fn uninstall_client(plan: &UninstallPlan) -> Result<(), String> {
    let paths = ConnectPaths::from_env();
    uninstall_client_at(
        plan,
        &paths,
        &config_path(),
        std::env::current_exe().ok().as_deref(),
        true,
    )
}

pub fn uninstall_client_at(
    plan: &UninstallPlan,
    paths: &ConnectPaths,
    config: &Path,
    current_exe: Option<&Path>,
    touch_keychain: bool,
) -> Result<(), String> {
    for tool in TOOLS {
        if !tool_connected(tool, paths) {
            continue;
        }
        if plan.dry_run {
            println!("dry-run: would disconnect {}", tool.as_str());
            continue;
        }
        if disconnect_tool(tool, paths)? {
            println!("Removed Pesto from {}.", tool.as_str());
        }
    }
    remove_file(config, plan.dry_run, "client config")?;
    for snippet in [paths.generic_snippet(), paths.grok_bot_snippet()] {
        remove_file(&snippet, plan.dry_run, "MCP snippet")?;
    }
    if touch_keychain && !plan.dry_run {
        let _ = keyring::Entry::new(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
            .and_then(|entry| entry.delete_credential());
    } else if plan.dry_run {
        println!("dry-run: would remove the saved client key");
    }
    let mut seen = Vec::new();
    for candidate in cli_candidates(&paths.home, current_exe) {
        if seen.iter().any(|item| item == &candidate) {
            continue;
        }
        seen.push(candidate.clone());
        if !pesto_cli_is_pesto(&candidate) {
            continue;
        }
        if plan.dry_run {
            println!("dry-run: would remove {}", candidate.display());
        } else if candidate.is_file() {
            fs::remove_file(&candidate)
                .map_err(|_| format!("Cannot remove {}", candidate.display()))?;
            println!("Removed {}.", candidate.display());
        }
    }
    if plan.dry_run {
        println!("dry-run: client uninstall plan complete");
    } else {
        println!("Pesto client is removed from this computer.");
    }
    Ok(())
}

fn remove_file(path: &Path, dry_run: bool, label: &str) -> Result<(), String> {
    if !path.is_file() {
        return Ok(());
    }
    if dry_run {
        println!("dry-run: would remove {label} {}", path.display());
        return Ok(());
    }
    fs::remove_file(path).map_err(|_| format!("Cannot remove {}", path.display()))?;
    Ok(())
}

pub fn client_config_path_for(home: &Path) -> PathBuf {
    home.join(".config/pesto/client.json")
}

pub fn default_home() -> PathBuf {
    home_dir()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::connect::{apply_tool_config, McpTarget};
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_home() -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "pesto-uninstall-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(dir.join(".config/pesto")).unwrap();
        fs::create_dir_all(dir.join(".cursor")).unwrap();
        fs::create_dir_all(dir.join(".codex")).unwrap();
        fs::create_dir_all(dir.join(".local/bin")).unwrap();
        dir
    }

    fn paths_for(home: &Path) -> ConnectPaths {
        ConnectPaths {
            home: home.to_path_buf(),
            claude_json: home.join(".claude.json"),
            claude_desktop: crate::connect::claude_desktop_config_path(home),
            codex_toml: home.join(".codex/config.toml"),
            cursor_mcp: home.join(".cursor/mcp.json"),
            pesto_dir: home.join(".config/pesto"),
        }
    }

    fn target() -> McpTarget {
        McpTarget {
            url: "http://127.0.0.1:18080/mcp/".into(),
            api_key: "lk_synthetic_uninstall".into(),
            namespace_id: None,
        }
    }

    #[test]
    fn parse_accepts_dry_run_only() {
        assert!(parse_uninstall_args(["--dry-run".into()]).unwrap().dry_run);
        assert!(parse_uninstall_args(["--delete-memories".into()]).is_err());
    }

    #[test]
    fn uninstall_removes_only_pesto_connect_entries_and_client_files() {
        let home = temp_home();
        let paths = paths_for(&home);
        fs::write(
            &paths.claude_json,
            r#"{"mcpServers":{"keep":{"type":"http","url":"https://example.com/mcp"}}}"#,
        )
        .unwrap();
        fs::create_dir_all(paths.claude_desktop.parent().unwrap()).unwrap();
        fs::write(
            &paths.claude_desktop,
            r#"{"mcpServers":{"keep-desktop":{"command":"npx"}}}"#,
        )
        .unwrap();
        apply_tool_config(ToolId::ClaudeCode, &paths, &target()).unwrap();
        apply_tool_config(ToolId::ClaudeDesktop, &paths, &target()).unwrap();
        apply_tool_config(ToolId::Codex, &paths, &target()).unwrap();
        apply_tool_config(ToolId::Cursor, &paths, &target()).unwrap();
        let config = client_config_path_for(&home);
        fs::write(&config, r#"{"base_url":"http://127.0.0.1:18080"}"#).unwrap();
        fs::write(home.join(".config/pesto/host-api-key"), "lk_host_stays\n").unwrap();
        let foreign = home.join(".local/bin/pesto");
        fs::write(&foreign, "#!/bin/sh\necho not-pesto\n").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mut perms = fs::metadata(&foreign).unwrap().permissions();
            perms.set_mode(0o755);
            fs::set_permissions(&foreign, perms).unwrap();
        }

        uninstall_client_at(
            &UninstallPlan { dry_run: false },
            &paths,
            &config,
            None,
            false,
        )
        .unwrap();

        let claude: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_json).unwrap()).unwrap();
        assert!(claude["mcpServers"].get("pesto").is_none());
        assert_eq!(
            claude["mcpServers"]["keep"]["url"],
            "https://example.com/mcp"
        );
        let desktop: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&paths.claude_desktop).unwrap()).unwrap();
        assert!(desktop["mcpServers"].get("pesto").is_none());
        assert_eq!(desktop["mcpServers"]["keep-desktop"]["command"], "npx");
        assert!(!config.exists());
        assert!(home.join(".config/pesto/host-api-key").exists());
        assert!(foreign.exists());
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn dry_run_leaves_client_files_in_place() {
        let home = temp_home();
        let paths = paths_for(&home);
        apply_tool_config(ToolId::Cursor, &paths, &target()).unwrap();
        let config = client_config_path_for(&home);
        fs::write(&config, r#"{"base_url":"http://127.0.0.1:18080"}"#).unwrap();
        uninstall_client_at(
            &UninstallPlan { dry_run: true },
            &paths,
            &config,
            None,
            false,
        )
        .unwrap();
        assert!(config.exists());
        assert!(tool_connected(ToolId::Cursor, &paths));
        fs::remove_dir_all(home).unwrap();
    }
}
