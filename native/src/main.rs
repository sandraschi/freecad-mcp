#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
use backend::{spawn_backend, stop_managed_child, BackendProcess};
use std::sync::Mutex;
use tauri::{Emitter, Manager};

#[tauri::command]
async fn start_backend(
    app: tauri::AppHandle,
    state: tauri::State<'_, BackendProcess>,
) -> Result<String, String> {
    spawn_backend(app, &state)
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_process::init())
        .manage(BackendProcess(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![start_backend])
        .setup(|app| {
            let handle = app.handle().clone();
            // Gate G: spawn off setup thread so UI shows instantly; backend.rs handles free_port + health poll + logs
            // Setup returns Ok(()) immediately so Tauri doesn't time out on backend cold start (FreeCAD 10s + health 12s).
            let handle2 = handle.clone();
            std::thread::spawn(move || {
                let state = handle2.state::<BackendProcess>();
                match spawn_backend(handle2.clone(), &state) {
                    Ok(msg) => {
                        let _ = handle2.emit("backend-status", msg);
                    }
                    Err(e) => {
                        eprintln!("Backend error: {}", e);
                        let _ = handle2.emit("backend-status", format!("error: {}", e));
                    }
                }
            });
            #[cfg(debug_assertions)]
            if let Some(window) = app.get_webview_window("main") {
                window.open_devtools();
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error building tauri application")
        .run(|app, event| match event {
            tauri::RunEvent::Exit | tauri::RunEvent::ExitRequested { .. } => {
                // Gate G: kill + wait to release exe lock before NSIS uninstall
                stop_managed_child(app.state::<BackendProcess>().inner());
            }
            // Do not wait for ExitRequested: after the window is gone it sometimes never came,
            // and the app and its server stayed running (seen 2026-12-31, tao 0.35.2).
            tauri::RunEvent::WindowEvent {
                event: tauri::WindowEvent::CloseRequested { .. },
                ..
            } => {
                stop_managed_child(app.state::<BackendProcess>().inner());
                app.cleanup_before_exit();
                std::process::exit(0);
            }
            _ => {}
        });
}
