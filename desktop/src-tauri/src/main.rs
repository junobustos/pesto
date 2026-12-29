use pesto_desktop::profiles::{DesktopState, Keychain};
use pesto_desktop::{commands, host, local_model, native_host};
use tauri::Manager;

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .setup(|app| {
            let path = app.path().app_config_dir()?.join("profiles.json");
            let state =
                DesktopState::open(path, Box::new(Keychain)).map_err(std::io::Error::other)?;
            app.manage(state);
            app.manage(local_model::ModelProgress::default());
            app.manage(host::HostProgress::default());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::list_profiles,
            commands::save_profile,
            commands::forget_key,
            commands::delete_profile,
            commands::connect,
            commands::disconnect,
            commands::api_request,
            commands::upload_wiki,
            commands::save_secret_file,
            local_model::local_model_command,
            local_model::local_model_progress,
            host::probe_local_host,
            host::install_host,
            host::install_docker_host,
            host::start_local_host,
            host::reset_local_host,
            host::host_install_progress,
            host::use_installed_host_key,
            native_host_stop,
        ])
        .run(tauri::generate_context!())
        .expect("failed to start Pesto");
}

#[tauri::command]
fn native_host_stop() -> Result<(), String> {
    native_host::stop()
}
