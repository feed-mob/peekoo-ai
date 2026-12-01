# Desktop release process

## Supported install targets

- Windows: NSIS and MSI installers attached to GitHub Releases.
- macOS: Apple Silicon DMG for manual installs plus updater archives for in-app updates.
- Linux: AppImage and DEB attached to GitHub Releases.
- Arch Linux: `peekoo-bin` AUR package sourced from the GitHub Release AppImage.

## One-time setup

1. Generate a Tauri updater key pair locally:

   ```bash
   cargo tauri signer generate -w ~/.tauri/peekoo.key
   ```

2. Commit the generated public key in `apps/desktop-tauri/src-tauri/tauri.conf.json`.
3. Store the private key and password in the `release` Actions environment:
   - `TAURI_SIGNING_PRIVATE_KEY`
   - `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`
4. Set up AUR publishing (see [AUR setup](#aur-setup) below).

## Workflows

- `Auto Tag`: watches `master` for version bumps in `Cargo.toml`, then creates the matching `v0.x.y` tag. A retry succeeds only if the existing tag points to the same commit.
- `Release`: runs after `Auto Tag` succeeds or from manual dispatch, builds installers, creates updater artifacts, drafts a GitHub Release, can publish a draft release as latest, and publishes to AUR when the release is published.
- `PR Release Label`: fails non-draft PRs that do not have a release-note label.
- `CI`: validates the workspace, release tooling tests, and the desktop UI build.

## Required GitHub repo settings

1. Require review and CI before merging to `master`, including changes to release workflows, scripts, and package templates. Block force pushes. Protect creation of `v*` tags and restrict updates and deletion from the time of creation. Allow the Auto Tag workflow to create release tags.
2. Set the default Actions token to read-only. The release workflows grant write access to the jobs that create tags, generate release notes, upload assets, or publish a draft.
3. Create protected environments with required reviewers. Allow `release` on `master` only. Allow `aur` on `master` and on protected release tags for the published-release event. Move signing secrets into `release` and AUR credentials into `aur`, then remove repository-wide copies. Scope sensitive organization secrets the same way. Workflow files on other refs can differ, so configure these restrictions before enabling the release jobs.
4. Store these environment secrets:
   - `release`: `TAURI_SIGNING_PRIVATE_KEY`, `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`
   - `aur`: `AUR_SSH_PRIVATE_KEY`
   - `aur`: `AUR_USERNAME`
   - `aur`: `AUR_EMAIL`

If Auto Tag is deleted and recreated, update its workflow ID in `release.yml` and `scripts/release_guard.py`. The current ID is `251771981`.

## Release labels

GitHub generates release notes from merged PRs. The sections come from labels in `.github/release.yml`.

- `feature` or `feat` -> `Features`
- `fix` -> `Fixes`
- `docs` -> `Documentation`
- `test` or `tests` -> `Tests`
- `chore`, `ci`, or `refactor` -> `Maintenance`
- `skip-changelog` -> exclude the PR from release notes

Use `.github/pull_request_template.md` as the default checklist when opening PRs.

## Standard release PR flow

1. Start from a clean working copy.
2. Run:

   ```bash
   just release 0.x.y
   ```

   This command:
   - creates `release/0.x.y`
   - bumps the checked-in version files and `Cargo.lock`
   - creates a signed commit with message `chore(release): 0.x.y`
   - pushes the branch to `origin`
   - opens a GitHub PR targeting `master`
   - applies the `chore` label automatically when that label exists in the repo

3. Review the version changes and run the checks you want, for example:
   ```bash
   python -m unittest scripts.tests.test_release
   cargo check
   cargo test -p peekoo-desktop-tauri
   cd apps/desktop-ui && bun run build
   ```

4. Add the appropriate release-note label to the PR before merging.
5. Merge the release PR into `master`.
6. `Auto Tag` creates `v0.x.y` from the merged `master` commit.
7. GitHub Actions runs the `Release` workflow automatically after `Auto Tag` finishes.
8. The workflow:
    - builds Windows installers (`nsis`, `msi`)
    - builds a macOS ARM64 `dmg` plus updater archives
    - builds Linux `AppImage` and `deb`
    - signs updater artifacts with the Tauri private key
    - asks GitHub to generate release notes
    - creates a draft GitHub Release
9. Open the draft release in GitHub.
10. Verify the uploaded files and the generated notes.
11. Open `Actions` -> `Release` -> `Run workflow`.
12. Set `finalize_release_tag` to `v0.x.y` and run the workflow.
13. Before publishing, the workflow compares all of `latest.json` with the manifest regenerated from the draft, including its notes and creation timestamp. If you edit the notes, regenerate the manifest before finalization. Each updater bundle must pass both the desktop client's signature check and a SHA-256 check against its platform build record. After publication, the workflow runs the AUR job in the same run. Keep finalization on `GITHUB_TOKEN` so it does not create a second release-event run.

## Manual release bump only

Use this when you want to update the version files without creating a branch, commit, push, or PR:

```bash
just release-bump 0.x.y
```

## Manual workflow dispatch

Use manual dispatch when you want to rebuild artifacts for the checked-in version after Auto Tag creates the matching tag, publish AUR for the latest release, or finalize an already-built draft release.

1. Open `Actions` in GitHub.
2. Select `Release`.
3. Click `Run workflow`.
4. Select `master`. For a rebuild, the version tag must already point to the selected `master` commit.
5. Choose exactly one action:
   - leave both inputs empty/false to rebuild draft release artifacts for the checked-in version
   - set `finalize_release_tag` to `v0.x.y` to publish a draft release and mark it as latest
   - set `publish_aur` to `true` to republish the AUR package from the current latest release
6. Run the workflow.

This still uses the version already checked into the repo. It does not bump versions for you.

## After the release

1. Install one artifact on each platform you care about.
2. Smoke-test app launch and the updater check.
3. Confirm the release page includes `latest.json`, the signature files, and the macOS updater archive.
4. AUR is updated automatically when the release is published. Verify the `peekoo-bin` AUR package shows the new version.

## AUR setup

The `publish-aur` job runs automatically when a GitHub Release is published.
It requires one-time setup:

1. Register the `peekoo-bin` package on [aur.archlinux.org](https://aur.archlinux.org/).
2. Generate an SSH key pair for AUR access:

   ```bash
   ssh-keygen -t ed25519 -C "aur" -f ~/.ssh/aur
   ```

3. Add the **public key** (`~/.ssh/aur.pub`) to your AUR account under SSH Keys.
4. Add three secrets to the `aur` environment under `Settings` -> `Environments`:
   - `AUR_SSH_PRIVATE_KEY`: contents of `~/.ssh/aur`
   - `AUR_USERNAME`: your AUR username (used as the git commit author)
   - `AUR_EMAIL`: your email (used as the git commit author)

Each platform records its published updater filenames and SHA-256 checksums alongside its build target, tag, and release commit. The manifest job collects the three records from its own workflow run. Finalization uses that single artifact from a successful `Release` run on `master`. AUR checks the downloaded AppImage against both the release asset digest and the recorded Linux checksum before updating `PKGBUILD`.

Finalize within the repository's Actions artifact retention period. A missing, expired, or mismatched record stops publication. Drafts with only the old Linux checksum lack the desktop records; rebuild with the updated workflow for a verified release commit. If the old tagged source lacks this tooling, cut a new version instead. A checksum attached to the release cannot replace the build record.

## Updating GitHub secrets

Load the values from the generated local files:

- private key: `~/.tauri/peekoo.key`
- key password: `~/.tauri/peekoo.key.password`

In GitHub:

1. Open `Settings` -> `Environments` -> `release`.
2. Create `TAURI_SIGNING_PRIVATE_KEY` with the full private key contents.
3. Create `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` with the password file contents.

## Notes

- macOS signing and notarization are not configured yet. Users must run `xattr -cr /Applications/Peekoo.app` after installing. See [`../../docs/en/installation/macos.md`](../../docs/en/installation/macos.md) for details. Release notes include this instruction automatically.
- Windows code signing is not configured yet, so SmartScreen warnings will still appear.
- The updater only works after the public key placeholder is replaced and release artifacts are signed by the workflow.
- Generated release notes come from GitHub's release notes API and are grouped by `.github/release.yml` labels.
- To get clean sections, label PRs with names like `feature`, `fix`, `docs`, `test`, `chore`, `ci`, or `refactor`.
- Add the `skip-changelog` label to any PR you do not want included in release notes.
- `.github/pull_request_template.md` reminds contributors to pick a release-note label before merge.
- `.github/workflows/pr-release-label.yml` fails non-draft PRs that are missing a release-note label.
