//! Lite Pesto client. It talks to a host and stores the API key in the OS keychain.
use pesto::connect::{
    apply_tool_config, choose_namespace, disconnect_tool, discover_local_host, existing_tool_key,
    existing_tool_namespace, format_status_line, grant_space_agent, grok_bot_instructions,
    host_healthy, key_reusable_for_tool, mcp_url, mint_tool_key, parse_connect_args,
    parse_disconnect_args, pick_tools_interactively, read_host_key_file, redacted_snippet,
    resolve_space, tenant_scope, tool_connected, verify_mcp, ConnectPaths, McpTarget, ToolId,
};
use pesto::{
    config_path, health_is_pesto, help_text, http_namespace_create, http_namespace_list,
    http_purge, http_receipt, http_search, http_undo, import_error, load_config, memory_body,
    nonempty_agent, normalize_url, pack_wiki, parse_namespace_args, parse_purge_args,
    parse_receipt_args, parse_search_args, parse_undo_args, save_config, valid_key, ClientConfig,
    NamespaceCommand, KEYCHAIN_ACCOUNT, KEYCHAIN_SERVICE,
};
use reqwest::blocking::{multipart, Client};
use reqwest::StatusCode;
use std::io::{self, Read};
use std::path::Path;
use std::time::Duration;

fn main() {
    let mut args = std::env::args().skip(1);
    let command = args.next().unwrap_or_else(|| "help".into());
    let result = match command.as_str() {
        "login" => login(args),
        "connect" => connect_cmd(args),
        "disconnect" => disconnect_cmd(args),
        "uninstall" => uninstall_cmd(args),
        "send" => send(args),
        "search" => search(args),
        "receipt" => receipt(args),
        "undo" => undo(args),
        "purge" => purge(args),
        "namespace" => namespace(args),
        "import" => import(args),
        "status" => status(),
        "version" | "--version" | "-V" => {
            println!("pesto {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        "help" | "--help" | "-h" => {
            print_help();
            Ok(())
        }
        other => Err(format!("Unknown command {other}. Run pesto help.")),
    };
    if let Err(error) = result {
        eprintln!("{error}");
        std::process::exit(1);
    }
}

fn print_help() {
    println!("{}", help_text());
}

fn client() -> Result<Client, String> {
    Client::builder()
        .timeout(Duration::from_secs(120))
        .connect_timeout(Duration::from_secs(10))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|_| "Cannot prepare the HTTP client".into())
}

fn login(mut args: impl Iterator<Item = String>) -> Result<(), String> {
    let url = normalize_url(&args.next().ok_or("Usage: pesto login <url>")?)?;
    let http = client()?;
    let health = http
        .get(format!("{url}/health"))
        .send()
        .map_err(|_| "Cannot reach the host. Check the URL and Tailscale.".to_string())?;
    let health_body = health
        .text()
        .map_err(|_| "The host did not return a health response")?;
    if !health_is_pesto(&health_body) {
        return Err("That URL did not respond as a Pesto host".into());
    }
    let key = read_key()?;
    if !valid_key(&key) {
        return Err("Enter a Pesto API key".into());
    }
    let tenant = http
        .get(format!("{url}/tenant"))
        .header("X-API-Key", &key)
        .send()
        .map_err(|_| "Cannot check the API key with the host")?;
    if tenant.status() == StatusCode::UNAUTHORIZED {
        return Err("The host rejected that API key".into());
    }
    if !tenant.status().is_success() {
        return Err(format!("The host returned {}", tenant.status()));
    }
    save_config(&config_path(), &ClientConfig { base_url: url })?;
    keyring::Entry::new(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
        .and_then(|entry| entry.set_password(&key))
        .map_err(|_| {
            "OS keychain is unavailable. On Linux, start a Secret Service such as GNOME Keyring."
                .to_string()
        })?;
    println!("Saved the host. The API key is in the OS keychain.");
    Ok(())
}

fn read_key() -> Result<String, String> {
    if std::io::IsTerminal::is_terminal(&io::stdin()) {
        return rpassword::prompt_password("API key: ")
            .map_err(|_| "Cannot read the API key".into());
    }
    let mut line = String::new();
    io::stdin()
        .read_line(&mut line)
        .map_err(|_| "Cannot read the API key")?;
    Ok(line.trim().to_string())
}

fn saved() -> Result<(ClientConfig, String), String> {
    let config = load_config(&config_path())?;
    let key = keyring::Entry::new(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
        .and_then(|entry| entry.get_password())
        .map_err(|_| "OS keychain is unavailable. Run pesto login again.".to_string())?;
    if !valid_key(&key) {
        return Err("The saved API key is invalid. Run pesto login again.".into());
    }
    Ok((config, key))
}

fn connect_host() -> Result<(String, String), String> {
    if let Ok((config, key)) = saved() {
        host_healthy(&config.base_url)?;
        return Ok((config.base_url, key));
    }
    let paths = ConnectPaths::from_env();
    let url = std::env::var("PESTO_URL")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .map(|value| normalize_url(&value))
        .transpose()?
        .or_else(discover_local_host)
        .ok_or("Run pesto login <url> first, or start a local host.")?;
    host_healthy(&url)?;
    let key = std::env::var("PESTO_API_KEY")
        .ok()
        .filter(|value| valid_key(value))
        .or_else(|| read_host_key_file(&paths))
        .ok_or("Run pesto login <url> first, or set PESTO_API_KEY.")?;
    Ok((url, key))
}

fn connect_cmd(args: impl Iterator<Item = String>) -> Result<(), String> {
    let parsed = parse_connect_args(args)?;
    let paths = ConnectPaths::from_env();
    if parsed.list {
        return list_connect(&paths);
    }
    let (base_url, admin_key) = connect_host()?;
    let (_, bound_agent) = tenant_scope(&base_url, &admin_key)?;
    if bound_agent.is_some() {
        return Err(
            "Connect needs a tenant-admin key so each tool can get its own agent key.".into(),
        );
    }
    let space = if let Some(name) = parsed.space.as_deref() {
        Some(resolve_space(&base_url, &admin_key, name)?)
    } else {
        None
    };
    let mut tools = parsed.tools;
    if tools.is_empty() {
        if parsed.yes {
            tools = pesto::connect::detected_writable_tools(&paths);
            if tools.is_empty() {
                return Err(
                    "No supported tools were detected. Name a tool, or pass generic.".into(),
                );
            }
        } else if io::IsTerminal::is_terminal(&io::stdin()) {
            tools = pick_tools_interactively(&paths)?;
        } else {
            return Err(
                "Name the tools to connect, or pass --yes to connect detected tools.".into(),
            );
        }
    } else if !parsed.yes && io::IsTerminal::is_terminal(&io::stdin()) {
        let names = tools
            .iter()
            .map(|tool| tool.as_str())
            .collect::<Vec<_>>()
            .join(", ");
        let answer = pesto::connect::prompt_line(&format!("Connect {names}? [Y/n] "))?;
        if matches!(answer.to_ascii_lowercase().as_str(), "n" | "no") {
            println!("No tools were changed.");
            return Ok(());
        }
    }
    if tools.is_empty() {
        println!("No tools were selected.");
        return Ok(());
    }
    for tool in tools {
        connect_one(
            tool,
            &paths,
            &base_url,
            &admin_key,
            space.as_ref(),
            parsed.clear_space,
        )?;
    }
    Ok(())
}

fn connect_one(
    tool: ToolId,
    paths: &ConnectPaths,
    base_url: &str,
    admin_key: &str,
    space: Option<&(String, String, String)>,
    clear_space: bool,
) -> Result<(), String> {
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
    match tool {
        ToolId::GrokBot => {
            println!(
                "{}",
                grok_bot_instructions(
                    &target.url,
                    &written,
                    space.map(|(_, name, _)| name.as_str())
                )
            );
        }
        ToolId::Generic => {
            println!("Wrote a generic MCP snippet to {}.", written.display());
            println!("{}", redacted_snippet(&target));
        }
        other => {
            println!(
                "Connected {}. Config: {}. MCP initialize succeeded.",
                other.as_str(),
                written.display()
            );
        }
    }
    if let Some((_, name, _)) = space {
        println!("Default Space: {name}");
    }
    Ok(())
}

fn list_connect(paths: &ConnectPaths) -> Result<(), String> {
    let host = connect_host().ok();
    for tool in [
        ToolId::ClaudeCode,
        ToolId::Codex,
        ToolId::Cursor,
        ToolId::GrokBot,
        ToolId::Generic,
    ] {
        let verified = match (&host, existing_tool_key(tool, paths)) {
            (Some((url, _)), Some(key)) if tool_connected(tool, paths) => {
                Some(verify_mcp(url, &key, None).is_ok())
            }
            _ => None,
        };
        println!("{}", format_status_line(tool, paths, verified));
    }
    Ok(())
}

fn uninstall_cmd(args: impl Iterator<Item = String>) -> Result<(), String> {
    let plan = pesto::uninstall::parse_uninstall_args(args)?;
    pesto::uninstall::uninstall_client(&plan)
}

fn disconnect_cmd(args: impl Iterator<Item = String>) -> Result<(), String> {
    let tool = parse_disconnect_args(args)?;
    let paths = ConnectPaths::from_env();
    if disconnect_tool(tool, &paths)? {
        println!("Removed Pesto from {}.", tool.as_str());
        if tool == ToolId::GrokBot {
            println!("Remove the pesto connector in Grok Bot if it is still installed.");
        }
        Ok(())
    } else {
        Err(format!("Pesto is not connected in {}.", tool.as_str()))
    }
}

fn search(args: impl Iterator<Item = String>) -> Result<(), String> {
    let request = parse_search_args(args)?;
    let (config, key) = saved()?;
    println!("{}", http_search(&config.base_url, &key, &request)?);
    Ok(())
}

fn receipt(args: impl Iterator<Item = String>) -> Result<(), String> {
    let memory_id = parse_receipt_args(args)?;
    let (config, key) = saved()?;
    println!("{}", http_receipt(&config.base_url, &key, memory_id)?);
    Ok(())
}

fn undo(args: impl Iterator<Item = String>) -> Result<(), String> {
    let command = parse_undo_args(args)?;
    let (config, key) = saved()?;
    println!("{}", http_undo(&config.base_url, &key, &command)?);
    Ok(())
}

fn purge(args: impl Iterator<Item = String>) -> Result<(), String> {
    let (memory_id, reason) = parse_purge_args(args)?;
    let (config, key) = saved()?;
    println!(
        "{}",
        http_purge(&config.base_url, &key, memory_id, &reason)?
    );
    Ok(())
}

fn namespace(args: impl Iterator<Item = String>) -> Result<(), String> {
    let command = parse_namespace_args(args)?;
    let (config, key) = saved()?;
    let text = match command {
        NamespaceCommand::List => http_namespace_list(&config.base_url, &key)?,
        NamespaceCommand::Create(create) => http_namespace_create(&config.base_url, &key, &create)?,
    };
    println!("{text}");
    Ok(())
}

fn send(args: impl Iterator<Item = String>) -> Result<(), String> {
    let (agent, namespace, words) = split_flags(args)?;
    let (config, key) = saved()?;
    let content = if words.is_empty() {
        let mut buffer = String::new();
        io::stdin()
            .read_to_string(&mut buffer)
            .map_err(|_| "Cannot read the memory from stdin")?;
        buffer
    } else {
        words.join(" ")
    };
    let body = memory_body(&content, agent.as_deref(), namespace.as_deref())?;
    let response = client()?
        .post(format!("{}/memories", config.base_url))
        .header("X-API-Key", key)
        .json(&body)
        .send()
        .map_err(|_| "Cannot send the memory to the host")?;
    if response.status() == StatusCode::ACCEPTED {
        println!("Sent. The host queued the memory.");
        Ok(())
    } else {
        Err(format!("The host returned {}", response.status()))
    }
}

fn import(args: impl Iterator<Item = String>) -> Result<(), String> {
    let mut args = args.peekable();
    let directory = args
        .next()
        .filter(|value| !value.starts_with("--"))
        .ok_or("Usage: pesto import <wiki-dir> --namespace ID")?;
    let (agent, namespace, extra) = split_flags(args)?;
    if !extra.is_empty() {
        return Err("Unexpected import arguments".into());
    }
    let namespace = namespace.ok_or("Pass --namespace ID")?;
    let dry_run = std::env::args().any(|arg| arg == "--dry-run");
    let lenient = std::env::args().any(|arg| arg == "--lenient");
    let (config, key) = saved()?;
    let bytes = pack_wiki(Path::new(&directory))?;
    let part = multipart::Part::bytes(bytes)
        .file_name("wiki.tar.gz")
        .mime_str("application/gzip")
        .map_err(|_| "Cannot prepare the wiki upload")?;
    let mut form = multipart::Form::new()
        .part("archive", part)
        .text("namespace_id", namespace)
        .text("lenient", if lenient { "true" } else { "false" })
        .text("dry_run", if dry_run { "true" } else { "false" });
    if let Some(agent) = nonempty_agent(agent.as_deref()) {
        form = form.text("agent_id", agent);
    }
    let response = client()?
        .post(format!("{}/wiki/import", config.base_url))
        .header("X-API-Key", key)
        .multipart(form)
        .send()
        .map_err(|_| "Cannot upload the wiki to the host")?;
    let status = response.status();
    let body = response.text().unwrap_or_default();
    if status.is_success() {
        println!("{}", redact_keys(&body));
        Ok(())
    } else {
        Err(import_error(&status.to_string(), &body))
    }
}

fn status() -> Result<(), String> {
    let (config, key) = saved()?;
    let http = client()?;
    let health = http
        .get(format!("{}/health", config.base_url))
        .send()
        .map_err(|_| "Cannot reach the host".to_string())?;
    let health_body = health.text().unwrap_or_default();
    if !health_is_pesto(&health_body) {
        return Err("The host health check did not look like Pesto".into());
    }
    println!("Host {} is up.", config.base_url);
    let service = http
        .get(format!("{}/status", config.base_url))
        .header("X-API-Key", &key)
        .send()
        .map_err(|_| "Cannot read host status")?;
    match service.status() {
        StatusCode::OK => {
            println!("{}", redact_keys(&service.text().unwrap_or_default()));
            Ok(())
        }
        StatusCode::FORBIDDEN => {
            println!("This key cannot read service status. The host is still reachable.");
            Ok(())
        }
        other => Err(format!("The host returned {other}")),
    }
}

fn redact_keys(body: &str) -> String {
    body.split_whitespace()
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

type Flags = (Option<String>, Option<String>, Vec<String>);

fn split_flags(args: impl Iterator<Item = String>) -> Result<Flags, String> {
    let mut agent = None;
    let mut namespace = None;
    let mut words = Vec::new();
    let mut args = args.peekable();
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--agent" => {
                agent = Some(args.next().ok_or("Pass an agent id after --agent")?);
            }
            "--namespace" => {
                namespace = Some(args.next().ok_or("Pass a namespace id after --namespace")?);
            }
            "--dry-run" | "--lenient" => {}
            other if other.starts_with("--") => return Err(format!("Unknown option {other}")),
            other => words.push(other.to_string()),
        }
    }
    Ok((agent, namespace, words))
}
