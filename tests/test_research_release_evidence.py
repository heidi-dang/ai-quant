"""Unsigned exact-source evidence bundle, no real signing or release authority."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha1, sha256
from pathlib import Path
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_release_evidence import (
    ROADMAP_SHA256, GATE_IDS, SourceRevision, EvidenceKind, EvidenceStatus,
    EvidenceArtifact, EvidencePayload, GateStatus, GateRow, ReleaseBundle,
    ReleasePins, verify_release_bundle,
)

NOW=datetime(2026,12,28,tzinfo=timezone.utc)
SCOPE=Scope("fixture-release",Environment.PAPER)


def git_oid(kind,raw):
    return sha1(f"{kind} {len(raw)}\0".encode()+raw).hexdigest()


def material():
    blob=bytes.fromhex(git_oid("blob",b"synthetic source"))
    tree=b"100644 fixture.txt\0"+blob
    tree_oid=git_oid("tree",tree)
    commit=(f"tree {tree_oid}\nauthor Fixture <fixture@example.invalid> 0 +0000\n"
            "committer Fixture <fixture@example.invalid> 0 +0000\n\nSynthetic source\n").encode()
    source=SourceRevision(git_oid("commit",commit),tree_oid,sha256(commit).hexdigest(),sha256(tree).hexdigest())
    roadmap=(Path(__file__).resolve().parents[1]/"docs/MASTER_ROADMAP.md").read_bytes()
    bindings={EvidenceKind.TEST:("G11","G26"),EvidenceKind.COVERAGE:("G20",),
              EvidenceKind.FIXTURE:("G26",),EvidenceKind.SBOM:("G19",),
              EvidenceKind.MUTATION:("G20",)}
    payloads=tuple(EvidencePayload(kind.value,b"synthetic-"+kind.value.encode())
                   for kind in sorted(EvidenceKind,key=lambda item:item.value))
    artifacts=tuple(EvidenceArtifact(item.artifact_id,kind,source,SCOPE,EvidenceStatus.VERIFIED,
        NOW,sha256(item.content).hexdigest(),bindings[kind]) for kind,item in
        zip(sorted(EvidenceKind,key=lambda item:item.value),payloads,strict=True))
    rows=tuple(GateRow(gate,GateStatus.ACCEPTED_SCOPED if gate=="G11" else
             GateStatus.PARTIAL if any(gate in artifact.gates for artifact in artifacts) else
             GateStatus.CONDITIONAL if gate in ("G23","G24") else GateStatus.PENDING,
             tuple(sorted(a.sha256 for a in artifacts if gate in a.gates))) for gate in GATE_IDS)
    bundle=ReleaseBundle(1,source,ROADMAP_SHA256,SCOPE,NOW+timedelta(seconds=1),artifacts,rows)
    pins=ReleasePins(source,SCOPE,ROADMAP_SHA256,bundle.gate_matrix_sha256,
        tuple((a.artifact_id,a.sha256,a.payload_sha256) for a in artifacts),bundle.sha256)
    return bundle,pins,payloads,commit,tree,roadmap


def run(values=None,**changes):
    bundle,pins,payloads,commit,tree,roadmap=material() if values is None else values
    return verify_release_bundle(**(dict(bundle=bundle,pins=pins,payloads=payloads,
        commit_object=commit,tree_object=tree,roadmap=roadmap,now=NOW+timedelta(seconds=2))|changes))


def repin(bundle):
    return ReleasePins(bundle.source,bundle.scope,bundle.roadmap_sha256,bundle.gate_matrix_sha256,
        tuple((a.artifact_id,a.sha256,a.payload_sha256) for a in bundle.artifacts),bundle.sha256)


class ReleaseEvidenceTests(unittest.TestCase):
    def test_exact_source_tree_roadmap_and_all_48_gates(self):
        values=material()
        result=run(values)
        self.assertTrue(result.verified)
        self.assertEqual(len(result.gate_statuses),48)
        self.assertEqual(result.accepted_scoped_count,1)
        self.assertEqual(result.pending_count,42)
        self.assertFalse(result.signed)
        self.assertFalse(result.live_trading_enabled)
        self.assertFalse(result.release_qualified)
        self.assertEqual(result,run(values))
        self.assertNotIn("synthetic-fixture",repr(result))
        self.assertEqual(len(result.sha256),64)

    def test_exact_source_objects_and_independent_pins_deny_tamper(self):
        values=material()
        bundle,pins,payloads,commit,tree,roadmap=values
        for changes in ({"commit_object":commit+b"x"},{"tree_object":tree+b"x"},
                        {"roadmap":roadmap+b"x"},{"pins":replace(pins,bundle_sha256="0"*64)},
                        {"pins":replace(pins,gate_matrix_sha256="0"*64)},
                        {"pins":replace(pins,source=replace(pins.source,tree_oid="0"*40))}):
            with self.subTest(changes=tuple(changes)):
                self.assertFalse(run(values,**changes).verified)
        self.assertFalse(run(values,payloads=tuple(reversed(payloads))).verified)
        self.assertFalse(run(values,payloads=(replace(payloads[0],content=b"tamper"),*payloads[1:])).verified)
        self.assertFalse(run(values,payloads=payloads[:-1]).verified)

    def test_gate_roster_order_and_evidence_qualification(self):
        bundle,pins,*_=material()
        for rows in (bundle.gates[:-1],bundle.gates+(bundle.gates[-1],),tuple(reversed(bundle.gates))):
            with self.assertRaises(ValueError):
                replace(bundle,gates=rows)
        bad=replace(bundle.artifacts[0],status=EvidenceStatus.UNQUALIFIED)
        changed=replace(bundle,artifacts=(bad,*bundle.artifacts[1:]))
        self.assertFalse(run(bundle=changed,pins=repin(changed)).verified)
        with self.assertRaises(ValueError):
            replace(bundle,artifacts=tuple(reversed(bundle.artifacts)))
        # G48 cannot be declared accepted by an unsigned fixture bundle.
        row=replace(bundle.gates[-1],status=GateStatus.ACCEPTED_SCOPED,
                    evidence_sha256=(bundle.artifacts[0].sha256,))
        changed=replace(bundle,gates=(*bundle.gates[:-1],row))
        self.assertFalse(run(bundle=changed,pins=repin(changed)).verified)

    def test_wrong_source_and_gate_binding_denied_even_rehashed(self):
        bundle,pins,*_=material()
        changed=replace(bundle,artifacts=(replace(bundle.artifacts[0],
            source=replace(bundle.source,commit_oid="1"*40)),*bundle.artifacts[1:]))
        self.assertFalse(run(bundle=changed,pins=repin(changed)).verified)
        row=replace(bundle.gates[10],evidence_sha256=(bundle.artifacts[0].sha256,))
        changed=replace(bundle,gates=(*bundle.gates[:10],row,*bundle.gates[11:]))
        self.assertFalse(run(bundle=changed,pins=repin(changed)).verified)



    def test_rehashed_invalid_git_tree_and_commit_grammar_are_refused(self):
        bundle, pins, payloads, commit, tree, roadmap = material()
        def check_objects(new_tree, new_commit):
            source = SourceRevision(git_oid("commit", new_commit), git_oid("tree", new_tree),
                sha256(new_commit).hexdigest(), sha256(new_tree).hexdigest())
            artifacts = tuple(replace(item, source=source) for item in bundle.artifacts)
            rows = tuple(replace(row, evidence_sha256=tuple(sorted(
                item.sha256 for item in artifacts if row.gate_id in item.gates)))
                for row in bundle.gates)
            revised = replace(bundle, source=source, artifacts=artifacts, gates=rows)
            return run(bundle=revised, pins=repin(revised), commit_object=new_commit,
                       tree_object=new_tree)
        malformed = b"not-a-git-tree"
        changed = commit.replace(bundle.source.tree_oid.encode(), git_oid("tree", malformed).encode())
        self.assertFalse(check_objects(malformed, changed).verified)
        duplicate = commit.replace(b"\n\n", b"\ntree "+bundle.source.tree_oid.encode()+b"\n\n", 1)
        self.assertFalse(check_objects(tree, duplicate).verified)
        unsafe = b"100644 ../file\0" + tree[-20:]
        changed = commit.replace(bundle.source.tree_oid.encode(), git_oid("tree", unsafe).encode())
        self.assertFalse(check_objects(unsafe, changed).verified)
        reversed_tree = b"100644 z\0"+tree[-20:]+b"100644 a\0"+tree[-20:]
        changed=commit.replace(bundle.source.tree_oid.encode(),git_oid("tree",reversed_tree).encode())
        self.assertFalse(check_objects(reversed_tree,changed).verified)
        malformed_commit=b"author Fixture\n"+commit
        self.assertFalse(check_objects(tree,malformed_commit).verified)
        self.assertFalse(run(commit_object=None).verified)

    def test_future_evidence_and_duplicate_payload_aliases_denied_after_repins(self):
        bundle, pins, payloads, *_ = material()
        def rebuilt(artifacts):
            rows=tuple(replace(row,evidence_sha256=tuple(sorted(
                item.sha256 for item in artifacts if row.gate_id in item.gates)))
                for row in bundle.gates)
            return replace(bundle,artifacts=artifacts,gates=rows)
        self.assertFalse(run(now=NOW).verified)
        future=rebuilt((replace(bundle.artifacts[0],observed_at=NOW+timedelta(seconds=3)),
                       *bundle.artifacts[1:]))
        self.assertFalse(run(bundle=future,pins=repin(future)).verified)
        alias=rebuilt((bundle.artifacts[0],replace(bundle.artifacts[1],
            payload_sha256=bundle.artifacts[0].payload_sha256),*bundle.artifacts[2:]))
        payload_alias=(payloads[0],replace(payloads[1],content=payloads[0].content),*payloads[2:])
        self.assertFalse(run(bundle=alias,pins=repin(alias),payloads=payload_alias).verified)


    def test_result_uses_exact_types_and_never_exposes_unverified_gate_rows(self):
        result=run()
        for changes in ({"verified":1},{"reason":"rejected"},{"gate_statuses":result.gate_statuses[:-1]},
                        {"verified":False},{"bundle_sha256":"malformed"}):
            with self.subTest(changes=changes), self.assertRaises((TypeError,ValueError)):
                replace(result,**changes)
        rejected=run(now=NOW)
        self.assertFalse(rejected.verified)
        self.assertEqual(rejected.gate_statuses,())
        self.assertFalse(rejected.release_qualified)


    def test_exact_gate_status_semantics_and_required_evidence_kinds(self):
        bundle, pins, payloads, *_=material()
        for gate,status,reason in (
            ("G23",GateStatus.PARTIAL,"conditional-scope-unqualified"),
            ("G01",GateStatus.CONDITIONAL,"unexpected-conditional-gate"),
            ("G19",GateStatus.PENDING,"pending-gate-has-evidence"),
            ("G01",GateStatus.PARTIAL,"missing-gate-evidence"),
            ("G19",GateStatus.ACCEPTED_SCOPED,"unsigned-gate-unqualified"),
        ):
            rows=tuple(replace(row,status=status) if row.gate_id==gate else row
                       for row in bundle.gates)
            revised=replace(bundle,gates=rows)
            with self.subTest(gate=gate,status=status):
                result=run(bundle=revised,pins=repin(revised))
                self.assertFalse(result.verified)
                self.assertEqual(result.reason,reason)
        revised=replace(bundle,artifacts=bundle.artifacts[:-1])
        result=run(bundle=revised,pins=repin(revised),payloads=payloads[:-1])
        self.assertEqual(result.reason,"missing-evidence-kind")

if __name__=="__main__":
    unittest.main()
