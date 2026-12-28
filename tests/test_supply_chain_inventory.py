import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "check_supply_chain", Path(__file__).resolve().parents[1] / "scripts/check_supply_chain.py")
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


class SupplyChainTests(unittest.TestCase):
    def test_pin_parser_rejects_unreviewed_or_unlocked_dependency(self):
        entries = inventory.parse_lock("requirements/coverage.txt",
            "coverage==7.10.7 --hash=sha256:" + inventory.WHEELS["coverage"]["sha256"])
        self.assertEqual(entries[0]["license"], "Apache-2.0")
        for invalid in ("coverage>=7.10.7", "coverage==7.10.7 --hash=sha256:" + "0"*64,
                        "other==1.0 --hash=sha256:" + "a"*64):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                inventory.parse_lock("requirements/coverage.txt", invalid)

    def test_conditional_dependency_marker_and_scope_cannot_drift(self):
        row = inventory.WHEELS["typing-extensions"]
        pin = "typing-extensions==4.16.0"
        suffix = " --hash=sha256:" + row["sha256"]
        entries = inventory.parse_lock("requirements/paper-postgres.txt",
                                      pin + " ; python_version < '3.13'" + suffix)
        self.assertEqual(entries[0]["marker"], "python_version < '3.13'")
        for bad in (pin + suffix, pin + " ; python_version < '3.12'" + suffix):
            with self.assertRaises(ValueError):
                inventory.parse_lock("requirements/paper-postgres.txt", bad)
        with self.assertRaises(ValueError):
            inventory.parse_lock("requirements/coverage.txt",
                                 pin + " ; python_version < '3.13'" + suffix)

    def test_artifact_tampering_and_missing_refusal(self):
        with tempfile.TemporaryDirectory() as root:
            row = inventory.WHEELS["coverage"]
            path = Path(root) / row["artifact"]
            with self.assertRaises(ValueError):
                inventory.verify_file(path, row["sha256"])
            path.write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                inventory.verify_file(path, row["sha256"])

    def test_unpinned_action_rejected(self):
        with self.assertRaises(ValueError):
            inventory.parse_actions("      - uses: actions/checkout@v5\n")

    def test_canonical_manifest_validation_rejects_tampering(self):
        manifest = {"scope": "known", "items": [{"sha256": "a"*64}]}
        data = inventory.encode(manifest)
        inventory.validate_manifest(data, manifest)
        altered = json.loads(data)
        altered["items"][0]["sha256"] = "b"*64
        with self.assertRaises(ValueError):
            inventory.validate_manifest(inventory.encode(altered), manifest)
        with self.assertRaises(ValueError):
            inventory.validate_manifest(b'{"scope":"bad","scope":"known","items":[]}', manifest)

    def test_static_import_inventory_and_unknown_dependency(self):
        source = {"src/ai_quant/example.py": b"import json, psycopg\nfrom ai_quant import domain\nfrom . import x\n"}
        result = {row["module"]: row["kind"] for row in inventory.import_inventory(source)}
        self.assertEqual(result, {"ai_quant": "project", "json": "stdlib", "psycopg": "locked-wheel"})
        with self.assertRaises(ValueError):
            inventory.import_inventory({"src/ai_quant/example.py": b"import unreviewed_library"})

    def test_actual_committed_inventory_matches_exact_blob(self):
        manifest = inventory.build(inventory.ROOT)
        files = manifest["source"]["files"]
        source = next(row for row in files if row["path"] == "pyproject.toml")
        blob = inventory.git(inventory.ROOT, "cat-file", "blob", source["git_blob"])
        self.assertEqual(source["sha256"], inventory.digest(blob))
        self.assertEqual(source["bytes"], len(blob))
        self.assertGreater(len(files), 10)
        self.assertFalse(manifest["limitations"]["g19_qualified"])
        self.assertEqual(manifest["limitations"]["vulnerability_scan"], "NOT_RUN")
        self.assertEqual(len(manifest["dependencies"]), 7)
        altered = json.loads(inventory.encode(manifest))
        altered["source"]["files"].pop()
        with self.assertRaises(ValueError):
            inventory.validate_manifest(inventory.encode(altered), manifest)
