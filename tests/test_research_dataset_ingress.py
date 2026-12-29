"""Actual private synthetic dataset ingestion; no external data."""
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from ai_quant.dataset_manifest import ResearchRights, RightsStatus
from ai_quant.market_data import ReplayPolicy, SyntheticStream
from ai_quant.research_dataset_ingress import prepare_ingress, publish_ingress, reload_ingress
from ai_quant.research_dataset_store import ResearchDatasetStore
from ai_quant.source_policy import (DataPurpose, MarketProduct, RightsRecord, RightsRequest,
                                    SourceOrigin, SourceScope, VerificationStatus)
from tests.unit.test_market_data import T0

STREAM = SyntheticStream('fixture-ingress', 'synthetic-ingress', 'TEST/AUD')
CUTOFF = T0 + timedelta(seconds=3)
EXPIRY = T0 + timedelta(days=1)
POLICY = ReplayPolicy(timedelta(seconds=2), timedelta(seconds=5))
RIGHTS = ResearchRights(RightsStatus.SYNTHETIC_RESEARCH, 'local-fixture', T0, EXPIRY)
SCOPE = SourceScope(STREAM.dataset_id, 'fixture-' + STREAM.venue, 'AU', MarketProduct.SPOT,
                    SourceOrigin.SYNTHETIC)
REQUESTS = tuple(RightsRequest(SCOPE, purpose, 'fixture-v1', 'local-fixture', 'a'*64)
                 for purpose in (DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH))
RECORDS = tuple(RightsRecord(1, r.scope, r.purpose, VerificationStatus.VERIFIED,
                            r.terms_revision, r.evidence_id, r.evidence_sha256, T0, EXPIRY)
                for r in REQUESTS)


def row(sequence=100, second=0):
    return {'sequence': sequence, 'source_at': f'2026-01-01T00:00:{second:02}Z',
            'observed_at': f'2026-01-01T00:00:{second+1:02}Z', 'price':'12.25', 'quantity':'0.125'}


def payload(rows):
    return json.dumps(rows, sort_keys=True, separators=(',', ':')).encode('ascii')


PAYLOADS = (('a.json', payload([row()])), ('b.json', payload([row(101, 1)])))


def prepare(**changes):
    return prepare_ingress(**{**dict(stream=STREAM, payloads=PAYLOADS, first_sequence=100,
        last_sequence=101, cutoff=CUTOFF, policy=POLICY, rights=RIGHTS, retention_until=EXPIRY,
        requests=REQUESTS, issuance_records=RECORDS), **changes})


class IngressTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ResearchDatasetStore(self.root)
        self.plan = prepare()

    def publish(self, **overrides):
        return publish_ingress(self.store, self.plan, PAYLOADS, **{
            **dict(expected_plan_sha256=self.plan.sha256, current_rights=RIGHTS,
                   current_records=RECORDS, checked_at=CUTOFF), **overrides})

    def reload(self, **overrides):
        return reload_ingress(ResearchDatasetStore(self.root), self.plan, **{
            **dict(expected_plan_sha256=self.plan.sha256, current_rights=RIGHTS,
                   current_records=RECORDS, checked_at=CUTOFF+timedelta(seconds=1)), **overrides})

    def test_actual_publish_duplicate_and_reopen(self):
        first = self.publish()
        path = self.root / self.plan.manifest.sha256 / 'data/a.json'
        stat = path.stat()
        self.assertEqual(path.read_bytes(), PAYLOADS[0][1])
        self.assertEqual(self.publish(checked_at=CUTOFF+timedelta(seconds=1)), first)
        self.assertEqual((path.stat().st_ino,path.stat().st_mtime_ns),(stat.st_ino,stat.st_mtime_ns))
        self.assertEqual(self.reload(),first)
        self.assertEqual([x.sequence for x in first.trades], [100,101])
        self.assertEqual(first.provenance_sha256,self.plan.replay_sha256)

    def test_revocation_quarantine_and_denied_first_publish(self):
        revoked = (replace(RECORDS[0],status=VerificationStatus.REVOKED), RECORDS[1])
        with self.assertRaises(ValueError):
            self.publish(current_records=revoked)
        self.assertFalse((self.root/self.plan.manifest.sha256).exists())
        self.assertTrue((self.root/('quarantine-'+self.plan.manifest.sha256+'.json')).exists())
        with self.assertRaises(ValueError):
            self.publish()

    def test_tamper_and_wrong_plan_pin(self):
        with self.assertRaises(ValueError):
            self.publish(expected_plan_sha256='0'*64)
        self.assertFalse((self.root/self.plan.manifest.sha256).exists())
        self.publish()
        path = self.root/self.plan.manifest.sha256/'data/b.json'
        path.chmod(0o600)
        path.write_bytes(path.read_bytes().replace(b'12.25',b'99.99'))
        with self.assertRaises(ValueError):
            self.reload()

    def test_malformed_gap_and_rights_mismatch(self):
        for changes in (
            {'payloads': (('a.json', payload([row(),row(102,1)])),)},
            {'payloads': (('a.json', b'[{"sequence":100,"sequence":101}]'),)},
            {'payloads': (('a.json', payload([row()])+b' '), PAYLOADS[1])},
            {'issuance_records': (RECORDS[0],replace(RECORDS[1],status=VerificationStatus.UNKNOWN))},
            {'requests': tuple(replace(r,scope=replace(SCOPE,venue_entity='fixture-other')) for r in REQUESTS)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                prepare(**changes)
        self.publish()
        extended = (replace(RECORDS[0],expires_at=EXPIRY+timedelta(days=1)),RECORDS[1])
        with self.assertRaises(ValueError):
            self.reload(current_records=extended)
        self.assertEqual(self.reload().provenance_sha256,self.plan.replay_sha256)

    def test_restart_process_and_revocation_after_publication(self):
        import subprocess
        import sys
        first = self.publish()
        code = '''
import sys
from pathlib import Path
from tests.test_research_dataset_ingress import prepare, CUTOFF, RIGHTS, RECORDS, timedelta
from ai_quant.research_dataset_ingress import reload_ingress
from ai_quant.research_dataset_store import ResearchDatasetStore
result = reload_ingress(ResearchDatasetStore(Path(sys.argv[1])), prepare(),
    expected_plan_sha256=sys.argv[2], current_rights=RIGHTS, current_records=RECORDS,
    checked_at=CUTOFF+timedelta(seconds=10))
print(result.provenance_sha256)
'''
        result = subprocess.run([sys.executable,'-c',code,str(self.root),self.plan.sha256],
                                check=True,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.stdout.strip(),first.provenance_sha256)
        with self.assertRaises(ValueError):
            self.reload(current_records=RECORDS[:1])
        self.assertTrue((self.root/('quarantine-'+self.plan.manifest.sha256+'.json')).exists())
        with self.assertRaises(ValueError):
            self.reload()
        self.assertTrue((self.root/self.plan.manifest.sha256/'data/a.json').exists())

    def test_plan_and_payload_pins_before_publication(self):
        from ai_quant.research_dataset_ingress import publish_ingress
        with self.assertRaises(ValueError):
            publish_ingress(self.store,self.plan,(PAYLOADS[0],('b.json',payload([row(101,2)]))),
                expected_plan_sha256=self.plan.sha256,current_rights=RIGHTS,current_records=RECORDS,
                checked_at=CUTOFF)
        self.assertFalse((self.root/self.plan.manifest.sha256).exists())
        changed = replace(self.plan,replay_sha256='0'*64)
        with self.assertRaises(ValueError):
            publish_ingress(self.store,changed,PAYLOADS,expected_plan_sha256=changed.sha256,
                            current_rights=RIGHTS,current_records=RECORDS,checked_at=CUTOFF)
        for changes in ({'first_sequence':True}, {'rights_record_sha256s':('bad','a'*64)},
                        {'publication':replace(self.plan.publication,lineage_sha256='a'*64)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.plan,**changes)
        with self.assertRaises(ValueError):
            self.publish(checked_at=CUTOFF-timedelta(seconds=1))
        with self.assertRaises(ValueError):
            self.publish(checked_at=CUTOFF+timedelta(seconds=1))
        self.assertEqual(self.publish(),self.reload())

    def test_denied_manifest_and_ambiguous_rights(self):
        for records in ([*RECORDS], (RECORDS[0],RECORDS[0]),
                        (replace(RECORDS[0],scope=replace(SCOPE,source_id='fixture-other')),RECORDS[1])):
            with self.assertRaises(ValueError):
                self.publish(current_records=records)
        with self.assertRaises(ValueError):
            self.publish(current_rights=replace(RIGHTS,status=RightsStatus.REVOKED))
        self.assertFalse((self.root/self.plan.manifest.sha256).exists())

    def test_invalid_payload_shapes_and_retention(self):
        for data in ((), [], (('a.json',b''),), (('a.json',b'\xff'),),
                     (('a.json',payload([])),), (('a.json',payload([dict(row(), price=12.25)])),),
                     (('b.json',PAYLOADS[0][1]),('a.json',PAYLOADS[1][1]))):
            with self.subTest(data=data), self.assertRaises(ValueError):
                prepare(payloads=data)
        with self.assertRaises(ValueError):
            prepare(rights=replace(RIGHTS,status=RightsStatus.UNKNOWN))
        self.publish()
        with self.assertRaises(ValueError):
            self.reload(checked_at=EXPIRY)
        self.assertTrue((self.root/('quarantine-'+self.plan.manifest.sha256+'.json')).exists())

    def test_bounded_dataset_and_exact_stream_scope(self):
        for changes in ({'stream':replace(STREAM,dataset_id='ordinary')},
                        {'stream':replace(STREAM,instrument='TEST/USD')},
                        {'requests':tuple(reversed(REQUESTS))}):
            with self.assertRaises(ValueError):
                prepare(**changes)
        # Exercise the total byte-budget boundary with a small fixture budget.
        from unittest.mock import patch
        from ai_quant import research_dataset_ingress as ingress
        with patch.object(ingress,'_MAX_DATASET_BYTES',len(PAYLOADS[0][1])):
            with self.assertRaisesRegex(ValueError,'bounded byte limit'):
                prepare()

    def test_concurrent_identical_publication_and_failed_atomic_write(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        with patch('ai_quant.research_dataset_store.os.rename',side_effect=OSError('fixture')):
            with self.assertRaises(ValueError):
                self.publish()
        self.assertFalse((self.root/self.plan.manifest.sha256).exists())
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b=tuple(pool.map(lambda _:self.publish(),range(2)))
        self.assertEqual(a,b)
        self.assertEqual(a,self.reload())
        self.assertEqual(sum(p.is_dir() for p in self.root.iterdir()),1)
