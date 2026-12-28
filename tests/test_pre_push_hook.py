"""Run the shipped pre-push hook against a fixture repository."""

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

HOOK = Path(__file__).resolve().parents[1] / "scaffold/.githooks/pre-push"
ZERO = "0" * 40


class PrePushHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", "--initial-branch=main"], cwd=self.repo, check=True)
        (self.repo / "app.txt").write_text("init\n")
        subprocess.run(["git", "add", "app.txt"], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "commit", "-qm", "init"],
            cwd=self.repo, check=True,
        )
        self.head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.repo, text=True
        ).strip()

    def write_ci(self, body, executable=True):
        ci = self.repo / "scripts/ci.sh"
        ci.parent.mkdir(parents=True, exist_ok=True)
        ci.write_text(body)
        ci.chmod(0o755 if executable else 0o644)
        return ci

    def commit_file(self, path, content, msg, epoch=None):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        subprocess.run(["git", "add", path], cwd=self.repo, check=True)
        env = dict(os.environ)
        if epoch is not None:
            stamp = f"{int(epoch)} +0900"
            env["GIT_AUTHOR_DATE"] = stamp
            env["GIT_COMMITTER_DATE"] = stamp
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "commit", "-qm", msg],
            cwd=self.repo, env=env, check=True,
        )
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.repo, text=True
        ).strip()

    def run_hook(self, stdin_lines=None, extra_env=None):
        if stdin_lines is None:
            stdin_lines = f"refs/heads/main {self.head} refs/heads/main {ZERO}\n"
        env = {k: v for k, v in os.environ.items()
               if k not in {"SKIP_LOCAL_CI", "GITHUB_ACTIONS", "SYNC_VERSION"}}
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["sh", str(HOOK)], cwd=self.repo, input=stdin_lines,
            env=env, text=True, capture_output=True,
        )

    def test_repo_without_ci_script_passes_quietly(self):
        res = self.run_hook()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stderr, "")

    def test_passing_ci_script_runs_and_allows_push(self):
        marker = self.repo / "ran.marker"
        self.write_ci(f"#!/bin/sh\necho ok > '{marker}'\n")
        res = self.run_hook()
        self.assertEqual(res.returncode, 0)
        self.assertTrue(marker.is_file())
        self.assertIn("running ./scripts/ci.sh", res.stderr)

    def test_failing_ci_script_blocks_push(self):
        self.write_ci("#!/bin/sh\necho 'lint failed' >&2\nexit 7\n")
        res = self.run_hook()
        self.assertEqual(res.returncode, 7)
        self.assertIn("lint failed", res.stderr)

    def test_bypasses_and_delete_only_push_skip_ci(self):
        self.write_ci("#!/bin/sh\nexit 9\n")
        for label, stdin_lines, env in (
            ("SKIP_LOCAL_CI=1", None, {"SKIP_LOCAL_CI": "1"}),
            ("GITHUB_ACTIONS=true", None, {"GITHUB_ACTIONS": "true"}),
            ("SYNC_VERSION", None, {"SYNC_VERSION": "2.0.13"}),
            ("delete-only", f"(delete) {ZERO} refs/heads/old {self.head}\n", None),
        ):
            with self.subTest(case=label):
                res = self.run_hook(stdin_lines=stdin_lines, extra_env=env)
                self.assertEqual(res.returncode, 0)

    def test_non_executable_ci_script_warns_without_blocking(self):
        self.write_ci("#!/bin/sh\nexit 9\n", executable=False)
        res = self.run_hook()
        self.assertEqual(res.returncode, 0)
        self.assertIn("not executable", res.stderr)

    def test_single_commit_push_warns_when_status_or_plans_stale(self):
        old_ts = time.time() - 12 * 86400
        self.commit_file("records/STATUS.md", "# Status\n", "status", epoch=old_ts)
        prev = self.commit_file("records/PLANS.md", "# Plans\n", "plans", epoch=old_ts)
        tip = self.commit_file("src/mod.py", "x = 1\n", "code change")

        # Single-commit push (prev..tip) still catches 12-day-old STATUS/PLANS.
        res = self.run_hook(f"refs/heads/main {tip} refs/heads/main {prev}\n")
        self.assertEqual(res.returncode, 0)
        self.assertIn("pushing code without records/ update", res.stderr)
        self.assertIn("records/STATUS.md", res.stderr)
        self.assertIn("records/PLANS.md", res.stderr)

        # Automated sync stays quiet.
        res_sync = self.run_hook(
            f"refs/heads/main {tip} refs/heads/main {prev}\n",
            extra_env={"SYNC_VERSION": "2.0.13"},
        )
        self.assertEqual(res_sync.returncode, 0)
        self.assertEqual(res_sync.stderr, "")

        # New branch push off origin/main also detects stale records.
        subprocess.run(["git", "update-ref", "refs/remotes/origin/main", prev], cwd=self.repo, check=True)
        res_branch = self.run_hook(f"refs/heads/feat {tip} refs/heads/feat {ZERO}\n")
        self.assertEqual(res_branch.returncode, 0)
        self.assertIn("records/STATUS.md", res_branch.stderr)

        # Pushing a commit that updates records/ silences the note.
        tip2 = self.commit_file("records/STATUS.md", "# Updated\n", "update status")
        res_ok = self.run_hook(f"refs/heads/main {tip2} refs/heads/main {tip}\n")
        self.assertEqual(res_ok.returncode, 0)
        self.assertEqual(res_ok.stderr, "")


if __name__ == "__main__":
    unittest.main()
