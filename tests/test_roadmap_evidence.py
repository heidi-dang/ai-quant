"""Read-only validation of the local synthetic G11 receipt and roadmap register."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
from random import Random
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
RECEIPT = DOCS / "evidence/G11-PAPER-20261228.json"
SCOPE = "synthetic local paper reservations and revocations only"
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
MIGRATION = re.compile(r"\d{4}_[a-z_]+\.sql")
SCHEDULES = {"".join(order) for order in permutations("ABR")}
ROW_FIELDS = {"a", "accepted", "actual_lock_wait", "b", "balance", "capital", "cash",
              "expected", "index", "observed", "replays_checked", "room", "schedule",
              "strict_snapshot"}
RECEIPT_FIELDS = {
    "accepted_per_case", "accepted_reservations", "candidate", "case_evidence_sha256",
    "cases_per_second", "distinct_cases", "duplicate_effects", "elapsed_seconds",
    "f11", "finished_utc", "gate", "isolation", "lanes", "migration_sha256",
    "observed_lock_distribution", "overspend", "package", "postgres",
    "postgres_isolation", "private_cluster_shutdown_verified", "psycopg",
    "python", "qualification_at_least_10000", "replays_checked", "result",
    "schedule_distribution", "scope", "seed", "sql_oracle_mismatches",
    "started_utc", "strict_snapshot_mode",
}


class EvidenceError(ValueError):
    """Invalid or inconsistent declared synthetic qualification evidence."""


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def parse_json(raw, maximum=65536):
    require(type(raw) is bytes and 0 < len(raw) <= maximum, "Invalid evidence byte size")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                          parse_int=_json_integer, parse_float=_json_decimal,
                          parse_constant=lambda _: _invalid_number())
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise EvidenceError("Malformed evidence JSON") from error


def _json_integer(text):
    require(len(text) <= 20, "Oversized JSON integer")
    return int(text)


def _json_decimal(text):
    require(re.fullmatch(r"(?:0|[1-9][0-9]{0,9})\.[0-9]{1,3}", text) is not None,
            "Invalid exact measurement decimal")
    return Decimal(text)


def _invalid_number():
    raise EvidenceError("Nonfinite JSON number")


def integer(value, minimum=0, maximum=2**63-1):
    require(type(value) is int and minimum <= value <= maximum,
            "Invalid bounded integer evidence")
    return value


def digest(value):
    require(type(value) is str and SHA.fullmatch(value) is not None,
            "Invalid SHA-256 evidence")
    return value


def parse_time(value):
    require(type(value) is str and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value) is not None,
        "Invalid UTC receipt timestamp")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except ValueError as error:
        raise EvidenceError("Invalid UTC receipt timestamp") from error


def exact_equal(actual, expected):
    """Type-sensitive recursive equality; bool must not compare equal to int."""
    if type(actual) is not type(expected):
        return False
    if type(expected) is dict:
        return actual.keys() == expected.keys() and all(
            exact_equal(actual[key], value) for key, value in expected.items())
    if type(expected) is list:
        return len(actual) == len(expected) and all(
            exact_equal(a, b) for a, b in zip(actual, expected))
    return actual == expected


def validate_receipt(raw, migrations):
    receipt = parse_json(raw)
    expected_fields = RECEIPT_FIELDS | ({"reconciled_admission_mode"} if len(migrations) >= 12 else set())
    require(type(receipt) is dict and receipt.keys() == expected_fields,
            "Unexpected receipt schema")
    if len(migrations) >= 12:
        require(receipt["reconciled_admission_mode"] is True,
                "Latest migration must exercise reconciled admission")
    require(receipt["scope"] == SCOPE and receipt["gate"] == "G11"
            and receipt["package"] == "WP35" and receipt["result"] == "pass",
            "Receipt is not a qualified synthetic paper result")
    require(type(receipt["candidate"]) is str and COMMIT.fullmatch(receipt["candidate"]),
            "Expected a full Git commit identity")
    require(receipt["strict_snapshot_mode"] is True
            and receipt["qualification_at_least_10000"] is True
            and receipt["private_cluster_shutdown_verified"] is True,
            "Missing strict measurement or shutdown evidence")
    require(receipt["postgres_isolation"] == "read committed",
            "Unexpected measurement isolation")
    for key in ("postgres", "psycopg", "python"):
        require(type(receipt[key]) is str and re.fullmatch(r"\d+\.\d+(?:\.\d+)?", receipt[key]),
                "Invalid version evidence")
    count = integer(receipt["distinct_cases"], 10000, 100000)
    lanes = integer(receipt["lanes"], 1, 12)
    integer(receipt["seed"], 0)
    for zero in ("overspend", "duplicate_effects", "sql_oracle_mismatches"):
        require(integer(receipt[zero]) == 0, "Nonzero observed failure count")
    require(integer(receipt["replays_checked"]) == count * 2, "Replay count mismatch")
    elapsed = receipt["elapsed_seconds"]
    rate = receipt["cases_per_second"]
    require(type(elapsed) in (Decimal, int) and type(rate) in (Decimal, int)
            and Decimal("0.001") <= elapsed <= 86400 and 0 < rate <= 1000000, "Invalid timing evidence")
    # The two published values are independently rounded to three decimals.
    require(abs(Decimal(rate) - Decimal(count)/Decimal(elapsed))
            <= Decimal("0.001") + Decimal(count)*Decimal("0.0005")/
            (Decimal(elapsed)*(Decimal(elapsed)-Decimal("0.0005"))),
            "Throughput does not match measured count and elapsed time")
    started, finished = parse_time(receipt["started_utc"]), parse_time(receipt["finished_utc"])
    require(started < finished and Decimal(str((finished-started).total_seconds()+1))
            >= Decimal(elapsed), "Inconsistent receipt time window")
    schedules, locks = receipt["schedule_distribution"], receipt["observed_lock_distribution"]
    require(type(schedules) is dict and set(schedules) == SCHEDULES
            and type(locks) is dict and set(locks) == {f"{s[0]}>{s[1]}" for s in SCHEDULES},
            "Missing observed schedule/lock categories")
    for schedule, value in schedules.items():
        require(integer(value, 1, count) == integer(locks[f"{schedule[0]}>{schedule[1]}"], 1, count),
                "Observed lock order does not match schedule")
    require(sum(schedules.values()) == count, "Schedule total mismatch")
    outcomes = receipt["accepted_per_case"]
    require(type(outcomes) is dict and outcomes.keys() == {"0", "1"},
            "Strict snapshot admits at most one reservation")
    expected_zero = sum(value for key, value in schedules.items() if key.startswith("R"))
    expected_one = count - expected_zero
    require(integer(outcomes["0"]) == expected_zero and integer(outcomes["1"]) == expected_one
            and integer(receipt["accepted_reservations"]) == expected_one,
            "Accepted reservation distribution mismatch")
    f11 = [{"available":200,"duplicate_replay":True,"loser":loser,"reserved":300,
            "wait_observed":True,"winner":winner} for winner,loser in (("A","B"),("B","A"))]
    isolation = [{"isolation":level,"reservation_after_revocation":False,
                  "serialization_sqlstate":"40001"}
                 for level in ("REPEATABLE READ","SERIALIZABLE")]
    require(exact_equal(receipt["f11"], f11), "Exact F11 evidence mismatch")
    require(exact_equal(receipt["isolation"], isolation), "Isolation evidence mismatch")
    lane_hashes = receipt["case_evidence_sha256"]
    require(type(lane_hashes) is dict and lane_hashes.keys() ==
            {f"cases-lane-{i:02}.jsonl" for i in range(lanes)}, "Lane inventory mismatch")
    for value in lane_hashes.values():
        digest(value)
    require(len(set(lane_hashes.values())) == lanes, "Duplicate lane evidence hashes")
    hashes = receipt["migration_sha256"]
    require(type(hashes) is dict and 9 <= len(hashes) <= 9999
            and all(MIGRATION.fullmatch(name) for name in hashes)
            and {name[:4] for name in hashes} == {f"{i:04}" for i in range(1,len(hashes)+1)},
            "Migration inventory mismatch")
    require(hashes.keys() == migrations.keys(), "Pinned migration inventory does not match source")
    for name, value in hashes.items():
        require(digest(value) == sha256(migrations[name]).hexdigest(),
                "Migration hash mismatch")
    return receipt


def validate_lanes(receipt, lane_bytes):
    """Verify raw lane hashes and independently reconstruct the recorded oracle."""
    require(lane_bytes.keys() == receipt["case_evidence_sha256"].keys(),
            "Unexpected lane inventory")
    count, lanes = receipt["distinct_cases"], receipt["lanes"]
    indexed, fingerprints = {}, set()
    schedules, locks, outcomes = Counter(), Counter(), Counter()
    for lane in range(lanes):
        name = f"cases-lane-{lane:02}.jsonl"
        raw = lane_bytes[name]
        require(type(raw) is bytes and len(raw) <= 64*1024*1024,
                "Invalid bounded lane bytes")
        require(sha256(raw).hexdigest() == receipt["case_evidence_sha256"][name],
                "Lane digest mismatch")
        for line in raw.splitlines():
            row = parse_json(line, 4096)
            require(type(row) is dict and row.keys() == ROW_FIELDS,
                    "Unexpected case evidence schema")
            index = integer(row["index"], 0, count-1)
            require(index % lanes == lane and index not in indexed, "Duplicate or misplaced case")
            cash, capital = integer(row["cash"],500,10000), integer(row["capital"],500,10000)
            room = integer(row["room"],20,min(cash,capital)//10)
            a,b = integer(row["a"],2,room),integer(row["b"],2,room)
            order = row["schedule"]
            require(type(order) is list and len(order)==3
                    and all(type(item) is str for item in order)
                    and "".join(order) in SCHEDULES, "Invalid case schedule")
            fingerprint = (cash,capital,room,a,b,tuple(order))
            require(fingerprint not in fingerprints, "Repeated synthetic case fingerprint")
            fingerprints.add(fingerprint)
            indexed[index] = fingerprint
            schedule = "".join(order)
            lock = f"{order[0]}>{order[1]}"
            accepted = [] if order[0]=="R" else [order[0]]
            reserved = 0 if not accepted else a if accepted==["A"] else b
            result = {op: "created" if op=="R" or op in accepted else "55000" for op in "ABR"}
            require(row["strict_snapshot"] is True and row["actual_lock_wait"] == lock
                    and integer(row["replays_checked"]) == 2
                    and exact_equal(row["expected"],result)
                    and exact_equal(row["observed"],result)
                    and exact_equal(row["accepted"],accepted)
                    and exact_equal(row["balance"],[
                        str(cash-reserved),str(reserved),"0",str(capital-reserved),
                        str(len(accepted)),"0"]), "Case outcome or balance oracle mismatch")
            schedules[schedule]+=1
            locks[lock]+=1
            outcomes[str(len(accepted))]+=1
    require(len(indexed)==count, "Missing case records")
    rng=Random(receipt["seed"])
    generated=set()
    for index in range(count):
        while True:
            cash,capital=rng.randint(500,10000),rng.randint(500,10000)
            room=rng.randint(20,min(cash,capital)//10)
            a,b=rng.randint(2,room),rng.randint(2,room)
            order=list("ABR")
            rng.shuffle(order)
            fingerprint=(cash,capital,room,a,b,tuple(order))
            if fingerprint not in generated:
                generated.add(fingerprint)
                break
        require(indexed[index]==fingerprint, "Case differs from seeded input")
    require(dict(schedules)==receipt["schedule_distribution"]
            and dict(locks)==receipt["observed_lock_distribution"]
            and dict(outcomes)==receipt["accepted_per_case"], "Lane aggregate distribution mismatch")


def migration_bytes(max_number=9):
    return {path.name:path.read_bytes() for path in (ROOT/"database/migrations").glob("*.sql")
            if MIGRATION.fullmatch(path.name) and 1 <= int(path.name[:4]) <= max_number}


class RoadmapEvidenceTests(unittest.TestCase):
    def test_register_unique_ids_and_accepted_scope_resolve_to_receipt(self):
        roadmap=(DOCS/"MASTER_ROADMAP.md").read_text()
        register=(DOCS/"ROADMAP_ACCEPTANCE.md").read_text()
        packages=re.findall(r"^- (WP\d{2}) ",roadmap,re.M)
        gates=re.findall(r"^- (G\d{2}) ",roadmap,re.M)
        self.assertEqual(packages,[f"WP{i:02}" for i in range(1,97)])
        self.assertEqual(gates,[f"G{i:02}" for i in range(1,49)])
        rows=re.findall(r"^\| ((?:WP|G)\d{2}) \| (.*?) \| (Partial|Pending|Conditional|Accepted) \| (.*?) \|$",register,re.M)
        self.assertEqual([row[0] for row in rows],packages+gates)
        self.assertEqual(len(set(row[0] for row in rows)),144)
        receipt=validate_receipt(RECEIPT.read_bytes(),migration_bytes())
        accepted=[row for row in rows if row[2]=="Accepted"]
        g11_rows=[row for row in accepted if row[0] in {receipt["gate"],receipt["package"]}]
        self.assertEqual({row[0] for row in g11_rows},{receipt["gate"],receipt["package"]})
        for identity,_,_,detail in g11_rows:
            with self.subTest(identity=identity):
                self.assertIn("Paper scope",detail)
                self.assertIn(receipt["candidate"][:7],detail)
                self.assertIn("evidence/G11-PAPER-20261228.json",detail)
        # One measurement supports two distinct roadmap categories, not two
        # separate experiments or full project qualification.
        links=[match for row in g11_rows for match in re.findall(
            r"\[receipt\]\((evidence/[^)]+)\)",row[3])]
        self.assertEqual(len(links),2)
        self.assertEqual(set(links),{"evidence/G11-PAPER-20261228.json"})
        for identity,_,_,detail in accepted:
            self.assertIn("scope",detail.lower())
            paths=re.findall(r"\[receipt\]\((evidence/[^)]+)\)",detail)
            self.assertTrue(paths,identity)
            self.assertTrue(all((DOCS/path).is_file() for path in paths),identity)

    def test_receipt_hashes_and_historical_candidate(self):
        receipt=validate_receipt(RECEIPT.read_bytes(),migration_bytes())
        shallow=subprocess.check_output(["git","rev-parse","--is-shallow-repository"],
                                        cwd=ROOT,text=True).strip()=="true"
        candidate=receipt["candidate"]
        exists=subprocess.run(["git","cat-file","-e",candidate+"^{commit}"],cwd=ROOT,
                              capture_output=True).returncode==0
        if shallow and not exists:
            self.skipTest("Historical commit unavailable in shallow checkout; current migration hashes checked")
        self.assertTrue(exists,"Receipt candidate commit must exist")
        subprocess.run(["git","merge-base","--is-ancestor",candidate,"HEAD"],cwd=ROOT,check=True)
        for name,expected in receipt["migration_sha256"].items():
            raw=subprocess.check_output(["git","show",f"{candidate}:database/migrations/{name}"],cwd=ROOT)
            self.assertEqual(sha256(raw).hexdigest(),expected)

    def test_malformed_and_inconsistent_receipts_deny(self):
        original=json.loads(RECEIPT.read_text())
        for field,value in (
            ("candidate","8a0a5b1"),("distinct_cases",9999),("distinct_cases",True),
            ("scope","live"),("result","partial"),("overspend",1),("duplicate_effects",False),
            ("replays_checked",20001),("accepted_reservations",10000),
            ("private_cluster_shutdown_verified",1),("strict_snapshot_mode",False),
            ("elapsed_seconds",0),("cases_per_second",1),
            ("schedule_distribution",{"ABR":10000}),("observed_lock_distribution",{}),
            ("accepted_per_case",{"0":1,"1":9999}),("f11",[]),("isolation",[]),
            ("case_evidence_sha256",{}),
        ):
            with self.subTest(field=field),self.assertRaises(EvidenceError):
                validate_receipt(json.dumps(original|{field:value}).encode(),migration_bytes())
        with self.assertRaises(EvidenceError):
            validate_receipt(RECEIPT.read_bytes().replace(b'"gate": "G11"',b'"gate": "G11", "gate": "G11"'),
                             migration_bytes())
        for malformed in (b'{"gate":NaN}',b'{"elapsed_seconds":0.0005}',
                          b'{"seed":123456789012345678901}',b'[]',b" "*65537):
            with self.subTest(malformed=malformed[:80]),self.assertRaises(EvidenceError):
                validate_receipt(malformed,migration_bytes())
        changed=migration_bytes()
        name=next(iter(changed))
        changed[name]+=b"\n"
        with self.assertRaises(EvidenceError):
            validate_receipt(RECEIPT.read_bytes(),changed)

    def test_lane_hash_mismatch_and_malformed_case_evidence_deny(self):
        receipt=validate_receipt(RECEIPT.read_bytes(),migration_bytes())
        lanes={name:b"{}\n" for name in receipt["case_evidence_sha256"]}
        with self.assertRaisesRegex(EvidenceError,"digest"):
            validate_lanes(receipt,lanes)
        # Rehashing malformed evidence cannot make it a valid case record.
        forged=deepcopy(receipt)
        forged["case_evidence_sha256"]={name:sha256(raw).hexdigest() for name,raw in lanes.items()}
        with self.assertRaisesRegex(EvidenceError,"schema"):
            validate_lanes(forged,lanes)

    @unittest.skipUnless(os.environ.get("AI_QUANT_G11_EVIDENCE_DIR"),
                         "Raw lane evidence is retained locally, not committed")
    def test_complete_local_lane_artifacts(self):
        receipt=validate_receipt(RECEIPT.read_bytes(),migration_bytes())
        root=Path(os.environ["AI_QUANT_G11_EVIDENCE_DIR"])
        lane_bytes={}
        for name in receipt["case_evidence_sha256"]:
            with (root/name).open("rb") as stream:
                lane_bytes[name]=stream.read(64*1024*1024+1)
        validate_lanes(receipt,lane_bytes)
        self.assertTrue(exact_equal(parse_json((root/"f11.json").read_bytes()),receipt["f11"]))
        self.assertTrue(exact_equal(parse_json((root/"isolation.json").read_bytes()),receipt["isolation"]))
        self.assertIn("server stopped",(root/"stop.log").read_text())


    def test_reconciled_admission_concurrency_receipt(self):
        raw = (DOCS/"evidence/G11-PAPER-S08-20261228.json").read_bytes()
        receipt = validate_receipt(raw, migration_bytes(12))
        self.assertIs(receipt["reconciled_admission_mode"], True)
        old = validate_receipt((DOCS/"evidence/G11-PAPER-S07-20261228.json").read_bytes(), migration_bytes(11))
        self.assertEqual(receipt["case_evidence_sha256"], old["case_evidence_sha256"])
        invalid = json.loads(raw)
        for value in (False, 1, None):
            with self.assertRaises(EvidenceError):
                validate_receipt(json.dumps(invalid | {"reconciled_admission_mode":value}).encode(), migration_bytes(12))
        invalid.pop("reconciled_admission_mode")
        with self.assertRaises(EvidenceError):
            validate_receipt(json.dumps(invalid).encode(), migration_bytes(12))

    def test_reconciled_admission_backup_receipt(self):
        receipt = json.loads((DOCS/"evidence/G17-PAPER-S08-20261228.json").read_text())
        self.assertEqual(receipt["gate"], "G17")
        self.assertIn("synthetic local paper quiescent", receipt["scope"])
        self.assertEqual(receipt["result"], "pass")
        self.assertEqual(receipt["rpo_lost_committed_transactions"], 0)
        self.assertEqual(receipt["migration_sha256"], {name:sha256(raw).hexdigest() for name,raw in migration_bytes(12).items()})
        self.assertEqual(len(receipt["snapshots"]),19)
        self.assertEqual(receipt["snapshots"]["reconciled_admission_receipts"]["count"],1)
        self.assertEqual(receipt["post_restore_reconciled_receipt_count"],2)
        for key in ("historical_reconciled_replay_unchanged", "post_restore_reconciled_admission_exactly_once",
                    "restored_admission_acl_separation", "restored_legacy_admission_fenced",
                    "restored_reconciled_admission_fenced", "restored_recovery_scope_unresolved",
                    "source_and_restore_stopped", "tampered_and_truncated_refused"):
            self.assertIs(receipt[key], True)
        self.assertGreater(receipt["rto_seconds"],receipt["gate_ready_seconds"])

    def test_current_disposal_concurrency_and_recovery_receipts(self):
        g11 = validate_receipt((DOCS/"evidence/G11-PAPER-S10-20261228.json").read_bytes(), migration_bytes(13))
        self.assertTrue(g11["reconciled_admission_mode"])
        old = validate_receipt((DOCS/"evidence/G11-PAPER-S08-20261228.json").read_bytes(), migration_bytes(12))
        self.assertEqual(g11["case_evidence_sha256"], old["case_evidence_sha256"])
        recovery = json.loads((DOCS/"evidence/G17-PAPER-S10-20261228.json").read_text())
        self.assertEqual(recovery["migration_sha256"], g11["migration_sha256"])
        self.assertEqual(len(recovery["snapshots"]),25)
        self.assertEqual(recovery["snapshots"]["hypothetical_disposals"]["count"],1)
        self.assertEqual(recovery["rpo_lost_committed_transactions"],0)
        for key in ("historical_hypothetical_disposal_replay_unchanged", "restored_hypothetical_disposal_acl_separation", "restored_hypothetical_disposal_cash_and_basis_exact", "historical_reconciled_replay_unchanged", "restored_recovery_scope_unresolved", "source_and_restore_stopped", "tampered_and_truncated_refused"):
            self.assertIs(recovery[key],True)

    def test_current_concurrency_and_recovery_receipts(self):
        rerun = validate_receipt((DOCS/"evidence/G11-PAPER-S07-20261228.json").read_bytes(), migration_bytes(11))
        prior = validate_receipt(RECEIPT.read_bytes(), migration_bytes())
        self.assertEqual(rerun["case_evidence_sha256"], prior["case_evidence_sha256"])
        recovery = json.loads((DOCS/"evidence/G17-PAPER-20261228.json").read_text())
        self.assertEqual(recovery["gate"], "G17")
        self.assertIn("synthetic local paper", recovery["scope"])
        self.assertEqual(recovery["result"], "pass")
        self.assertEqual(recovery["rpo_lost_committed_transactions"], 0)
        self.assertEqual(len(recovery["snapshots"]), 18)
        self.assertEqual(recovery["candidate"], rerun["candidate"])
        self.assertEqual(recovery["migration_sha256"], rerun["migration_sha256"])
        for key in ("source_and_restore_stopped","tampered_and_truncated_refused",
                    "reconciled_before_entry","unknown_sleeve_remained_fenced",
                    "idempotent_resumed_admission"):
            self.assertIs(recovery[key], True)
        self.assertEqual(recovery["unknown_retained_commitment_aud"],"41")
        self.assertGreater(recovery["rto_seconds"], recovery["gate_ready_seconds"])
        self.assertGreater(recovery["gate_ready_seconds"], 0)


if __name__=="__main__":
    unittest.main()
