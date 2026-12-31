pub mod archive;
pub mod commands;
pub mod host;
pub mod local_model;
pub mod profiles;
pub mod setup;
pub mod tools;
pub mod uninstall;

use std::net::Ipv4Addr;
use url::{Host, Url};

#[derive(Debug, PartialEq, Eq)]
pub enum Transport {
    Trusted,
    RequiresAcknowledgement,
}

/// Validate a server origin and classify whether plain HTTP needs acknowledgement.
pub fn classify_transport(input: &str) -> Result<Transport, &'static str> {
    let url = Url::parse(input).map_err(|_| "Invalid server URL")?;
    if !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err("Credentials, query strings, and fragments are not allowed");
    }
    if url.scheme() == "https" && url.host().is_some() {
        return Ok(Transport::Trusted);
    }
    if url.scheme() != "http" {
        return Err("Only HTTP and HTTPS are supported");
    }
    let trusted = match url.host() {
        Some(Host::Domain(host)) => host == "localhost" || host.ends_with(".ts.net"),
        Some(Host::Ipv4(ip)) => {
            ip == Ipv4Addr::LOCALHOST || (u32::from(ip) & 0xffc0_0000) == 0x6440_0000
        }
        _ => false,
    };
    Ok(if trusted {
        Transport::Trusted
    } else {
        Transport::RequiresAcknowledgement
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_supported_transports() {
        for url in [
            "http://localhost:8080",
            "http://127.0.0.1:8080",
            "http://host.ts.net",
            "http://100.64.0.1",
            "http://100.127.255.255",
            "https://example.com",
        ] {
            assert_eq!(classify_transport(url), Ok(Transport::Trusted));
        }
        for url in [
            "http://example.com",
            "http://100.128.0.1",
            "http://127.0.0.2",
            "http://ts.net",
        ] {
            assert_eq!(
                classify_transport(url),
                Ok(Transport::RequiresAcknowledgement)
            );
        }
        for url in [
            "ftp://example.com",
            "https://u:p@example.com",
            "http://localhost/?secret=x",
            "not a url",
        ] {
            assert!(classify_transport(url).is_err());
        }
    }
}

#[cfg(test)]
mod ipc_tests {
    use super::commands;
    use super::profiles::{DesktopState, SecretStore};
    use serde_json::{json, Value};
    use std::collections::HashMap;
    use std::sync::{Arc, Mutex};
    use tauri::Manager;

    #[derive(Clone, Default)]
    struct MockKeychain(Arc<Mutex<HashMap<String, String>>>);
    impl SecretStore for MockKeychain {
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

    #[test]
    fn ipc_keeps_profile_keys_separate_and_deletes_them() {
        let root = std::env::temp_dir().join(format!("pesto-ipc-{}", uuid::Uuid::new_v4()));
        let path = root.join("profiles.json");
        let keys = MockKeychain::default();
        let app = tauri::test::mock_builder()
            .invoke_handler(tauri::generate_handler![
                commands::save_profile,
                commands::list_profiles,
                commands::delete_profile
            ])
            .build(tauri::test::mock_context(tauri::test::noop_assets()))
            .unwrap();
        app.manage(DesktopState::open(path.clone(), Box::new(keys.clone())).unwrap());
        let window = tauri::WebviewWindowBuilder::new(&app, "main", Default::default())
            .build()
            .unwrap();
        let call = |command: &str, body: Value| -> Value {
            tauri::test::get_ipc_response(
                &window,
                tauri::webview::InvokeRequest {
                    cmd: command.into(),
                    callback: tauri::ipc::CallbackFn(0),
                    error: tauri::ipc::CallbackFn(1),
                    url: "tauri://localhost".parse().unwrap(),
                    body: tauri::ipc::InvokeBody::Json(body),
                    headers: Default::default(),
                    invoke_key: tauri::test::INVOKE_KEY.into(),
                },
            )
            .unwrap()
            .deserialize()
            .unwrap()
        };
        let save = |name: &str, url: &str, key: &str| {
            call(
                "save_profile",
                json!({
                    "input": {"id": null, "name": name, "base_url": url, "kind": "local", "ca_cert_path": null, "allow_unencrypted": false},
                    "apiKey": key
                }),
            )
        };
        let first = save("Local", "http://127.0.0.1:8080", "lk_synthetic_one");
        let second = save("Tailnet", "https://host.ts.net", "lk_synthetic_two");
        let first_id = first["profile"]["id"].as_str().unwrap();
        let second_id = second["profile"]["id"].as_str().unwrap();
        assert_eq!(
            keys.get(first_id).unwrap().as_deref(),
            Some("lk_synthetic_one")
        );
        assert_eq!(
            keys.get(second_id).unwrap().as_deref(),
            Some("lk_synthetic_two")
        );
        assert!(!std::fs::read_to_string(&path).unwrap().contains("lk_"));
        call("delete_profile", json!({"profileId": first_id}));
        assert!(keys.get(first_id).unwrap().is_none());
        assert!(keys.get(second_id).unwrap().is_some());
        assert_eq!(
            call("list_profiles", json!({})).as_array().unwrap().len(),
            1
        );
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    #[ignore = "requires the disposable desktop e2e server"]
    fn e2e_native_command_layer() {
        let key = std::env::var("PESTO_E2E_KEY").expect("use desktop/tests/e2e_smoke.py");
        let url = std::env::var("PESTO_E2E_URL").unwrap();
        let folder = std::env::var("PESTO_E2E_WIKI").unwrap();
        let root = std::env::temp_dir().join(format!("pesto-e2e-{}", uuid::Uuid::new_v4()));
        let keys = MockKeychain::default();
        let app = tauri::test::mock_builder()
            .invoke_handler(tauri::generate_handler![
                commands::save_profile,
                commands::connect,
                commands::disconnect,
                commands::api_request,
                commands::upload_wiki
            ])
            .build(tauri::test::mock_context(tauri::test::noop_assets()))
            .unwrap();
        app.manage(DesktopState::open(root.join("profiles.json"), Box::new(keys)).unwrap());
        let window = tauri::WebviewWindowBuilder::new(&app, "main", Default::default())
            .build()
            .unwrap();
        let call = |command: &str, body: Value| -> Value {
            tauri::test::get_ipc_response(
                &window,
                tauri::webview::InvokeRequest {
                    cmd: command.into(),
                    callback: tauri::ipc::CallbackFn(0),
                    error: tauri::ipc::CallbackFn(1),
                    url: "tauri://localhost".parse().unwrap(),
                    body: tauri::ipc::InvokeBody::Json(body),
                    headers: Default::default(),
                    invoke_key: tauri::test::INVOKE_KEY.into(),
                },
            )
            .unwrap()
            .deserialize()
            .unwrap()
        };
        let saved = call(
            "save_profile",
            json!({"input": {"id": null, "name": "Synthetic", "base_url": url, "kind": "local", "ca_cert_path": null, "allow_unencrypted": false}, "apiKey": key}),
        );
        let profile = saved["profile"]["id"].as_str().unwrap();
        let connected = call("connect", json!({"profileId": profile, "apiKey": null}));
        assert_eq!(connected["tenant"]["key_scope"], "tenant");
        let rejected = tauri::test::get_ipc_response(
            &window,
            tauri::webview::InvokeRequest {
                cmd: "connect".into(),
                callback: tauri::ipc::CallbackFn(0),
                error: tauri::ipc::CallbackFn(1),
                url: "tauri://localhost".parse().unwrap(),
                body: tauri::ipc::InvokeBody::Json(
                    json!({"profileId": profile, "apiKey": "lk_rejected_key"}),
                ),
                headers: Default::default(),
                invoke_key: tauri::test::INVOKE_KEY.into(),
            },
        );
        let rejected = match rejected {
            Ok(response) => response
                .deserialize::<Value>()
                .map(|_| ())
                .map_err(|err| err.to_string()),
            Err(err) => Err(err.to_string()),
        };
        assert!(rejected.is_err(), "a rejected key must not connect");
        call("disconnect", json!({}));
        let disconnected = tauri::test::get_ipc_response(
            &window,
            tauri::webview::InvokeRequest {
                cmd: "api_request".into(),
                callback: tauri::ipc::CallbackFn(0),
                error: tauri::ipc::CallbackFn(1),
                url: "tauri://localhost".parse().unwrap(),
                body: tauri::ipc::InvokeBody::Json(
                    json!({"method": "GET", "path": "/tenant", "query": {}, "jsonBody": null}),
                ),
                headers: Default::default(),
                invoke_key: tauri::test::INVOKE_KEY.into(),
            },
        );
        assert!(
            disconnected.is_err(),
            "disconnect must drop the active host"
        );
        let again = call("connect", json!({"profileId": profile, "apiKey": null}));
        assert_eq!(again["tenant"]["key_scope"], "tenant");
        let request = |method: &str, path: &str, query: Value, body: Value| -> Value {
            call(
                "api_request",
                json!({"method": method, "path": path, "query": query, "jsonBody": body}),
            )
        };
        let ns = request(
            "POST",
            "/namespaces",
            json!({}),
            json!({"name": "Synthetic", "read_policy": "open", "write_policy": "open", "agents": []}),
        );
        let namespace = ns["namespace_id"].as_str().unwrap();
        let bound = request(
            "POST",
            "/keys",
            json!({}),
            json!({"label": "Synthetic", "agent_id": "fixture"}),
        );
        let key_id = bound["key"]["id"].as_i64().unwrap();
        let upload = |operation: &str, dry: bool| -> Value {
            call(
                "upload_wiki",
                json!({"folder": folder, "operation": operation, "namespaceId": namespace, "agentId": "fixture", "lenient": false, "dryRun": dry}),
            )
        };
        assert_eq!(upload("validate", false)["blocking"], false);
        upload("import", true);
        upload("import", false);
        let topics = request(
            "GET",
            "/topics",
            json!({"namespace_id": namespace, "agent_id": "fixture"}),
            Value::Null,
        );
        let slug = topics["topics"][0]["slug"].as_str().unwrap();
        let topic = request(
            "GET",
            "/topics/lookup",
            json!({"namespace_id": namespace, "slug": slug, "agent_id": "fixture"}),
            Value::Null,
        );
        let revision = topic["gist_revision"].as_i64().unwrap();
        let edited = request(
            "PUT",
            "/topics/lookup/gist",
            json!({}),
            json!({"namespace_id": namespace, "slug": slug, "agent_id": "fixture", "gist": "Synthetic revised gist.", "expected_revision": revision}),
        );
        assert_eq!(edited["gist_revision"].as_i64(), Some(revision + 1));
        let dream = request("POST", "/dream", json!({}), json!({"agent_id": "fixture"}));
        let run_id = dream["run_id"].as_str().unwrap();
        let report = request(
            "GET",
            &format!("/dream/runs/{run_id}"),
            json!({}),
            Value::Null,
        );
        assert!(report["status"].is_string());
        let space = request(
            "POST",
            "/namespaces",
            json!({}),
            json!({"name": "Round trip", "read_policy": "grant", "write_policy": "grant", "agents": ["default"]}),
        );
        let space_id = space["namespace_id"].as_str().unwrap();
        let remember = |text: &str| {
            request(
                "POST",
                "/memories",
                json!({}),
                json!({"content": text, "namespace_id": space_id, "agent_id": "default"}),
            );
        };
        remember("Synthetic cedar note about the round trip.");
        remember("Synthetic maple note that should survive.");
        let mut saved = false;
        for _ in 0..40 {
            let listed = request(
                "GET",
                "/memories",
                json!({"namespace_id": space_id, "agent_id": "default", "top_k": 20}),
                Value::Null,
            );
            let texts: Vec<_> = listed
                .as_array()
                .unwrap()
                .iter()
                .filter_map(|row| row["text"].as_str())
                .collect();
            if texts.iter().any(|text| text.contains("cedar"))
                && texts.iter().any(|text| text.contains("maple"))
            {
                saved = true;
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(500));
        }
        assert!(saved, "queued memories did not appear in the space");
        let explained = request(
            "POST",
            "/viz/search-explain",
            json!({}),
            json!({
                "query": "Synthetic cedar",
                "namespace_id": space_id,
                "agent_id": "default",
                "top_k": 5,
                "rehearse": false
            }),
        );
        let matches = explained["results"].as_array().unwrap();
        let cedar = matches
            .iter()
            .find(|row| row["text"].as_str().unwrap_or("").contains("cedar"))
            .expect("search should return the cedar memory");
        let cedar_id = cedar["id"].as_i64().unwrap();
        request(
            "DELETE",
            &format!("/memories/{cedar_id}"),
            json!({}),
            Value::Null,
        );
        let after_delete = request(
            "GET",
            "/memories",
            json!({"namespace_id": space_id, "agent_id": "default", "top_k": 20}),
            Value::Null,
        );
        let remaining: Vec<_> = after_delete
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|row| row["text"].as_str())
            .collect();
        assert!(!remaining.iter().any(|text| text.contains("cedar")));
        assert!(remaining.iter().any(|text| text.contains("maple")));
        request(
            "DELETE",
            &format!("/namespaces/{space_id}"),
            json!({}),
            Value::Null,
        );
        let private_rows = request(
            "GET",
            "/memories",
            json!({"agent_id": "default", "top_k": 20}),
            Value::Null,
        );
        let private_texts: Vec<_> = private_rows
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|row| row["text"].as_str())
            .collect();
        assert!(
            private_texts.iter().any(|text| text.contains("maple")),
            "removing a space must keep the memory in private memory"
        );
        assert!(!private_texts.iter().any(|text| text.contains("cedar")));
        let spaces = request("GET", "/namespaces", json!({}), Value::Null);
        assert!(!spaces["namespaces"]
            .as_array()
            .unwrap()
            .iter()
            .any(|space| space["namespace_id"].as_str() == Some(space_id)));
        request("DELETE", &format!("/keys/{key_id}"), json!({}), Value::Null);
        std::fs::remove_dir_all(root).unwrap();
    }
}
