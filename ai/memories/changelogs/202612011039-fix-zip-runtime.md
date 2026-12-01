## 2026-12-01 10:39: fix: Upgrade ZIP handling in the desktop app

Skill installation and managed Node.js extraction now require `zip` 9.0.5 or later and report filename decoding errors. The Windows updater takes the same ZIP dependency through `tauri-plugin-updater` 2.14.1. The workspace lockfile resolves all three paths to `zip` 9.9.0, addressing GHSA-m665-v7pm-7grj.
