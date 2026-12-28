"""Offline adversarial contracts, data provenance and terminal accounting."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone, tzinfo
from decimal import Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import unittest

from ai_quant.contracts import EventEnvelope, canonical_json
from ai_quant.dataset_manifest import (
    DatasetManifest, DatasetVerificationError, Partition, ResearchRights,
    RightsStatus, verify_dataset,
)
from ai_quant.domain import Environment, FinancialSnapshot, Mandate, Scope, SpotProposal
from ai_quant.market_data import (
    MarketDataError, ReplayPolicy, SyntheticStream, SyntheticTrade, replay_trades,
)
from ai_quant.paper_lifecycle import (
    CancelEvent, CancelPhase, FillEvent, FinalizeEvent, OrderStatus,
    PaperOrderIntent, apply_event, open_order,
)
from ai_quant.risk import PaperReservationBook, Reason, evaluate_paper


D = Decimal
T = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture", Environment.PAPER)
PROPOSAL = SpotProposal("proposal", "group", SCOPE, "COIN/AUD", D("2"), D("20"),
                        D("19"), D("1"), D("0.8"), T, T + timedelta(seconds=60))
INTENT = PaperOrderIntent("order", PROPOSAL, T)
STREAM = SyntheticStream("dataset", "synthetic-fixture", "COIN/AUD")
POLICY = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=5))
SEED = 20261229


class MutableUtc(tzinfo):
    """A caller-held tzinfo can change after timestamp validation."""
    offset = timedelta(0)

    def utcoffset(self, dt):
        return self.offset

    def dst(self, dt):
        return timedelta(0)


def decimal_units(units, scale=8):
    divisor = 10**scale
    return D(f"{units // divisor}.{units % divisor:0{scale}d}")


def trade(sequence=1, stream=STREAM):
    stamp = T + timedelta(seconds=sequence)
    return SyntheticTrade(stream, sequence, stamp, stamp + timedelta(seconds=1),
                          D("20.00000001"), D("0.00000001"))


def replay(trades, stream=STREAM, **kwargs):
    return replay_trades(stream, trades, **{
        "first_sequence": 1,
        "last_sequence": 2,
        "as_of": T + timedelta(seconds=4),
        "policy": POLICY,
        **kwargs,
    })


class ContractReplayAdversarialTests(unittest.TestCase):
    def test_frozen_risk_evidence_cannot_be_refreshed_by_mutating_timezone(self):
        old = T - timedelta(seconds=120)
        zone = MutableUtc()
        observed = old.replace(tzinfo=zone)
        snapshot = FinancialSnapshot(SCOPE, D("1000"), D("1000"), D("0"), D("0"),
                                     observed, True, False)
        candidate = replace(PROPOSAL, observed_at=observed,
                            expires_at=(old + timedelta(seconds=60)).replace(tzinfo=zone))
        mandate = Mandate.from_strings("0.55", "1000", "10", "1")
        initial = evaluate_paper(mandate, snapshot, candidate, T)
        self.assertFalse(initial.allowed)
        zone.offset = -timedelta(seconds=120)
        result = evaluate_paper(mandate, snapshot, candidate, T)
        self.assertFalse(result.allowed)
        self.assertIn(Reason.STALE_SNAPSHOT, result.reasons)
        self.assertIn(Reason.STALE_PROPOSAL, result.reasons)

    def test_mutable_timestamp_cannot_rewrite_reservation_clock_high_water(self):
        snapshot = FinancialSnapshot(SCOPE, D("1000"), D("1000"), D("0"), D("0"),
                                     T, True, False)
        mandate = Mandate.from_strings("0.55", "1000", "10", "1")
        book = PaperReservationBook(snapshot, mandate)
        zone = MutableUtc()
        later = (T + timedelta(seconds=1)).replace(tzinfo=zone)
        self.assertTrue(book.reserve(PROPOSAL, later).allowed)
        zone.offset = timedelta(seconds=120)
        other = replace(PROPOSAL, proposal_id="other", position_group_id="other",
                        symbol="OTHER/AUD")
        result = book.reserve(other, T)
        self.assertFalse(result.allowed)
        self.assertIn(Reason.CLOCK_REGRESSION, result.reasons)
        self.assertEqual(book.reserved_cash_aud, D("41"))

    def test_intent_and_fill_timestamps_are_immutable_against_mutable_timezone(self):
        zone = MutableUtc()
        intent = replace(INTENT, created_at=T.replace(tzinfo=zone))
        event = FillEvent("event", SCOPE, intent.order_id, 1,
                          (T + timedelta(seconds=1)).replace(tzinfo=zone), "fill",
                          D("1"), D("20"), D("0"))
        zone.offset = timedelta(hours=1)
        self.assertEqual(intent.created_at, T)
        self.assertEqual(event.occurred_at, T + timedelta(seconds=1))
        self.assertEqual(apply_event(open_order(intent), event).filled_quantity, D("1"))

    def test_same_asset_base_quote_is_not_a_spot_proposal(self):
        with self.assertRaises(ValueError):
            replace(PROPOSAL, symbol="AUD/AUD")

    def test_lifecycle_sequence_has_same_bounded_wire_range_as_other_contracts(self):
        event = FillEvent("event", SCOPE, INTENT.order_id, 2**63 - 1, T, "fill",
                          D("1"), D("20"), D("0"))
        self.assertEqual(event.sequence, 2**63 - 1)
        with self.assertRaises(ValueError):
            replace(event, sequence=2**63)

    def test_lifecycle_context_independent_of_mutated_import_time_defaults(self):
        script = textwrap.dedent("""
            from decimal import DefaultContext, Decimal as D, ROUND_DOWN
            DefaultContext.prec = 2
            DefaultContext.Emax = 9
            DefaultContext.Emin = -9
            DefaultContext.rounding = ROUND_DOWN
            from tests.security.test_contract_replay_adversarial import PROPOSAL, INTENT, T, SCOPE
            from dataclasses import replace
            from ai_quant.paper_lifecycle import FillEvent, FinalizeEvent, open_order, apply_event
            proposal = replace(PROPOSAL, quantity=D("1000000000000"),
                               entry_price_aud=D("1000000000000"), cost_buffer_aud=D("1"))
            intent = replace(INTENT, proposal=proposal)
            state = open_order(intent)
            state = apply_event(state, FillEvent("event", SCOPE, intent.order_id, 1, T,
                                "fill", D("1000000000000"), D("1000000000000"), D("1")))
            total = D("1000000000000000000000001")
            state = apply_event(state, FinalizeEvent("final", SCOPE, intent.order_id, 2,
                                T, D("1000000000000"), D("1"), total))
            assert state.terminal and state.cash_spent_aud == total
            assert state.reserved_cash_aud == state.released_cash_aud == 0
        """)
        result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_hash_is_content_identity_not_scope_authorization(self):
        payload = {"price": D("1.25")}
        envelope = EventEnvelope.from_payload(
            payload, schema_version=1,
            event_id="c09ba36e-3d98-43a4-a5b4-e4849900a47a", scope=SCOPE,
            occurred_at=T, observed_at=T, source_seq=0,
            correlation_id="08e80d66-1d5c-454d-a87b-ef9b6ed145ae",
        )
        for env in Environment:
            scoped = replace(envelope, scope=Scope("other", env))
            self.assertTrue(scoped.verify_payload(payload))
            self.assertNotEqual(canonical_json(scoped.to_dict()),
                                canonical_json(envelope.to_dict()))
            self.assertFalse(scoped.verify_payload({"price": D("1.26")}))
            with self.assertRaises(ValueError):
                if env is not Environment.PAPER:
                    PaperOrderIntent("bad", replace(PROPOSAL, scope=scoped.scope), T)
                else:
                    apply_event(open_order(INTENT), FillEvent(
                        "event", scoped.scope, INTENT.order_id, 1, T, "fill",
                        D("1"), D("20"), D("0"),
                    ))

    def test_replay_receipt_binds_stream_quantity_sequence_cutoff_and_policy(self):
        rows = (trade(), trade(2))
        original = replay(rows).provenance_sha256
        self.assertEqual(original, replay(tuple(rows)).provenance_sha256)
        for stream in (replace(STREAM, dataset_id="changed"),
                       replace(STREAM, venue="synthetic-other"),
                       replace(STREAM, instrument="OTHER/AUD")):
            with self.subTest(stream=stream):
                changed = tuple(replace(row, stream=stream) for row in rows)
                self.assertNotEqual(original, replay(changed, stream).provenance_sha256)
                with self.assertRaises(MarketDataError):
                    replay((rows[0], changed[1]))
        self.assertNotEqual(original, replay((replace(rows[0], quantity=D("0.00000002")),
                                             rows[1])).provenance_sha256)
        self.assertNotEqual(original, replay(rows, as_of=T+timedelta(seconds=5)).provenance_sha256)
        self.assertNotEqual(original, replay(rows, policy=ReplayPolicy(
            timedelta(seconds=3), timedelta(seconds=5))).provenance_sha256)
        with self.assertRaises(MarketDataError):
            replay(rows, last_sequence=2**63-1)
        with self.assertRaises(ValueError):
            replay(rows, last_sequence=2**63)

    def test_oversized_dataset_metadata_is_rejected_without_allocating_payload(self):
        rights = ResearchRights(RightsStatus.SYNTHETIC_RESEARCH, "rights", T,
                                T + timedelta(seconds=5))
        digest = sha256(b"placeholder").hexdigest()
        limit = 8 * 1024 * 1024
        with self.assertRaises(ValueError):
            Partition("oversized", limit+1, digest, T, T)
        large_parts = tuple(Partition(f"part-{index}", limit, digest, T, T)
                            for index in range(5))
        with self.assertRaises(ValueError):
            DatasetManifest("dataset", large_parts, rights, T + timedelta(seconds=10))
        many_parts = tuple(Partition(f"part-{index:03}", 1, digest, T, T)
                           for index in range(129))
        with self.assertRaises(ValueError):
            DatasetManifest("dataset", many_parts, rights, T + timedelta(seconds=10))

    def test_dataset_all_partitions_must_verify_and_permission_is_time_bound(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            (root / "a").write_bytes(b"a")
            (root / "b").write_bytes(b"b")
            rights = ResearchRights(RightsStatus.SYNTHETIC_RESEARCH, "rights", T,
                                    T + timedelta(seconds=5))
            parts = tuple(Partition(name, 1, sha256(name.encode()).hexdigest(), T, T)
                          for name in ("a", "b"))
            manifest = DatasetManifest("dataset", parts, rights, T + timedelta(seconds=10))

            def verify(**changes):
                return verify_dataset(root, manifest, **{
                    "expected_sha256": manifest.sha256, "current_rights": rights,
                    "as_of": T, "checked_at": T + timedelta(seconds=4), **changes,
                })

            self.assertEqual(tuple(payload for _, payload in verify()), (b"a", b"b"))
            for status in (RightsStatus.UNKNOWN, RightsStatus.REVOKED):
                with self.assertRaises(DatasetVerificationError):
                    verify(current_rights=ResearchRights(status, "rights", T, None))
            for changes in ({"checked_at": T+timedelta(seconds=5)},
                            {"checked_at": T-timedelta(microseconds=1), "as_of": T-timedelta(seconds=1)},
                            {"current_rights": replace(rights, evidence_id="forged")},
                            {"expected_sha256": "0"*64}):
                with self.subTest(changes=changes), self.assertRaises(DatasetVerificationError):
                    verify(**changes)
            (root / "b").write_bytes(b"x")
            with self.assertRaises(DatasetVerificationError):
                verify()

    def test_seeded_terminal_cash_quantity_and_fees_conserve_exactly(self):
        rng = Random(SEED)
        for index in range(250):
            quantity_units = rng.randrange(2, 100000000000)
            qty = decimal_units(quantity_units)
            price = decimal_units(rng.randrange(1, 100000000000))
            fee = decimal_units(rng.randrange(0, 100000000))
            # Keep the proposed price above the positive stop.
            entry = price + D("1")
            proposal = replace(PROPOSAL, quantity=qty, entry_price_aud=entry,
                               stop_price_aud=D("0.00000001"))
            intent = replace(INTENT, proposal=proposal)
            fill_units = quantity_units if index % 2 == 0 else rng.randrange(1, quantity_units)
            amount = decimal_units(fill_units)
            expected = Fraction(amount) * Fraction(price) + Fraction(fee)
            # Both input operands have <=8 places and the exact product <=16.
            cash = decimal_units(int(expected * 10**16), scale=16)
            expected_commitment = Fraction(qty) * Fraction(entry) + Fraction(1)
            state = open_order(intent)
            with self.subTest(index=index), localcontext() as context:
                context.prec = 2
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                event = FillEvent("event", SCOPE, intent.order_id, 1, T, "fill",
                                  amount, price, fee)
                filled = apply_event(state, event)
                self.assertEqual(Fraction(filled.cash_spent_aud), expected)
                self.assertEqual(Fraction(filled.reserved_cash_aud), expected_commitment-expected)
                self.assertIs(apply_event(filled, event), filled)
                if fill_units != quantity_units:
                    filled = apply_event(filled, CancelEvent("request", SCOPE,
                        intent.order_id, 2, T, CancelPhase.REQUESTED))
                    filled = apply_event(filled, CancelEvent("ack", SCOPE,
                        intent.order_id, 3, T, CancelPhase.ACKNOWLEDGED))
                    self.assertEqual(filled.released_cash_aud, 0)
                    terminal_status = OrderStatus.CANCELLED
                else:
                    terminal_status = OrderStatus.RECONCILED
                evidence = FinalizeEvent("final", SCOPE, intent.order_id,
                    len(filled.events)+1, T, amount, fee, cash)
                final = apply_event(filled, evidence)
                self.assertEqual(final.status, terminal_status)
                self.assertEqual(final.reserved_cash_aud, 0)
                self.assertEqual(Fraction(final.released_cash_aud), expected_commitment-expected)
                self.assertEqual(Fraction(final.fees_aud), Fraction(fee))
                self.assertEqual(Fraction(final.filled_quantity), Fraction(amount))
                self.assertIs(apply_event(final, evidence), final)


if __name__ == "__main__":
    unittest.main()
