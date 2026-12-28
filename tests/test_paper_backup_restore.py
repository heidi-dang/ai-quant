"""Offline controls for the opt-in authenticated backup digest fixture."""

from pathlib import Path
import tempfile
import unittest


class PaperBackupRestoreTests(unittest.TestCase):
    def test_backup_digest_and_size_reject_changed_or_truncated_bytes(self):
        from scripts.check_paper_backup_restore import backup_receipt, verify_backup

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.dump"
            path.write_bytes(b"synthetic backup payload")
            receipt = backup_receipt(path)
            verify_backup(path, receipt)
            for payload in (b"synthetic backup payloae", b"synthetic"):
                path.write_bytes(payload)
                with self.assertRaises(ValueError):
                    verify_backup(path, receipt)

    def test_symlink_backup_is_rejected(self):
        from scripts.check_paper_backup_restore import backup_receipt

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.dump"
            path.write_bytes(b"synthetic backup payload")
            linked = Path(directory) / "linked.dump"
            linked.symlink_to(path)
            with self.assertRaises(ValueError):
                backup_receipt(linked)

    def test_snapshot_mismatch_never_authorizes_admission(self):
        from scripts.check_paper_backup_restore import reconciliation_gate

        source = {"balances": "a" * 64, "positions": "b" * 64}
        reconciliation_gate(source, dict(source))
        with self.assertRaises(ValueError):
            reconciliation_gate(source, {"balances": "a" * 64, "positions": "c" * 64})
        with self.assertRaises(ValueError):
            reconciliation_gate(source, {})
