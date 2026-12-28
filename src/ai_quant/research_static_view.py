"""Pure offline HTML renderer for validated synthetic research projections.

The renderer does not acquire data, write files, authenticate users, or perform
administrative or financial actions. Its independently retained digest pins are
fixture expectations, not signatures or authorization.
"""

from datetime import datetime, timezone
from decimal import Decimal
import hmac
import html
import re
from typing import Iterable

from ai_quant.paper_admin_view import (
    AdminCapabilities,
    AdminReportEvidence,
    AdminReviewEvidence,
    PaperAdminProjection,
)
from ai_quant.domain import Environment, Scope
from ai_quant.research_learning_view import (
    EvidenceFreshness,
    EvidenceKind,
    EvidenceStatus,
    LearningDashboardProjection,
    LearningReceiptView,
    LearningSubjectProgress,
)
from ai_quant.research_market_view import (
    InstrumentView,
    MarketView,
    ProjectedBar,
    ProjectedLevel,
    VenueView,
)


_SHA256 = re.compile(r"[0-9a-f]{64}")
_MANDATE_KEYS = {
    "min_win_probability",
    "capital_aud",
    "max_notional_pct",
    "max_loss_pct",
}
_MAX_DECIMAL_CHARS = 128
_MAX_MARKET_BARS = 4096
_MAX_MARKET_LEVELS = 2048
_MAX_MARKET_BADGES = 1024
_MAX_RENDERED_BYTES = 2 * 1024 * 1024
_INVALID_MARKET_BADGES = frozenset({"stale", "missing", "gapped"})


class ResearchStaticViewError(ValueError):
    """A projection, independent digest pin, or projected value is invalid."""


def _escape(value: object) -> str:
    """Escape every interpolated text or attribute value."""
    return html.escape(str(value), quote=True)


def _pin(value: object, name: str) -> str:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ResearchStaticViewError(f"An exact {name} SHA-256 pin is required")
    return value


def _matches_pin(actual: object, expected: str, name: str) -> None:
    if type(actual) is not str or not hmac.compare_digest(actual, expected):
        raise ResearchStaticViewError(f"{name} differs from its independent fixture pin")


def _timestamp(value: object, name: str) -> str:
    if type(value) is not datetime or value.utcoffset() is None:
        raise ResearchStaticViewError(f"{name} must be a timezone-aware timestamp")
    try:
        return value.astimezone(timezone.utc).isoformat()
    except (OverflowError, TypeError, ValueError) as error:
        raise ResearchStaticViewError(f"{name} is not renderable") from error


def _decimal(value: object, name: str) -> str:
    if type(value) is not Decimal or not value.is_finite():
        raise ResearchStaticViewError(f"{name} must be an exact finite decimal")
    parts = value.as_tuple()
    digits = len(parts.digits)
    if parts.exponent >= 0:
        width = digits + parts.exponent
    else:
        decimal_position = digits + parts.exponent
        width = (
            digits + 1
            if decimal_position > 0
            else 2 - decimal_position + digits
        )
    if parts.sign:
        width += 1
    if width > _MAX_DECIMAL_CHARS:
        raise ResearchStaticViewError(f"{name} exceeds the rendered decimal bound")
    return format(value, "f")


def _validate_market(view: object, expected: str) -> MarketView:
    if type(view) is not MarketView:
        raise ResearchStaticViewError("A typed market projection is required")
    try:
        valid = view.verify_digest()
    except (AttributeError, TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        raise ResearchStaticViewError("Market projection digest verification failed")
    _matches_pin(view.digest_sha256, expected, "Market projection")
    _timestamp(view.cutoff, "Market cutoff")
    if (type(view.instruments) is not tuple or len(view.instruments) > 100 or any(
        type(item) is not InstrumentView for item in view.instruments
    )):
        raise ResearchStaticViewError("Market instrument rows must be typed and immutable")
    total_venues = 0
    total_bars = total_levels = total_badges = 0
    for instrument in view.instruments:
        if (type(instrument.symbol) is not str
                or type(instrument.badges) is not tuple
                or len(instrument.badges) > _MAX_MARKET_BADGES
                or any(type(badge) is not str for badge in instrument.badges)
                or type(instrument.venues) is not tuple
                or len(instrument.venues) > 256
                or any(type(venue) is not VenueView for venue in instrument.venues)):
            raise ResearchStaticViewError("Malformed market instrument projection")
        total_venues += len(instrument.venues)
        total_badges += len(instrument.badges)
        if total_venues > 256:
            raise ResearchStaticViewError("Market venue rows exceed the renderer bound")
        if total_badges > _MAX_MARKET_BADGES:
            raise ResearchStaticViewError("Market badges exceed the renderer bound")
        if len(instrument.symbol) > 65 or any(len(badge) > 96 for badge in instrument.badges):
            raise ResearchStaticViewError("Market display text exceeds its bound")
        for venue in instrument.venues:
            if (type(venue.venue) is not str
                    or type(venue.badges) is not tuple
                    or len(venue.badges) > _MAX_MARKET_BADGES
                    or any(type(badge) is not str for badge in venue.badges)
                    or type(venue.bars) is not tuple
                    or len(venue.bars) > 128
                    or any(type(row) is not ProjectedBar for row in venue.bars)
                    or type(venue.bids) is not tuple
                    or len(venue.bids) > _MAX_MARKET_LEVELS
                    or any(type(row) is not ProjectedLevel for row in venue.bids)
                    or type(venue.asks) is not tuple
                    or len(venue.asks) > _MAX_MARKET_LEVELS
                    or any(type(row) is not ProjectedLevel for row in venue.asks)):
                raise ResearchStaticViewError("Malformed market venue projection")
            if (len(venue.venue) > 128 or any(len(badge) > 96 for badge in venue.badges)
                    or len(venue.bids) + len(venue.asks) > _MAX_MARKET_LEVELS):
                raise ResearchStaticViewError("Market display rows exceed renderer bounds")
            total_bars += len(venue.bars)
            total_levels += len(venue.bids) + len(venue.asks)
            total_badges += len(venue.badges)
            if total_bars > _MAX_MARKET_BARS:
                raise ResearchStaticViewError("Aggregate market bars exceed the renderer bound")
            if total_levels > _MAX_MARKET_LEVELS:
                raise ResearchStaticViewError("Aggregate market levels exceed the renderer bound")
            if total_badges > _MAX_MARKET_BADGES:
                raise ResearchStaticViewError("Market badges exceed the renderer bound")
            for name in (
                "bar_end", "bar_observed_at", "book_source_at", "book_assessed_at",
            ):
                value = getattr(venue, name)
                if value is not None:
                    _timestamp(value, name)
            for row in venue.bars:
                _timestamp(row.start, "Bar start")
                _timestamp(row.end, "Bar end")
                if row.status not in {"bar", "missing"}:
                    raise ResearchStaticViewError("Unknown projected bar status")
                if row.status == "bar":
                    for field in ("open", "high", "low", "close", "volume"):
                        _decimal(getattr(row, field), f"Bar {field}")
                    if type(row.trade_count) is not int or row.trade_count < 0:
                        raise ResearchStaticViewError("Invalid projected bar trade count")
            for row in (*venue.bids, *venue.asks):
                _decimal(row.price, "Book price")
                _decimal(row.quantity, "Book quantity")
    return view


def _validate_admin(view: object, expected: str) -> PaperAdminProjection:
    if type(view) is not PaperAdminProjection:
        raise ResearchStaticViewError("A typed read-only administration projection is required")
    try:
        valid = view.verify_digest()
    except (AttributeError, TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        raise ResearchStaticViewError("Administration projection digest verification failed")
    _matches_pin(view.projection_digest, expected, "Administration projection")
    if (type(view.scope) is not Scope
            or type(view.scope.sleeve) is not str
            or len(view.scope.sleeve) > 64):
        raise ResearchStaticViewError("Administration scope is malformed or unbounded")
    _timestamp(view.checked_at, "Administration checked-at")
    _timestamp(view.activated_at, "Mandate activation")
    _timestamp(view.expires_at, "Mandate expiry")
    values = view.mandate_values
    if set(values) != _MANDATE_KEYS or any(
        type(values[key]) is not Decimal or not values[key].is_finite()
        for key in _MANDATE_KEYS
    ):
        raise ResearchStaticViewError("Exactly four finite decimal mandate values are required")
    if view.status not in {"active", "paused", "revoked", "expired"}:
        raise ResearchStaticViewError("Unknown read-only approval status")
    if (view.actionable is not False or view.authorization_granted is not False
            or view.commands != () or type(view.capabilities) is not AdminCapabilities
            or view.capabilities.actionable is not False
            or view.capabilities.cancel_protection is not False):
        raise ResearchStaticViewError("Administration projection is not strictly read-only")
    if (type(view.reviews) is not tuple
            or len(view.reviews) > 128
            or any(type(row) is not AdminReviewEvidence for row in view.reviews)
            or type(view.reports) is not tuple
            or len(view.reports) > 32
            or any(type(row) is not AdminReportEvidence for row in view.reports)):
        raise ResearchStaticViewError("Malformed administration evidence rows")
    return view


def _validate_learning(view: object, expected: str) -> LearningDashboardProjection:
    if type(view) is not LearningDashboardProjection:
        raise ResearchStaticViewError("A typed learning dashboard projection is required")
    try:
        actual = view.sha256
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ResearchStaticViewError("Learning projection digest cannot be computed") from None
    _matches_pin(actual, expected, "Learning projection")
    _timestamp(view.generated_at, "Learning dashboard generation time")
    if (type(view.scope) is not Scope
            or view.scope.environment is not Environment.HISTORICAL
            or type(view.scope.sleeve) is not str
            or len(view.scope.sleeve) > 64
            or not view.scope.sleeve.startswith(("fixture-", "synthetic-"))
            or type(view.synthetic_learner_id) is not str
            or len(view.synthetic_learner_id) > 64
            or not view.synthetic_learner_id.startswith(("fixture-", "synthetic-"))):
        raise ResearchStaticViewError("A historical synthetic learning scope is required")
    if view.promotion_enabled is not False or view.actions_enabled is not False:
        raise ResearchStaticViewError("Learning projection must remain non-actionable")
    if (type(view.subjects) is not tuple
            or len(view.subjects) > 80
            or any(type(row) is not LearningSubjectProgress for row in view.subjects)
            or type(view.receipts) is not tuple
            or len(view.receipts) > 4096
            or any(type(row) is not LearningReceiptView for row in view.receipts)):
        raise ResearchStaticViewError("Malformed learning subject or receipt rows")
    for name in ("experiments", "drift", "validation"):
        rows = getattr(view, name)
        if (type(rows) is not tuple or len(rows) > 4096
                or any(type(row) is not LearningReceiptView for row in rows)):
            raise ResearchStaticViewError(f"Malformed learning {name} rows")
    integer_counts = (
        view.subject_count,
        view.required_exercise_count,
        view.verified_exercise_receipt_count,
        view.completed_subject_count,
        view.failed_receipt_count,
        view.unqualified_receipt_count,
        view.stale_receipt_count,
    )
    if any(type(value) is not int or value < 0 for value in integer_counts):
        raise ResearchStaticViewError("Learning counts must be non-negative integers")
    if (view.required_exercise_count > 4096
            or view.verified_exercise_receipt_count > view.required_exercise_count
            or view.completed_subject_count > view.subject_count):
        raise ResearchStaticViewError("Learning totals exceed curriculum bounds")
    subject_ids = tuple(row.subject_id for row in view.subjects)
    if (any(type(subject_id) is not str or len(subject_id) > 64 for subject_id in subject_ids)
            or len(set(subject_ids)) != len(subject_ids)):
        raise ResearchStaticViewError("Learning subject identities must be unique and bounded")
    if (view.subject_count != len(view.subjects)
            or view.required_exercise_count != sum(
                row.required_exercise_count for row in view.subjects
            )
            or view.verified_exercise_receipt_count != sum(
                row.verified_exercise_count for row in view.subjects
            )
            or view.completed_subject_count != sum(row.complete for row in view.subjects)):
        raise ResearchStaticViewError("Learning curriculum totals disagree with subject rows")
    if any(
        type(row.required_exercise_count) is not int
        or type(row.verified_exercise_count) is not int
        or not 1 <= row.required_exercise_count <= 64
        or not 0 <= row.verified_exercise_count <= row.required_exercise_count
        or type(row.complete) is not bool
        or row.complete != (
            row.verified_exercise_count == row.required_exercise_count
        )
        for row in view.subjects
    ):
        raise ResearchStaticViewError("Invalid per-subject learning progress")
    receipt_ids = []
    subject_exercises: dict[str, set[str]] = {
        subject_id: set() for subject_id in subject_ids
    }
    exercise_evidence = set()
    worksheet_ids = set()
    worksheet_digests = set()
    for row in view.receipts:
        if (type(row.kind) is not EvidenceKind
                or type(row.status) is not EvidenceStatus
                or type(row.freshness) is not EvidenceFreshness
                or type(row.receipt_id) is not str
                or not row.receipt_id
                or len(row.receipt_id) > 64
                or type(row.evidence_id) is not str
                or not row.evidence_id
                or len(row.evidence_id) > 64):
            raise ResearchStaticViewError("Invalid learning receipt display values")
        _timestamp(row.submitted_at, "Learning receipt submission time")
        receipt_ids.append(row.receipt_id)
        if row.kind is EvidenceKind.EXERCISE:
            if (type(row.subject_id) is not str
                    or row.subject_id not in subject_exercises
                    or row.learner_id != view.synthetic_learner_id
                    or type(row.worksheet_id) is not str
                    or not row.worksheet_id
                    or len(row.worksheet_id) > 64
                    or type(row.worksheet_sha256) is not str
                    or _SHA256.fullmatch(row.worksheet_sha256) is None
                    or type(row.work_observed_at) is not datetime):
                raise ResearchStaticViewError(
                    "Exercise receipts require the scoped learner and worksheet evidence"
                )
            work_at = _timestamp(row.work_observed_at, "Exercise work observed-at")
            submitted_at = _timestamp(row.submitted_at, "Learning receipt submission time")
            generated_at = _timestamp(
                view.generated_at, "Learning dashboard generation time",
            )
            if work_at > submitted_at or submitted_at > generated_at:
                raise ResearchStaticViewError(
                    "Exercise work and receipt submission must precede the dashboard"
                )
            evidence_key = (row.subject_id, row.evidence_id)
            if (evidence_key in exercise_evidence
                    or row.worksheet_id in worksheet_ids
                    or row.worksheet_sha256 in worksheet_digests):
                raise ResearchStaticViewError("Exercise evidence or worksheet was reused")
            exercise_evidence.add(evidence_key)
            worksheet_ids.add(row.worksheet_id)
            worksheet_digests.add(row.worksheet_sha256)
            if (row.status is EvidenceStatus.VERIFIED
                    and row.freshness is EvidenceFreshness.CURRENT):
                subject_exercises[row.subject_id].add(row.evidence_id)
    if len(set(receipt_ids)) != len(receipt_ids):
        raise ResearchStaticViewError("Learning receipt identities must be unique")
    for subject in view.subjects:
        actual_count = len(subject_exercises[subject.subject_id])
        if (subject.verified_exercise_count != actual_count
                or subject.complete != (
                    actual_count == subject.required_exercise_count
                )):
            raise ResearchStaticViewError(
                "Learning subject progress disagrees with distinct current worksheet receipts"
            )
    if (view.failed_receipt_count != sum(
            row.status is EvidenceStatus.FAILED for row in view.receipts)
            or view.unqualified_receipt_count != sum(
                row.status is EvidenceStatus.UNQUALIFIED for row in view.receipts)
            or view.stale_receipt_count != sum(
                row.freshness is EvidenceFreshness.STALE for row in view.receipts)):
        raise ResearchStaticViewError("Learning evidence totals disagree with receipt rows")
    for name, kind in (
        ("experiments", EvidenceKind.EXPERIMENT),
        ("drift", EvidenceKind.DRIFT),
        ("validation", EvidenceKind.VALIDATION),
    ):
        if getattr(view, name) != tuple(row for row in view.receipts if row.kind is kind):
            raise ResearchStaticViewError(f"Learning {name} rows disagree with receipts")
    return view


def _badge(name: str) -> str:
    labels = {
        "missing": "MISSING",
        "stale": "STALE",
        "gapped": "GAPPED",
        "source-rights-unqualified": "RIGHTS UNQUALIFIED",
        "source-rights-scope-unbound": "RIGHTS UNQUALIFIED",
    }
    label = labels.get(name, name.replace("-", " ").upper())
    return f'<span class="badge">{_escape(label)}</span>'


def _badges(names: Iterable[str], *, rights_unqualified: bool = False) -> str:
    result = [_badge(name) for name in names]
    if rights_unqualified and not any(
        name.startswith("source-rights-") for name in names
    ):
        result.append(_badge("source-rights-unqualified"))
    return "".join(result)


def _has_invalid_market_badge(names: Iterable[str]) -> bool:
    return any(name.casefold() in _INVALID_MARKET_BADGES for name in names)


def _render_market(view: MarketView) -> str:
    sections = []
    for instrument_index, instrument in enumerate(view.instruments):
        instrument_invalid = _has_invalid_market_badge(instrument.badges)
        badges = _badges(instrument.badges)
        if not instrument.venues:
            content = (
                f'<p class="empty-state">No venue evidence is available for '
                f'<strong>{_escape(instrument.symbol)}</strong>. '
                "No current validated bar values. "
                "No current validated bid or ask values.</p>"
            )
        else:
            venues = []
            for venue in instrument.venues:
                suppress_values = (
                    instrument_invalid or _has_invalid_market_badge(venue.badges)
                )
                bars = []
                for row in venue.bars:
                    if row.status == "missing":
                        bars.append(
                            "<tr><td>"
                            f"{_escape(_timestamp(row.start, 'Bar start'))} – "
                            f"{_escape(_timestamp(row.end, 'Bar end'))}"
                            '</td><td colspan="6"><span class="badge">MISSING</span>'
                            " No bar was projected.</td></tr>"
                        )
                    elif not suppress_values:
                        cells = (
                            _timestamp(row.end, "Bar end"),
                            _decimal(row.open, "Bar open"),
                            _decimal(row.high, "Bar high"),
                            _decimal(row.low, "Bar low"),
                            _decimal(row.close, "Bar close"),
                            _decimal(row.volume, "Bar volume"),
                            str(row.trade_count),
                        )
                        bars.append("<tr>" + "".join(
                            f"<td>{_escape(value)}</td>" for value in cells
                        ) + "</tr>")
                if suppress_values and any(row.status == "bar" for row in venue.bars):
                    bars.append(
                        '<tr><td colspan="7">Current bar values suppressed because '
                        "market evidence is stale, missing, or gapped.</td></tr>"
                    )
                if bars:
                    bar_content = (
                        '<div class="table-wrap"><table><caption>Projected bars</caption>'
                        "<thead><tr><th scope=\"col\">End (UTC)</th>"
                        "<th scope=\"col\">Open</th><th scope=\"col\">High</th>"
                        "<th scope=\"col\">Low</th><th scope=\"col\">Close</th>"
                        "<th scope=\"col\">Volume</th><th scope=\"col\">Trades</th>"
                        "</tr></thead><tbody>" + "".join(bars) + "</tbody></table></div>"
                    )
                else:
                    bar_content = '<p class="empty-state">No current validated bar values.</p>'

                def level_table(
                    label: str,
                    levels: tuple[ProjectedLevel, ...],
                    suppressed: bool,
                ) -> str:
                    if not levels or suppressed:
                        return (
                            f'<section><h4>{_escape(label)}</h4><p class="empty-state">'
                            + (
                                "Current values suppressed because market evidence is "
                                "stale, missing, or gapped."
                                if suppressed and levels
                                else "No current validated bid or ask values."
                            )
                            + "</p></section>"
                        )
                    rows = "".join(
                        "<tr>"
                        f"<td>{_escape(_decimal(row.price, 'Book price'))}</td>"
                        f"<td>{_escape(_decimal(row.quantity, 'Book quantity'))}</td>"
                        "</tr>" for row in levels
                    )
                    return (
                        f'<section><h4>{_escape(label)}</h4><div class="table-wrap">'
                        '<table><thead><tr><th scope="col">Price</th>'
                        '<th scope="col">Quantity</th></tr></thead><tbody>'
                        f"{rows}</tbody></table></div></section>"
                    )

                timestamps = []
                for label, value in (
                    ("Bar observed", venue.bar_observed_at),
                    ("Book source", venue.book_source_at),
                    ("Book assessed", venue.book_assessed_at),
                ):
                    if value is not None:
                        timestamps.append(
                            f"<li><span>{_escape(label)}:</span> "
                            f"<time>{_escape(_timestamp(value, label))}</time></li>"
                        )
                timestamp_list = (
                    '<ul class="timestamps">' + "".join(timestamps) + "</ul>"
                    if timestamps else ""
                )
                venues.append(
                    '<article class="card venue-card">'
                    f"<h3>{_escape(venue.venue)}</h3>"
                    f'<div class="badges">{_badges(venue.badges, rights_unqualified=True)}</div>'
                    f"{timestamp_list}"
                    f"<h4>Bars</h4>{bar_content}"
                    '<div class="book-grid">'
                    f"{level_table('Bids', venue.bids, suppress_values)}"
                    f"{level_table('Asks', venue.asks, suppress_values)}"
                    "</div></article>"
                )
            content = '<div class="card-grid">' + "".join(venues) + "</div>"
        sections.append(
            '<section class="panel" aria-labelledby="market-instrument-'
            f'{instrument_index}">'
            f'<div class="section-heading"><h3 id="market-instrument-'
            f'{instrument_index}">'
            f"{_escape(instrument.symbol)}</h3>"
            f'<div class="badges">{badges}</div></div>{content}</section>'
        )
    if not sections:
        return '<p class="empty-state">No instruments were projected.</p>'
    return "".join(sections)


def _render_admin(view: PaperAdminProjection) -> str:
    values = view.mandate_values
    labels = (
        ("Minimum win probability", "min_win_probability", "ratio"),
        ("Allocated capital", "capital_aud", "AUD"),
        ("Maximum position notional", "max_notional_pct", "%"),
        ("Planned loss limit", "max_loss_pct", "%"),
    )
    mandate_rows = "".join(
        "<tr>"
        f"<th scope=\"row\">{_escape(label)}</th>"
        f"<td>{_escape(_decimal(values[key], label))} {_escape(unit)}</td>"
        "</tr>"
        for label, key, unit in labels
    )
    review_rows = []
    for row in view.reviews:
        state = row.status.upper()
        badges = [f'<span class="badge">{_escape(state)}</span>']
        if row.stale:
            badges.append(_badge("stale"))
        if row.consumed:
            badges.append('<span class="badge">CONSUMED</span>')
        review_rows.append(
            "<tr>"
            f"<th scope=\"row\">{_escape(row.review_id)}</th>"
            f"<td>{''.join(badges)}</td>"
            f"<td>{_escape(row.version)}</td>"
            f"<td><time>{_escape(_timestamp(row.recorded_at, 'Review recorded-at'))}</time></td>"
            "</tr>"
        )
    report_rows = []
    for row in view.reports:
        report_badges = ['<span class="badge">NON-ACTIONABLE</span>']
        if row.stale:
            report_badges.append(_badge("stale"))
        report_rows.append(
            "<tr>"
            f"<th scope=\"row\">{_escape(row.report_id)} v{_escape(row.version)}</th>"
            f"<td>{''.join(report_badges)}</td>"
            f"<td><time>{_escape(_timestamp(row.as_of, 'Report timestamp'))}</time></td>"
            "</tr>"
        )
    review_body = (
        "".join(review_rows) if review_rows else
        '<tr><td colspan="4">No review evidence projected.</td></tr>'
    )
    reviews = (
        '<div class="table-wrap"><table><caption>Approval evidence (read-only)</caption>'
        '<thead><tr><th scope="col">Review</th><th scope="col">State</th>'
        '<th scope="col">Version</th><th scope="col">Recorded (UTC)</th></tr></thead>'
        f"<tbody>{review_body}</tbody></table></div>"
    )
    report_body = (
        "".join(report_rows) if report_rows else
        '<tr><td colspan="3">No report evidence projected.</td></tr>'
    )
    reports = (
        '<div class="table-wrap"><table><caption>Research reports</caption>'
        '<thead><tr><th scope="col">Report</th><th scope="col">State</th>'
        '<th scope="col">As of (UTC)</th></tr></thead>'
        f"<tbody>{report_body}</tbody></table></div>"
    )
    capability = view.capabilities
    capability_rows = (
        ("Local monitoring", capability.local_monitoring),
        ("Research readiness", capability.research_ready),
        ("Entry review readiness", capability.entry_review_ready),
        ("Reduction review readiness", capability.reduction_review_ready),
    )
    capabilities = "".join(
        f"<li>{_escape(label)}: <strong>{'YES' if ready else 'NO'}</strong></li>"
        for label, ready in capability_rows
    )
    return (
        '<section class="panel" aria-labelledby="admin-heading">'
        '<h2 id="admin-heading">Read-only paper administration</h2>'
        '<p class="callout"><strong>Approval status:</strong> '
        f'<span class="badge">{_escape(view.status.upper())}</span> '
        f'<span>Checked <time>'
        f'{_escape(_timestamp(view.checked_at, "Admin checked-at"))}</time></span>'
        "</p>"
        f'<p class="muted">Admin scope: {_escape(view.scope.environment.value)} / '
        f'{_escape(view.scope.sleeve)} · Checked-at cutoff: '
        f'<time>{_escape(_timestamp(view.checked_at, "Admin checked-at"))}</time></p>'
        '<p class="notice">No approval or execution authority. This projection cannot '
        "change mandate, reviews, or account state.</p>"
        '<h3>Four mandate parameters</h3>'
        '<div class="table-wrap"><table><caption>Exact read-only mandate values</caption>'
        '<tbody>' + mandate_rows + "</tbody></table></div>"
        f"<h3>Readiness evidence</h3><ul>{capabilities}</ul>"
        f"<h3>Review records</h3>{reviews}"
        f"<h3>Reports</h3>{reports}"
        "</section>"
    )


def _render_learning(view: LearningDashboardProjection) -> str:
    issue_count = (
        view.failed_receipt_count + view.unqualified_receipt_count + view.stale_receipt_count
    )
    issues = (
        '<p class="critical" role="status"><strong>Evidence needs attention:</strong> '
        f"{_escape(view.failed_receipt_count)} failed · "
        f"{_escape(view.unqualified_receipt_count)} unqualified · "
        f"{_escape(view.stale_receipt_count)} stale receipt(s).</p>"
        if issue_count else
        '<p class="notice">No failed, unqualified, or stale receipts in this pinned fixture.</p>'
    )
    subject_rows = "".join(
        "<tr>"
        f"<th scope=\"row\">{_escape(row.subject_id)}</th>"
        f"<td>{_escape(row.verified_exercise_count)} / "
        f"{_escape(row.required_exercise_count)}</td>"
        f"<td>{'COMPLETE' if row.complete else 'IN PROGRESS'}</td>"
        "</tr>"
        for row in view.subjects
    )
    receipt_rows = []
    for row in view.receipts:
        status = row.status.value.upper()
        freshness = row.freshness.value.upper()
        receipt_rows.append(
            "<tr>"
            f"<th scope=\"row\">{_escape(row.receipt_id)}</th>"
            f"<td>{_escape(row.kind.value)}</td>"
            f"<td>{_escape(row.evidence_id)}</td>"
            f"<td><span class=\"badge\">{_escape(status)}</span> "
            f'<span class="badge">{_escape(freshness)}</span></td>'
            f"<td><time>{_escape(_timestamp(row.submitted_at, 'Receipt submitted-at'))}</time></td>"
            "</tr>"
        )
    receipt_body = (
        "".join(receipt_rows) if receipt_rows else
        '<tr><td colspan="5">No learning receipts projected.</td></tr>'
    )
    receipt_content = (
        '<div class="table-wrap"><table><caption>All pinned learning receipts</caption>'
        '<thead><tr><th scope="col">Receipt</th><th scope="col">Kind</th>'
        '<th scope="col">Evidence</th><th scope="col">Status and freshness</th>'
        '<th scope="col">Submitted (UTC)</th></tr></thead><tbody>'
        f"{receipt_body}"
        "</tbody></table></div>"
    )
    subject_body = (
        subject_rows if subject_rows else
        '<tr><td colspan="3">No curriculum subjects projected.</td></tr>'
    )
    return (
        '<section class="panel" aria-labelledby="learning-heading">'
        '<h2 id="learning-heading">Synthetic learning dashboard</h2>'
        f'<p class="callout"><strong>Exact curriculum progress:</strong> '
        f'<span class="metric">{_escape(view.verified_exercise_receipt_count)} / '
        f'{_escape(view.required_exercise_count)} verified exercises</span> · '
        f'<span class="metric">{_escape(view.completed_subject_count)} / '
        f'{_escape(view.subject_count)} subjects complete</span></p>'
        f"{issues}"
        f'<p class="muted">Synthetic learner: {_escape(view.synthetic_learner_id)} · '
        f'Learning scope: {_escape(view.scope.environment.value)} / '
        f'{_escape(view.scope.sleeve)} · Generated-at cutoff: '
        f'<time>{_escape(_timestamp(view.generated_at, "Dashboard generated-at"))}'
        "</time></p>"
        '<div class="table-wrap"><table><caption>Per-subject verified progress</caption>'
        '<thead><tr><th scope="col">Subject</th><th scope="col">Verified / required</th>'
        f'<th scope="col">State</th></tr></thead><tbody>{subject_body}</tbody></table></div>'
        f"<h3>Evidence detail</h3>{receipt_content}"
        '<p class="notice">Synthetic evidence only. Learning progress does not establish '
        "competence, approval, promotion, or permission to act.</p>"
        "</section>"
    )


_CSS = """
:root{color-scheme:light;--ink:#172b3a;--muted:#526777;--line:#cbd6dc;
--paper:#f3f6f7;--surface:#fff;--blue:#124b66;--warn:#7b3500;--warn-bg:#fff0d9;
--red:#7f1d1d;--red-bg:#fff0ef;--green:#14532d}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 system-ui,
-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
a{color:var(--blue)}
:focus-visible{outline:3px solid #005fcc;outline-offset:3px}
.shell{width:min(100% - 2rem,1180px);margin:0 auto}
.masthead{padding:2rem 0 1.5rem}
.masthead h1{font-size:clamp(1.7rem,4vw,2.7rem);line-height:1.15;margin:.3rem 0}
.eyebrow,.muted{color:var(--muted)}
.status-strip{display:flex;flex-wrap:wrap;gap:.55rem;margin:1rem 0}
.badge{display:inline-block;border:1px solid #9a5b16;border-radius:999px;
background:var(--warn-bg);color:#542600;font-size:.76rem;font-weight:800;
letter-spacing:.035em;padding:.16rem .56rem}
.badge-row{display:flex;flex-wrap:wrap;gap:.4rem}
.panel,.card{background:var(--surface);border:1px solid var(--line);border-radius:.7rem;
box-shadow:0 2px 8px #172b3a0b}
.panel{padding:clamp(1rem,3vw,1.6rem);margin:1rem 0}
.panel>h2{font-size:1.45rem;margin:.1rem 0 1rem}
.panel h3{font-size:1.12rem}
.panel h4{font-size:1rem;margin:.85rem 0 .4rem}
.section-heading{display:flex;align-items:center;justify-content:space-between;gap:1rem}
.card-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,28rem),1fr));
gap:1rem}
.card{padding:1rem;min-width:0}
.venue-card h3{overflow-wrap:anywhere}
.book-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}
.table-wrap{max-width:100%;overflow-x:auto;border:1px solid var(--line);border-radius:.4rem}
table{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums}
caption{text-align:left;font-weight:700;padding:.65rem .75rem;color:var(--blue)}
th,td{padding:.55rem .7rem;border-top:1px solid var(--line);vertical-align:top}
thead th{background:#e8eff2}
tbody th{font-weight:650}
.callout,.notice,.critical,.empty-state{padding:.8rem 1rem;border-radius:.45rem}
.callout{background:#eaf3f7;border-left:4px solid var(--blue)}
.notice{background:#edf5ee;border-left:4px solid var(--green)}
.critical{background:var(--red-bg);border:2px solid #a62b24;color:var(--red);font-size:1.05rem}
.empty-state{background:#f0f3f4;color:#344a57}
.metric{font-weight:800;white-space:nowrap}
.timestamps{padding-left:1.2rem;color:var(--muted);font-size:.9rem}
time{font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.footer{padding:1rem 0 2rem;color:var(--muted);font-size:.9rem}
@media (max-width:720px){
 .shell{width:min(100% - 1rem,1180px)}
 .masthead{padding-top:1.2rem}
 .section-heading{align-items:flex-start;flex-direction:column;gap:.25rem}
 .book-grid{grid-template-columns:1fr}
 .panel{padding:1rem}
 th,td{padding:.48rem .55rem}
}
"""


def render_research_static_view(
    market: MarketView,
    admin: PaperAdminProjection,
    learning: LearningDashboardProjection,
    *,
    expected_market_sha256: str,
    expected_admin_sha256: str,
    expected_learning_sha256: str,
) -> str:
    """Return one self-contained HTML document from pinned typed projections.

    All three expected digests must be retained independently from the values
    being rendered. The function returns a string only: it performs no file I/O,
    deployment, network access, JavaScript generation, or state mutation.
    """
    market_pin = _pin(expected_market_sha256, "market")
    admin_pin = _pin(expected_admin_sha256, "administration")
    learning_pin = _pin(expected_learning_sha256, "learning")
    market_view = _validate_market(market, market_pin)
    admin_view = _validate_admin(admin, admin_pin)
    learning_view = _validate_learning(learning, learning_pin)
    document = (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        "<title>Synthetic research snapshot · AI Quant</title>"
        f"<style>{_CSS}</style></head><body>"
        '<div class="shell"><header class="masthead">'
        '<p class="eyebrow">AI Quant · offline research view</p>'
        "<h1>Synthetic research snapshot</h1>"
        '<p>This static document presents validated local fixture projections. '
        "<strong>Non-actionable: not live data, not an order interface, and not "
        "investment advice.</strong></p>"
        '<div class="status-strip" aria-label="Snapshot status">'
        '<span class="badge">SYNTHETIC ONLY</span>'
        '<span class="badge">NON-ACTIONABLE</span>'
        '<span class="badge">RIGHTS UNQUALIFIED</span>'
        f'<span>Market scope: synthetic fixture projection · Market cutoff: <time>'
        f'{_escape(_timestamp(market_view.cutoff, "Market cutoff"))}'
        "</time></span></div></header>"
        '<main id="main-content"><section class="panel" aria-labelledby="market-heading">'
        '<h2 id="market-heading">Market terminal</h2>'
        '<p class="muted">Only values included in the pinned synthetic projection are shown. '
        "Rights are not qualified for external or operational use.</p>"
        f"{_render_market(market_view)}</section>"
        f"{_render_admin(admin_view)}"
        f"{_render_learning(learning_view)}"
        "</main>"
        '<footer class="footer">Read-only static rendering · no network requests, '
        "external assets, controls, or persistence.</footer></div></body></html>"
    )
    if len(document.encode("utf-8")) > _MAX_RENDERED_BYTES:
        raise ResearchStaticViewError("Rendered document exceeds the byte bound")
    return document


__all__ = ["ResearchStaticViewError", "render_research_static_view"]
