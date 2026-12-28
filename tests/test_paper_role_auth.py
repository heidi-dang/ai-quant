"""Opt-in authenticated PostgreSQL fixture qualification."""

import base64
import hashlib
import hmac
from pathlib import Path
import stat
import subprocess
import tempfile
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PaperRoleAuthTests(unittest.TestCase):
    def test_scram_verifier_format_and_password_separation(self):
        from scripts.check_paper_role_auth import scram_verifier

        password = "synthetic-unit-password"
        salt = bytes(range(16))
        verifier = scram_verifier(password, salt)
        scheme, params, keys = verifier.split("$")
        self.assertEqual(scheme, "SCRAM-SHA-256")
        iterations, encoded_salt = params.split(":")
        self.assertEqual(iterations, "4096")
        self.assertEqual(base64.b64decode(encoded_salt), salt)
        salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 4096)
        client = hmac.digest(salted, b"Client Key", "sha256")
        expected = (hashlib.sha256(client).digest(),
                    hmac.digest(salted, b"Server Key", "sha256"))
        self.assertEqual(tuple(map(base64.b64decode, keys.split(":"))), expected)
        self.assertNotIn(password, verifier)
        self.assertNotEqual(verifier, scram_verifier("different-fixture-password", salt))

    def test_harness_exposes_no_default_connection_or_credentials(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/check_paper_role_auth.py"),
                                 "--help"], cwd=ROOT, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--postgres", result.stdout)

    def test_private_file_exclusive_mode(self):
        from scripts.check_paper_role_auth import private_file

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture"
            private_file(path, "unit-test-only")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                private_file(path, "replacement")
            self.assertEqual(path.read_text(), "unit-test-only")

    def test_explicit_opt_in_required(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/check_paper_role_auth.py")],
            cwd=ROOT, capture_output=True, text=True, timeout=5,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("explicit --postgres required", result.stderr)
