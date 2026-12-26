"""Run the shipped pre-commit hook against a staged fixture repository."""

from pathlib import Path
import subprocess
import tempfile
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


if __name__ == "__main__":
    unittest.main()
