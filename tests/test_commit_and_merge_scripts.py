"""Test worktree-safe project resolution, --artifacts forwarding, and merge-pr staleness notes."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
NEW_MSG = ROOT / "scaffold/new-commit-message.sh"
CHECK_MSG = ROOT / "scaffold/check-commit-standards.sh"
MERGE_PR = ROOT / "scaffold/merge-pr.sh"


class CommitAndMergeScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "my-real-repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "--initial-branch=main"], cwd=self.repo, check=True)
        scripts_dir = self.repo / "scripts"
        scripts_dir.mkdir()
        for src, name in (
            (NEW_MSG, "new-commit-message.sh"),
            (CHECK_MSG, "check-commit-standards.sh"),
            (MERGE_PR, "merge-pr.sh"),
        ):
            dst = scripts_dir / name
            shutil.copy2(src, dst)
            dst.chmod(0o755)
        (self.repo / "README.md").write_text("# test\n")
        self._commit(self.repo, "bootstrap: init")

    def _commit(self, cwd, msg, epoch=None):
        subprocess.run(["git", "add", "-A"], cwd=cwd, check=True)
        env = dict(os.environ)
        if epoch is not None:
            stamp = f"{int(epoch)} +0900"
            env["GIT_AUTHOR_DATE"] = stamp
            env["GIT_COMMITTER_DATE"] = stamp
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "commit", "-qm", msg],
            cwd=cwd, env=env, check=True,
        )

    def _make_worktree(self, name="pt-scratch-worktree"):
        wt = self.root / name
        subprocess.run(
            ["git", "worktree", "add", "-q", "-b", f"branch-{name}", str(wt), "main"],
            cwd=self.repo, check=True,
        )
        return wt

    def test_worktree_uses_spec_project_id_ignoring_fenced_examples(self):
        spec = self.repo / "records/SPEC.md"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text(
            "# Spec\n\n"
            "```markdown\n- Project id: wrong-example\n```\n\n"
            "- Project id: `Custom_Id`\n"
        )
        self._commit(self.repo, "bootstrap: add spec")
        wt = self._make_worktree("some-random-worktree-dir")
        out_msg = self.root / "msg1.txt"
        subprocess.run(
            ["sh", "scripts/new-commit-message.sh", "--subject", "feat: check",
             "--agent", "tester", "--output", str(out_msg)],
            cwd=wt, check=True, capture_output=True, text=True,
        )
        self.assertIn("project: Custom_Id\n", out_msg.read_text())

    def test_worktree_falls_back_to_main_repo_dir_when_spec_missing_or_empty(self):
        spec = self.repo / "records/SPEC.md"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text("# Spec\n\n- Project id:\n")
        self._commit(self.repo, "bootstrap: empty spec")
        wt = self._make_worktree("unrelated-temp-tree")
        out_msg = self.root / "msg2.txt"
        subprocess.run(
            ["sh", "scripts/new-commit-message.sh", "--subject", "feat: check",
             "--agent", "tester", "--output", str(out_msg)],
            cwd=wt, check=True, capture_output=True, text=True,
        )
        self.assertIn("project: my-real-repo\n", out_msg.read_text())

        # Explicit --project still wins.
        out_override = self.root / "msg3.txt"
        subprocess.run(
            ["sh", "scripts/new-commit-message.sh", "--subject", "feat: check",
             "--agent", "tester", "--project", "explicit-id", "--output", str(out_override)],
            cwd=wt, check=True, capture_output=True, text=True,
        )
        self.assertIn("project: explicit-id\n", out_override.read_text())

    def test_merge_pr_forwards_artifacts_uses_worktree_project_and_warns_stale(self):
        old_ts = time.time() - 10 * 86400
        (self.repo / "records").mkdir(exist_ok=True)
        (self.repo / "records/SPEC.md").write_text("# Spec\n\n- Project id: my-real-repo\n")
        (self.repo / "records/STATUS.md").write_text("# Status\n")
        (self.repo / "records/PLANS.md").write_text("# Plans\n")
        self._commit(self.repo, "bootstrap: records", epoch=old_ts)
        subprocess.run(
            ["git", "remote", "add", "origin", "git@github.com:LPFchan/my-real-repo.git"],
            cwd=self.repo, check=True,
        )
        wt = self._make_worktree("pt-merge-tree")

        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        capture_file = self.root / "gh-captured.txt"
        gh_stub = fake_bin / "gh"
        gh_stub.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"pr\" ] && [ \"$2\" = \"view\" ]; then\n"
            "  printf '%s\\n' \"$FAKE_GH_VIEW\"\n"
            "  exit 0\n"
            "fi\n"
            "if [ \"$1\" = \"pr\" ] && [ \"$2\" = \"merge\" ]; then\n"
            "  printf '%s\\n' \"$@\" > \"$FAKE_GH_CAPTURE\"\n"
            "  exit 0\n"
            "fi\n"
            "exit 1\n"
        )
        gh_stub.chmod(0o755)

        sections = self.root / "sections.txt"
        sections.write_text(
            "changes:\n- add feature\n"
            "rationale:\n- needed\n"
            "checks:\n- unit tests pass\n"
        )
        env = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_GH_CAPTURE": str(capture_file),
            "FAKE_GH_VIEW": "deadbeef1234\nsrc/core.py",
        }
        res = subprocess.run(
            [
                "sh", "scripts/merge-pr.sh",
                "--pr", "42",
                "--subject", "feat: add core",
                "--changes-file", str(sections),
                "--agent", "gemini-4-neon",
                "--artifacts", "RSH-20261229-001, DEC-20261229-001",
            ],
            cwd=wt, env=env, text=True, capture_output=True, check=True,
        )
        # Warns on stderr because code PR skips records/ while STATUS/PLANS are 10d old.
        self.assertIn("PR #42 changes code without records/ update", res.stderr)
        self.assertIn("records/STATUS.md", res.stderr)
        self.assertIn("records/PLANS.md", res.stderr)

        captured = capture_file.read_text()
        self.assertIn("project: my-real-repo\n", captured)
        self.assertIn("artifacts: RSH-20261229-001, DEC-20261229-001", captured)
        self.assertIn("deadbeef1234", captured)

        # Quiet when the PR itself touches records/.
        env["FAKE_GH_VIEW"] = "deadbeef5678\nsrc/core.py\nrecords/STATUS.md"
        res_clean = subprocess.run(
            [
                "sh", "scripts/merge-pr.sh",
                "--pr", "43",
                "--subject", "feat: add core with status",
                "--changes-file", str(sections),
                "--agent", "gemini-4-neon",
            ],
            cwd=wt, env=env, text=True, capture_output=True, check=True,
        )
        self.assertEqual(res_clean.stderr, "")


if __name__ == "__main__":
    unittest.main()
