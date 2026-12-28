from dataclasses import replace
from datetime import timedelta
import hashlib
import unittest

from ai_quant.market_admission import admit_kraken_fixture
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, SourceScope,
    VerificationStatus,
)
from tests.unit.test_kraken_public import T0, MAPPING, fixture

SCOPE = SourceScope("fixture-synthetic-trades-a", "fixture-kraken-spot", "AU",
                    MarketProduct.SPOT, SourceOrigin.SYNTHETIC)
PIN = hashlib.sha256(b"synthetic fixture terms").hexdigest()
REQUEST = RightsRequest(SCOPE, DataPurpose.INTERNAL_RESEARCH, "v1", "local-fixture", PIN)
RECORD = RightsRecord(1, SCOPE, DataPurpose.INTERNAL_RESEARCH, VerificationStatus.VERIFIED,
                      "v1", "local-fixture", PIN, T0, T0+timedelta(days=1))


def admit(request=REQUEST, record=RECORD, payload=None):
    return admit_kraken_fixture(
        fixture() if payload is None else payload, mapping=MAPPING, fixture_id="synthetic-trades-a",
        observed_at=T0+timedelta(seconds=2), as_of=T0+timedelta(seconds=3),
        checked_at=T0+timedelta(seconds=3), max_source_age=timedelta(seconds=3),
        rights_request=request, current_rights=record,
    )


class MarketAdmissionTests(unittest.TestCase):
    def test_allowed_synthetic_receipt_binds_rights_and_data(self):
        result = admit()
        self.assertTrue(result.decision.allowed)
        self.assertEqual(result.decision.record_sha256, RECORD.sha256)
        self.assertEqual(result.evidence_sha256, admit().evidence_sha256)
        changed = replace(RECORD, expires_at=T0+timedelta(days=2))
        self.assertNotEqual(admit(record=changed).evidence_sha256, result.evidence_sha256)

    def test_denied_rights_never_normalize_even_invalid_input(self):
        for request, record in (
            (REQUEST, None),
            (REQUEST, replace(RECORD, status=VerificationStatus.REVOKED)),
            (REQUEST, replace(RECORD, expires_at=T0+timedelta(seconds=1))),
            (replace(REQUEST, purpose=DataPurpose.TRAINING), RECORD),
            (replace(REQUEST, scope=replace(SCOPE, origin=SourceOrigin.EXTERNAL)), RECORD),
            (replace(REQUEST, scope=replace(SCOPE, source_id="fixture-other")), RECORD),
        ):
            with self.subTest(request=request, record=record), self.assertRaisesRegex(
                    ValueError, "(rights|scope|fixture)"):
                admit(request, record, payload={"malformed": True})
