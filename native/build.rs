fn main() {
    // Without this, cargo reuses a cached result from before .cargo/config.toml set it (BUG-139).
    println!("cargo:rerun-if-env-changed=STATIC_VCRUNTIME");
    tauri_build::build()
}
