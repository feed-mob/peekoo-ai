import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from scripts import build_updater_manifest as updater
from scripts.bundle_checksums import UPDATER_SUFFIXES, build_checksums


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def version_at(sha):
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('Expected a full commit SHA')
    version = tomllib.loads(git('show', f'{sha}:Cargo.toml'))['workspace']['package']['version']
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('Expected MAJOR.MINOR.PATCH in workspace.package.version')
    return version


def remote_tag(tag):
    if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
        raise ValueError('Invalid release tag')
    ref = f'refs/tags/{tag}'
    peeled = ref + '^{}'
    rows = git('ls-remote', 'origin', ref, peeled).splitlines()
    refs = {name: sha for sha, name in (row.split('\t') for row in rows)}
    return refs.get(peeled, refs.get(ref))


def ensure_tag(tag, sha, repository):
    current = remote_tag(tag)
    if current is None:
        creation = subprocess.run(['gh', 'api', '--method', 'POST', f'repos/{repository}/git/refs',
                                   '-f', f'ref=refs/tags/{tag}', '-f', f'sha={sha}'])
        current = remote_tag(tag)
        if current is None:
            creation.check_returncode()
    if current != sha:
        raise ValueError(f'{tag} does not point to {sha}')


def verify_draft(release, owner, repo, tag, sha):
    if not release['draft'] or release['tag_name'] != tag or release['target_commitish'] != sha:
        raise ValueError('Draft release must match the verified tag and SHA')
    names = {asset['name'] for asset in release['assets']}
    for suffix in ('.dmg', *UPDATER_SUFFIXES):
        if not any(name.endswith(suffix) for name in names):
            raise ValueError(f'Missing release asset ending in {suffix}')
    for name in names:
        if name.endswith(UPDATER_SUFFIXES) and name + '.sig' not in names:
            raise ValueError(f'Missing updater signature for {name}')
    expected = updater.build_manifest(release, tag[1:], False, owner, repo, tag)
    required = {'darwin-aarch64', 'linux-x86_64', 'windows-x86_64'}
    if not required.issubset(expected['platforms']) or not all(
        entry['signature'] for entry in expected['platforms'].values()
    ):
        raise ValueError('Missing signed platform in release assets')
    manifest = next((a for a in release['assets'] if a['name'] == 'latest.json'), None)
    if manifest is None:
        raise ValueError('Missing updater manifest')
    actual = json.loads(updater.fetch_asset_text(manifest['url']))
    if actual != expected:
        raise ValueError('Updater manifest does not match the signed release assets')
    checksums = build_checksums(f'{owner}/{repo}', tag, sha)
    verify_bundle_signatures(release['assets'], owner, repo, tag, expected['platforms'], checksums)


def verify_bundle_signatures(assets, owner, repo, tag, platforms, checksums):
    config = Path('apps/desktop-tauri/src-tauri/tauri.conf.json')
    key = json.loads(config.read_text())['plugins']['updater']['pubkey']
    by_name = {asset['name']: asset for asset in assets}
    bundles = {name for name in by_name if name.endswith(UPDATER_SUFFIXES)}
    if bundles != checksums.keys():
        raise ValueError('Release bundles differ from the approved platform build records')
    manifest_signatures = {entry['url']: entry['signature'] for entry in platforms.values()}
    with tempfile.TemporaryDirectory() as tmp:
        public_key = Path(tmp, 'updater.pub')
        public_key.write_bytes(base64.b64decode(key, validate=True))
        bundle = Path(tmp, 'bundle')
        signature = Path(tmp, 'bundle.minisig')
        for name in sorted(bundles):
            asset = by_name[name]
            detached = updater.fetch_asset_text(by_name[name + '.sig']['url'])
            url = updater.asset_download_url(owner, repo, tag, asset)
            if url in manifest_signatures and manifest_signatures[url] != detached:
                raise ValueError(f'Updater signature changed during verification: {name}')
            signature.write_bytes(base64.b64decode(detached, validate=True))
            with bundle.open('wb') as out:
                subprocess.run(['gh', 'api', f"repos/{owner}/{repo}/releases/assets/{int(asset['id'])}",
                                '-H', 'Accept: application/octet-stream'], stdout=out, check=True)
            subprocess.run(['minisign', '-V', '-q', '-p', str(public_key), '-m', str(bundle),
                            '-x', str(signature)], check=True)
            with bundle.open('rb') as f:
                if hashlib.file_digest(f, 'sha256').hexdigest() != checksums[name]:
                    raise ValueError(f'Bundle does not match the approved build: {name}')


def verify_appimage(release, tag, sha):
    if release['draft'] or release['tag_name'] != tag or release['target_commitish'] != sha:
        raise ValueError('AUR requires a published release for the verified commit')
    name = f'Peekoo_{tag[1:]}_amd64.AppImage'
    asset = next(a for a in release['assets'] if a['name'] == name)
    path = Path(os.environ['RUNNER_TEMP']) / name
    subprocess.run(['gh', 'release', 'download', tag, '--pattern', name, '--output', str(path),
                    '--clobber'], check=True)
    with path.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    if path.stat().st_size != asset['size'] or asset['size'] <= 0 or asset['digest'] != 'sha256:' + digest:
        raise ValueError('AppImage size or digest does not match release metadata')
    if build_checksums(os.environ['GITHUB_REPOSITORY'], tag, sha).get(name) != digest:
        raise ValueError('AppImage does not match the approved build')
    return digest


def main(command):
    repository = os.environ['GITHUB_REPOSITORY']
    if repository != 'feed-mob/peekoo-ai':
        raise ValueError('Release commands require the canonical Peekoo repository')
    owner, repo = repository.split('/')
    event = os.environ['GITHUB_EVENT_NAME']
    ref = os.environ['GITHUB_REF']
    sha = os.environ['GITHUB_SHA']
    if event == 'workflow_dispatch' and ref != 'refs/heads/master':
        raise ValueError('Manual release commands require master')
    if command == 'auto-tag':
        if event != 'push' or ref != 'refs/heads/master' or git('rev-parse', 'HEAD') != sha:
            raise ValueError('Auto Tag requires the master push commit')
        ensure_tag('v' + version_at(sha), sha, repository)
        return
    if command == 'prepare' and event in ('workflow_run', 'workflow_dispatch'):
        if event == 'workflow_run':
            run = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())['workflow_run']
            if (run['head_repository']['full_name'], run['event'], run['head_branch'],
                run['conclusion'], run['workflow_id']) != (repository, 'push', 'master', 'success', 251771981):
                raise ValueError('Expected a successful canonical Auto Tag push on master')
            sha = run['head_sha']
        version = version_at(sha)
        tag = 'v' + version
    elif command in ('finalize', 'aur'):
        tag = os.environ['RELEASE_TAG']
        if not tag and command == 'aur' and event == 'workflow_dispatch':
            tag = subprocess.check_output(['gh', 'release', 'view', '--json', 'tagName', '--jq', '.tagName'], text=True).strip()
        sha = remote_tag(tag)
        if not sha or 'v' + version_at(sha) != tag:
            raise ValueError('Release tag must match the version in the tagged commit')
        if event == 'release' and sha != os.environ['GITHUB_SHA']:
            raise ValueError('Published tag has moved since the release event')
    else:
        raise ValueError('Unsupported release command or event')
    subprocess.run(['git', 'merge-base', '--is-ancestor', sha, 'refs/remotes/origin/master'], check=True)
    if remote_tag(tag) != sha:
        raise ValueError(f'Expected tag {tag} at {sha}')
    outputs = {'tag_name': tag, 'tag_version': tag[1:], 'target_sha': sha}
    if command in ('finalize', 'aur'):
        release = updater.fetch_release(owner, repo, tag)
        if command == 'finalize':
            verify_draft(release, owner, repo, tag, sha)
            latest = updater.fetch_release(owner, repo, tag)
            for field in ('id', 'draft', 'target_commitish', 'tag_name', 'body', 'created_at'):
                if latest[field] != release[field]:
                    raise ValueError('Draft changed during verification')
            if {(a['id'], a['name'], a['digest']) for a in latest['assets']} != {
                (a['id'], a['name'], a['digest']) for a in release['assets']
            }:
                raise ValueError('Draft assets changed during verification')
        else:
            outputs['sha256'] = verify_appimage(release, tag, sha)
        if remote_tag(tag) != sha:
            raise ValueError('Tag moved during release verification')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
        for name, value in outputs.items():
            print(f'{name}={value}', file=f)


if __name__ == '__main__':
    main(sys.argv[1])
