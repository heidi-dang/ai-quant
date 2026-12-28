"""Exact committed-inventory SPDX candidate interoperability regressions."""

import hashlib
import json
from pathlib import Path
import unittest

from scripts import check_supply_chain as inventory
from scripts import export_spdx as spdx


class SpdxExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(__file__).resolve().parents[1]
        cls.commit=inventory.git(cls.root,"rev-parse","HEAD").decode().strip()
        cls.manifest=inventory.build(cls.root,cls.commit)
        cls.data=inventory.encode(cls.manifest)
        cls.pin=hashlib.sha256(cls.data).hexdigest()

    def export(self, data=None, pin=None, commit=None):
        return spdx.export_candidate(self.root, self.commit if commit is None else commit,
                                     self.data if data is None else data,
                                     self.pin if pin is None else pin)

    def test_exact_source_and_deterministic_package_file_checksums(self):
        candidate=self.export()
        self.assertEqual(candidate,self.export())
        self.assertEqual(candidate["spdxVersion"],"SPDX-2.3")
        self.assertEqual(candidate["SPDXID"],"SPDXRef-DOCUMENT")
        self.assertEqual(candidate["dataLicense"],"CC0-1.0")
        self.assertIn(self.commit,candidate["documentNamespace"])
        self.assertIn(self.pin,candidate["documentNamespace"])
        packages={row["name"]:row for row in candidate["packages"]}
        project=packages["ai-quant"]
        self.assertTrue(project["filesAnalyzed"])
        self.assertIn(self.commit,project["sourceInfo"])
        self.assertIn(self.pin,project["sourceInfo"])
        by_path={row["fileName"]:row for row in candidate["files"]}
        paths=self.manifest["source"]["files"]
        self.assertEqual(set(by_path),{"./"+row["path"] for row in paths})
        sha1s=[]
        for row in paths:
            entry=by_path["./"+row["path"]]
            blob=inventory.git(self.root,"cat-file","blob",row["git_blob"])
            checks={item["algorithm"]:item["checksumValue"] for item in entry["checksums"]}
            self.assertEqual(checks["SHA256"],row["sha256"])
            self.assertEqual(checks["SHA1"],hashlib.sha1(blob).hexdigest())
            self.assertEqual(entry["licenseConcluded"],"NOASSERTION")
            self.assertEqual(entry["licenseInfoInFiles"],["NOASSERTION"])
            sha1s.append(checks["SHA1"])
        self.assertEqual(project["packageVerificationCode"]["packageVerificationCodeValue"],
                         hashlib.sha1("".join(sorted(sha1s)).encode("ascii")).hexdigest())

    def test_locked_components_scope_licensing_and_relationships(self):
        candidate=self.export()
        packages={row["name"]:row for row in candidate["packages"]}
        self.assertEqual(len(candidate["packages"]),1+len(self.manifest["dependencies"]))
        for component in self.manifest["dependencies"]:
            row=packages[component["name"]]
            self.assertFalse(row["filesAnalyzed"])
            self.assertEqual(row["licenseConcluded"],"NOASSERTION")
            self.assertEqual(row["licenseDeclared"],component["license"])
            self.assertIn(component["scope"],row["comment"])
            if component["kind"]=="github-action":
                self.assertEqual(row["versionInfo"],component["commit"])
                self.assertNotIn("checksums",row)
            else:
                self.assertEqual(row["versionInfo"],component["version"])
                self.assertEqual(row["checksums"],[{"algorithm":"SHA256",
                    "checksumValue":component["sha256"]}])
                self.assertEqual(row["packageFileName"],component["artifact"])
        self.assertIn("python_version < '3.13'",packages["typing-extensions"]["comment"])
        self.assertIn("NOT_RUN",candidate["comment"])
        self.assertIn("NOASSERTION",candidate["comment"])
        self.assertIn("unqualified",candidate["comment"])
        ids={"SPDXRef-DOCUMENT"}|{row["SPDXID"] for row in candidate["packages"]+candidate["files"]}
        self.assertEqual(len(ids),1+len(candidate["packages"])+len(candidate["files"]))
        relationships=candidate["relationships"]
        triples={(r["spdxElementId"],r["relationshipType"],r["relatedSpdxElement"]) for r in relationships}
        self.assertEqual(len(triples),len(relationships))
        self.assertIn(("SPDXRef-DOCUMENT","DESCRIBES",packages["ai-quant"]["SPDXID"]),triples)
        for file in candidate["files"]:
            self.assertIn((packages["ai-quant"]["SPDXID"],"CONTAINS",file["SPDXID"]),triples)
        self.assertIn((packages["psycopg"]["SPDXID"],"DEPENDS_ON",packages["typing-extensions"]["SPDXID"]),triples)
        for source,_,target in triples:
            self.assertIn(source,ids)
            self.assertIn(target,ids)

    def test_tampered_input_rehashed_and_duplicate_json_denied(self):
        for mutation in (
            lambda m:m["source"]["files"].append(m["source"]["files"][0]),
            lambda m:m["dependencies"].append(m["dependencies"][0]),
            lambda m:m["source"].update(commit="f"*40),
            lambda m:m["source"]["files"][0].update(sha256="f"*64),
            lambda m:m["limitations"].update(vulnerability_scan="PASSED"),
        ):
            value=json.loads(self.data)
            mutation(value)
            data=inventory.encode(value)
            with self.assertRaises(ValueError):
                self.export(data,hashlib.sha256(data).hexdigest())
        for data in (b'{"source":{},"source":{}}',self.data+b"\n"):
            with self.assertRaises(ValueError):
                self.export(data,hashlib.sha256(data).hexdigest())
        with self.assertRaises(ValueError):
            self.export(pin="0"*64)
        with self.assertRaises(ValueError):
            self.export(commit="HEAD")

    def test_candidate_exact_verification_detects_rehashed_output_tampering(self):
        expected=self.export()
        data=spdx.encode(expected)
        spdx.validate_candidate(data,expected)
        changed=json.loads(data)
        changed["packages"][0]["licenseConcluded"]="MIT"
        with self.assertRaises(ValueError):
            spdx.validate_candidate(spdx.encode(changed),expected)
        with self.assertRaises(ValueError):
            spdx.validate_candidate(data+b"\n",expected)
