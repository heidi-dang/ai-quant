"""Purpose-scoped admission for project-authored Kraken-shaped fixtures.

This path does not connect to Kraken, fetch data, accept terms or establish
external data rights. It keeps source policy attached to normalized evidence
while the actual market-data rights registry is not yet qualified.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from ai_quant.contracts import canonical_hash
from ai_quant.domain import utc_time
from ai_quant.kraken_public import KrakenSpotMapping, KrakenTradePage, normalize_trade_page
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceDecision, SourceOrigin,
    evaluate_source_rights,
)


@dataclass(frozen=True, slots=True)
class AdmittedFixturePage:
    page: KrakenTradePage
    decision: SourceDecision
    evidence_sha256: str


def admit_kraken_fixture(payload: dict, *, mapping: KrakenSpotMapping, fixture_id: str,
                         observed_at: datetime, as_of: datetime, checked_at: datetime,
                         max_source_age: timedelta,
                         rights_request: RightsRequest, current_rights: RightsRecord | None
                         ) -> AdmittedFixturePage:
    """Deny external or mismatched purposes before normalizing any input."""
    if type(rights_request) is not RightsRequest:
        raise TypeError("Explicit rights request required")
    scope = rights_request.scope
    if (scope.origin is not SourceOrigin.SYNTHETIC
            or scope.product is not MarketProduct.SPOT
            or scope.venue_entity != "fixture-kraken-spot"
            or type(fixture_id) is not str or scope.source_id != "fixture-" + fixture_id
            or rights_request.purpose is not DataPurpose.INTERNAL_RESEARCH):
        raise ValueError("Fixture does not match the requested internal research rights")
    # Historical market cutoffs are not current permission checks. The caller
    # must supply an independently controlled current rights record and clock.
    as_of, checked_at = utc_time(as_of), utc_time(checked_at)
    if checked_at < as_of:
        raise ValueError("Rights check cannot precede market observation cutoff")
    decision = evaluate_source_rights(rights_request, current_rights, checked_at=checked_at)
    if not decision.allowed:
        raise ValueError("Synthetic fixture rights were not verified")
    page = normalize_trade_page(payload, mapping=mapping, fixture_id=fixture_id,
                                observed_at=observed_at, as_of=as_of,
                                max_source_age=max_source_age)
    digest = canonical_hash({"schema_version": 1, "kind": "synthetic_market_admission",
                             "source_sha256": page.source_sha256,
                             "record_sha256": decision.record_sha256,
                             "purpose": rights_request.purpose.value,
                             "checked_at": decision.checked_at})
    return AdmittedFixturePage(page, decision, digest)
