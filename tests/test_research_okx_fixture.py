"""WP12 fictional OKX-shaped normalization; no provider contract claims."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import unittest

from ai_quant.contracts import canonical_hash
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, SourceScope, VerificationStatus,
)
from ai_quant.research_okx_fixture import (
    FixtureRegion, FixtureContext, NormalizedFixture, fixture_receipt_digest, normalize_fixture,
)

D=Decimal
T=datetime(2026,1,1,tzinfo=timezone.utc)
EPOCH=datetime(1970,1,1,tzinfo=timezone.utc)


def millis(stamp):
    return str((stamp-EPOCH)//timedelta(milliseconds=1))


def context(product=MarketProduct.SPOT,region=FixtureRegion.NORTH):
    name=region.value
    scope=SourceScope(f"fixture-okx-{name}-feed",f"fixture-okx-{name}","ZZ",product,SourceOrigin.SYNTHETIC)
    return FixtureContext(region,scope,"TEST-AUD" if product is MarketProduct.SPOT else "TEST-AUD-SWAP")


def rights(ctx):
    request=RightsRequest(ctx.source_scope,DataPurpose.INTERNAL_RESEARCH,"fixture-terms",
                         "fixture-proof","a"*64)
    record=RightsRecord(1,request.scope,request.purpose,VerificationStatus.VERIFIED,
        request.terms_revision,request.evidence_id,request.evidence_sha256,
        T-timedelta(days=1),T+timedelta(days=1))
    return request,record


def payload(ctx):
    spot=ctx.source_scope.product is MarketProduct.SPOT
    instrument=dict(instType="SPOT" if spot else "SWAP",instId=ctx.instrument_id,
        baseCcy="TEST",quoteCcy="AUD",settleCcy="AUD",ctType="none" if spot else "linear",
        ctVal="1" if spot else "0.25",ctMult="1" if spot else "2",ctValCcy="TEST",
        tickSz="0.01",lotSz="0.1",pxPrecision=2,qtyPrecision=1,minSz="0.1",maxSz="10",minNotional="1")
    if spot:
        rows=[dict(seqId="10",instId=ctx.instrument_id,ts=millis(T-timedelta(seconds=2)),px="20.01",sz="0.1"),
              dict(seqId="11",instId=ctx.instrument_id,ts=millis(T-timedelta(seconds=1)),px="20.02",sz="0.2")]
    else:
        rows=[dict(seqId="10",instId=ctx.instrument_id,fundingTime=millis(T-timedelta(hours=4)),
                   nextFundingTime=millis(T),fundingRate="-0.00000001"),
              dict(seqId="11",instId=ctx.instrument_id,fundingTime=millis(T),
                   nextFundingTime=millis(T+timedelta(hours=4)),fundingRate="0.00000002")]
    return dict(code="0",msg="",origin="synthetic",region=ctx.region.value,
                source_id=ctx.source_scope.source_id,
                entity=ctx.source_scope.venue_entity,instrument=instrument,data=rows)


def normalize(ctx,body=None,expected_receipt_digest=None,**kwargs):
    body=payload(ctx) if body is None else body
    request,record=rights(ctx)
    args=dict(context=ctx,rights_request=request,current_rights=record,
        expected_rights_digest=record.sha256,expected_payload_digest=canonical_hash(body),
        observed_at=T,as_of=T,checked_at=T,first_sequence=10,last_sequence=11,
        max_source_age=timedelta(seconds=5),max_observation_delay=timedelta(hours=5)
        if ctx.source_scope.product is MarketProduct.PERPETUAL else timedelta(seconds=5))
    args |= kwargs
    expected=(fixture_receipt_digest(body,**args) if expected_receipt_digest is None
              else expected_receipt_digest)
    return normalize_fixture(body,expected_receipt_digest=expected,**args)


class OkxFixtureTests(unittest.TestCase):
    def test_exact_spot_metadata_and_sequence(self):
        ctx=context()
        result=normalize(ctx)
        self.assertEqual(result.context,ctx)
        self.assertEqual(result.spot_instrument.tick_size,D("0.01"))
        self.assertEqual(result.spot_instrument.lot_size,D("0.1"))
        self.assertEqual(tuple(t.sequence for t in result.trades),(10,11))
        self.assertEqual(result.trades[0].price,D("20.01"))
        self.assertEqual(result.trades[0].quantity,D("0.1"))
        self.assertEqual(result.trades[-1].source_at,T-timedelta(seconds=1))
        self.assertIsNone(result.contract)
        self.assertEqual(result.funding,())
        self.assertFalse(result.execution_supported)
        self.assertFalse(result.regional_qualification)
        self.assertEqual(result,normalize(ctx))
        self.assertEqual(len(result.digest),64)
        with self.assertRaises(FrozenInstanceError):
            result.execution_supported=True

    def test_fixture_regional_scope_and_rights_pin(self):
        ctx=context()
        north=normalize(ctx)
        south=normalize(context(region=FixtureRegion.SOUTH))
        self.assertNotEqual(north.digest,south.digest)
        request,record=rights(ctx)
        for changes in ({"rights_request":replace(request,purpose=DataPurpose.COLLECTION)},
                        {"current_rights":replace(record,status=VerificationStatus.REVOKED)},
                        {"current_rights":replace(record,expires_at=T)},
                        {"current_rights":None},{"expected_rights_digest":"0"*64},
                        {"expected_payload_digest":"0"*64},
                        {"checked_at":T-timedelta(seconds=1)}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                normalize(ctx,**changes)
        for bad in (replace(ctx.source_scope,origin=SourceOrigin.EXTERNAL),
                    replace(ctx.source_scope,jurisdiction="AU"),
                    replace(ctx.source_scope,venue_entity="fixture-okx-south")):
            with self.assertRaises(ValueError):
                replace(ctx,source_scope=bad)
        altered=payload(ctx)
        altered["region"]="south"
        with self.assertRaises(ValueError):
            normalize(ctx,altered)
        altered=payload(ctx)
        altered["source_id"]="fixture-okx-north-other-feed"
        with self.assertRaises(ValueError):
            normalize(ctx,altered)

    def test_exact_source_identity_scopes_payload_and_dataset(self):
        first=context()
        second=FixtureContext(first.region,replace(first.source_scope,source_id="fixture-okx-north-other"),
                              first.instrument_id)
        body=payload(first)
        first_result=normalize(first,body)
        with self.assertRaises(ValueError):
            normalize(second,body)
        second_body=payload(second)
        second_result=normalize(second,second_body)
        self.assertNotEqual(first_result.payload_digest,second_result.payload_digest)
        self.assertNotEqual(first_result.trades[0].stream.dataset_id,
                            second_result.trades[0].stream.dataset_id)
        self.assertEqual(first_result.trades[0].stream.dataset_id,first.source_scope.source_id)
        with self.assertRaises(ValueError):
            normalize(first,body,expected_receipt_digest="0"*64)

    def test_signed_funding_and_inert_explicit_contract_units(self):
        ctx=context(MarketProduct.PERPETUAL)
        result=normalize(ctx)
        self.assertIsNone(result.spot_instrument)
        self.assertEqual(result.trades,())
        self.assertEqual(result.contract.contract_value,D("0.25"))
        self.assertEqual(result.contract.multiplier,D("2"))
        self.assertEqual([row.rate for row in result.funding],[D("-0.00000001"),D("0.00000002")])
        self.assertEqual(result.funding[0].next_funding_at,T)
        self.assertFalse(result.execution_supported)
        inverse=payload(ctx)
        inverse["instrument"].update(ctType="inverse",settleCcy="TEST",ctValCcy="AUD")
        self.assertEqual(normalize(ctx,inverse).contract.contract_type,"inverse")
        with localcontext() as decimal_context:
            decimal_context.prec=2
            self.assertEqual(normalize(ctx),result)

    def test_missing_multiplier_and_incompatible_contract_metadata_fail_closed(self):
        for ctx in (context(),context(MarketProduct.PERPETUAL)):
            for changes in ({"ctMult":None},{"ctMult":"0"},{"ctVal":"-1"},
                            {"ctType":"unknown"},{"settleCcy":"WRONG"},{"ctValCcy":"WRONG"},
                            {"tickSz":"0.001"},{"lotSz":"0.01"},{"minSz":"0.15"}):
                body=payload(ctx); body["instrument"].update(changes)
                with self.subTest(product=ctx.source_scope.product,changes=changes),self.assertRaises((TypeError,ValueError)):
                    normalize(ctx,body)
            body=payload(ctx); del body["instrument"]["ctMult"]
            with self.assertRaises(ValueError):
                normalize(ctx,body)
        invalid=payload(context()); invalid["instrument"]["ctMult"]="2"
        with self.assertRaises(ValueError):
            normalize(context(),invalid)

    def test_source_and_sequence_time_failures(self):
        ctx=context()
        for changes in ({"seqId":"010"},{"seqId":"12"},{"seqId":10},
                        {"ts":millis(T+timedelta(seconds=1))},{"ts":"1.1"},
                        {"px":"20.001"},{"sz":"0.15"},{"px":20},{"sz":"11"},
                        {"instId":"OTHER-AUD"}):
            body=payload(ctx); body["data"][0].update(changes)
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                normalize(ctx,body)
        for options in ({"first_sequence":False},{"last_sequence":12},{"first_sequence":11},
                        {"max_source_age":timedelta(microseconds=1)},
                        {"observed_at":T+timedelta(seconds=1)},
                        {"max_observation_delay":timedelta(microseconds=1)}):
            with self.subTest(options=options),self.assertRaises((TypeError,ValueError)):
                normalize(ctx,**options)

    def test_funding_contiguous_schedule_and_signed_rate_bounds(self):
        ctx=context(MarketProduct.PERPETUAL)
        for changes in ({"fundingRate":"-0"},{"fundingRate":"1.01"},{"fundingRate":"NaN"},
                        {"fundingRate":0},{"fundingRate":"0.00000000000000001"},
                        {"nextFundingTime":millis(T-timedelta(hours=4))},
                        {"nextFundingTime":millis(T-timedelta(seconds=1))},
                        {"fundingTime":millis(T+timedelta(seconds=1))}):
            body=payload(ctx); body["data"][0].update(changes)
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                normalize(ctx,body)

    def test_strict_envelope_rejects_extras_empty_error_and_wrong_origin(self):
        ctx=context()
        for changes in ({"origin":"external"},{"entity":"fixture-okx-south"},{"code":"1"},
                        {"msg":"fixture warning"},{"data":[]},{"data":{}},{"extra":True}):
            body=payload(ctx); body.update(changes)
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                normalize(ctx,body)
        body=payload(ctx); body["data"][0]["extra"]="fixture"
        with self.assertRaises(ValueError):
            normalize(ctx,body)

    def test_funding_cutoff_interval_and_exact_receipt_identity(self):
        ctx=context(MarketProduct.PERPETUAL)
        result=normalize(ctx)
        self.assertEqual(len(result.digest),64)
        changed=payload(ctx)
        changed["data"][-1]["fundingRate"]="0.00000003"
        self.assertNotEqual(result.digest,normalize(ctx,changed).digest)
        with self.assertRaises(ValueError):
            normalize(ctx,changed,expected_payload_digest=result.payload_digest)
        for options in ({"as_of":T+timedelta(seconds=6),"checked_at":T+timedelta(seconds=6)},
                        {"as_of":T+timedelta(hours=4),"checked_at":T+timedelta(hours=4),
                         "max_source_age":timedelta(hours=5)}):
            with self.assertRaises(ValueError):
                normalize(ctx,**options)
        for change in ({"rate":D("1.1")},{"rate":D("-0")},{"rate":0},{"rate":D("1e999999")},{"rate":D("NaN")},
                       {"next_funding_at":result.funding[-1].funding_at}):
            with self.assertRaises((TypeError,ValueError)):
                replace(result.funding[-1],**change)
        for change in ({"multiplier":D(0)},{"contract_type":"unknown"},
                       {"base":"AUD"},{"settlement":"OTHER"},{"lot_size":D("0.01")}):
            with self.assertRaises((TypeError,ValueError)):
                replace(result.contract,**change)

    def test_normalized_receipt_cannot_be_detached_or_rehashed(self):
        spot=normalize(context())
        forged_payload=payload(context())
        forged_payload["data"][0]["px"]="20.03"
        with self.assertRaises(ValueError):
            normalize(context(),forged_payload,expected_payload_digest=spot.payload_digest)
        changed_trade=replace(spot.trades[0],price=D("20.03"))
        for changes in ({"trades":(changed_trade,*spot.trades[1:])},
                        {"spot_replay_digest":"0"*64},
                        {"first_sequence":9}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(spot,**changes)
        with self.assertRaises(TypeError):
            NormalizedFixture()
        funding=normalize(context(MarketProduct.PERPETUAL))
        changed_funding=replace(funding.funding[0],rate=D("0.00000003"))
        for changes in ({"funding":(changed_funding,*funding.funding[1:])},
                        {"funding":(replace(funding.funding[0],funding_at=T-timedelta(hours=3)),
                                    *funding.funding[1:])},
                        {"funding":(replace(funding.funding[0],sequence=12),
                                    *funding.funding[1:])}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                replace(funding,**changes)

    def test_typed_bounds_and_instrument_identity(self):
        ctx=context()
        for change in ({"region":"north"},{"source_scope":None},{"instrument_id":"AUD-AUD"},
                       {"instrument_id":"TEST-USD"},{"source_scope":replace(ctx.source_scope,product=MarketProduct.OPTION)}):
            with self.assertRaises((TypeError,ValueError)):
                replace(ctx,**change)
        for options in ({"context":None},{"rights_request":None},{"expected_payload_digest":"bad"},
                        {"max_source_age":timedelta(0)},{"max_observation_delay":timedelta(days=2)},
                        {"first_sequence":-1},{"last_sequence":2**63},{"first_sequence":12},{"last_sequence":1010}):
            with self.assertRaises((TypeError,ValueError)):
                normalize(ctx,**options)
        for item in ({"pxPrecision":True},{"qtyPrecision":9},{"instType":"SWAP"},{"baseCcy":"OTHER"}):
            body=payload(ctx);body["instrument"].update(item)
            with self.assertRaises((TypeError,ValueError)):
                normalize(ctx,body)
        body=payload(ctx);body["data"][0]["ts"]="253402300800000"
        with self.assertRaises(ValueError):
            normalize(ctx,body)
        changed=payload(ctx);changed["data"][1]["ts"]=millis(T-timedelta(seconds=3))
        with self.assertRaises(ValueError):
            normalize(ctx,changed)
