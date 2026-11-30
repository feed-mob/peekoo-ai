import hashlib
import io
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path


TARGETS = {
    'aarch64-apple-darwin': ('.app.tar.gz',),
    'x86_64-unknown-linux-gnu': ('.AppImage', '.deb'),
    'x86_64-pc-windows-msvc': ('.msi', '-setup.exe'),
}
UPDATER_SUFFIXES = tuple(suffix for suffixes in TARGETS.values() for suffix in suffixes)


def record_build(paths, tag, sha, target, directory):
    bundles = {}
    for path in map(Path, paths):
        if not path.name.endswith(TARGETS[target]):
            continue
        if path.name in bundles:
            raise ValueError(f'Duplicate updater bundle: {path.name}')
        with path.open('rb') as f:
            digest = hashlib.sha256()
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                digest.update(chunk)
        bundles[path.name] = digest.hexdigest()
    if not all(any(name.endswith(suffix) for name in bundles) for suffix in TARGETS[target]):
        raise ValueError(f'Missing local updater bundle for {target}')
    record = {'tag': tag, 'target_sha': sha, 'target': target, 'bundles': bundles}
    (directory / f'{target}.json').write_text(json.dumps(record), encoding='utf-8')


def build_checksums(repository, tag, sha):
    api = ['gh', 'api', '--method', 'GET']
    root = f'repos/{repository}/actions'
    name = f'updater-checksums-{sha}'
    pages = json.loads(subprocess.check_output([
        *api, '--paginate', '--slurp', f'{root}/artifacts', '-f', f'name={name}', '-F', 'per_page=100',
    ]))
    artifacts = sorted((a for page in pages for a in page['artifacts'] if a['name'] == name),
                       key=lambda a: a['id'], reverse=True)
    for artifact in artifacts:
        source = artifact['workflow_run']
        if source['head_branch'] != 'master' or source['head_repository_id'] != source['repository_id']:
            continue
        run = json.loads(subprocess.check_output([*api, f"{root}/runs/{source['id']}"]))
        if (run['path'] != '.github/workflows/release.yml' or run['head_branch'] != 'master'
                or run['head_repository']['full_name'] != repository or run['repository']['full_name'] != repository
                or run['event'] not in ('workflow_run', 'workflow_dispatch') or run['conclusion'] != 'success'):
            continue
        subprocess.run(['git', 'merge-base', '--is-ancestor', sha, run['head_sha']], check=True)
        subprocess.run(['git', 'merge-base', '--is-ancestor', run['head_sha'], 'refs/remotes/origin/master'], check=True)
        if artifact['expired'] or artifact['size_in_bytes'] > 64 * 1024:
            raise ValueError('Build checksum record is expired or oversized')
        data = subprocess.check_output([*api, f"{root}/artifacts/{artifact['id']}/zip"])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sorted(archive.namelist()) != sorted(f'{target}.json' for target in TARGETS):
                raise ValueError('Expected build records for all three platforms from one run')
            checksums = {}
            for target, suffixes in TARGETS.items():
                entry = archive.getinfo(f'{target}.json')
                if entry.file_size > 4096:
                    raise ValueError('Oversized platform record')
                record = json.loads(archive.read(entry))
                if (record['tag'], record['target_sha'], record['target']) != (tag, sha, target):
                    raise ValueError(f'Build record does not match {tag}, {sha}, {target}')
                bundles = record['bundles']
                if not all(any(n.endswith(s) for n in bundles) for s in suffixes):
                    raise ValueError(f'Missing recorded bundle for {target}')
                for filename, digest in bundles.items():
                    if filename in checksums or not filename.endswith(suffixes) or not re.fullmatch('[0-9a-f]{64}', digest):
                        raise ValueError(f'Invalid recorded bundle: {filename}')
                    checksums[filename] = digest
            return checksums
    raise ValueError('No checksum record from a successful master Release build for this commit')


if __name__ == '__main__':
    paths = json.loads(os.environ['ARTIFACT_PATHS'])
    if os.environ['BUILD_TARGET'] == 'aarch64-apple-darwin':
        paths = [f'Peekoo_{os.environ["RELEASE_TAG"][1:]}_aarch64.app.tar.gz', 'Peekoo_aarch64.app.tar.gz']
    record_build(paths, os.environ['RELEASE_TAG'], os.environ['TARGET_SHA'],
                 os.environ['BUILD_TARGET'], Path(os.environ['RUNNER_TEMP']))
