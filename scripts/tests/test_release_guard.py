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
from pathlib import Path
from unittest.mock import patch

from scripts import release_guard as guard
from scripts import appimage_checksum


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
            with patch.object(guard, 'verify_build_record') as verify:
                self.assertEqual(guard.verify_appimage(release, tag, sha), digest)
                verify.assert_called_once_with('feed-mob/peekoo-ai', tag, sha, asset['name'], digest)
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
                       assets=[dict(name=n, url=n) for n in names])
        args = ('feed-mob', 'peekoo-ai', 'v1.2.3')
        with patch.object(guard.updater, 'fetch_asset_text', return_value='test-signature'):
            actual = guard.updater.build_manifest(release, '1.2.3', False, *args)
        with patch.object(guard.updater, 'fetch_asset_text', side_effect=lambda asset:
                          json.dumps(actual) if asset == 'latest.json' else 'test-signature'):
            with self.assertRaises(ValueError):
                guard.verify_draft(release, *args, 'a' * 40)
            with patch.object(guard, 'verify_bundle_signatures') as verify:
                guard.verify_draft(release, *args, 'a' * 40)
                verify.assert_called_once()
            del actual['platforms']['windows-x86_64']
            with self.assertRaisesRegex(ValueError, 'does not match'):
                guard.verify_draft(release, *args, 'a' * 40)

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
                guard.verify_bundle_signatures(assets, 'org', 'repo', 'v1.2.3', {})
                payload.write_bytes(b'different installer')
                with self.assertRaises(subprocess.CalledProcessError):
                    guard.verify_bundle_signatures(assets, 'org', 'repo', 'v1.2.3', {})


class LinuxBuildRecordTests(unittest.TestCase):
    def test_only_accepts_the_bytes_recorded_by_a_successful_release_build(self):
        repo, tag, sha = 'feed-mob/peekoo-ai', 'v1.2.3', 'a' * 40
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp, 'Peekoo_1.2.3_amd64.AppImage')
            image.write_bytes(b'original build')
            appimage_checksum.record_build([str(image)], tag, sha, Path(tmp))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as archive:
                archive.write(Path(tmp, appimage_checksum.RECORD), appimage_checksum.RECORD)
        run = dict(path='.github/workflows/release.yml', event='workflow_run', head_branch='master',
                   head_repository={'full_name': repo}, repository={'full_name': repo}, head_sha=sha,
                   conclusion='success')
        artifact = dict(name='appimage-checksum-' + sha, id=123, expired=False, size_in_bytes=len(buf.getvalue()),
                        workflow_run=dict(id=456, head_branch='master', head_repository_id=1, repository_id=1))
        artifacts = [artifact]

        def api(args):
            if '--paginate' in args:
                return json.dumps([{'artifacts': artifacts}])
            if args[-1].endswith('/runs/456'):
                return json.dumps(run)
            self.assertTrue(args[-1].endswith('/artifacts/123/zip'))
            return buf.getvalue()

        original = hashlib.sha256(b'original build').hexdigest()
        with patch.object(subprocess, 'check_output', side_effect=api), patch.object(subprocess, 'run') as ancestry:
            def verify(digest=original):
                appimage_checksum.verify_build_record(repo, tag, sha, image.name, digest)

            verify()
            ancestry.assert_any_call(['git', 'merge-base', '--is-ancestor', sha, sha], check=True)
            ancestry.assert_any_call(['git', 'merge-base', '--is-ancestor', sha, 'refs/remotes/origin/master'], check=True)
            with self.assertRaisesRegex(ValueError, 'does not match'):
                verify(hashlib.sha256(b'replacement').hexdigest())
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
