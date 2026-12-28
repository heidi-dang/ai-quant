"""The optional Linux paper driver's complete wheel-only dependency set."""

from pathlib import Path
import unittest


class PaperDriverLockTests(unittest.TestCase):
    def test_exact_hash_pinned_dependencies_and_python_marker(self):
        lock = Path(__file__).resolve().parents[2] / "requirements" / "paper-postgres.txt"
        self.assertTrue(lock.is_file(), "optional PostgreSQL driver lock missing")
        entries = [
            line.strip() for line in lock.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(entries, [
            "psycopg==3.3.11 --hash=sha256:df7bcaeacddfe33dd05bf8d83b1ea575af3a1f79346f6a675f5f78d32eccc94e",
            "typing-extensions==4.16.0 ; python_version < '3.13' --hash=sha256:481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
        ])
