fn main() {
    // the commands the connect page may call; a server's own pages get none (capabilities/connect.json)
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(&["servers", "connect", "forget"]))).unwrap()
}
