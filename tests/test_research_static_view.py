"""Offline static HTML rendering for validated synthetic research projections."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urlparse
import unittest
from unittest.mock import patch

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope
from ai_quant.paper_admin_view import AdminReportEvidence
import ai_quant.research_static_view as static_view
from ai_quant.research_static_view import (
    ResearchStaticViewError,
    render_research_static_view,
)
from tests.test_paper_admin_view import project as admin_project
from tests.test_research_learning_view import (
    NOW as LEARNING_NOW,
    EvidenceKind,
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
from ai_quant.research_market_view import ProjectedLevel, project_market_view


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


def repin_market(market, instruments):
    changed = replace(market, instruments=instruments, digest_sha256="")
    return replace(
        changed,
        digest_sha256=canonical_hash(changed.digest_preimage()),
    )


def repin_learning(learning, **changes):
    changed = replace(learning, **changes)
    return changed, changed.sha256


def repin_admin(admin, **changes):
    for name, value in changes.items():
        object.__setattr__(admin, name, value)
    object.__setattr__(admin, "projection_digest", admin.recompute_digest())
    return admin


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

    def test_badged_market_values_are_suppressed_but_missing_bars_stay_explicit(self):
        _, admin, learning, pins = fixture_views()
        gapped_market = project_market_view(
            ("COIN/AUD",),
            (evidence(bar_series(), book_material(gap=True)[0]),),
            cutoff=at(30),
            max_age=timedelta(seconds=60),
        )
        self.assertIn("gapped", gapped_market.instruments[0].venues[0].badges)
        html = render(
            (gapped_market, admin, learning, pins),
            (gapped_market.digest_sha256, pins[1], pins[2]),
        )
        self.assertIn("GAPPED", html)
        self.assertIn("Current bar values suppressed", html)
        self.assertNotIn("<td>13</td>", html)

        missing_market = project_market_view(
            ("COIN/AUD",),
            (evidence(bar_series(missing=True), book_material()[0]),),
            cutoff=at(30),
            max_age=timedelta(seconds=60),
        )
        html = render(
            (missing_market, admin, learning, pins),
            (missing_market.digest_sha256, pins[1], pins[2]),
        )
        self.assertIn("MISSING", html)
        self.assertIn("No bar was projected.", html)
        self.assertIn("Current bar values suppressed", html)
        self.assertNotIn("<td>13</td>", html)

    def test_subject_completion_is_reconciled_to_current_distinct_worksheet_receipts(self):
        market, admin, learning, pins = fixture_views()
        subject = replace(
            learning.subjects[0],
            verified_exercise_count=2,
            complete=True,
        )
        forged, forged_pin = repin_learning(
            learning,
            subjects=(subject, *learning.subjects[1:]),
            verified_exercise_receipt_count=2,
            completed_subject_count=1,
        )
        self.assertNotEqual(forged.sha256, learning.sha256)
        with self.assertRaises(ResearchStaticViewError):
            render(
                (market, admin, forged, pins),
                (pins[0], pins[1], forged_pin),
            )

    def test_exercise_receipts_require_matching_learner_and_unique_worksheet_evidence(self):
        market, admin, learning, pins = fixture_views()
        current = learning.receipts[0]
        wrong_learner, wrong_learner_pin = repin_learning(
            learning,
            receipts=(replace(current, learner_id="synthetic-other"), *learning.receipts[1:]),
        )
        missing_worksheet, missing_worksheet_pin = repin_learning(
            learning,
            receipts=(replace(current, worksheet_id=None, worksheet_sha256=None),
                      *learning.receipts[1:]),
        )
        stale = learning.receipts[1]
        reused, reused_pin = repin_learning(
            learning,
            receipts=(
                current,
                replace(
                    stale,
                    evidence_id=current.evidence_id,
                    worksheet_id=current.worksheet_id,
                    worksheet_sha256=current.worksheet_sha256,
                ),
            ),
        )
        for projection, pin in (
            (wrong_learner, wrong_learner_pin),
            (missing_worksheet, missing_worksheet_pin),
            (reused, reused_pin),
        ):
            with self.subTest(pin=pin), self.assertRaises(ResearchStaticViewError):
                render(
                    (market, admin, projection, pins),
                    (pins[0], pins[1], pin),
                )

    def test_duplicate_symbol_sections_have_distinct_dom_ids_and_scopes_are_labeled(self):
        market, admin, learning, pins = fixture_views()
        duplicated = repin_market(
            market,
            (market.instruments[0], market.instruments[0]),
        )
        html = render(
            (duplicated, admin, learning, pins),
            (duplicated.digest_sha256, pins[1], pins[2]),
        )
        document = _Document()
        document.feed(html)
        ids = [value for _, key, value in document.attributes if key == "id"]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("market-instrument-0", ids)
        self.assertIn("market-instrument-1", ids)
        for label in (
            "Market scope: synthetic fixture projection",
            "Market cutoff:",
            "Admin scope: paper / fixture",
            "Checked-at cutoff:",
            "Learning scope: historical / fixture-research",
            "Generated-at cutoff:",
        ):
            self.assertIn(label, html)

    def test_decimal_and_rendered_document_bounds_fail_before_unbounded_output(self):
        self.assertEqual(static_view._decimal(Decimal("0.72"), "ratio"), "0.72")
        self.assertEqual(
            static_view._decimal(Decimal("9" * 128), "boundary"),
            "9" * 128,
        )
        for value in (Decimal("9" * 129), Decimal("1e1000000000")):
            with self.subTest(value=str(value)[:20]), self.assertRaises(
                ResearchStaticViewError
            ):
                static_view._decimal(value, "bounded decimal")
        document = render()
        document_bytes = len(document.encode("utf-8"))
        with patch.object(static_view, "_MAX_RENDERED_BYTES", document_bytes):
            self.assertEqual(render(), document)
        with patch.object(static_view, "_MAX_RENDERED_BYTES", document_bytes - 1):
            with self.assertRaises(ResearchStaticViewError):
                render()

    def test_exact_scalar_helpers_reject_malformed_and_overflow_values(self):
        with self.assertRaises(ResearchStaticViewError):
            static_view._pin(123, "test")
        with self.assertRaises(ResearchStaticViewError):
            static_view._matches_pin(None, "0" * 64, "test")
        with self.assertRaises(ResearchStaticViewError):
            static_view._timestamp("not-a-time", "test")
        with self.assertRaises(ResearchStaticViewError):
            static_view._timestamp(
                datetime.min.replace(tzinfo=timezone(timedelta(hours=1))),
                "overflow",
            )
        with self.assertRaises(ResearchStaticViewError):
            static_view._decimal(1.0, "test")
        self.assertEqual(static_view._decimal(Decimal("-1"), "negative"), "-1")

    def test_typed_projection_validation_rejects_bad_shapes_scopes_and_authority(self):
        market, admin, learning, pins = fixture_views()

        with self.assertRaises(ResearchStaticViewError):
            render((None, admin, learning, pins), pins)

        broken_digest = replace(market, digest_sha256="0" * 64)
        with self.assertRaises(ResearchStaticViewError):
            render((broken_digest, admin, learning, pins), pins)
        broken_preimage = replace(market, cutoff=object())
        with self.assertRaises(ResearchStaticViewError):
            render(
                (broken_preimage, admin, learning, pins),
                (pins[0], pins[1], pins[2]),
            )

        instrument = market.instruments[0]
        bad_instruments = repin_market(market, list(market.instruments))
        bad_venue = repin_market(
            market,
            (replace(
                instrument,
                venues=(replace(instrument.venues[0], venue=None),),
            ),),
        )
        for candidate in (bad_instruments, bad_venue):
            with self.subTest(digest=candidate.digest_sha256), self.assertRaises(
                ResearchStaticViewError
            ):
                render(
                    (candidate, admin, learning, pins),
                    (candidate.digest_sha256, pins[1], pins[2]),
                )

        cases = []
        cases.append(repin_admin(admin_project(), capital_aud="not-decimal"))
        cases.append(repin_admin(admin_project(), status="unknown"))
        long_scope = Scope("fixture-long", Environment.PAPER)
        object.__setattr__(long_scope, "sleeve", "x" * 65)
        cases.append(repin_admin(admin_project(), scope=long_scope))
        cases.append(repin_admin(admin_project(), reviews=[]))
        for candidate in cases:
            with self.subTest(digest=candidate.projection_digest), self.assertRaises(
                ResearchStaticViewError
            ):
                render(
                    (market, candidate, learning, pins),
                    (pins[0], candidate.projection_digest, pins[2]),
                )

        malformed_learning = replace(learning, scope="not-a-scope")
        with self.assertRaises(ResearchStaticViewError):
            render(
                (market, admin, malformed_learning, pins),
                (pins[0], pins[1], "0" * 64),
            )
        wrong_scope, wrong_scope_pin = repin_learning(
            learning,
            scope=Scope("fixture-other", Environment.PAPER),
        )
        with self.assertRaises(ResearchStaticViewError):
            render(
                (market, admin, wrong_scope, pins),
                (pins[0], pins[1], wrong_scope_pin),
            )
        actionable = replace(learning)
        object.__setattr__(actionable, "actions_enabled", True)
        with self.assertRaises(ResearchStaticViewError):
            render(
                (market, admin, actionable, pins),
                (pins[0], pins[1], actionable.sha256),
            )

    def test_valid_market_rows_and_book_levels_render_as_values(self):
        market, admin, learning, pins = fixture_views()
        current_market = project_market_view(
            ("COIN/AUD",),
            (evidence(bar_series(), book_material()[0]),),
            cutoff=at(30),
            max_age=timedelta(seconds=60),
        )
        html = render(
            (current_market, admin, learning, pins),
            (current_market.digest_sha256, pins[1], pins[2]),
        )
        self.assertIn("<td>13</td>", html)
        self.assertIn("<td>10</td>", html)

    def test_learning_freshness_categories_and_duplicate_row_invariants(self):
        market, admin, learning, pins = fixture_views()
        stale_verified = learning_receipt(
            receipt_id="r-verified-stale",
            evidence_id="exercise-1",
            status=EvidenceStatus.VERIFIED,
            submitted_at=LEARNING_NOW - timedelta(days=2),
        )
        current_failed = learning_receipt(
            receipt_id="r-failed-current",
            evidence_id="exercise-2",
            status=EvidenceStatus.FAILED,
        )
        stale_dashboard = learning_project((stale_verified, current_failed))
        html = render(
            (market, admin, stale_dashboard, pins),
            (pins[0], pins[1], stale_dashboard.sha256),
        )
        self.assertIn("0 / 3 verified exercises", html)
        self.assertIn("FAILED", html)
        self.assertIn("STALE", html)

        duplicate_ids, duplicate_ids_pin = repin_learning(
            learning,
            receipts=(
                learning.receipts[0],
                replace(learning.receipts[1],
                        receipt_id=learning.receipts[0].receipt_id),
            ),
        )
        future_work, future_work_pin = repin_learning(
            learning,
            receipts=(
                replace(learning.receipts[0], work_observed_at=LEARNING_NOW),
                learning.receipts[1],
            ),
        )
        bad_category, bad_category_pin = repin_learning(
            learning,
            experiments=(learning.receipts[0],),
        )
        for projection, pin in (
            (duplicate_ids, duplicate_ids_pin),
            (future_work, future_work_pin),
            (bad_category, bad_category_pin),
        ):
            with self.subTest(pin=pin), self.assertRaises(ResearchStaticViewError):
                render(
                    (market, admin, projection, pins),
                    (pins[0], pins[1], pin),
                )

        non_exercise = learning_receipt(
            receipt_id="r-experiment",
            kind=EvidenceKind.EXPERIMENT,
            evidence_id="experiment-1",
        )
        experiment_dashboard = learning_project((non_exercise,))
        self.assertIn("experiment-1", render(
            (market, admin, experiment_dashboard, pins),
            (pins[0], pins[1], experiment_dashboard.sha256),
        ))

    def test_learning_subject_and_count_edges_reject_claimed_totals(self):
        market, admin, learning, pins = fixture_views()
        subject = learning.subjects[0]
        changed_subjects = (
            replace(subject, verified_exercise_count=False),
            learning.subjects[1],
        )
        cases = (
            repin_learning(learning, subjects=list(learning.subjects)),
            repin_learning(learning, experiments=list(learning.experiments)),
            repin_learning(learning, failed_receipt_count=-1),
            repin_learning(learning, required_exercise_count=5000),
            repin_learning(learning, subjects=(subject, subject)),
            repin_learning(
                learning,
                subjects=changed_subjects,
                verified_exercise_receipt_count=0,
            ),
            repin_learning(
                learning,
                subjects=(
                    replace(subject, complete=0),
                    learning.subjects[1],
                ),
            ),
            repin_learning(
                learning,
                completed_subject_count=learning.completed_subject_count + 1,
            ),
            repin_learning(
                learning,
                receipts=(
                    replace(learning.receipts[0], receipt_id=""),
                    learning.receipts[1],
                ),
            ),
        )
        for projection, pin in cases:
            with self.subTest(pin=pin), self.assertRaises(ResearchStaticViewError):
                render(
                    (market, admin, projection, pins),
                    (pins[0], pins[1], pin),
                )

    def test_admin_capability_and_pin_fail_closed(self):
        market, admin, learning, pins = fixture_views()
        actionable_admin = admin_project()
        object.__setattr__(actionable_admin.capabilities, "actionable", True)
        object.__setattr__(
            actionable_admin,
            "projection_digest",
            actionable_admin.recompute_digest(),
        )
        with self.assertRaises(ResearchStaticViewError):
            render(
                (market, actionable_admin, learning, pins),
                (pins[0], actionable_admin.projection_digest, pins[2]),
            )
        with self.assertRaises(ResearchStaticViewError):
            render(
                (market, admin, learning, pins),
                ("bad-pin", pins[1], pins[2]),
            )

        with self.assertRaises(ResearchStaticViewError):
            render((market, None, learning, pins), pins)
        with self.assertRaises(ResearchStaticViewError):
            render((market, admin, None, pins), pins)

    def test_digest_verifier_exceptions_fail_closed(self):
        market, admin, learning, pins = fixture_views()
        with patch.object(type(market), "verify_digest", side_effect=ValueError):
            with self.assertRaises(ResearchStaticViewError):
                render((market, admin, learning, pins), pins)
        with patch.object(type(admin), "verify_digest", side_effect=ValueError):
            with self.assertRaises(ResearchStaticViewError):
                render((market, admin, learning, pins), pins)

        with self.assertRaises(ResearchStaticViewError):
            render((None, admin, learning, pins), pins)

    def test_optional_market_timestamps_and_explicit_rights_badge_are_rendered(self):
        market, admin, learning, pins = fixture_views()
        current_market = project_market_view(
            ("COIN/AUD",),
            (evidence(bar_series(), book_material()[0]),),
            cutoff=at(30),
            max_age=timedelta(seconds=60),
        )
        instrument = current_market.instruments[0]
        venue = instrument.venues[0]
        optional_none = repin_market(
            current_market,
            (replace(
                instrument,
                venues=(replace(
                    venue,
                    bar_end=None,
                    bar_observed_at=None,
                    book_source_at=None,
                    book_assessed_at=None,
                    badges=("source-rights-scope-unbound",),
                ),),
            ),),
        )
        html = render(
            (optional_none, admin, learning, pins),
            (optional_none.digest_sha256, pins[1], pins[2]),
        )
        self.assertIn("RIGHTS UNQUALIFIED", html)
        self.assertNotIn("Bar observed:", html)

        custom_badge = repin_market(
            current_market,
            (replace(
                instrument,
                venues=(replace(venue, badges=("custom-observed",)),),
            ),),
        )
        custom_html = render(
            (custom_badge, admin, learning, pins),
            (custom_badge.digest_sha256, pins[1], pins[2]),
        )
        self.assertIn("CUSTOM OBSERVED", custom_html)

        uppercase_stale = repin_market(
            current_market,
            (replace(
                instrument,
                venues=(replace(venue, badges=("STALE",)),),
            ),),
        )
        stale_html = render(
            (uppercase_stale, admin, learning, pins),
            (uppercase_stale.digest_sha256, pins[1], pins[2]),
        )
        self.assertIn("STALE", stale_html)
        self.assertIn("Current bar values suppressed", stale_html)
        self.assertNotIn("<td>13</td>", stale_html)

    def test_aggregate_market_rows_levels_and_badges_are_bounded(self):
        market, admin, learning, pins = fixture_views()
        market = project_market_view(
            ("COIN/AUD",),
            (evidence(bar_series(), book_material()[0]),),
            cutoff=at(30),
            max_age=timedelta(seconds=60),
        )
        instrument = market.instruments[0]
        venue = instrument.venues[0]

        too_many_bars = tuple(
            replace(venue, venue=f"fixture-venue-{index}", bars=venue.bars * 64)
            for index in range(33)
        )
        too_many_rows = repin_market(
            market, (replace(instrument, venues=too_many_bars),),
        )
        too_many_levels = repin_market(
            market,
            (replace(
                instrument,
                venues=(
                    replace(venue, bids=venue.bids * 1024),
                    replace(venue, venue="fixture-alt", bids=venue.bids * 1025),
                ),
            ),),
        )
        too_many_badges = repin_market(
            market,
            (replace(
                instrument,
                badges=("x",) * 600,
                venues=(replace(venue, badges=("y",) * 425),),
            ),),
        )
        too_many_instrument_badges = repin_market(
            market,
            (
                replace(instrument, badges=("x",) * 600),
                replace(
                    instrument,
                    symbol="OTHER/AUD",
                    badges=("y",) * 600,
                    venues=(),
                ),
            ),
        )
        for candidate in (
            too_many_rows,
            too_many_levels,
            too_many_badges,
            too_many_instrument_badges,
        ):
            with self.subTest(digest=candidate.digest_sha256), self.assertRaises(
                ResearchStaticViewError
            ):
                render(
                    (candidate, admin, learning, pins),
                    (candidate.digest_sha256, pins[1], pins[2]),
                )

    def test_market_projection_shape_and_value_boundaries_fail_closed(self):
        market, admin, learning, pins = fixture_views()
        instrument = market.instruments[0]
        venue = instrument.venues[0]
        numeric_bar = next(row for row in venue.bars if row.status == "bar")
        malformed = (
            repin_market(market, (replace(instrument, symbol=None),)),
            repin_market(
                market,
                (replace(instrument, venues=(replace(venue, venue="v" * 129),)),),
            ),
            repin_market(
                market,
                (replace(instrument, venues=(
                    replace(venue, bar_observed_at="not-a-timestamp"),
                )),),
            ),
            repin_market(
                market,
                (replace(instrument, venues=(
                    replace(venue, bars=(replace(venue.bars[0], status="unknown"),)),
                )),),
            ),
            repin_market(
                market,
                (replace(instrument, venues=(
                    replace(venue, bars=(
                        replace(numeric_bar, trade_count=True),
                    )),
                )),),
            ),
            repin_market(
                market,
                (replace(instrument, venues=(
                    replace(venue, bars=(
                        replace(numeric_bar, close="not-a-decimal"),
                    )),
                )),),
            ),
            repin_market(
                market,
                (replace(instrument, venues=(
                    replace(venue, bids=(
                        ProjectedLevel("not-a-decimal", Decimal("1")),
                    )),
                )),),
            ),
            repin_market(
                market,
                (replace(instrument, badges=("b" * 97,)),),
            ),
            repin_market(
                market,
                (replace(instrument, symbol="s" * 66),),
            ),
        )
        for candidate in malformed:
            with self.subTest(digest=candidate.digest_sha256), self.assertRaises(
                ResearchStaticViewError
            ):
                render(
                    (candidate, admin, learning, pins),
                    (candidate.digest_sha256, pins[1], pins[2]),
                )

        too_many_instruments = repin_market(
            market, (instrument,) * 101,
        )
        too_many_venues = repin_market(
            market,
            (
                replace(instrument, venues=(venue,) * 128),
                replace(market.instruments[1], symbol="OTHER/AUD", venues=(venue,) * 129),
            ),
        )
        for candidate in (too_many_instruments, too_many_venues):
            with self.subTest(digest=candidate.digest_sha256), self.assertRaises(
                ResearchStaticViewError
            ):
                render(
                    (candidate, admin, learning, pins),
                    (candidate.digest_sha256, pins[1], pins[2]),
                )

    def test_empty_sections_and_scoped_cutoffs_have_explicit_fallbacks(self):
        market, admin, learning, pins = fixture_views()
        empty_market = repin_market(market, ())
        empty_learning, empty_learning_pin = repin_learning(
            learning,
            subject_count=0,
            required_exercise_count=0,
            verified_exercise_receipt_count=0,
            completed_subject_count=0,
            failed_receipt_count=0,
            unqualified_receipt_count=0,
            stale_receipt_count=0,
            subjects=(),
            receipts=(),
            experiments=(),
            drift=(),
            validation=(),
        )
        empty_admin = repin_admin(admin_project(), reviews=(), reports=())
        html = render(
            (empty_market, empty_admin, empty_learning, pins),
            (empty_market.digest_sha256, empty_admin.projection_digest,
             empty_learning_pin),
        )
        for fallback in (
            "No instruments were projected.",
            "No review evidence projected.",
            "No report evidence projected.",
            "No curriculum subjects projected.",
            "No learning receipts projected.",
            "No failed, unqualified, or stale receipts",
        ):
            self.assertIn(fallback, html)

    def test_stale_review_and_report_states_remain_distinct_and_read_only(self):
        admin = admin_project()
        review = admin.reviews[0]
        changed_review = replace(review, stale=True, consumed=True)
        report = AdminReportEvidence(
            "report-fixture",
            1,
            "a" * 64,
            admin.checked_at - timedelta(days=1),
            True,
            False,
        )
        fresh_report = AdminReportEvidence(
            "report-current",
            1,
            "b" * 64,
            admin.checked_at,
            False,
            False,
        )
        admin = repin_admin(
            admin,
            reviews=(changed_review,),
            reports=(report, fresh_report),
        )
        market, _, learning, pins = fixture_views()
        html = render(
            (market, admin, learning, pins),
            (pins[0], admin.projection_digest, pins[2]),
        )
        self.assertIn("CONSUMED", html)
        self.assertIn("report-fixture v1", html)
        self.assertIn("report-current v1", html)
        self.assertIn("NON-ACTIONABLE", html)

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
