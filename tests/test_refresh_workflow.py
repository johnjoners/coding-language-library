import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class RefreshWorkflowTests(unittest.TestCase):
    def test_refresh_keeps_branch_when_merge_fails(self):
        self.run_refresh(merge_fails=True)

    def test_refresh_opens_and_merges_a_pull_request_then_deletes_branch(self):
        self.run_refresh(merge_fails=False)

    def test_refresh_keeps_branch_when_merge_is_pending(self):
        self.run_refresh(merge_fails=False, merge_pending=True)

    def run_refresh(self, merge_fails, merge_pending=False):
        workflow = yaml.safe_load((ROOT / '.github/workflows/refresh-sources.yml').read_text())
        steps = workflow['jobs']['check-and-propose']['steps']
        script = next(step['run'] for step in steps if 'gh pr' in step.get('run', ''))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / 'remote.git'
            repo = root / 'repo'
            repo.mkdir()
            subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
            subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
            def git(*args):
                return subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True, text=True)
            git('config', 'user.name', 'Test')
            git('config', 'user.email', 'test@example.invalid')
            git('remote', 'add', 'origin', str(remote))
            (repo / 'data').mkdir()
            (repo / 'data/snapshot.json').write_text('{}\n')
            git('add', 'data')
            git('commit', '-qm', 'base')
            git('push', '-q', '-u', 'origin', 'main')
            (repo / 'data/snapshot.json').write_text('{"updated": true}\n')
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            gh = bin_dir / 'gh'
            gh.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$GH_LOG"\nif [ "$1 $2" = "pr create" ]; then printf "%s\\n" "https://example.invalid/pull/1"; fi\nif [ "$1 $2" = "pr merge" ] && [ "$FAIL_MERGE" = 1 ]; then exit 1; fi\nif [ "$1 $2" = "pr view" ]; then if [ "$MERGE_PENDING" = 1 ]; then printf "OPEN\\n"; else printf "MERGED\\n"; fi; fi\n')
            gh.chmod(0o755)
            log = root / 'gh.log'
            env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}', GH_LOG=str(log), GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1', FAIL_MERGE='1' if merge_fails else '0', MERGE_PENDING='1' if merge_pending else '0')
            completed = subprocess.run(['bash', '-e', '-c', script], cwd=repo, env=env, capture_output=True, text=True)
            calls = log.read_text() if log.exists() else ''
            self.assertEqual(completed.returncode == 0, not (merge_fails or merge_pending), completed.stderr)
            self.assertIn('pr create ', calls)
            self.assertIn('pr merge ', calls)
            self.assertIn('--match-head-commit', calls)
            branches = subprocess.run(['git', '--git-dir', str(remote), 'for-each-ref', '--format=%(refname)', 'refs/heads/automated/'], check=True, capture_output=True, text=True)
            expected = 'refs/heads/automated/source-refresh-123-1\n' if merge_fails or merge_pending else ''
            self.assertEqual(branches.stdout, expected)


if __name__ == '__main__':
    unittest.main()
