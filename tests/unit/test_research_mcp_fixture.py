"""Bounded in-process synthetic MCP protocol and policy oracles."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import unittest
from uuid import UUID

from ai_quant.domain import Environment, Scope
from ai_quant.paper_orderbook import BookLevel, BookStatus
from ai_quant.research_jobs import JobEventKind, replay_job
from ai_quant.research_mcp_fixture import (
    FixtureContext, MAX_MESSAGE_BYTES, MAX_MESSAGES, PROTOCOL_VERSION, ResearchMCPFixture,
)
from ai_quant.tool_policy import ResearchRole
from tests.test_paper_orderbook import engine, ready, at
from tests.unit.test_research_jobs import REQUEST,T,event

SCOPE=REQUEST.scope
OWNER=REQUEST.owner_id
NOW=T+timedelta(seconds=2)


def context(*,rights=True,role=ResearchRole.READER,jobs=True,markets=True,now=NOW):
    job=replay_job(REQUEST,(event(1,JobEventKind.CLAIM,1),),now=NOW)
    _,view=ready()
    return FixtureContext(SCOPE,role,OWNER,now,rights,(job,) if jobs else (),
                          (view,) if markets else ())


def message(session,method,params=None,identifier=1):
    data={"jsonrpc":"2.0","method":method}
    if identifier is not None:
        data["id"]=identifier
    if params is not None:
        data["params"]=params
    response=session.handle(json.dumps(data).encode())
    return None if response is None else json.loads(response)


def init(session):
    response=message(session,"initialize",{"protocolVersion":PROTOCOL_VERSION,
                    "capabilities":{},"clientInfo":{"name":"fixture-client","version":"1.0"}})
    assert "result" in response
    assert message(session,"notifications/initialized",identifier=None) is None
    return response


def args(**extra):
    return {"schema_version":1,"request_id":str(UUID(int=600)),
            "scope":{"sleeve":SCOPE.sleeve,"environment":SCOPE.environment.value},**extra}


def call(session,name,arguments):
    result=message(session,"tools/call",{"name":name,"arguments":arguments},identifier="call-1")
    if "error" in result:
        return result
    return json.loads(result["result"]["content"][0]["text"])


class ResearchMCPFixtureTests(unittest.TestCase):
    def test_initialize_and_catalog_only_three_read_tools(self):
        session=ResearchMCPFixture(context())
        self.assertEqual(message(session,"tools/list")["error"]["code"],-32002)
        result=init(session)["result"]
        self.assertEqual(result["protocolVersion"],PROTOCOL_VERSION)
        self.assertEqual(result["capabilities"],{"tools":{"listChanged":False}})
        tools=message(session,"tools/list",{})["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools},
                         {"system_health","job_status","market_health"})
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertEqual(message(session,"initialize",{})["error"]["code"],-32002)

    def test_health_job_and_market_typed_synthetic_results(self):
        session=ResearchMCPFixture(context())
        init(session)
        health=call(session,"system_health",args())
        self.assertEqual(health["status"],"OK")
        self.assertFalse(health["result"]["live_trading_enabled"])
        self.assertFalse(health["result"]["release_qualified"])
        self.assertFalse(health["result"]["authenticated"])
        self.assertFalse(health["result"]["network_listener"])
        job=call(session,"job_status",args(job_id=REQUEST.job_id))
        self.assertEqual(job["status"],"OK")
        self.assertEqual(job["result"]["status"],"running")
        self.assertEqual(job["result"]["job_id"],REQUEST.job_id)
        self.assertNotIn("owner_id",job["result"])
        self.assertNotIn("journal",job["result"])
        market=call(session,"market_health",args(venue="synthetic-book"))
        self.assertEqual(market["status"],"OK")
        self.assertEqual(market["result"]["sequence"],101)
        self.assertTrue(market["data_quality"]["fresh"])
        self.assertNotIn("bids",market["result"])
        self.assertFalse(market["result"]["feed_qualified"])

    def test_rights_scope_role_and_unknown_tools_do_not_expose_data(self):
        session=ResearchMCPFixture(context(rights=False))
        init(session)
        self.assertEqual(message(session,"tools/list")["result"]["tools"],[])
        self.assertEqual(call(session,"system_health",args())["status"],"DENIED")
        session=ResearchMCPFixture(context())
        init(session)
        for scope in ({"sleeve":"other","environment":"historical"},
                      {"sleeve":SCOPE.sleeve,"environment":"supervised_live"},
                      {"sleeve":SCOPE.sleeve,"environment":"paper"}):
            self.assertEqual(call(session,"system_health",args(scope=scope))["status"],"DENIED")
        self.assertEqual(call(session,"unknown_tool",args())["status"],"DENIED")
        self.assertEqual(call(session,"backtest_request",args())["status"],"DENIED")
        self.assertEqual(call(session,"market_snapshot",args())["status"],"UNAVAILABLE")
        researcher=ResearchMCPFixture(context(role=ResearchRole.RESEARCHER))
        init(researcher)
        self.assertEqual(call(researcher,"backtest_request",args())["status"],"UNAVAILABLE")

    def test_unknown_jobs_and_market_venues_and_stale_evidence(self):
        session=ResearchMCPFixture(context(jobs=False,markets=False))
        init(session)
        self.assertEqual(call(session,"job_status",args(job_id=REQUEST.job_id))["status"],"UNAVAILABLE")
        self.assertEqual(call(session,"market_health",args(venue="synthetic-book"))["status"],"UNAVAILABLE")
        stale=ResearchMCPFixture(context(now=NOW+timedelta(seconds=61)))
        init(stale)
        job=call(stale,"job_status",args(job_id=REQUEST.job_id))
        self.assertEqual(job["status"],"STALE")
        self.assertFalse(job["data_quality"]["fresh"])
        market=call(stale,"market_health",args(venue="synthetic-book"))
        self.assertEqual(market["status"],"STALE")
        self.assertFalse(market["data_quality"]["fresh"])

    def test_job_snapshot_scope_owner_and_forged_state_rejected(self):
        base=context()
        job=base.jobs[0]
        for invalid in (replace(job,status=job.status.__class__.SUCCEEDED),
                        replay_job(replace(REQUEST,owner_id="other"),(),now=NOW),
                        replay_job(replace(REQUEST,scope=Scope("other",Environment.HISTORICAL)),
                                   (),now=NOW)):
            with self.assertRaises(ValueError):
                replace(base,jobs=(invalid,))
        with self.assertRaises(ValueError):
            replace(base,jobs=(job,job))
        with self.assertRaises(ValueError):
            replace(base,jobs=[job])
        with self.assertRaises(ValueError):
            replace(base,jobs=(job.request,))
        with self.assertRaises(ValueError):
            replace(base,role="reader")
        with self.assertRaises(ValueError):
            replace(base,scope=Scope(SCOPE.sleeve,Environment.DEMO))

    def test_jsonrpc_malformed_duplicate_nonfinite_and_bounds(self):
        session=ResearchMCPFixture(context())
        for raw in (b'{"jsonrpc":"2.0","id":1,"id":2,"method":"tools/list"}',
                    b'{"jsonrpc":"2.0","id":NaN,"method":"tools/list"}',
                    b'{"jsonrpc":"2.0","id":1.5,"method":"tools/list"}',
                    b"\xff",b" "* (MAX_MESSAGE_BYTES+1),b"["*20+b"]"*20):
            self.assertEqual(json.loads(session.handle(raw))["error"]["code"],-32700)
        for raw in (b"[]",b"null",b'{"jsonrpc":"1.0","id":1,"method":"tools/list"}',
                    b'{"jsonrpc":"2.0","id":true,"method":"tools/list"}',
                    b'{"jsonrpc":"2.0","id":1,"method":"tools/list","unexpected":true}',
                    b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":[]}'):
            self.assertEqual(json.loads(session.handle(raw))["error"]["code"],-32600)

    def test_handshake_version_and_notifications_do_not_bypass_state(self):
        session=ResearchMCPFixture(context())
        self.assertIsNone(message(session,"notifications/initialized",identifier=None))
        self.assertEqual(message(session,"tools/list")["error"]["code"],-32002)
        for params in ({"protocolVersion":"unknown","capabilities":{},
                        "clientInfo":{"name":"fixture","version":"1"}},
                       {"protocolVersion":PROTOCOL_VERSION,"capabilities":{"roots":{}},
                        "clientInfo":{"name":"fixture","version":"1"}}):
            self.assertEqual(message(session,"initialize",params)["error"]["code"],-32602)
        self.assertEqual(message(session,"initialize",{"protocolVersion":PROTOCOL_VERSION,
                    "capabilities":{},"clientInfo":{"name":"fixture","version":"1"}})["result"]["protocolVersion"],
                         PROTOCOL_VERSION)
        self.assertEqual(message(session,"tools/list")["error"]["code"],-32002)
        self.assertIsNone(message(session,"notifications/initialized",identifier=None))
        self.assertIsNone(message(session,"tools/call",{"name":"system_health","arguments":args()},
                                  identifier=None))
        self.assertEqual(message(session,"unknown/method")["error"]["code"],-32601)

    def test_typed_tool_schema_malformed_arguments_and_no_role_override(self):
        session=ResearchMCPFixture(context())
        init(session)
        for name,arguments in (
            ("system_health",args(schema_version=True)),
            ("system_health",args(request_id="invalid")),
            ("system_health",args(request_id=str(UUID(int=0)))),
            ("tool;command",args()),
            ("system_health",args(role="researcher")),
            ("system_health",args(scope={"sleeve":SCOPE.sleeve})),
            ("job_status",args()),
            ("job_status",args(job_id="invalid")),
            ("market_health",args(venue="external")),
            ("system_health",args(unexpected=True)),
        ):
            with self.subTest(name=name,arguments=arguments):
                self.assertEqual(call(session,name,arguments)["error"]["code"],-32602)

    def test_invalid_or_waiting_market_view_and_future_context_refused(self):
        base=context()
        view=base.markets[0]
        for invalid in (
            replace(view,bids=()), replace(view,asks=list(view.asks)),
            replace(view,asks=view.bids), replace(view,source_at=None),
            replace(view,sequence=None), replace(view,provenance_sha256="bad"),
            replace(view,observed_at=view.source_at-timedelta(seconds=1)),
            replace(view,bids=(object(),)),
            replace(view,asks=(BookLevel(Decimal("9"),Decimal("1")),)),
            replace(view,status=BookStatus.SYNCING),
            replace(view,assessed_at=NOW+timedelta(seconds=1)),
        ):
            with self.subTest(invalid=invalid),self.assertRaises((TypeError,ValueError)):
                replace(base,markets=(invalid,))
        waiting=engine().view(as_of=at(2))
        session=ResearchMCPFixture(replace(base,markets=(waiting,)))
        init(session)
        report=call(session,"market_health",args(venue="synthetic-book"))
        self.assertEqual(report["status"],"UNAVAILABLE")
        self.assertFalse(report["data_quality"]["complete"])
        self.assertIsNone(report["data_quality"]["age_ms"])
        self.assertNotIn("bids",report["result"])

    def test_job_and_market_clock_only_state_never_claim_live_health(self):
        later=NOW+timedelta(seconds=10)
        session=ResearchMCPFixture(context(now=later))
        init(session)
        job=call(session,"job_status",args(job_id=REQUEST.job_id))
        self.assertEqual(job["result"]["status"],"lease_expired")
        market=call(session,"market_health",args(venue="synthetic-book"))
        self.assertEqual(market["status"],"STALE")
        self.assertIsNone(market["result"])

    def test_escaped_duplicate_keys_surrogates_and_integer_overflow(self):
        session=ResearchMCPFixture(context())
        for raw in (
            br'{"jsonrpc":"2.0","id":1,"\u0069d":2,"method":"tools/list"}',
            br'{"jsonrpc":"2.0","id":1,"method":"\ud800"}',
            b'{"jsonrpc":"2.0","id":9223372036854775808,"method":"tools/list"}',
            b'{"jsonrpc":"2.0","id":999999999999999999999,"method":"tools/list"}',
            b"}",b'{"method":',
        ):
            with self.subTest(raw=raw):
                self.assertEqual(json.loads(session.handle(raw))["error"]["code"],-32700)
        with self.assertRaises(TypeError):
            ResearchMCPFixture(object())

    def test_session_message_bound(self):
        session=ResearchMCPFixture(context())
        init(session)
        for _ in range(MAX_MESSAGES-2):
            response=message(session,"tools/list")
            self.assertIn("result",response)
        self.assertEqual(message(session,"tools/list")["error"]["code"],-32000)


if __name__ == "__main__":
    unittest.main()
