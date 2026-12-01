## 2026-11-30 12:05: fix: Verify desktop release tags before publishing

`auto-tag.yml` accepts a retry at the same commit. `release.yml` checks the upstream run, verifies the version tag and its ancestry on `master`, then builds the verified commit. Manual dispatch uses `master`. Finalization checks `latest.json` against signed platform assets. The AUR job verifies the AppImage download before updating `PKGBUILD`.

`scripts/release_guard.py` implements the checks. `ai/docs/release.md` lists the environment secrets, approvals, and tag rules the repository owner must configure.

Linux, macOS, and Windows retain checksums for the final updater bundles in a single Actions artifact from the release build. AUR requires the Linux AppImage record. Finalization checks each bundle against its build record and the desktop client's public key, then checks the complete updater manifest, including its publication date and release notes.
