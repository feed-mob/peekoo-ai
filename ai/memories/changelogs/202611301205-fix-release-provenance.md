## 2026-11-30 12:05: fix: Verify desktop release tags before publishing

`auto-tag.yml` accepts a retry at the same commit. `release.yml` checks the upstream run, verifies the version tag and its ancestry on `master`, then builds the verified commit. Manual dispatch uses `master`. Finalization checks `latest.json` against signed platform assets. The AUR job verifies the AppImage download before updating `PKGBUILD`.

`scripts/release_guard.py` implements the checks. `ai/docs/release.md` lists the environment secrets, approvals, and tag rules the repository owner must configure.

The Linux build now retains its AppImage SHA-256 in Actions. AUR requires that independent build record. Finalization verifies the updater bundle bytes with Minisign and the desktop client's public key before marking the release latest.
