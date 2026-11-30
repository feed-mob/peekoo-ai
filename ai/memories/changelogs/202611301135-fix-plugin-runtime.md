## 2026-11-30 11:35: fix: Run plugins on Wasmtime 48 LTS

The plugin host uses the upstream Extism `v1.40.0` Git revision. That release supports Wasmtime 48 LTS and synchronous WASI Preview 1. Its Rust host crate was not published to crates.io. Cargo displays the Git dependency's upstream workspace version as `0.0.0+replaced-by-ci`.

`crates/peekoo-plugin-host/Cargo.toml` pins the upstream commit. `Cargo.lock` resolves `wasmtime` and `wasmtime-wasi` to `48.0.10` for all desktop targets. This replaces the `37.0.3` engine flagged by Dependabot alerts 18, 21, and 49. Existing plugins still target `wasm32-wasip1`.

CI uses the committed lockfile for Clippy and Rust tests. The macOS and Windows jobs run the plugin host and store suites alongside the existing Linux workspace job.
