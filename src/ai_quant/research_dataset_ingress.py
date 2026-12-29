"""Bounded private synthetic spot dataset ingress and deterministic replay.

The caller retains the independently approved plan digest and current rights.
This is not a provider client, licensing authority or production data store.
Historical replay uses the immutable original cutoff, not the current clock.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import hmac
import json
import re

from ai_quant.contracts import canonical_hash
from ai_quant.dataset_manifest import DatasetManifest, Partition, ResearchRights, RightsStatus
from ai_quant.domain import utc_time
from ai_quant.market_data import ReplayPolicy, SyntheticStream, SyntheticTrade, TradeReplay, replay_trades
from ai_quant.research_dataset_store import DatasetAccess, DatasetPublication, ResearchDatasetStore, lineage_sha256
from ai_quant.source_lineage import LineageArtifact
from ai_quant.source_policy import DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin, evaluate_source_rights

_SHA = re.compile(r'[0-9a-f]{64}')
_PURPOSES = (DataPurpose.RETENTION, DataPurpose.INTERNAL_RESEARCH)
_MAX_PARTITIONS = 128
_MAX_PARTITION_BYTES = 8 * 1024 * 1024
_MAX_DATASET_BYTES = 32 * 1024 * 1024
_MAX_TRADES = 20000


def _digest(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def _requests(stream, requests):
    if (type(stream) is not SyntheticStream or not stream.dataset_id.startswith('fixture-')
            or stream.dataset_id == 'fixture-' or not stream.instrument.endswith('/AUD')
            or type(requests) is not tuple or len(requests) != 2
            or any(type(r) is not RightsRequest for r in requests)
            or tuple(r.purpose for r in requests) != _PURPOSES
            or requests[0].scope != requests[1].scope):
        raise ValueError('Exact synthetic AUD stream and retention/research rights required')
    scope = requests[0].scope
    if (scope.origin is not SourceOrigin.SYNTHETIC or scope.product is not MarketProduct.SPOT
            or scope.source_id != stream.dataset_id or scope.venue_entity != 'fixture-' + stream.venue):
        raise ValueError('Source rights scope differs from stream')


def _records(requests, records, checked):
    if (type(records) is not tuple or len(records) > 2
            or any(type(r) is not RightsRecord for r in records)):
        raise ValueError('Exact immutable source-rights snapshot required')
    index = {(r.scope,r.purpose):r for r in records}
    keys = {(r.scope,r.purpose) for r in requests}
    if len(index) != len(records) or not index.keys() <= keys:
        raise ValueError('Ambiguous or unrelated source rights')
    return tuple(evaluate_source_rights(r,index.get((r.scope,r.purpose)),checked_at=checked)
                 for r in requests)


def _manifest_allowed(rights, checked, retention):
    return (type(rights) is ResearchRights and rights.status is RightsStatus.SYNTHETIC_RESEARCH
            and rights.expires_at is not None and rights.verified_at <= checked < rights.expires_at
            and checked < retention)


def _decode(stream, payloads):
    if type(payloads) is not tuple or not 0 < len(payloads) <= _MAX_PARTITIONS:
        raise ValueError('Bounded immutable partition payloads required')
    partitions, trades, total = [], [], 0
    for item in payloads:
        if (type(item) is not tuple or len(item) != 2 or type(item[0]) is not str
                or type(item[1]) is not bytes or not 0 < len(item[1]) <= _MAX_PARTITION_BYTES):
            raise ValueError('Invalid bounded partition payload')
        path, data = item
        total += len(data)
        if total > _MAX_DATASET_BYTES:
            raise ValueError('Dataset exceeds bounded byte limit')
        try:
            rows = json.loads(data.decode('ascii'))
            if (type(rows) is not list or not 0 < len(rows) <= _MAX_TRADES - len(trades)
                    or json.dumps(rows, sort_keys=True, separators=(',', ':')).encode('ascii') != data):
                raise ValueError('Exact canonical nonempty JSON trade array required')
            group = tuple(SyntheticTrade.from_record(stream,row) for row in rows)
        except (UnicodeError, TypeError, ValueError, RecursionError) as error:
            raise ValueError('Invalid canonical synthetic trade partition') from error
        partitions.append(Partition(path,len(data),sha256(data).hexdigest(),
                                    min(t.observed_at for t in group),max(t.observed_at for t in group)))
        trades.extend(group)
    return tuple(partitions),tuple(trades)


@dataclass(frozen=True, slots=True)
class IngressPlan:
    stream: SyntheticStream
    manifest: DatasetManifest
    publication: DatasetPublication
    requests: tuple[RightsRequest, ...]
    rights_record_sha256s: tuple[str, ...]
    first_sequence: int
    last_sequence: int
    policy: ReplayPolicy
    replay_sha256: str

    def __post_init__(self):
        _requests(self.stream,self.requests)
        if (type(self.manifest) is not DatasetManifest or type(self.publication) is not DatasetPublication
                or type(self.policy) is not ReplayPolicy or self.manifest.dataset_id != self.stream.dataset_id
                or self.publication.manifest_sha256 != self.manifest.sha256
                or self.publication.lineage_sha256 != lineage_sha256(self.lineage)
                or type(self.first_sequence) is not int or type(self.last_sequence) is not int
                or not 0 <= self.first_sequence <= self.last_sequence < 2**63
                or self.last_sequence-self.first_sequence+1 > _MAX_TRADES
                or type(self.rights_record_sha256s) is not tuple or len(self.rights_record_sha256s) != 2
                or any(not _digest(v) for v in (*self.rights_record_sha256s,self.replay_sha256))
                or not _manifest_allowed(self.manifest.rights,self.cutoff,self.manifest.retention_until)
                or any(p.observed_through > self.cutoff for p in self.manifest.partitions)):
            raise ValueError('Inconsistent immutable ingress plan')

    @property
    def cutoff(self):
        return self.publication.available_at

    @property
    def lineage(self):
        return (LineageArtifact(self.manifest.sha256,(),self.requests),)

    @property
    def sha256(self):
        return canonical_hash({'schema':'synthetic-dataset-ingress-v1',
            'stream':[self.stream.dataset_id,self.stream.venue,self.stream.instrument],
            'publication':self.publication.sha256,'rights_records':self.rights_record_sha256s,
            'range':[self.first_sequence,self.last_sequence],
            'policy_us':[self.policy.max_observation_delay//timedelta(microseconds=1),
                         self.policy.max_source_age//timedelta(microseconds=1)],
            'replay_sha256':self.replay_sha256})


def prepare_ingress(*, stream, payloads, first_sequence, last_sequence, cutoff, policy,
                    rights, retention_until, requests, issuance_records) -> IngressPlan:
    """Validate source rights before parsing and derive exact independent plan preimage."""
    cutoff,retention_until = utc_time(cutoff),utc_time(retention_until)
    _requests(stream,requests)
    decisions = _records(requests,issuance_records,cutoff)
    if not _manifest_allowed(rights,cutoff,retention_until) or not all(d.allowed for d in decisions):
        raise ValueError('Synthetic ingestion rights denied')
    parts,trades = _decode(stream,payloads)
    manifest = DatasetManifest(stream.dataset_id,parts,rights,retention_until)
    replay = replay_trades(stream,trades,first_sequence=first_sequence,last_sequence=last_sequence,
                           as_of=cutoff,policy=policy)
    lineage = (LineageArtifact(manifest.sha256,(),requests),)
    publication = DatasetPublication(manifest.sha256,cutoff,lineage_sha256(lineage))
    return IngressPlan(stream,manifest,publication,requests,tuple(d.record_sha256 for d in decisions),
                       first_sequence,last_sequence,policy,replay.provenance_sha256)


def _access(store, plan, expected, rights, records, checked):
    if (type(store) is not ResearchDatasetStore or type(plan) is not IngressPlan
            or not _digest(expected) or not hmac.compare_digest(plan.sha256,expected)):
        raise ValueError('Exact private store and independent plan pin required')
    checked = utc_time(checked)
    if checked < plan.cutoff:
        raise ValueError('Dataset not yet available at current check')
    decisions = _records(plan.requests,records,checked)
    access = DatasetAccess(rights,plan.lineage,records,plan.cutoff,checked)
    if (rights != plan.manifest.rights or not _manifest_allowed(rights,checked,plan.manifest.retention_until)
            or not all(d.allowed for d in decisions)):
        # Existing store records its irreversible local quarantine before any
        # data read, including denial before first publication.
        store.read(plan.manifest,plan.publication,expected_publication_sha256=plan.publication.sha256,
                   access=access)
        raise ValueError('Denied synthetic access')
    if tuple(d.record_sha256 for d in decisions) != plan.rights_record_sha256s:
        raise ValueError('Source rights assertions changed; require a new approved plan')
    return access


def _replay(plan,payloads):
    parts,trades = _decode(plan.stream,payloads)
    if parts != plan.manifest.partitions:
        raise ValueError('Partition content or observation bounds differ from plan')
    replay = replay_trades(plan.stream,trades, first_sequence=plan.first_sequence,
                           last_sequence=plan.last_sequence,as_of=plan.cutoff,policy=plan.policy)
    if not hmac.compare_digest(replay.provenance_sha256,plan.replay_sha256):
        raise ValueError('Normalized replay differs from pinned plan')
    return replay


def publish_ingress(store, plan, payloads, *, expected_plan_sha256, current_rights,
                    current_records, checked_at) -> TradeReplay:
    """Validate exact source content, publish atomically, then replay stored bytes."""
    access = _access(store,plan,expected_plan_sha256,current_rights,current_records,checked_at)
    _replay(plan,payloads)
    store.publish(plan.manifest,plan.publication,payloads,
                  expected_publication_sha256=plan.publication.sha256,access=access)
    return reload_ingress(store,plan,expected_plan_sha256=expected_plan_sha256,
                          current_rights=current_rights,current_records=current_records,checked_at=checked_at)


def reload_ingress(store, plan, *, expected_plan_sha256, current_rights,
                   current_records, checked_at) -> TradeReplay:
    """Reopen an independently pinned plan and revalidate actual immutable files."""
    access = _access(store,plan,expected_plan_sha256,current_rights,current_records,checked_at)
    rows = store.read(plan.manifest,plan.publication,
                      expected_publication_sha256=plan.publication.sha256,access=access)
    return _replay(plan,tuple((part.relative_path,data) for part,data in rows))
