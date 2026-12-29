"""Fixed fictional offline research workspace; no inputs, persistence or authority.

Run with python -m ai_quant.research_demo_workspace. All times and identities
are invented. Pins are separately retained fixture expectations, not signatures.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Mandate, Scope
from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades
from ai_quant.paper_bars import aggregate_bars
from ai_quant.paper_admin_view import PaperAdminProjection, project_paper_admin
from ai_quant.paper_degradation import CapabilityHealth, HealthEvidence, ProtectionStatus
from ai_quant.paper_eligibility import AccountClass, EligibilityRecord, EligibilityRegistry, EligibilityScope
from ai_quant.paper_mandate import MandateStatus, PaperMandate, initial_state
from ai_quant.paper_review_record import (
    HumanReviewRecord, ReviewRegistry, ReviewStatus, initial_state as review_initial_state,
)
from ai_quant.research_learning_view import (
    EvidenceKind, EvidenceProvenance, EvidenceStatus, LearningDashboardProjection,
    LearningEvidence, LearningFreshnessPolicy, LearningSubject, ProvenanceOrigin,
    learning_receipt_pin, project_learning_dashboard,
)
from ai_quant.research_market_view import MarketEvidence, MarketView, project_market_view
from ai_quant.research_static_view import render_research_static_view
from ai_quant.source_policy import MarketProduct, SourceOrigin, VerificationStatus

_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_NOW = _START + timedelta(seconds=30)
_LEARNER = "synthetic-demo-learner"
# Fixed fixture expectations are not derived during the demonstration.
_MANDATE_PIN = "bd19c1fecce25aa2a26efc65ae92905a6ff3f19cba3abc67c52bcf2c5f44098e"
_REVIEW_PIN = "55a8b8757210a0a4d984a84a2ec2fb87b60167282417403f80d7dc0ae48ea8cf"
_HEALTH_PIN = "37bbf9da98768462a20df1c65abe09a32ead46c4b47f6661d42e5ef8e39902b6"
_ELIGIBILITY_PIN = "98a369e567bf0625905ddf5b6adf671147bb96fff99b31546186d46df3519daa"
_CURRICULUM_PIN = "485417ed124cfde479368b364db64a3717d262215e314ce49c5852088d777797"
_ROSTER_PIN = "b5c3b9b13c63cae3af4d112c6ad37d15cb7f4b7b1e7402ac64d5c4b95d6abbdb"
_FRESHNESS_PIN = "b11991a1d951f3e820ece574aa1d6b2bb081a2403b8d1eadf661a924e00f8dc7"
_MARKET_PIN = "a77a77235e3cc8e210b3865d9653cb5540ed662309ddb1c7d83f3deea75c4170"
_ADMIN_PIN = "6bf39c0be5df7d57c2429d15c8cff224f5fb96a934c3d2b3f2bc362747d64634"
_LEARNING_PIN = "2d12cb73d9ec3387e2046332c5775c6096c2ee3db29a5e346bcb7178d39ba015"


@dataclass(frozen=True, slots=True)
class DemoWorkspace:
    market: MarketView
    admin: PaperAdminProjection
    learning: LearningDashboardProjection
    html: str


def _market() -> MarketView:
    stream = SyntheticStream("fixture-demo-market", "synthetic-demo", "FABLE/AUD")
    rows = tuple(
        SyntheticTrade(stream, index, _START + timedelta(seconds=second),
                       _START + timedelta(seconds=second + 1),
                       Decimal(price), Decimal(quantity))
        for index, (second, price, quantity) in enumerate(
            ((-2, "9", "1"), (0, "10", "1"), (5, "12", "2"), (10, "11", "1"), (18, "13", "1"), (20, "14", "1")), 1
        )
    )
    replay = replay_trades(stream, rows, first_sequence=1, last_sequence=6,
                           as_of=_START + timedelta(seconds=22),
                           policy=ReplayPolicy(timedelta(seconds=2), timedelta(seconds=30)))
    bars = aggregate_bars(replay, start=_START, end=_START + timedelta(seconds=20),
                          interval=timedelta(seconds=10))
    return project_market_view(
        ("FABLE/AUD", "VOID/AUD"), (MarketEvidence(bars, None, bar_replay=replay),),
        cutoff=_NOW, max_age=timedelta(seconds=60),
    )


def _admin() -> PaperAdminProjection:
    scope = Scope("fixture-demo", Environment.PAPER)
    eligibility_scope = EligibilityScope(
        "AU", "fixture-demo-venue", "fixture-demo-account", AccountClass.RETAIL,
        MarketProduct.SPOT, Environment.PAPER, SourceOrigin.SYNTHETIC,
    )
    eligibility = EligibilityRecord(
        eligibility_scope, 1, "fixture-terms", VerificationStatus.UNKNOWN,
        _START, _NOW + timedelta(minutes=5),
        canonical_hash({"fixture": "unknown-entitlement"}), frozenset({AccountClass.RETAIL}),
    )
    unknown = CapabilityHealth.UNKNOWN
    health = HealthEvidence(
        eligibility_scope, _NOW - timedelta(seconds=5), _NOW + timedelta(seconds=20),
        eligibility.sha256, unknown, unknown, unknown, unknown, unknown, unknown,
        False, ProtectionStatus.UNKNOWN, canonical_hash({"fixture": "unknown-health"}),
    )
    mandate = PaperMandate(
        1, "fixture-demo-mandate", scope, 1, 1,
        Mandate.from_strings("0.75", "1000.00", "5", "0.5"),
        _START, _NOW + timedelta(hours=1), MandateStatus.PAUSED,
    )
    state = initial_state(mandate, now=_NOW - timedelta(seconds=1))
    record = HumanReviewRecord(
        1, "fixture-demo-review", scope, "synthetic-demo-reviewer",
        canonical_hash({"fixture": "fictional-proposal"}),
        canonical_hash({"fixture": "insufficient-evidence"}), 1, ReviewStatus.DECLINED,
        _NOW - timedelta(seconds=10), _NOW + timedelta(minutes=5),
    )
    review = review_initial_state(ReviewRegistry((record,)), now=_NOW - timedelta(seconds=1))
    return project_paper_admin(
        approval_state=state, review_state=review, expected_scope=scope,
        expected_mandate_digest=_MANDATE_PIN,
        expected_review_state_digest=_REVIEW_PIN,
        eligibility_registry=EligibilityRegistry((eligibility,)), health_evidence=health,
        expected_health_scope=eligibility_scope, expected_health_digest=_HEALTH_PIN,
        terms_revision="fixture-terms", expected_eligibility_version=1,
        expected_eligibility_digest=_ELIGIBILITY_PIN,
        reports=(), expected_report_digests=(), now=_NOW,
    )


def _learning(market: MarketView) -> LearningDashboardProjection:
    scope = Scope("fixture-demo-learning", Environment.HISTORICAL)
    curriculum = (LearningSubject("fixture-candle-reading", ("fixture-open", "fixture-volume")),)
    policy = LearningFreshnessPolicy("fixture-demo-freshness", timedelta(days=1))
    # A fictional submitted worksheet compares a declared answer against the
    # genuine projected synthetic first candle. No claim of human competence.
    first = market.instruments[0].venues[0].bars[0]
    answer = Decimal("10")
    worksheet = canonical_hash({
        "kind": "fixture-candle-open-worksheet", "learner": _LEARNER,
        "market_sha256": market.digest_sha256, "answer": answer, "expected": first.open,
    })
    observed = _NOW
    # The observation is of a closed bar; receipt and dashboard follow it.
    submitted = observed + timedelta(seconds=1)
    provenance = EvidenceProvenance(
        ProvenanceOrigin.SYNTHETIC, "fixture-demo-source", worksheet, observed, "0" * 64,
    )
    provenance = replace(provenance, provenance_sha256=provenance.content_sha256)
    receipt = LearningEvidence(
        "fixture-demo-receipt", EvidenceKind.EXERCISE, "fixture-open",
        "fixture-candle-reading", scope,
        EvidenceStatus.VERIFIED if answer == first.open else EvidenceStatus.FAILED,
        submitted, provenance, "0" * 64, _LEARNER, "fixture-demo-worksheet", worksheet, observed,
    )
    receipt = replace(receipt, receipt_sha256=receipt.content_sha256)
    pins = (learning_receipt_pin(receipt),)
    return project_learning_dashboard(
        scope=scope, curriculum=curriculum,
        expected_curriculum_sha256=_CURRICULUM_PIN,
        receipts=(receipt,), expected_receipt_pins=pins,
        expected_receipt_roster_sha256=_ROSTER_PIN,
        expected_synthetic_learner_id=_LEARNER, freshness_policy=policy,
        expected_freshness_policy_sha256=_FRESHNESS_PIN,
        now=submitted + timedelta(seconds=1),
    )


def build_demo_workspace() -> DemoWorkspace:
    """Build only the bounded built-in synthetic fixture and render its HTML."""
    market = _market()
    admin = _admin()
    learning = _learning(market)
    html = render_research_static_view(
        market, admin, learning,
        expected_market_sha256=_MARKET_PIN,
        expected_admin_sha256=_ADMIN_PIN,
        expected_learning_sha256=_LEARNING_PIN,
    )
    return DemoWorkspace(market, admin, learning, html)


if __name__ == "__main__":
    print(build_demo_workspace().html)
