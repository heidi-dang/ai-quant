#!/usr/bin/env python3
"""Export a reproducible SPDX 2.3 JSON candidate from the checked Git inventory.

Only committed blob identities and reviewed dependency lock metadata are
included. No external fetching, package analysis, licence interpretation,
vulnerability scan or schema-conformance assertion is performed. CC0-1.0 is
the SPDX document data-licence field, not a licence assertion for any source.
Unknown project/file/dependency licences are NOASSERTION. The inventory and
its independently retained SHA-256, plus the full source commit, are required:

    python3 scripts/export_spdx.py --revision COMMIT --inventory INVENTORY \
        --expected-inventory-sha256 SHA256

Pass --verify CANDIDATE to reproduce and compare exact canonical export bytes.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import re

# Load the checked sibling file explicitly, independent of cwd/PYTHONPATH.
_spec=importlib.util.spec_from_file_location(
    "check_supply_chain",Path(__file__).resolve().with_name("check_supply_chain.py"))
inventory=importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inventory)


def encode(candidate):
    return inventory.encode(candidate)


def _identifier(kind, parts):
    key=json.dumps(parts,ensure_ascii=True,separators=(",",":")).encode("ascii")
    return f"SPDXRef-{kind}-{hashlib.sha256(key).hexdigest()}"


def _checksum(algorithm, digest):
    return {"algorithm":algorithm,"checksumValue":digest}


def _relationship(source, kind, target, comment=None):
    row={"spdxElementId":source,"relationshipType":kind,"relatedSpdxElement":target}
    if comment is not None:
        row["comment"]=comment
    return row


def _package(component):
    kind=component["kind"]
    version=component["commit"] if kind=="github-action" else component["version"]
    identifier=_identifier("Package",[kind,component["name"],version])
    notes=[f"Inventory scope: {component['scope']}.",
           f"Integrity: {component['integrity']}."]
    if kind=="python-wheel":
        if component["marker"] is not None:
            notes.append(f"Conditional marker: {component['marker']}.")
        if component["requires"]:
            notes.append("Reviewed direct requirements: "+"; ".join(component["requires"])+".")
        notes.append(f"Reviewed metadata URL: {component['metadata_url']}.")
        notes.append(f"Metadata SHA-256: {component['metadata_sha256']}; "
                     f"licence text SHA-256: {component['license_sha256']}.")
    if kind=="ubuntu-deb":
        notes.append("Upstream licence label: "+component["upstream_license"]+
                     "; distribution package licensing remains NOASSERTION.")
    row={"SPDXID":identifier,"name":component["name"],"versionInfo":version,
         "downloadLocation":"NOASSERTION","filesAnalyzed":False,
         "licenseConcluded":"NOASSERTION","licenseDeclared":component["license"],
         "copyrightText":"NOASSERTION","comment":" ".join(notes)}
    if kind=="github-action":
        # A commit is source identity, not a SHA-256 checked package artifact.
        row["sourceInfo"]="Pinned reviewed Git source revision: "+component["source"]
    else:
        row["packageFileName"]=component["artifact"]
        row["checksums"]=[_checksum("SHA256",component["sha256"])]
    return row


def export_candidate(root, revision, inventory_data, expected_inventory_sha256):
    """Freshly reproduce exact committed manifest. Never trust parsed input JSON."""
    if type(revision) is not str or re.fullmatch(r"[a-f0-9]{40}",revision) is None:
        raise ValueError("Explicit full source commit SHA required")
    if (type(expected_inventory_sha256) is not str
            or re.fullmatch(r"[a-f0-9]{64}",expected_inventory_sha256) is None):
        raise ValueError("Explicit independent inventory SHA-256 required")
    if type(inventory_data) is not bytes or not hmac.compare_digest(
            inventory.digest(inventory_data),expected_inventory_sha256):
        raise ValueError("Independent inventory bytes digest mismatch")
    manifest=inventory.build(root,revision)
    inventory.validate_manifest(inventory_data,manifest)
    commit,tree,rows,contents=inventory.tree_inventory(root,revision)
    source=manifest["source"]
    if source["commit"]!=commit or source["tree"]!=tree or source["files"]!=rows:
        raise ValueError("Committed source inventory mismatch")
    project_id=_identifier("Package",["committed-project",source["project"],commit])
    files=[]
    relationships=[_relationship("SPDXRef-DOCUMENT","DESCRIBES",project_id)]
    file_paths=set()
    sha1s=[]
    for row in rows:
        path=row["path"]
        if path in file_paths:
            raise ValueError("Duplicate committed file path")
        file_paths.add(path)
        data=contents[path]
        sha256=inventory.digest(data)
        sha1=hashlib.sha1(data).hexdigest()
        if sha256!=row["sha256"]:
            raise ValueError("Committed file content checksum mismatch")
        sha1s.append(sha1)
        identifier=_identifier("File",[path])
        files.append({"SPDXID":identifier,"fileName":"./"+path,
                      "checksums":[_checksum("SHA1",sha1),_checksum("SHA256",sha256)],
                      "licenseConcluded":"NOASSERTION","licenseInfoInFiles":["NOASSERTION"],
                      "copyrightText":"NOASSERTION",
                      "comment":f"Git blob {row['git_blob']}; mode {row['mode']}; {row['bytes']} bytes."})
        relationships.append(_relationship(project_id,"CONTAINS",identifier))
    # SPDX 2.3 package verification code is the SHA-1 of sorted content
    # SHA-1 values, not Git blob IDs and not an artifact SHA-256.
    verification=hashlib.sha1("".join(sorted(sha1s)).encode("ascii")).hexdigest()
    project={"SPDXID":project_id,"name":source["project"],"versionInfo":source["version"],
             "downloadLocation":"NOASSERTION","filesAnalyzed":True,
             "packageVerificationCode":{"packageVerificationCodeValue":verification},
             "licenseConcluded":"NOASSERTION","licenseDeclared":"NOASSERTION",
             "licenseInfoFromFiles":["NOASSERTION"],"copyrightText":"NOASSERTION",
             "sourceInfo":f"Exact committed Git source {commit}; tree {tree}; "
                          f"canonical source/dependency inventory SHA-256 {expected_inventory_sha256}.",
             "comment":"File checksums only; no distributable package archive checksum asserted."}
    packages=[project]
    ids={project_id}
    wheel_ids={}
    for component in manifest["dependencies"]:
        package=_package(component)
        identifier=package["SPDXID"]
        if identifier in ids:
            raise ValueError("Duplicate package component identity")
        ids.add(identifier)
        packages.append(package)
        if component["kind"]=="python-wheel":
            wheel_ids[component["name"]]=identifier
            relation="DEV_DEPENDENCY_OF" if component["scope"]=="optional-development" else "OPTIONAL_DEPENDENCY_OF"
        elif component["kind"]=="github-action":
            relation="BUILD_DEPENDENCY_OF"
        else:
            relation="TEST_DEPENDENCY_OF"
        relationships.append(_relationship(identifier,relation,project_id,component["scope"]))
    relationships.append(_relationship(wheel_ids["psycopg"],"DEPENDS_ON",wheel_ids["typing-extensions"],
                                       "Conditional only: python_version < '3.13'."))
    for row in files:
        if row["SPDXID"] in ids:
            raise ValueError("Duplicate file or package identifier")
        ids.add(row["SPDXID"])
    ids.add("SPDXRef-DOCUMENT")
    seen=set()
    for row in relationships:
        triple=tuple(row[key] for key in ("spdxElementId","relationshipType","relatedSpdxElement"))
        if triple in seen or triple[0] not in ids or triple[2] not in ids:
            raise ValueError("Duplicate or unbound relationship")
        seen.add(triple)
    stamp=int(inventory.git(root,"show","-s","--format=%ct",commit).decode().strip())
    created=datetime.fromtimestamp(stamp,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    limitations=manifest["limitations"]
    return {"spdxVersion":"SPDX-2.3","dataLicense":"CC0-1.0","SPDXID":"SPDXRef-DOCUMENT",
            "name":f"{source['project']}-committed-candidate-{commit}",
            "documentNamespace":f"https://example.invalid/ai-quant/spdx-candidate-v1/{commit}/{expected_inventory_sha256}",
            "creationInfo":{"created":created,"creators":["Tool: ai-quant-spdx-candidate-v1"],
                            "comment":"Deterministic source commit timestamp; not actual export/scan time."},
            "comment":"SPDX 2.3 JSON candidate; external schema/conformance validation NOT_RUN. "
                      "G19 unqualified. Unknown licensing NOASSERTION. Artifact checksums are reviewed "
                      "lock metadata, not fresh artifact acquisition or signature verification. "
                      "No vulnerability-free claim. Inventory limitations: "+
                      json.dumps(limitations,sort_keys=True,separators=(",",":")),
            "packages":sorted(packages,key=lambda row:row["SPDXID"]),
            "files":files,
            "relationships":sorted(relationships,key=lambda row:(
                row["spdxElementId"],row["relationshipType"],row["relatedSpdxElement"]))}


def validate_candidate(data, expected):
    if type(data) is not bytes or data!=encode(expected):
        raise ValueError("SPDX candidate does not match exact independently rebuilt export")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision",required=True,help="Full immutable commit SHA")
    parser.add_argument("--inventory",required=True,type=Path,help="Canonical source/dependency inventory")
    parser.add_argument("--expected-inventory-sha256",required=True)
    parser.add_argument("--verify",type=Path,help="Match existing candidate to reproduced canonical bytes")
    args=parser.parse_args()
    candidate=export_candidate(inventory.ROOT,args.revision,args.inventory.read_bytes(),
                               args.expected_inventory_sha256)
    if args.verify is not None:
        validate_candidate(args.verify.read_bytes(),candidate)
        print("Exact SPDX candidate matched; external schema validation NOT_RUN; G19 unqualified.")
    else:
        print(encode(candidate).decode(),end="")


if __name__=="__main__":
    main()
