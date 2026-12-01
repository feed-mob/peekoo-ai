import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from scripts import release_guard as guard
from scripts import bundle_checksums


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / 'checkout'
        remote = self.root / 'origin.git'
        subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
        subprocess.run(['git', 'init', '-qb', 'master', str(self.repo)], check=True)
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        self.git('config', 'tag.gpgSign', 'false')
        self.git('remote', 'add', 'origin', str(remote))
        (self.repo / 'Cargo.toml').write_text('[workspace.package]\nversion="1.2.3"\n')
        self.git('add', 'Cargo.toml')
        self.git('commit', '-qm', 'release')
        self.sha = self.git('rev-parse', 'HEAD')
        self.git('push', '-q', 'origin', 'master')
        self.run_info = dict(head_repository={'full_name': 'feed-mob/peekoo-ai'}, event='push',
                             head_branch='master', conclusion='success', workflow_id=251771981,
                             head_sha=self.sha)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def execute(self, command, event='workflow_run', ref='refs/heads/master', **extra):
        event_file = self.root / 'event.json'
        event_file.write_text(json.dumps({'workflow_run': self.run_info}))
        output = self.root / 'output'
        output.write_text('')
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]),
                   GITHUB_REPOSITORY='feed-mob/peekoo-ai', GITHUB_SHA=self.sha,
                   GITHUB_EVENT_NAME=event, GITHUB_EVENT_PATH=str(event_file),
                   GITHUB_REF=ref, GITHUB_OUTPUT=str(output), **extra)
        result = subprocess.run([sys.executable, '-m', 'scripts.release_guard', command],
                                cwd=self.repo, env=env, capture_output=True, text=True)
        return result, output.read_text()

    def test_only_matching_remote_tag_accepts_release(self):
        self.git('branch', 'v1.2.3')
        self.git('push', '-q', 'origin', 'refs/heads/v1.2.3')
        self.assertNotEqual(self.execute('prepare')[0].returncode, 0)
        self.git('tag', '-am', 'release', 'v1.2.3')
        self.git('push', '-q', 'origin', 'refs/tags/v1.2.3')
        for event in ['workflow_run', 'workflow_dispatch']:
            result, output = self.execute('prepare', event)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'target_sha={self.sha}\n', output)
        self.assertEqual(self.execute('auto-tag', 'push')[0].returncode, 0)
        self.git('commit', '--allow-empty', '-qm', 'later')
        self.git('tag', '-f', 'v1.2.3', 'HEAD')
        self.git('push', '-qf', 'origin', 'refs/tags/v1.2.3')
        self.assertNotEqual(self.execute('prepare')[0].returncode, 0)

    def test_wrong_run_and_non_master_dispatch_refuse_outputs(self):
        self.git('tag', 'v1.2.3')
        self.git('push', '-q', 'origin', 'refs/tags/v1.2.3')
        for key, value in [('head_repository', {'full_name': 'other/repo'}), ('event', 'pull_request'),
                           ('head_branch', 'feature'), ('conclusion', 'failure'), ('workflow_id', 1)]:
            with self.subTest(field=key), patch.dict(self.run_info, {key: value}):
                result, output = self.execute('prepare')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')
        for command in ['prepare', 'aur', 'finalize']:
            result, _ = self.execute(command, 'workflow_dispatch', ref='refs/heads/feature')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('require master', result.stderr)

    def test_tagged_commit_outside_master_is_rejected(self):
        self.git('switch', '-qc', 'feature')
        self.git('commit', '--allow-empty', '-qm', 'side')
        self.run_info['head_sha'] = self.git('rev-parse', 'HEAD')
        self.git('tag', 'v1.2.3')
        self.git('push', '-q', 'origin', 'refs/tags/v1.2.3')
        result, output = self.execute('prepare')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, '')

    def test_missing_tag_created_once_with_the_push_sha(self):
        gh = self.root / 'gh'
        gh.write_text('#!/bin/sh\nset -eu\ntest "$1 $2 $3" = "api --method POST"\n'
                      'git --git-dir="$ORIGIN" update-ref "${6#ref=}" "${8#sha=}"\n'
                      'echo create >> "$CALLS"\n')
        gh.chmod(0o755)
        calls = self.root / 'calls'
        with patch.dict(os.environ, PATH=f'{self.root}:{os.environ["PATH"]}',
                        ORIGIN=str(self.root / 'origin.git'), CALLS=str(calls)):
            for _ in range(2):
                result, _ = self.execute('auto-tag', 'push')
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.read_text().splitlines(), ['create'])


class DraftManifestTests(unittest.TestCase):
    def test_aur_digest_must_match_downloaded_bytes(self):
        tag, sha = 'v1.2.3', 'a' * 40
        data = b'fixture AppImage'
        digest = hashlib.sha256(data).hexdigest()
        asset = dict(name='Peekoo_1.2.3_amd64.AppImage', size=len(data), digest='sha256:' + digest)
        release = dict(tag_name=tag, target_commitish=sha, draft=False, assets=[asset])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_REPOSITORY='feed-mob/peekoo-ai'), patch.object(subprocess, 'run'):
            download = Path(tmp, asset['name'])
            download.write_bytes(data)
            with patch.object(guard, 'build_checksums', return_value={asset['name']: digest}) as verify:
                self.assertEqual(guard.verify_appimage(release, tag, sha), digest)
                verify.assert_called_once_with('feed-mob/peekoo-ai', tag, sha)
            with patch.object(guard, 'build_checksums', return_value={asset['name']: '0' * 64}), self.assertRaisesRegex(ValueError, 'approved build'):
                guard.verify_appimage(release, tag, sha)
            download.write_bytes(data[::-1])
            with self.assertRaisesRegex(ValueError, 'digest'):
                guard.verify_appimage(release, tag, sha)
            release['draft'] = True
            with self.assertRaisesRegex(ValueError, 'published'):
                guard.verify_appimage(release, tag, sha)

    def test_finalization_checks_actual_manifest_against_signed_assets(self):
        names = ['Peekoo_aarch64.app.tar.gz', 'Peekoo_1.2.3_amd64.AppImage', 'Peekoo_x64.msi',
                 'Peekoo_x64-setup.exe', 'Peekoo_1.2.3_amd64.deb']
        names += [n + '.sig' for n in names] + ['latest.json', 'Peekoo.dmg']
        release = dict(tag_name='v1.2.3', target_commitish='a' * 40, draft=True,
                       created_at='2026-11-30T01:02:03Z', body='Release notes',
                       assets=[dict(name=n, url=n) for n in names])
        args = ('feed-mob', 'peekoo-ai', 'v1.2.3')
        with patch.object(guard.updater, 'fetch_asset_text', return_value='test-signature'):
            actual = guard.updater.build_manifest(release, '1.2.3', False, *args)
        with patch.object(guard, 'build_checksums', return_value={}), \
                patch.object(guard.updater, 'fetch_asset_text', return_value='test-signature'), \
                patch.object(guard.updater, 'fetch_manifest', return_value=actual):
            with self.assertRaises(ValueError):
                guard.verify_draft(release, *args, 'a' * 40)
            with patch.object(guard, 'verify_bundle_signatures') as verify:
                guard.verify_draft(release, *args, 'a' * 40)
                verify.assert_called_once()
                for field, value in [('pub_date', 'not-a-timestamp'), ('notes', 'Other release')]:
                    with self.subTest(field=field), patch.dict(actual, {field: value}):
                        with self.assertRaisesRegex(ValueError, 'does not match'):
                            guard.verify_draft(release, *args, 'a' * 40)
            del actual['platforms']['windows-x86_64']
            with self.assertRaisesRegex(ValueError, 'does not match'):
                guard.verify_draft(release, *args, 'a' * 40)
        for date in [None, '2026-02-30T00:00:00Z', '2026-01-01']:
            with patch.dict(release, created_at=date), patch.object(guard.updater, 'fetch_asset_text', return_value='sig'), self.assertRaises(ValueError):
                guard.updater.build_manifest(release, '1.2.3', False, *args)

    def test_bundle_verification_uses_real_detached_signature_and_client_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            public_key = Path(tmp, 'key.pub')
            secret = Path(tmp, 'key')
            subprocess.run(['minisign', '-G', '-W', '-p', public_key, '-s', secret],
                           check=True, stdout=subprocess.DEVNULL)
            payload = Path(tmp, 'app.msi')
            payload.write_bytes(b'signed installer')
            subprocess.run(['minisign', '-S', '-s', secret, '-m', payload], check=True)
            sig = base64.b64encode(Path(str(payload) + '.minisig').read_bytes()).decode()
            config = {'plugins': {'updater': {'pubkey': base64.b64encode(public_key.read_bytes()).decode()}}}
            gh = Path(tmp, 'gh')
            gh.write_text('#!/bin/sh\nset -eu\ntest "$2" = repos/org/repo/releases/assets/123\ncat "$FIXTURE"\n')
            gh.chmod(0o755)
            assets = [dict(name='app.msi', id=123), dict(name='app.msi.sig', url='fixture')]
            with patch.dict(os.environ, PATH=f'{tmp}:{os.environ["PATH"]}', FIXTURE=str(payload)), \
                    patch.object(guard.updater, 'fetch_asset_text', return_value=sig), \
                    patch.object(Path, 'read_text', return_value=json.dumps(config)):
                checksums = {'app.msi': hashlib.sha256(payload.read_bytes()).hexdigest()}
                guard.verify_bundle_signatures(assets, 'org', 'repo', 'v1.2.3', {}, checksums)
                with self.assertRaisesRegex(ValueError, 'approved build'):
                    guard.verify_bundle_signatures(assets, 'org', 'repo', 'v1.2.4', {},
                                                   {'app.msi': hashlib.sha256(b'new release').hexdigest()})
                payload.write_bytes(b'different installer')
                with self.assertRaises(subprocess.CalledProcessError):
                    guard.verify_bundle_signatures(assets, 'org', 'repo', 'v1.2.3', {}, checksums)


class PlatformBuildRecordTests(unittest.TestCase):
    def test_finalize_draft_rejects_an_older_signed_bundle_and_invalid_date(self):
        repo, tag, sha = 'feed-mob/peekoo-ai', 'v1.2.3', 'a' * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret, key = root / 'key', root / 'key.pub'
            subprocess.run(['minisign', '-G', '-W', '-p', key, '-s', secret], check=True, stdout=subprocess.DEVNULL)
            config = root / 'apps/desktop-tauri/src-tauri/tauri.conf.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({'plugins': {'updater': {'pubkey': base64.b64encode(key.read_bytes()).decode()}}}))
            names = {
                'aarch64-apple-darwin': ['Peekoo_aarch64.app.tar.gz', 'Peekoo_1.2.3_aarch64.app.tar.gz'],
                'x86_64-unknown-linux-gnu': ['Peekoo_1.2.3_amd64.AppImage', 'Peekoo_1.2.3_amd64.deb'],
                'x86_64-pc-windows-msvc': ['Peekoo_x64.msi', 'Peekoo_x64-setup.exe'],
            }
            assets = [dict(name='latest.json', url='latest.json'), dict(name='Peekoo.dmg')]
            def sign(path):
                subprocess.run(['minisign', '-S', '-s', secret, '-m', path], check=True)
                Path(str(path) + '.sig').write_bytes(base64.b64encode(Path(str(path) + '.minisig').read_bytes()))

            for target, filenames in names.items():
                paths = []
                for name in filenames:
                    path = root / name
                    path.write_bytes(('current build: ' + name).encode())
                    paths.append(path)
                    sign(path)
                    asset_id = len(assets)
                    (root / str(asset_id)).symlink_to(path)
                    assets.extend([dict(name=name, id=asset_id), dict(name=name + '.sig', url=name + '.sig')])
                bundle_checksums.record_build(paths, tag, sha, target, root)
            with zipfile.ZipFile(root / 'artifact.zip', 'w') as archive:
                for target in names:
                    archive.write(root / f'{target}.json', f'{target}.json')
            gh = root / 'gh'
            gh.write_text('''#!/bin/sh
set -eu
case "$*" in
    *--paginate*) cat "$FIXTURE/artifacts.json";;
    */runs/456) cat "$FIXTURE/run.json";;
    */artifacts/123/zip) cat "$FIXTURE/artifact.zip";;
    *) cat "$FIXTURE/${2##*/}";;
esac
''')
            gh.chmod(0o755)
            (root / 'artifacts.json').write_text(json.dumps([{'artifacts': [dict(
                name='updater-checksums-' + sha, id=123, expired=False, size_in_bytes=(root / 'artifact.zip').stat().st_size,
                workflow_run=dict(id=456, head_branch='master', head_repository_id=1, repository_id=1))]}]))
            (root / 'run.json').write_text(json.dumps(dict(path='.github/workflows/release.yml', event='workflow_dispatch', head_branch='master',
                head_repository={'full_name': repo}, repository={'full_name': repo}, head_sha=sha, conclusion='success')))
            release = dict(draft=True, tag_name=tag, target_commitish=sha, created_at='2026-11-30T09:00:00Z', body='Notes', assets=assets)
            args = ('feed-mob', 'peekoo-ai', tag)
            with chdir(root), patch.dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}', FIXTURE=str(root)), \
                    patch.object(guard.updater, 'fetch_asset_text', side_effect=lambda url: Path(url).read_text()), \
                    patch.object(guard.updater, 'fetch_manifest', side_effect=lambda url: json.loads(Path(url).read_text())):
                git = root / 'git'
                git.write_text('#!/bin/sh\ntest "$1 $2 $3" = "merge-base --is-ancestor ' + sha + '"\n')
                git.chmod(0o755)
                manifest = guard.updater.build_manifest(release, '1.2.3', False, *args)
                Path('latest.json').write_text(json.dumps(manifest))
                guard.verify_draft(release, *args, sha)
                Path('latest.json').write_text(json.dumps(dict(manifest, pub_date='yesterday')))
                with self.assertRaisesRegex(ValueError, 'manifest does not match'):
                    guard.verify_draft(release, *args, sha)
                old_bundle = Path('Peekoo_x64.msi')
                old_bundle.write_bytes(b'previous signed release')
                sign(old_bundle)
                Path('latest.json').write_text(json.dumps(guard.updater.build_manifest(release, '1.2.3', False, *args)))
                with self.assertRaisesRegex(ValueError, 'Bundle does not match the approved build: Peekoo_x64.msi'):
                    guard.verify_draft(release, *args, sha)

    def test_loads_all_platforms_from_one_successful_release_build(self):
        repo, tag, sha = 'feed-mob/peekoo-ai', 'v1.2.3', 'a' * 40
        records = {}
        expected = {}
        with tempfile.TemporaryDirectory() as tmp:
            for target, suffixes in bundle_checksums.TARGETS.items():
                paths = []
                for suffix in suffixes:
                    path = Path(tmp, 'Peekoo_' + target + suffix)
                    path.write_bytes(path.name.encode())
                    paths.append(path)
                    expected[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
                bundle_checksums.record_build(paths, tag, sha, target, Path(tmp))
                records[target + '.json'] = json.loads(Path(tmp, target + '.json').read_bytes())

        def pack():
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as archive:
                for name, record in records.items():
                    archive.writestr(name, json.dumps(record))
            return buf.getvalue()
        run = dict(path='.github/workflows/release.yml', event='workflow_run', head_branch='master',
                   head_repository={'full_name': repo}, repository={'full_name': repo}, head_sha=sha,
                   conclusion='success')
        artifact = dict(name='updater-checksums-' + sha, id=123, expired=False, size_in_bytes=len(pack()),
                        workflow_run=dict(id=456, head_branch='master', head_repository_id=1, repository_id=1))
        artifacts = [artifact]

        def api(args):
            if '--paginate' in args:
                return json.dumps([{'artifacts': artifacts}])
            if args[-1].endswith('/runs/456'):
                return json.dumps(run)
            self.assertTrue(args[-1].endswith('/artifacts/123/zip'))
            return pack()

        with patch.object(subprocess, 'check_output', side_effect=api), patch.object(subprocess, 'run') as ancestry:
            def verify():
                return bundle_checksums.build_checksums(repo, tag, sha)

            self.assertEqual(verify(), expected)
            ancestry.assert_any_call(['git', 'merge-base', '--is-ancestor', sha, sha], check=True)
            ancestry.assert_any_call(['git', 'merge-base', '--is-ancestor', sha, 'refs/remotes/origin/master'], check=True)
            linux = 'x86_64-unknown-linux-gnu.json'
            for field, value in [('tag', 'v1.2.2'), ('target_sha', 'b' * 40), ('target', 'x86_64-pc-windows-msvc')]:
                with patch.dict(records[linux], {field: value}), self.assertRaisesRegex(ValueError, 'does not match'):
                    verify()
            with patch.dict(records, {linux: records[linux]}, clear=True), self.assertRaisesRegex(ValueError, 'all three platforms'):
                verify()
            for field, value in [('event', 'pull_request'), ('head_branch', 'other'),
                                 ('path', '.github/workflows/ci.yml'), ('conclusion', 'failure'),
                                 ('head_repository', {'full_name': 'fork/repo'})]:
                with self.subTest(field=field), patch.dict(run, {field: value}), self.assertRaises(ValueError):
                    verify()
            with patch.dict(artifact, expired=True), self.assertRaisesRegex(ValueError, 'expired'):
                verify()
            artifacts.clear()
            with self.assertRaisesRegex(ValueError, 'No checksum record'):
                verify()


class RawManifestWhitespaceTests(unittest.TestCase):
    def test_fetch_rejects_untrimmed_nbsp_and_accepts_json_whitespace(self):
        document = b'{"version":"1.2.3"}'
        nbsp = "\u00a0".encode()

        def load(body):
            with patch.object(guard.updater.urllib.request, 'urlopen', return_value=io.BytesIO(body)):
                return guard.updater.fetch_manifest('https://example.invalid/latest.json')

        for body in (nbsp + document, document + nbsp):
            with self.subTest(body=body), self.assertRaises(json.JSONDecodeError):
                load(body)
        self.assertEqual(load(b' \t\r\n' + document + b'\n'), {'version': '1.2.3'})
