"""Each original roadmap package and gate has exactly one honest status row."""
from pathlib import Path
import re
import unittest

DOCS = Path(__file__).resolve().parents[1] / "docs"


class RoadmapAcceptanceTests(unittest.TestCase):
    def test_register_covers_the_immutable_roadmap(self):
        roadmap = (DOCS / "MASTER_ROADMAP.md").read_text()
        register = (DOCS / "ROADMAP_ACCEPTANCE.md").read_text()
        packages = re.findall(r"^- (WP\d{2}) ", roadmap, re.M)
        gates = re.findall(r"^- (G\d{2}) ", roadmap, re.M)
        rows = re.findall(r"^\| ((?:WP|G)\d{2}) \| (.*?) \| (Partial|Pending|Conditional|Accepted) \| (.*?) \|$", register, re.M)
        self.assertEqual(len(packages), 96)
        self.assertEqual(len(gates), 48)
        self.assertEqual([row[0] for row in rows], packages + gates)
        self.assertTrue(all(name and detail for _, name, _, detail in rows))
        for identity, _, state, evidence in rows:
            if state == "Accepted":
                with self.subTest(identity=identity):
                    self.assertRegex(evidence, r"\b[0-9a-f]{7,40}\b")
                    self.assertIn("scope", evidence.lower())
