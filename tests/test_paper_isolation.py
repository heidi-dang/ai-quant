"""The offline qualification harness must deny mutation imports and socket APIs."""

from pathlib import Path
import shutil
import tempfile
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PaperIsolationTests(unittest.TestCase):
    def test_restricted_fixture_package_replay_and_import_denial(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/check_paper_isolation.py")],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Research fixture replay verified", result.stdout)
        self.assertIn("Isolated synthetic research baseline verified", result.stdout)
        self.assertIn("Authoritative mutation imports denied: 20", result.stdout)
        self.assertIn("Isolated synthetic snapshot-plus-delta verified", result.stdout)
        self.assertIn("Isolated synthetic fenced research job verified", result.stdout)
        self.assertIn("Socket creation blocked by Python audit hook", result.stdout)
        self.assertIn("Production isolation remains unqualified", result.stdout)

    def test_dependency_check_rejects_direct_authority_import(self):
        from scripts.check_paper_isolation import dependency_check

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "ai_quant"
            shutil.copytree(ROOT / "src" / "ai_quant", source)
            module = source / "market_data.py"
            with module.open("a") as stream:
                stream.write("\nfrom ai_quant.paper_postgres import PaperPostgresFixtureStore\n")
            with self.assertRaisesRegex(RuntimeError, "Unapproved fixture dependency"):
                dependency_check(source)
