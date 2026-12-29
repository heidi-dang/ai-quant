"""Executable offline workspace contract."""
from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext
from html.parser import HTMLParser
import subprocess
import sys
import unittest

from ai_quant.research_demo_workspace import build_demo_workspace


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.urls = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.urls.extend(value for key, value in attrs if key in {"href", "src", "action"})


class DemoWorkspaceTests(unittest.TestCase):
    def test_exact_fixture_and_read_only_projections(self):
        demo = build_demo_workspace()
        venue = demo.market.instruments[0].venues[0]
        self.assertEqual(venue.bars[0].open, Decimal("10"))
        self.assertEqual(venue.bars[0].close, Decimal("12"))
        self.assertEqual(venue.bars[0].volume, Decimal("3"))
        self.assertIn("source-rights-unqualified", venue.badges)
        self.assertEqual(demo.admin.status, "paused")
        self.assertFalse(demo.admin.authorization_granted)
        self.assertFalse(demo.admin.capabilities.entry_review_ready)
        self.assertEqual(demo.admin.reviews[0].status, "declined")
        self.assertEqual(demo.learning.verified_exercise_receipt_count, 1)
        self.assertEqual(demo.learning.required_exercise_count, 2)
        self.assertFalse(demo.learning.promotion_enabled)
        self.assertTrue(demo.market.verify_digest())
        self.assertTrue(demo.admin.verify_digest())
        with self.assertRaises(FrozenInstanceError):
            demo.html = ""

    def test_deterministic_document_and_module_stdout(self):
        demo = build_demo_workspace()
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(demo, build_demo_workspace())
        result = subprocess.run(
            [sys.executable, "-m", "ai_quant.research_demo_workspace"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(result.stdout, demo.html + "\n")
        self.assertEqual(result.stderr, "")
        doc = Document()
        doc.feed(demo.html)
        self.assertIn("html", doc.tags)
        self.assertFalse(set(doc.tags) & {"script", "link", "img", "form", "button", "iframe"})
        self.assertEqual(doc.urls, [])
        for label in ("NON-ACTIONABLE", "SYNTHETIC ONLY", "RIGHTS UNQUALIFIED",
                      "PAUSED", "DECLINED", "1 / 2 verified exercises"):
            self.assertIn(label, demo.html)

    def test_independent_projection_pins_and_tampering(self):
        from unittest.mock import patch
        from ai_quant import research_demo_workspace as workspace

        demo = build_demo_workspace()
        self.assertEqual(demo.market.digest_sha256,
                         "a77a77235e3cc8e210b3865d9653cb5540ed662309ddb1c7d83f3deea75c4170")
        self.assertEqual(demo.admin.projection_digest,
                         "6bf39c0be5df7d57c2429d15c8cff224f5fb96a934c3d2b3f2bc362747d64634")
        self.assertEqual(demo.learning.sha256,
                         "2d12cb73d9ec3387e2046332c5775c6096c2ee3db29a5e346bcb7178d39ba015")
        for name in ("MARKET", "ADMIN", "LEARNING", "MANDATE", "REVIEW", "HEALTH",
                     "ELIGIBILITY", "CURRICULUM", "ROSTER", "FRESHNESS"):
            with self.subTest(pin=name), patch.object(workspace, f"_{name}_PIN", "0" * 64):
                with self.assertRaises(ValueError):
                    build_demo_workspace()
