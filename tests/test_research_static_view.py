"""Offline static HTML rendering for validated synthetic research projections."""

from dataclasses import replace
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse
import unittest

from ai_quant.contracts import canonical_hash
from ai_quant.research_static_view import (
    ResearchStaticViewError,
    render_research_static_view,
)
from tests.test_paper_admin_view import project as admin_project
from tests.test_research_learning_view import (
    NOW as LEARNING_NOW,
    EvidenceStatus,
    project as learning_project,
    receipt as learning_receipt,
)
from tests.test_research_market_view import (
    at,
    bar_series,
    book_material,
    evidence,
)
from ai_quant.research_market_view import project_market_view


# Fixture expectations are recorded separately from projection instances.
EXPECTED_MARKET_SHA256 = "a3d8f0c576b8966fb40477e80c4284fdb1ab39ae199d585b11c92b4ca845d15b"
EXPECTED_ADMIN_SHA256 = "66429ee3ad9d921e285721142130989a213d69bd790e4f4da4bd68ff24976e56"
EXPECTED_LEARNING_SHA256 = "2db20f4935c58f87e1440750ccd7186c9d6b932e9a22b384e3a6cecb1870acf8"
EXPECTED_STALE_MARKET_SHA256 = "b1776e458e6c2488a9684be24badfbe300dfa3677381f9016d725e658e18597f"
EXPECTED_PINS = (
    EXPECTED_MARKET_SHA256,
    EXPECTED_ADMIN_SHA256,
    EXPECTED_LEARNING_SHA256,
)


class _Document(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.attributes = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes.extend((tag, key, value) for key, value in attrs)

    def handle_data(self, data):
        self.text.append(data)


def fixture_views():
    gapped_book, _ = book_material(gap=True)
    market = project_market_view(
        ("COIN/AUD", "EMPTY/AUD"),
        (evidence(bar_series(missing=True), gapped_book),),
        cutoff=at(30),
        max_age=timedelta(seconds=60),
    )
    admin = admin_project()
    learning = learning_project((
        learning_receipt(receipt_id="r-current"),
        learning_receipt(
            receipt_id="r-failed-stale",
            evidence_id="exercise-2",
            status=EvidenceStatus.FAILED,
            submitted_at=LEARNING_NOW - timedelta(days=2),
        ),
    ))
    return market, admin, learning, EXPECTED_PINS


def render(views=None, pins=None):
    market, admin, learning, expected = fixture_views() if views is None else views
    expected = expected if pins is None else pins
    return render_research_static_view(
        market,
        admin,
        learning,
        expected_market_sha256=expected[0],
        expected_admin_sha256=expected[1],
        expected_learning_sha256=expected[2],
    )


class ResearchStaticViewTests(unittest.TestCase):
    def test_is_a_complete_accessible_offline_document_with_responsive_css(self):
        html = render()
        document = _Document()
        document.feed(html)

        self.assertIn("html", document.tags)
        self.assertIn("main", document.tags)
        self.assertIn("header", document.tags)
        self.assertNotIn("script", document.tags)
        self.assertNotIn("form", document.tags)
        self.assertNotIn("button", document.tags)
        self.assertNotIn("input", document.tags)
        self.assertNotIn("select", document.tags)
        self.assertNotIn("textarea", document.tags)
        for forbidden in ("script", "link", "img", "iframe", "source", "form"):
            self.assertNotIn(forbidden, document.tags)
        html_attrs = {key: value for tag, key, value in document.attributes if tag == "html"}
        self.assertEqual(html_attrs["lang"], "en")
        self.assertTrue(any(
            tag == "meta" and key == "content" and "width=device-width" in value
            for tag, key, value in document.attributes
        ))
        self.assertIn("@media", html)
        self.assertRegex(html, r"@media\s*\(max-width:\s*\d+px\)")
        self.assertIn("focus-visible", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn("grid-template-columns:1fr", html)
        self.assertIn("Synthetic research snapshot", html)
        self.assertIn("Non-actionable", html)
        self.assertIn("2026-12-28", html)

        urls = [
            value for _, key, value in document.attributes
            if key in {"href", "src", "action"}
        ]
        self.assertEqual(urls, [])
        self.assertFalse(any(urlparse(value).scheme for value in urls))
        self.assertNotIn("url(", html)

    def test_shows_exact_mandate_curriculum_and_problem_counts(self):
        html = render()

        for value in ("0.72", "1250.00", "7.5", "0.8"):
            self.assertIn(value, html)
        self.assertIn("Approval status", html)
        self.assertIn("ACTIVE", html)
        self.assertIn("No approval or execution authority", html)
        self.assertIn("1 / 3", html)
        self.assertIn("0 / 2 subjects", html)
        self.assertIn("1 failed", html)
        self.assertIn("1 stale", html)
        self.assertIn("FAILED", html)
        self.assertIn("STALE", html)

    def test_discloses_missing_gap_and_unqualified_rights_without_invented_values(self):
        html = render()

        for badge in ("MISSING", "GAPPED", "RIGHTS UNQUALIFIED"):
            self.assertIn(badge, html)
        self.assertIn("EMPTY/AUD", html)
        self.assertIn("No current validated bar values", html)
        self.assertIn("No current validated bid or ask values", html)

    def test_stale_market_badge_is_prominent_and_stale_values_are_suppressed(self):
        _, admin, learning, pins = fixture_views()
        stale_market = project_market_view(
            ("COIN/AUD",),
            (evidence(bar_series(), book_material()[0]),),
            cutoff=at(1000),
            max_age=timedelta(seconds=60),
        )
        self.assertEqual(stale_market.digest_sha256, EXPECTED_STALE_MARKET_SHA256)
        html = render(
            (stale_market, admin, learning, pins),
            (EXPECTED_STALE_MARKET_SHA256, pins[1], pins[2]),
        )

        self.assertIn("STALE", html)
        self.assertIn("No current validated bar values", html)
        self.assertIn("No current validated bid or ask values", html)

    def test_all_projected_text_is_escaped_and_never_becomes_markup(self):
        market, admin, learning, pins = fixture_views()
        venue = market.instruments[0].venues[0]
        hostile_venue = '<img src=x onerror="alert(1)">'
        changed_venue = replace(venue, venue=hostile_venue)
        instrument = replace(
            market.instruments[0], venues=(changed_venue,),
        )
        changed_market = replace(
            market,
            instruments=(instrument, *market.instruments[1:]),
            digest_sha256="",
        )
        changed_market = replace(
            changed_market,
            digest_sha256=canonical_hash(changed_market.digest_preimage()),
        )
        malicious_pins = (
            changed_market.digest_sha256, pins[1], pins[2],
        )
        html = render((changed_market, admin, learning, malicious_pins))
        document = _Document()
        document.feed(html)

        self.assertNotIn("img", document.tags)
        self.assertIn("&lt;img", html)

    def test_each_projection_requires_its_exact_independent_digest_pin(self):
        market, admin, learning, pins = fixture_views()
        for index in range(3):
            bad = list(pins)
            bad[index] = "0" * 64
            with self.subTest(index=index), self.assertRaises(ResearchStaticViewError):
                render((market, admin, learning, pins), tuple(bad))

    def test_tampered_projection_or_inconsistent_learning_counts_fail_closed(self):
        market, admin, learning, pins = fixture_views()
        changed_market = replace(market, digest_sha256="0" * 64)
        with self.assertRaises(ResearchStaticViewError):
            render((changed_market, admin, learning, pins))

        object.__setattr__(admin, "capital_aud", admin.capital_aud + 1)
        with self.assertRaises(ResearchStaticViewError):
            render((market, admin, learning, pins))

        admin = admin_project()
        changed_learning = replace(learning, failed_receipt_count=0)
        changed_pins = (pins[0], pins[1], changed_learning.sha256)
        with self.assertRaises(ResearchStaticViewError):
            render((market, admin, changed_learning, changed_pins))

    def test_missing_projection_is_not_represented_as_an_empty_success(self):
        with self.assertRaises(ResearchStaticViewError):
            render_research_static_view(
                None, None, None,
                expected_market_sha256="0" * 64,
                expected_admin_sha256="0" * 64,
                expected_learning_sha256="0" * 64,
            )


if __name__ == "__main__":
    unittest.main()
