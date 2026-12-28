"""Synthetic immutable model registry contracts; never deserialize or run artifacts."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from random import Random
import unittest

from ai_quant.domain import Environment, Scope
from ai_quant.research_model_registry import (
    ModelCompatibility, ModelManifest, ModelRegistry, ModelRegistryError,
    ModelState, ModelReason, RevocationReason, assess_model, register_model,
    revoke_model, feature_schema_digest, partition_digest, rights_binding_digest,
)
from ai_quant.source_policy import (
    DataPurpose, MarketProduct, RightsRecord, RightsRequest, SourceOrigin,
    SourceScope, VerificationStatus,
)
from tests import test_research_validation as fixture

ARTIFACT = b"opaque synthetic model bytes\x00\xff"
CODE = b"synthetic provenance only; never executed"
SCOPE = Scope("research-fixture", Environment.HISTORICAL)


def material(*, version=1, predecessor=None, model_id="model-fixture", artifact=ARTIFACT):
    dataset=fixture.fixture()
    plan=fixture.plan(dataset)
    split=fixture.qualify(dataset,plan)
    created=plan.registered_at+timedelta(seconds=1)
    now=split.evaluated_at+timedelta(seconds=1)
    scope=SourceScope("fixture-"+dataset.stream.dataset_id,
                      "fixture-"+dataset.stream.venue,"AU",MarketProduct.SPOT,SourceOrigin.SYNTHETIC)
    requests=tuple(RightsRequest(scope,purpose,"fixture-v1","fixture-rights","a"*64)
                   for purpose in (DataPurpose.INTERNAL_RESEARCH,DataPurpose.TRAINING))
    records=tuple(RightsRecord(1,scope,request.purpose,VerificationStatus.VERIFIED,
        request.terms_revision,request.evidence_id,request.evidence_sha256,
        plan.registered_at-timedelta(seconds=1),now+timedelta(minutes=5)) for request in requests)
    manifest=ModelManifest(1,model_id,version,predecessor,SCOPE,dataset.stream,
        dataset.sha256,feature_schema_digest(plan),sha256(CODE).hexdigest(),
        sha256(artifact).hexdigest(),len(artifact),rights_binding_digest(requests,records),
        plan.sha256,split.provenance_sha256,partition_digest(dataset,plan,split.train_ids,"train"),
        partition_digest(dataset,plan,split.holdout_ids,"holdout"),created)
    return dict(manifest=manifest,artifact=artifact,code=CODE,dataset=dataset,plan=plan,
                split=split,training_ids=split.train_ids,rights_requests=requests,
                current_rights=records,now=now,expected_manifest_sha256=manifest.sha256)


def register(registry=None, **overrides):
    values=material()
    values.update(overrides)
    return register_model(ModelRegistry() if registry is None else registry,**values)


def inspect(registry, values=None, **overrides):
    if values is None:
        values=material()
    manifest=values["manifest"]
    kwargs=dict(model_id=manifest.model_id,version=manifest.version,
        expected_manifest_sha256=manifest.sha256,
        compatibility=ModelCompatibility.from_manifest(manifest),
        current_rights=values["current_rights"],now=values["now"])
    kwargs.update(overrides)
    return assess_model(registry,**kwargs)


class ResearchModelRegistryTests(unittest.TestCase):
    def test_register_exact_opaque_artifact_and_no_promotion(self):
        empty=ModelRegistry()
        registry=register(empty)
        self.assertEqual(empty.entries,())
        self.assertEqual(len(registry.entries),1)
        self.assertEqual(registry.entries[0].artifact,ARTIFACT)
        self.assertEqual(registry.entries[0].code,CODE)
        self.assertEqual(register(registry),registry)
        result=inspect(registry)
        self.assertEqual(result.state,ModelState.RESEARCH_EVIDENCE)
        self.assertFalse(result.model_promoted)
        self.assertFalse(result.execution_authorized)
        self.assertEqual(result.reasons,())

    def test_tampered_artifact_code_and_expected_pin_never_register(self):
        for changes in ({"artifact":ARTIFACT+b"x"},{"code":CODE+b"x"},
                        {"expected_manifest_sha256":"0"*64},
                        {"artifact":bytearray(ARTIFACT)}):
            with self.subTest(changes=changes),self.assertRaises((TypeError,ValueError)):
                register(**changes)
        values=material()
        for field in ("dataset_sha256","feature_schema_sha256","code_sha256","artifact_sha256",
                      "rights_sha256","plan_sha256","split_sha256","training_sha256","holdout_sha256"):
            manifest=replace(values["manifest"],**{field:"0"*64})
            with self.subTest(field=field),self.assertRaises(ModelRegistryError):
                register(**(values|dict(manifest=manifest,expected_manifest_sha256=manifest.sha256)))
        with self.assertRaises(ValueError):
            replace(values["manifest"],artifact_size=16*1024*1024+1)

    def test_training_relation_and_registration_chronology_are_bound(self):
        values=material()
        for ids in (values["split"].holdout_ids,values["split"].train_ids+values["split"].holdout_ids,
                    (),tuple(reversed(values["split"].train_ids))):
            with self.subTest(ids=ids),self.assertRaises(ModelRegistryError):
                register(**(values|{"training_ids":ids}))
        forged=replace(values["split"],train_ids=values["split"].holdout_ids,
                       holdout_ids=values["split"].train_ids)
        with self.assertRaises(ModelRegistryError):
            register(**(values|{"split":forged}))
        for created in (values["plan"].registered_at-timedelta(microseconds=1),
                        values["split"].evaluated_at):
            manifest=replace(values["manifest"],created_at=created)
            with self.subTest(created=created),self.assertRaises(ModelRegistryError):
                register(**(values|dict(manifest=manifest,expected_manifest_sha256=manifest.sha256)))

    def test_immutable_entry_cannot_bypass_registration_lineage_checks(self):
        values=material()
        entry=register(**values).entries[0]
        for changes in ({"training_ids":entry.split.holdout_ids},
                        {"split":replace(entry.split,provenance_sha256="b"*64)},
                        {"dataset":replace(entry.dataset,as_of=entry.dataset.as_of+timedelta(seconds=1))},
                        {"artifact":entry.artifact+b"tampered"}):
            with self.subTest(changes=changes),self.assertRaises(ModelRegistryError):
                replace(entry,**changes)

    def test_current_rights_expiry_revocation_and_record_replacement_quarantine(self):
        values=material()
        registry=register(**values)
        missing=inspect(registry,values,current_rights=())
        self.assertEqual(missing.state,ModelState.QUARANTINED)
        self.assertIn(ModelReason.RIGHTS_UNAVAILABLE,missing.reasons)
        for status in (VerificationStatus.UNKNOWN,VerificationStatus.REVOKED):
            records=(replace(values["current_rights"][0],status=status),values["current_rights"][1])
            self.assertEqual(inspect(registry,values,current_rights=records).state,ModelState.QUARANTINED)
        replaced=(replace(values["current_rights"][0],expires_at=values["now"]+timedelta(minutes=10)),
                  values["current_rights"][1])
        self.assertEqual(inspect(registry,values,current_rights=replaced).state,ModelState.QUARANTINED)
        expiry=min(record.expires_at for record in values["current_rights"])
        self.assertEqual(inspect(registry,values,now=expiry).state,ModelState.QUARANTINED)
        self.assertEqual(inspect(registry,values).state,ModelState.RESEARCH_EVIDENCE)

    def test_incompatible_scope_or_hash_abstains_and_no_live_model_scope(self):
        values=material()
        registry=register(**values)
        compatibility=ModelCompatibility.from_manifest(values["manifest"])
        for field in ("dataset_sha256","feature_schema_sha256","code_sha256","rights_sha256",
                      "plan_sha256","split_sha256","training_sha256","holdout_sha256",
                      "artifact_sha256"):
            changed=replace(compatibility,**{field:"0"*64})
            result=inspect(registry,values,compatibility=changed)
            self.assertEqual(result.state,ModelState.ABSTAIN)
            self.assertIn(ModelReason.INCOMPATIBLE,result.reasons)
        result=inspect(registry,values,expected_manifest_sha256="0"*64)
        self.assertEqual(result.state,ModelState.ABSTAIN)
        self.assertEqual(inspect(registry,values,version=2).state,ModelState.ABSTAIN)
        for env in Environment:
            if env is not Environment.HISTORICAL:
                with self.subTest(env=env),self.assertRaises(ValueError):
                    replace(values["manifest"],scope=Scope("research-fixture",env))

    def test_seeded_opaque_artifact_hash_and_manifest_independent_oracle(self):
        rng=Random(20270106)
        def digest(body):
            return sha256(json.dumps(body,sort_keys=True,separators=(",",":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()
        for index in range(64):
            artifact=rng.randbytes(rng.randrange(1,128))
            values=material(artifact=artifact)
            manifest=values["manifest"]
            dataset,plan,split=values["dataset"],values["plan"],values["split"]
            feature=digest({"kind":"research-feature-schema-v1","feature_ids":plan.feature_ids,
                            "target_id":plan.target_id})
            def partition(ids,kind):
                return digest({"kind":"research-model-partition-v1","partition":kind,
                               "dataset_sha256":dataset.sha256,"plan_sha256":plan.sha256,
                               "sample_ids":ids})
            body={"schema_version":1,"model_id":manifest.model_id,"version":1,
                  "predecessor_sha256":None,"scope":{"sleeve":SCOPE.sleeve,
                  "environment":"historical"},"stream":{"dataset_id":dataset.stream.dataset_id,
                  "venue":dataset.stream.venue,"instrument":dataset.stream.instrument},
                  "dataset_sha256":dataset.sha256,"feature_schema_sha256":feature,
                  "code_sha256":sha256(CODE).hexdigest(),"artifact_sha256":sha256(artifact).hexdigest(),
                  "artifact_size":len(artifact),"rights_sha256":manifest.rights_sha256,
                  "plan_sha256":plan.sha256,"split_sha256":split.provenance_sha256,
                  "training_sha256":partition(split.train_ids,"train"),
                  "holdout_sha256":partition(split.holdout_ids,"holdout"),
                  "created_at":manifest.created_at.isoformat(timespec="microseconds").replace("+00:00","Z")}
            with self.subTest(index=index):
                self.assertEqual(manifest.sha256,digest({"kind":"synthetic-research-model-v1","manifest":body}))
                self.assertNotEqual(body["training_sha256"],body["holdout_sha256"])
                self.assertEqual(register(**values).entries[0].artifact,artifact)

    def test_rights_binding_is_exact_and_cannot_borrow_other_source_or_purpose(self):
        values=material()
        requests,records=values["rights_requests"],values["current_rights"]
        registry=register(**values)
        for current in (records[:1],records+(records[0],),[records[0],records[1]]):
            with self.subTest(current=current):
                with self.assertRaises(ModelRegistryError):
                    register(**(values|{"current_rights":current}))
                self.assertEqual(inspect(registry,values,current_rights=current).state,
                                 ModelState.QUARANTINED)
        wrong=tuple(replace(record,scope=replace(record.scope,source_id="fixture-other")) for record in records)
        self.assertEqual(inspect(registry,values,current_rights=wrong).state,ModelState.QUARANTINED)
        with self.assertRaises(ModelRegistryError):
            rights_binding_digest(tuple(reversed(requests)),records)

    def test_version_chain_and_revocation_propagate_without_erasing_artifacts(self):
        first=material()
        registry=register(**first)
        second=material(version=2,predecessor=first["manifest"].sha256,artifact=b"challenger")
        second["now"]+=timedelta(seconds=1)
        registry2=register(registry,**second)
        self.assertEqual(len(registry2.entries),2)
        self.assertEqual(inspect(registry2,second).state,ModelState.RESEARCH_EVIDENCE)
        with self.assertRaises(ModelRegistryError):
            register(registry,**material(version=3,predecessor=first["manifest"].sha256))
        with self.assertRaises(ModelRegistryError):
            register(registry,**material(artifact=b"different"))
        now=second["now"]+timedelta(seconds=1)
        revoked=revoke_model(registry2,model_id=first["manifest"].model_id,version=1,
            expected_manifest_sha256=first["manifest"].sha256,reason=RevocationReason.RETRACTED,now=now)
        self.assertEqual(revoked.entries,registry2.entries)
        self.assertEqual(inspect(revoked,second,now=now).state,ModelState.QUARANTINED)
        self.assertEqual(inspect(revoked,first,now=now).state,ModelState.QUARANTINED)
        self.assertEqual(inspect(revoked,second,now=second["now"]).state,ModelState.ABSTAIN)


if __name__=="__main__":
    unittest.main()
