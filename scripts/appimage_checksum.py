import hashlib
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path


RECORD = 'appimage-checksum.json'


def record_build(paths, tag, sha, directory):
    name = f'Peekoo_{tag[1:]}_amd64.AppImage'
    images = [Path(p) for p in paths if Path(p).name == name]
    if len(images) != 1:
        raise ValueError(f'Expected exactly one locally built {name}')
    with images[0].open('rb') as image:
        digest = hashlib.sha256()
        for chunk in iter(lambda: image.read(1024 * 1024), b''):
            digest.update(chunk)
    record = {'filename': name, 'tag': tag, 'target_sha': sha, 'sha256': digest.hexdigest()}
    (directory / RECORD).write_text(json.dumps(record), encoding='utf-8')


def verify_build_record(repository, tag, sha, filename, digest):
    api = ['gh', 'api', '--method', 'GET']
    root = f'repos/{repository}/actions'
    name = f'appimage-checksum-{sha}'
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
            raise ValueError('Linux build checksum record is expired or oversized')
        data = subprocess.check_output([*api, f"{root}/artifacts/{artifact['id']}/zip"])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.namelist() != [RECORD] or archive.getinfo(RECORD).file_size > 4096:
                raise ValueError('Invalid Linux build checksum record')
            record = json.loads(archive.read(RECORD))
        if record != {'filename': filename, 'tag': tag, 'target_sha': sha, 'sha256': digest}:
            raise ValueError('AppImage does not match the Linux build checksum record')
        return
    raise ValueError('No checksum record from a successful master Release build for this commit')


if __name__ == '__main__':
    record_build(json.loads(os.environ['ARTIFACT_PATHS']), os.environ['RELEASE_TAG'],
                 os.environ['TARGET_SHA'], Path(os.environ['RUNNER_TEMP']))
