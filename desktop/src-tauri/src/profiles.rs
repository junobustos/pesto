use crate::{classify_transport, Transport};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use uuid::Uuid;

const SERVICE: &str = "pesto-desktop";

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Profile {
    pub id: String,
    pub name: String,
    pub base_url: String,
    pub kind: String,
    pub ca_cert_path: Option<String>,
    #[serde(default)]
    pub allow_unencrypted: bool,
}

#[derive(Deserialize)]
pub struct ProfileInput {
    pub id: Option<String>,
    pub name: String,
    pub base_url: String,
    pub kind: String,
    pub ca_cert_path: Option<String>,
    pub allow_unencrypted: bool,
}

pub trait SecretStore: Send + Sync {
    fn set(&self, id: &str, value: &str) -> Result<(), String>;
    fn get(&self, id: &str) -> Result<Option<String>, String>;
    fn delete(&self, id: &str) -> Result<(), String>;
}

pub struct Keychain;
impl SecretStore for Keychain {
    fn set(&self, id: &str, value: &str) -> Result<(), String> {
        keyring::Entry::new(SERVICE, id)
            .and_then(|e| e.set_password(value))
            .map_err(|_| "OS keychain is unavailable".into())
    }
    fn get(&self, id: &str) -> Result<Option<String>, String> {
        match keyring::Entry::new(SERVICE, id).and_then(|e| e.get_password()) {
            Ok(key) => Ok(Some(key)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(_) => Err("OS keychain is unavailable".into()),
        }
    }
    fn delete(&self, id: &str) -> Result<(), String> {
        match keyring::Entry::new(SERVICE, id).and_then(|e| e.delete_credential()) {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(_) => Err("OS keychain is unavailable; key was not forgotten".into()),
        }
    }
}

pub struct State {
    pub profiles: Vec<Profile>,
    pub session_keys: HashMap<String, String>,
    pub session_only: HashSet<String>,
    pub active: Option<String>,
}

pub struct DesktopState {
    pub inner: Mutex<State>,
    pub path: PathBuf,
    pub secrets: Box<dyn SecretStore>,
}

impl DesktopState {
    pub fn open(path: PathBuf, secrets: Box<dyn SecretStore>) -> Result<Self, String> {
        let profiles = match fs::read(&path) {
            Ok(data) => serde_json::from_slice(&data).map_err(|_| "Profile metadata is invalid")?,
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Vec::new(),
            Err(_) => return Err("Cannot read profile metadata".into()),
        };
        Ok(Self {
            inner: Mutex::new(State {
                profiles,
                session_keys: HashMap::new(),
                session_only: HashSet::new(),
                active: None,
            }),
            path,
            secrets,
        })
    }

    pub fn save(&self, profiles: &[Profile]) -> Result<(), String> {
        let parent = self.path.parent().ok_or("Invalid profile location")?;
        fs::create_dir_all(parent).map_err(|_| "Cannot create profile directory")?;
        let temp = parent.join(format!("profiles-{}.tmp", Uuid::new_v4()));
        let bytes = serde_json::to_vec_pretty(profiles).map_err(|_| "Cannot encode profiles")?;
        let result = (|| -> std::io::Result<()> {
            let mut options = OpenOptions::new();
            options.write(true).create_new(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                options.mode(0o600);
            }
            let mut file = options.open(&temp)?;
            file.write_all(&bytes)?;
            file.sync_all()?;
            fs::rename(&temp, &self.path)?;
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temp);
        }
        result.map_err(|_| "Cannot save profile metadata".into())
    }
}

pub fn validate(input: ProfileInput) -> Result<Profile, String> {
    let name = input.name.trim();
    if name.is_empty() || name.len() > 120 || name.contains("lk_") {
        return Err("Enter a valid profile name".into());
    }
    if !matches!(input.kind.as_str(), "local" | "tailnet" | "other") {
        return Err("Invalid profile kind".into());
    }
    let url = input.base_url.trim().trim_end_matches('/');
    let transport = classify_transport(url).map_err(str::to_owned)?;
    if transport == Transport::RequiresAcknowledgement && !input.allow_unencrypted {
        return Err("Confirm that this HTTP connection is unencrypted".into());
    }
    let parsed = url::Url::parse(url).map_err(|_| "Invalid server URL")?;
    if parsed.path() != "/" {
        return Err("Server URL must not contain a path".into());
    }
    if input
        .ca_cert_path
        .as_ref()
        .is_some_and(|p| p.contains("lk_"))
    {
        return Err("Invalid CA certificate path".into());
    }
    let id = match input.id {
        Some(id) => Uuid::parse_str(&id)
            .map_err(|_| "Invalid profile ID")?
            .to_string(),
        None => Uuid::new_v4().to_string(),
    };
    Ok(Profile {
        id,
        name: name.into(),
        base_url: url.into(),
        kind: input.kind,
        ca_cert_path: input.ca_cert_path.filter(|p| !p.is_empty()),
        allow_unencrypted: input.allow_unencrypted,
    })
}

pub fn write_secret(path: &Path, secret: &str) -> Result<(), String> {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options
        .open(path)
        .map_err(|_| "Cannot create file; choose a new path")?;
    file.write_all(secret.as_bytes())
        .and_then(|_| file.sync_all())
        .map_err(|_| "Cannot write secret file".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[derive(Clone, Default)]
    struct MockSecrets(Arc<Mutex<HashMap<String, String>>>);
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

    fn draft(url: &str, allow: bool) -> ProfileInput {
        ProfileInput {
            id: None,
            name: "Synthetic".into(),
            base_url: url.into(),
            kind: "local".into(),
            ca_cert_path: None,
            allow_unencrypted: allow,
        }
    }

    #[test]
    fn profile_metadata_and_secrets_are_separate_per_profile() {
        let dir = std::env::temp_dir().join(format!("pesto-profile-test-{}", Uuid::new_v4()));
        let path = dir.join("profiles.json");
        let mock = MockSecrets::default();
        let state = DesktopState::open(path.clone(), Box::new(mock.clone())).unwrap();
        let a = validate(draft("http://127.0.0.1:8080", false)).unwrap();
        let b = validate(draft("https://host.ts.net", false)).unwrap();
        state.save(&[a.clone(), b.clone()]).unwrap();
        mock.set(&a.id, "lk_synthetic_a").unwrap();
        mock.set(&b.id, "lk_synthetic_b").unwrap();
        assert!(!fs::read_to_string(&path).unwrap().contains("lk_"));
        assert_eq!(mock.get(&a.id).unwrap().as_deref(), Some("lk_synthetic_a"));
        assert_eq!(mock.get(&b.id).unwrap().as_deref(), Some("lk_synthetic_b"));
        mock.delete(&a.id).unwrap();
        assert!(mock.get(&a.id).unwrap().is_none());
        assert_eq!(mock.get(&b.id).unwrap().as_deref(), Some("lk_synthetic_b"));
        let restored = DesktopState::open(path, Box::new(mock)).unwrap();
        assert_eq!(restored.inner.lock().unwrap().profiles.len(), 2);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn remote_http_needs_explicit_acknowledgement() {
        assert!(validate(draft("http://example.com", false)).is_err());
        assert!(validate(draft("http://example.com", true)).is_ok());
        assert!(validate(draft("http://100.64.0.5:8080", false)).is_ok());
        assert!(validate(draft("https://u:p@example.com", true)).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn secret_file_is_private_and_does_not_replace_existing_files() {
        use std::os::unix::fs::PermissionsExt;
        let path = std::env::temp_dir().join(format!("pesto-secret-test-{}", Uuid::new_v4()));
        write_secret(&path, "lk_synthetic").unwrap();
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert!(write_secret(&path, "lk_other").is_err());
        assert_eq!(fs::read_to_string(&path).unwrap(), "lk_synthetic");
        fs::remove_file(path).unwrap();
    }
}
