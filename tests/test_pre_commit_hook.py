"""Run the shipped pre-commit hook against a staged fixture repository."""

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

HOOK = Path(__file__).resolve().parents[1] / "scaffold/.githooks/pre-commit"


class PreCommitLineLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)

    def stage(self, path, lines):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n" * lines)
        subprocess.run(["git", "add", path], cwd=self.repo, check=True)

    def stage_text(self, path, content):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        subprocess.run(["git", "add", path], cwd=self.repo, check=True)

    def commit(self, msg, epoch=None):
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

    def hook(self):
        result = subprocess.run(["sh", str(HOOK)], cwd=self.repo, text=True,
                                capture_output=True)
        self.assertEqual(result.returncode, 0)
        return result.stderr

    def test_long_code_file_warns_without_blocking(self):
        self.stage("src/big file.py", 1001)
        out = self.hook()
        self.assertIn("src/big file.py has 1001 lines (limit 1000)", out)
        self.assertIn("real responsibility", out)

    def test_code_at_limit_docs_records_and_non_code_are_quiet(self):
        self.stage("src/ok.ts", 1000)
        self.stage("docs/guide.py", 2000)
        self.stage("records/notes.sh", 2000)
        self.stage("README.md", 2000)
        self.stage("package-lock.json", 2000)
        self.assertEqual(self.hook(), "")

    def test_only_staged_content_is_measured(self):
        self.stage("app.go", 10)
        (self.repo / "app.go").write_text("x\n" * 5000)
        self.assertEqual(self.hook(), "")

    def test_prod_python_sys_modules_shim_warns_but_tests_stay_quiet(self):
        self.stage_text("src/facade.py", "import sys\npkg = sys.modules[__package__]\n")
        self.stage_text("src/entry.py", "import sys\nsys.modules.setdefault('x', object())\n")
        self.stage_text("tests/test_app.py", "import sys\nsys.modules.setdefault('x', object())\n")
        self.stage_text("src/test_helper.py", "import sys\npkg = sys.modules[__package__]\n")
        out = self.hook()
        self.assertIn("src/facade.py uses sys.modules indirection", out)
        self.assertIn("src/entry.py uses sys.modules indirection", out)
        self.assertNotIn("tests/test_app.py", out)
        self.assertNotIn("src/test_helper.py", out)

    def test_js_test_source_eval_warns_but_prod_stays_quiet(self):
        self.stage_text("tests/ui.test.ts", "const fn = new Function('return 1');\n")
        self.stage_text("src/widget.spec.js", "vm.runInContext(code, ctx);\n")
        self.stage_text("src/runtime.ts", "const fn = new Function('return 1');\n")
        out = self.hook()
        self.assertIn("tests/ui.test.ts evaluates source strings", out)
        self.assertIn("src/widget.spec.js evaluates source strings", out)
        self.assertNotIn("src/runtime.ts", out)

    def test_stale_records_by_age_warns_on_code_stage_unless_records_staged(self):
        old_ts = time.time() - 10 * 86400
        self.stage_text("records/STATUS.md", "# Status\n")
        self.stage_text("records/PLANS.md", "# Plans\n")
        self.commit("init records", epoch=old_ts)

        # Non-code docs stay quiet even when records are old.
        self.stage_text("README.md", "hi\n")
        self.assertEqual(self.hook(), "")

        # Staging code without records/ warns once with both stale docs.
        self.stage_text("src/app.py", "print(1)\n")
        out = self.hook()
        self.assertIn("code staged without records/ update", out)
        self.assertIn("records/STATUS.md", out)
        self.assertIn("records/PLANS.md", out)

        # Staging any records/ file silences the staleness note.
        self.stage_text("records/STATUS.md", "# Status updated\n")
        self.assertEqual(self.hook(), "")

    def test_stale_records_by_commit_count_warns_after_five_non_record_commits(self):
        now = time.time()
        self.stage_text("records/STATUS.md", "# Status\n")
        self.stage_text("records/PLANS.md", "# Plans\n")
        self.commit("init records", epoch=now)

        for i in range(5):
            self.stage_text("src/app.py", f"v = {i}\n")
            self.commit(f"code {i}", epoch=now + i + 1)

        # Exactly 5 non-record commits behind is still within threshold.
        self.stage_text("src/app.py", "v = 5\n")
        self.assertEqual(self.hook(), "")
        self.commit("code 5", epoch=now + 6)

        # 6th non-record commit behind triggers advisory warning.
        self.stage_text("src/app.py", "v = 6\n")
        out = self.hook()
        self.assertIn("6 commits behind", out)
        self.assertIn("records/STATUS.md", out)
        self.assertIn("records/PLANS.md", out)


if __name__ == "__main__":
    unittest.main()
