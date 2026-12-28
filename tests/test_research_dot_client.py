"""Fixed synthetic in-process read client; no transport or external account."""
from dataclasses import replace
from datetime import timedelta
from uuid import UUID
import json
import unittest

from ai_quant.contracts import canonical_json
from ai_quant.domain import Scope, Environment
from ai_quant.research_mcp_fixture import ResearchMCPFixture, MAX_RESPONSE_BYTES
from ai_quant.research_dot_client import (
    DotReadClient, ReadOperation, ReadRequest, ReadStatus, validate_read_response,
)
from tests.unit.test_research_mcp_fixture import context, init, args, message, NOW, SCOPE, REQUEST


def uid(i):
    return str(UUID(int=i+1000))


def client(ctx=None, scope=SCOPE, **kwargs):
    ctx=context() if ctx is None else ctx
    return DotReadClient(ResearchMCPFixture(ctx), scope,
        expected_observed_at=ctx.assessed_at, max_age=timedelta(seconds=10),**kwargs)


def response(operation=ReadOperation.SYSTEM_HEALTH,target=None):
    session=ResearchMCPFixture(context())
    init(session)
    req=ReadRequest(operation,SCOPE,uid(1),target)
    raw=session.handle(canonical_json({"jsonrpc":"2.0","id":7,"method":"tools/call",
        "params":{"name":operation.value,"arguments":req.arguments()}}))
    return req,raw


def validate(req,raw,**changes):
    return validate_read_response(raw,request=req,correlation_id=7,expected_observed_at=NOW,
        checked_at=changes.pop("checked_at",NOW),max_age=timedelta(seconds=10),**changes)


def edit(raw,change):
    outer=json.loads(raw)
    body=json.loads(outer["result"]["content"][0]["text"])
    change(body)
    outer["result"]["content"][0]["text"]=canonical_json(body).decode()
    return canonical_json(outer)


class DotClientTests(unittest.TestCase):
    def test_three_actual_fixture_reads_no_authority(self):
        c=client()
        session=c.connect()
        self.assertIs(session.status,ReadStatus.CONNECTED)
        self.assertEqual(session.tools,tuple(sorted(op.value for op in ReadOperation)))
        self.assertEqual(session,c.connect())
        health=c.system_health(uid(1),now=NOW)
        job=c.job_status(uid(2),REQUEST.job_id,now=NOW)
        market=c.market_health(uid(3),"synthetic-book",now=NOW)
        for value in (health,job,market):
            self.assertIs(value.status,ReadStatus.OK)
            self.assertEqual(value.scope,SCOPE)
            self.assertFalse(value.authenticated)
            self.assertFalse(value.actionable)
            self.assertFalse(value.execution_authorized)
            self.assertEqual(len(value.sha256),64)
        self.assertEqual(job.payload["job_id"],REQUEST.job_id)
        self.assertEqual(market.payload["sequence"],101)
        self.assertFalse(health.payload["release_qualified"])
        changed=health.payload
        changed["release_qualified"]=True
        self.assertFalse(health.payload["release_qualified"])

    def test_denied_mismatch_and_outage_no_fallback(self):
        denied=client(context(rights=False))
        self.assertIs(denied.connect().status,ReadStatus.DENIED)
        self.assertIs(denied.system_health(uid(1),now=NOW).status,ReadStatus.DENIED)
        mismatch=client(scope=Scope("other",Environment.HISTORICAL))
        self.assertIs(mismatch.connect().status,ReadStatus.CONNECTED)
        self.assertIs(mismatch.system_health(uid(1),now=NOW).status,ReadStatus.DENIED)
        outage=DotReadClient(None,SCOPE,expected_observed_at=NOW,max_age=timedelta(seconds=1))
        self.assertIs(outage.connect().status,ReadStatus.OUTAGE)
        self.assertIs(outage.system_health(uid(1),now=NOW).status,ReadStatus.OUTAGE)
        self.assertIs(client().system_health(uid(1),now=NOW).status,ReadStatus.NOT_READY)

    def test_absent_and_stale_fixture_evidence(self):
        c=client(context(jobs=False,markets=False))
        c.connect()
        self.assertIs(c.job_status(uid(1),REQUEST.job_id,now=NOW).status,ReadStatus.UNAVAILABLE)
        self.assertIs(c.market_health(uid(2),"synthetic-book",now=NOW).status,ReadStatus.UNAVAILABLE)
        later=NOW+timedelta(seconds=61)
        c=client(context(now=later))
        c.connect()
        for result in (c.job_status(uid(1),REQUEST.job_id,now=later),
                       c.market_health(uid(2),"synthetic-book",now=later)):
            self.assertIs(result.status,ReadStatus.STALE)
            self.assertIsNone(result.payload)
        c=client()
        c.connect()
        self.assertIs(c.system_health(uid(1),now=NOW+timedelta(seconds=10)).status,ReadStatus.OK)
        self.assertIs(c.system_health(uid(2),now=NOW+timedelta(seconds=10,microseconds=1)).status,ReadStatus.STALE)

    def test_typed_scope_and_request_bounds(self):
        for changes in ({"scope":Scope("fixture",Environment.DEMO)},{"target":"unexpected"},
                        {"operation":"system_health"},{"request_id":"bad"}):
            req=ReadRequest(ReadOperation.SYSTEM_HEALTH,SCOPE,uid(1))
            with self.subTest(changes=changes),self.assertRaises((ValueError,TypeError)):
                replace(req,**changes)
        c=client()
        c.connect()
        self.assertIs(c.system_health(uid(1),now=NOW).status,ReadStatus.OK)
        self.assertIs(c.system_health(uid(1),now=NOW).status,ReadStatus.DUPLICATE)
        with self.assertRaises(ValueError):
            c.market_health(uid(2),"ordinary-venue",now=NOW)
        with self.assertRaises(ValueError):
            c.job_status(uid(3),"bad",now=NOW)

    def test_pure_response_validation_rejects_malformed_and_mismatch(self):
        req,raw=response()
        self.assertIs(validate(req,raw).status,ReadStatus.OK)
        for bad in (None,b"\xff",b" "* (MAX_RESPONSE_BYTES+1),b"[]",b'{"id":1,"id":2}',
                    b'{"jsonrpc":"2.0","id":7,"result":NaN}',b"["*30+b"]"*30):
            with self.subTest(bad=type(bad)):
                self.assertIn(validate(req,bad).status,(ReadStatus.MALFORMED,ReadStatus.OUTAGE))
        for changes in ({"id":8},{"id":True}):
            changed=canonical_json(json.loads(raw)|changes)
            self.assertIs(validate(req,changed).status,ReadStatus.MISMATCH)
        for change,status in (
            (lambda b:b.update(request_id=uid(9)),ReadStatus.MISMATCH),
            (lambda b:b.update(schema_version=True),ReadStatus.MALFORMED),
            (lambda b:b["result"].update(scope={"sleeve":"other","environment":"historical"}),ReadStatus.MISMATCH),
            (lambda b:b["result"].update(live_trading_enabled=True),ReadStatus.MALFORMED),
            (lambda b:b["data_quality"].update(age_ms=1),ReadStatus.MALFORMED),
            (lambda b:b.update(observed_at="2026-01-01T00:00:00.000000Z"),ReadStatus.MISMATCH),
        ):
            with self.subTest(status=status):
                self.assertIs(validate(req,edit(raw,change)).status,status)

    def test_job_and_market_exact_target_and_quality(self):
        for operation,target,field,wrong in (
            (ReadOperation.JOB_STATUS,REQUEST.job_id,"job_id",uid(77)),
            (ReadOperation.MARKET_HEALTH,"synthetic-book","venue","synthetic-other"),
        ):
            req,raw=response(operation,target)
            self.assertIs(validate(req,raw).status,ReadStatus.OK)
            self.assertIs(validate(req,edit(raw,lambda b:b["result"].update({field:wrong}))).status,ReadStatus.MISMATCH)
            self.assertIs(validate(req,edit(raw,lambda b:b["data_quality"].update(age_ms=999))).status,ReadStatus.MALFORMED)
            self.assertIs(validate(req,edit(raw,lambda b:b["data_quality"].update(provenance="bad"))).status,ReadStatus.MALFORMED)

    def test_session_response_exact_handshake_catalog_and_denials(self):
        from ai_quant.research_dot_client import SessionPhase, validate_session_response
        fixture=ResearchMCPFixture(context())
        hello=message(fixture,"initialize",{"protocolVersion":"2025-03-26","capabilities":{},
            "clientInfo":{"name":"dot-fixture","version":"1.0"}})
        phase=SessionPhase.INITIALIZE
        self.assertIs(validate_session_response(canonical_json(hello),phase=phase).status,ReadStatus.CONNECTED)
        bad=hello|{"result":hello["result"]|{"protocolVersion":"unsupported"}}
        self.assertIs(validate_session_response(canonical_json(bad),phase=phase).status,ReadStatus.MALFORMED)
        self.assertIs(validate_session_response(None,phase=phase).status,ReadStatus.OUTAGE)
        self.assertIs(validate_session_response(canonical_json(hello|{"id":2}),phase=phase).status,ReadStatus.MISMATCH)
        with self.assertRaises(TypeError):
            validate_session_response(canonical_json(hello),phase="initialize")
        message(fixture,"notifications/initialized",identifier=None)
        catalog=message(fixture,"tools/list",{},identifier=2)
        phase=SessionPhase.CATALOG
        self.assertIs(validate_session_response(canonical_json(catalog),phase=phase).status,ReadStatus.CONNECTED)
        tools=catalog["result"]["tools"]
        for changed in (tools[:1],[tools[0]]*3,[tools[0]|{"name":"unknown"},*tools[1:]],
                        [tools[0]|{"annotations":{"readOnlyHint":False}},*tools[1:]],
                        [tools[0]|{"inputSchema":{}},*tools[1:]]):
            self.assertIs(validate_session_response(canonical_json(catalog|{"result":{"tools":changed}}),
                                                  phase=phase).status,ReadStatus.MALFORMED)
        self.assertIs(validate_session_response(canonical_json(catalog|{"result":{"tools":[]}}),
                                              phase=phase).status,ReadStatus.DENIED)
        error=canonical_json({"jsonrpc":"2.0","id":2,"error":{"code":-32002,"message":"not ready"}})
        self.assertIs(validate_session_response(error,phase=phase).status,ReadStatus.PROTOCOL_ERROR)
        already=DotReadClient(fixture,SCOPE,expected_observed_at=NOW,max_age=timedelta(seconds=10))
        self.assertIs(already.connect().status,ReadStatus.PROTOCOL_ERROR)
        self.assertEqual(len(client().connect().sha256),64)

    def test_protocol_envelope_and_report_malformed_variants(self):
        req,raw=response()
        err={"jsonrpc":"2.0","id":7,"error":{"code":-32602,"message":"invalid params"}}
        self.assertIs(validate(req,canonical_json(err)).status,ReadStatus.PROTOCOL_ERROR)
        self.assertIs(validate(req,canonical_json(err|{"error":{"code":5,"message":"bad"}})).status,ReadStatus.MALFORMED)
        outer=json.loads(raw)
        for result in ({"content":[],"isError":False},{"content":[{"type":"image","text":"x"}],"isError":False},
                       outer["result"]|{"isError":True},{}):
            self.assertIs(validate(req,canonical_json(outer|{"result":result})).status,ReadStatus.MALFORMED)
        for change in (lambda b:b.update(observed_at=3),lambda b:b.update(observed_at="invalid"),
                       lambda b:b.update(observed_at=NOW.isoformat()),lambda b:b.update(warnings=[]),
                       lambda b:b.update(status="new"),lambda b:b.update(status="outage"),
                       lambda b:b["data_quality"].update(fresh=False),
                       lambda b:b["data_quality"].update(age_ms=-1),
                       lambda b:b.update(error_code="unexpected"),
                       lambda b:b.update(result=None)):
            self.assertIs(validate(req,edit(raw,change)).status,ReadStatus.MALFORMED)
        with self.assertRaises(ValueError):
            validate_read_response(raw,request=req,correlation_id=True,expected_observed_at=NOW,
                checked_at=NOW,max_age=timedelta(seconds=10))
        with self.assertRaises(ValueError):
            DotReadClient(None,SCOPE,expected_observed_at=NOW,max_age=timedelta(days=1))
        with self.assertRaises(TypeError):
            DotReadClient(object(),SCOPE,expected_observed_at=NOW,max_age=timedelta(seconds=1))
        with self.assertRaises(ValueError):
            ReadRequest(ReadOperation.SYSTEM_HEALTH,SCOPE,str(UUID(int=0)))

    def test_read_bound_clock_regression_and_known_fixture_outage(self):
        from ai_quant.research_mcp_fixture import MAX_MESSAGES
        c=client()
        c.connect()
        self.assertIs(c.system_health(uid(1),now=NOW+timedelta(seconds=1)).status,ReadStatus.OK)
        self.assertIs(c.system_health(uid(2),now=NOW).status,ReadStatus.MISMATCH)
        for i in range(3,MAX_MESSAGES+1):
            status=c.system_health(uid(i),now=NOW+timedelta(seconds=1)).status
            self.assertIs(status,ReadStatus.OK if i<=MAX_MESSAGES-2 else ReadStatus.BOUNDED)
        fixture=ResearchMCPFixture(context())
        for _ in range(MAX_MESSAGES-1):
            fixture.handle(b"{}")
        c=DotReadClient(fixture,SCOPE,expected_observed_at=NOW,max_age=timedelta(seconds=1))
        self.assertIs(c.connect().status,ReadStatus.MALFORMED)

    def test_real_completed_job_and_waiting_market_metadata(self):
        from ai_quant.research_jobs import JobEventKind,replay_job
        from tests.unit.test_research_jobs import event
        from tests.test_paper_orderbook import engine, at
        done=replay_job(REQUEST,(event(1,JobEventKind.CLAIM,1),
            event(2,JobEventKind.COMPLETE,2,artifact="c"*64)),now=NOW)
        waiting=engine().view(as_of=at(2))
        ctx=replace(context(),jobs=(done,),markets=(waiting,))
        c=client(ctx)
        c.connect()
        self.assertEqual(c.job_status(uid(1),REQUEST.job_id,now=NOW).payload["artifact_digest"],"c"*64)
        result=c.market_health(uid(2),"synthetic-book",now=NOW)
        self.assertIs(result.status,ReadStatus.UNAVAILABLE)
        self.assertEqual(result.error_code,"fixture_market_not_ready")
        self.assertIsNone(result.payload)

    def test_non_success_receipt_validation_never_exposes_payload(self):
        def fixture_reply(operation,target,ctx,scope=SCOPE):
            fixture=ResearchMCPFixture(ctx)
            init(fixture)
            req=ReadRequest(operation,scope,uid(1),target)
            raw=fixture.handle(canonical_json({"jsonrpc":"2.0","id":7,"method":"tools/call",
                "params":{"name":operation.value,"arguments":req.arguments()}}))
            return req,raw
        req,raw=fixture_reply(ReadOperation.SYSTEM_HEALTH,None,context(rights=False))
        self.assertIs(validate(req,edit(raw,lambda b:b.update(result={"unsafe":True}))).status,ReadStatus.MALFORMED)
        req,raw=fixture_reply(ReadOperation.JOB_STATUS,REQUEST.job_id,context(jobs=False))
        self.assertIs(validate(req,edit(raw,lambda b:b.update(error_code="bad"))).status,ReadStatus.MALFORMED)
        from tests.test_paper_orderbook import engine, at
        req,raw=fixture_reply(ReadOperation.MARKET_HEALTH,"synthetic-book",
                              replace(context(),markets=(engine().view(as_of=at(2)),)))
        self.assertIs(validate(req,edit(raw,lambda b:b["result"].update(venue="synthetic-other"))).status,ReadStatus.MISMATCH)
        self.assertIs(validate(req,edit(raw,lambda b:b["result"].update(feed_qualified=True))).status,ReadStatus.MALFORMED)
        later=NOW+timedelta(seconds=61)
        req,raw=fixture_reply(ReadOperation.JOB_STATUS,REQUEST.job_id,context(now=later))
        self.assertIs(validate_read_response(edit(raw,lambda b:b.update(error_code="wrong")),
            request=req,correlation_id=7,expected_observed_at=later,checked_at=later,
            max_age=timedelta(seconds=10)).status,ReadStatus.MALFORMED)
        for op,target,change in (
            (ReadOperation.JOB_STATUS,REQUEST.job_id,lambda b:b["result"].update(synthetic=False)),
            (ReadOperation.JOB_STATUS,REQUEST.job_id,lambda b:b["result"].update(artifact_digest="c"*64)),
            (ReadOperation.MARKET_HEALTH,"synthetic-book",lambda b:b["result"].update(feed_qualified=True)),
            (ReadOperation.MARKET_HEALTH,"synthetic-book",lambda b:b["result"].update(source_observed_at="2025-01-01T00:00:00.000000Z")),
        ):
            req,raw=response(op,target)
            self.assertIs(validate(req,edit(raw,change)).status,ReadStatus.MALFORMED)

    def test_exact_aud_asset_and_bounded_job_fence_contract(self):
        req,raw=response(ReadOperation.MARKET_HEALTH,"synthetic-book")
        for symbol in ("TEST/USD","AUD/AUD","TEST_/AUD","test/AUD","A"*33+"/AUD"):
            with self.subTest(symbol=symbol):
                self.assertIs(validate(req,edit(raw,lambda b:b["result"].update(symbol=symbol))).status,
                              ReadStatus.MALFORMED)
        req,raw=response(ReadOperation.JOB_STATUS,REQUEST.job_id)
        for epoch in (11,0,True):
            with self.subTest(epoch=epoch):
                self.assertIs(validate(req,edit(raw,lambda b:b["result"].update(fence_epoch=epoch))).status,
                              ReadStatus.MALFORMED)

    def test_detached_ok_receipt_requires_correlation_and_bounded_typed_payload(self):
        req,raw=response()
        original=validate(req,raw)
        for changes in ({"correlation_id":None},{"correlation_id":0},{"response_sha256":None},
                        {"payload_bytes":b" "* (MAX_RESPONSE_BYTES+1)},
                        {"payload_bytes":canonical_json({"unexpected":True})},
                        {"checked_at":NOW+timedelta(seconds=11)}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(original,**changes)

    def test_detached_receipt_recomputation_requires_independent_context_and_bytes(self):
        from ai_quant.research_dot_client import verify_read_receipt
        req,raw=response()
        original=validate(req,raw)
        args=dict(request=req,correlation_id=7,expected_observed_at=NOW,checked_at=NOW,
            max_age=timedelta(seconds=10),expected_receipt_sha256=original.sha256)
        self.assertTrue(verify_read_receipt(original,raw,**args))
        self.assertFalse(verify_read_receipt(original,raw,**(args|{"expected_receipt_sha256":"f"*64})))
        altered=replace(original,response_sha256="f"*64)
        self.assertFalse(verify_read_receipt(altered,raw,**(args|{"expected_receipt_sha256":altered.sha256})))
        self.assertFalse(verify_read_receipt(original,raw,**(args|{"checked_at":NOW+timedelta(seconds=1)})))
        denied=edit(raw,lambda b:b["result"].update(scope={"sleeve":"other","environment":"historical"}))
        self.assertFalse(verify_read_receipt(original,denied,**args))

    def test_receipt_constructor_checks_typed_metadata_and_non_success_payload(self):
        from ai_quant.research_dot_client import verify_read_receipt
        req,raw=response()
        result=validate(req,raw)
        for changes in (
            {"status":ReadStatus.CONNECTED},{"age_ms":-1},{"error_code":"!"},
            {"observed_at":None},{"observed_at":None,"age_ms":None},
            {"status":ReadStatus.DENIED},
            {"status":ReadStatus.OUTAGE,"observed_at":None,"age_ms":None,
             "payload_bytes":None,"correlation_id":None},
        ):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                replace(result,**changes)
        self.assertFalse(verify_read_receipt(None,raw,request=req,correlation_id=7,
            expected_observed_at=NOW,checked_at=NOW,max_age=timedelta(seconds=10),
            expected_receipt_sha256=result.sha256))

    def test_genuine_job_fence_boundary_and_requeued_fence(self):
        from ai_quant.research_jobs import JobEventKind, FailureCode, replay_job
        from tests.unit.test_research_jobs import T,event
        request=replace(REQUEST,max_attempts=10)
        events=[]
        for fence in range(1,11):
            events.append(replace(event(len(events)+1,JobEventKind.CLAIM,2*fence-1,fence=fence),
                                  request_digest=request.request_digest))
            if fence<10:
                events.append(replace(event(len(events)+1,JobEventKind.FAIL,2*fence,fence=fence,
                    failure=FailureCode.WORKER_ERROR),request_digest=request.request_digest))
        for count,checked,expected_status,expected_epoch in (
                (0,T,"queued",0),(2,T+timedelta(seconds=2),"queued",1),
                (19,T+timedelta(seconds=19),"running",10)):
            actual=replay_job(request,tuple(events[:count]),now=checked)
            ctx=replace(context(now=max(checked,NOW)),jobs=(actual,),markets=())
            c=client(ctx)
            c.connect()
            report=c.job_status(uid(count+1),request.job_id,now=ctx.assessed_at)
            self.assertIs(report.status,ReadStatus.OK)
            self.assertEqual(report.payload["status"],expected_status)
            self.assertEqual(report.payload["fence_epoch"],expected_epoch)
