"""Actual private loopback synthetic transport, no external endpoints."""
from datetime import timedelta
from http.client import HTTPConnection
from socket import AF_INET, SOCK_STREAM, socket
from time import monotonic, sleep
import unittest
from uuid import UUID

from ai_quant.contracts import canonical_json
from ai_quant.domain import Environment, Scope
from ai_quant.research_dot_client import (
    ReadOperation,ReadRequest,ReadStatus,SessionPhase,validate_read_response,
    validate_session_response,
)
from ai_quant.research_mcp_fixture import MAX_MESSAGE_BYTES,PROTOCOL_VERSION
from ai_quant.research_local_mcp_transport import (
    LOOPBACK_HOST,FIXTURE_PATH,LocalMCPTransport,
)
from tests.unit.test_research_mcp_fixture import context,NOW,SCOPE,REQUEST


def rpc(method,identifier=None,params=None):
    body={"jsonrpc":"2.0","method":method}
    if identifier is not None:
        body["id"]=identifier
    if params is not None:
        body["params"]=params
    return canonical_json(body)


def post(transport,raw,*,headers=None,path=FIXTURE_PATH,method="POST"):
    conn=HTTPConnection(LOOPBACK_HOST,transport.port,timeout=2)
    try:
        conn.request(method,path,body=raw,headers={"Content-Type":"application/json"}|(headers or {}))
        response=conn.getresponse()
        return response.status,response.read(),response.getheader("Content-Type")
    finally:
        conn.close()


def handshake(transport):
    init=rpc("initialize",1,{"protocolVersion":PROTOCOL_VERSION,"capabilities":{},
                          "clientInfo":{"name":"loopback-fixture","version":"1.0"}})
    first=post(transport,init)
    assert first[0]==200
    ack=post(transport,rpc("notifications/initialized"))
    assert ack[0]==204 and ack[1]==b""
    listing=post(transport,rpc("tools/list",2,{}))
    return first,listing


def read(transport,op,target=None,*,ident=3,scope=SCOPE,observed=NOW,checked=NOW):
    request=ReadRequest(op,scope,str(UUID(int=1000+ident)),target)
    status,raw,_=post(transport,rpc("tools/call",ident,{"name":op.value,"arguments":request.arguments()}))
    assert status==200
    return validate_read_response(raw,request=request,correlation_id=ident,expected_observed_at=observed,
                                  checked_at=checked,max_age=timedelta(seconds=10))


class LocalMCPTransportTests(unittest.TestCase):
    def test_actual_loopback_handshake_catalog_and_three_fixed_reads(self):
        with LocalMCPTransport(context()) as transport:
            self.assertEqual(transport.host,"127.0.0.1")
            self.assertGreater(transport.port,0)
            self.assertTrue(transport.is_running)
            first,listing=handshake(transport)
            self.assertEqual(first[2],"application/json")
            self.assertIs(validate_session_response(first[1],phase=SessionPhase.INITIALIZE).status,ReadStatus.CONNECTED)
            catalog=validate_session_response(listing[1],phase=SessionPhase.CATALOG)
            self.assertEqual(catalog.tools,tuple(sorted(op.value for op in ReadOperation)))
            for op,target,id_ in ((ReadOperation.SYSTEM_HEALTH,None,3),
                                  (ReadOperation.JOB_STATUS,REQUEST.job_id,4),
                                  (ReadOperation.MARKET_HEALTH,"synthetic-book",5)):
                result=read(transport,op,target,ident=id_)
                self.assertIs(result.status,ReadStatus.OK)
                self.assertFalse(result.authenticated)
                self.assertFalse(result.execution_authorized)
        self.assertFalse(transport.is_running)
        with socket(AF_INET,SOCK_STREAM) as probe:
            probe.settimeout(1)
            self.assertNotEqual(probe.connect_ex((LOOPBACK_HOST,transport.port)),0)

    def test_exact_method_path_host_content_type_and_body_bounds(self):
        with LocalMCPTransport(context()) as transport:
            raw=rpc("tools/list",2)
            cases=(
                ({"method":"GET"},405),({"path":"/other"},404),
                ({"headers":{"Host":"localhost"}},400),
                ({"headers":{"Content-Type":"text/plain"}},415),
                ({"headers":{"Content-Length":str(MAX_MESSAGE_BYTES+1)}},413),
                ({"headers":{"Content-Length":"0"}},400),
                ({"headers":{"Transfer-Encoding":"chunked"}},400),
                ({"headers":{"Origin":"http://127.0.0.1"}},400),
            )
            for changes,expected in cases:
                with self.subTest(changes=changes):
                    status,_,_=post(transport,raw,**changes)
                    self.assertEqual(status,expected)
            first,listing=handshake(transport)
            self.assertEqual(listing[0],200)

    def test_malformed_json_and_unsupported_methods_never_reach_fixture(self):
        with LocalMCPTransport(context()) as transport:
            for raw,expected in (
                (b"not-json",400),(b'{"id":1,"id":2}',400),
                (rpc("unknown",1),403),(rpc("tools/call",1,{"name":"portfolio_snapshot","arguments":{}}),403),
                (rpc("tools/list"),400),(rpc("notifications/initialized",1),400),
            ):
                with self.subTest(raw=raw):
                    self.assertEqual(post(transport,raw)[0],expected)
            handshake(transport)
            result=read(transport,ReadOperation.SYSTEM_HEALTH)
            self.assertIs(result.status,ReadStatus.OK)

    def test_scope_denial_and_absent_fixture_evidence_via_real_socket(self):
        with LocalMCPTransport(context(jobs=False,markets=False)) as transport:
            handshake(transport)
            denied=read(transport,ReadOperation.SYSTEM_HEALTH,scope=Scope("other",Environment.HISTORICAL))
            self.assertIs(denied.status,ReadStatus.DENIED)
            missing=read(transport,ReadOperation.JOB_STATUS,REQUEST.job_id,ident=4)
            self.assertIs(missing.status,ReadStatus.UNAVAILABLE)
            wrong=post(transport,rpc("tools/list",6,{}))[1]
            self.assertIs(validate_session_response(wrong,phase=SessionPhase.CATALOG).status,ReadStatus.MISMATCH)
        with LocalMCPTransport(context(rights=False)) as transport:
            _,listing=handshake(transport)
            self.assertIs(validate_session_response(listing[1],phase=SessionPhase.CATALOG).status,ReadStatus.DENIED)

    def test_split_body_with_extra_bytes_does_not_dispatch(self):
        with LocalMCPTransport(context()) as transport:
            raw=rpc("initialize",1,{"protocolVersion":PROTOCOL_VERSION,"capabilities":{},
                "clientInfo":{"name":"loopback-fixture","version":"1.0"}})
            with socket(AF_INET,SOCK_STREAM) as peer:
                peer.settimeout(2)
                peer.connect((LOOPBACK_HOST,transport.port))
                peer.sendall((f"POST {FIXTURE_PATH} HTTP/1.1\r\nHost: {LOOPBACK_HOST}:{transport.port}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(raw)}\r\n\r\n").encode())
                sleep(0.03)
                peer.sendall(raw+b"x")
                self.assertIn(b"400",peer.recv(4096).split(b"\r\n")[0])
            _,listing=handshake(transport)
            self.assertEqual(listing[0],200)

    def test_incomplete_body_deadline_and_deterministic_context_stop(self):
        with LocalMCPTransport(context(),request_timeout=timedelta(milliseconds=150)) as transport:
            with socket(AF_INET,SOCK_STREAM) as peer:
                peer.settimeout(2)
                peer.connect((LOOPBACK_HOST,transport.port))
                peer.sendall((f"POST {FIXTURE_PATH} HTTP/1.1\r\nHost: {LOOPBACK_HOST}:{transport.port}\r\n"
                              "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{").encode())
                started=monotonic()
                self.assertIn(b"408",peer.recv(4096).split(b"\r\n")[0])
                self.assertLess(monotonic()-started,2)
            handshake(transport)
        transport=LocalMCPTransport(context())
        with transport, socket(AF_INET,SOCK_STREAM) as peer:
            peer.connect((LOOPBACK_HOST,transport.port))
            peer.sendall(b"POST ")
            started=monotonic()
            transport.close()
            self.assertLess(monotonic()-started,1)
            self.assertFalse(transport.is_running)
        with self.assertRaises(RuntimeError):
            with transport:
                pass
