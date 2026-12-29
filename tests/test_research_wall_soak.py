"""Local elapsed-time soak observations; no service or real-market access."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep
import unittest
from unittest.mock import patch

from ai_quant.research_soak_fixture import SoakPlan, run_soak_fixture
from ai_quant.research_wall_soak import (
    WallSoakPlan, ClockObservation, WallIncident, start_wall_soak,
    observe_wall_soak, read_wall_soak, WallSoakError,
)

T=datetime(2026,1,1,tzinfo=timezone.utc)
SYNTHETIC=SoakPlan(73,T)
WORKLOAD=run_soak_fixture(SYNTHETIC,expected_plan_sha256=SYNTHETIC.sha256)


def plan(count=3,cadence=2):
    return WallSoakPlan(SYNTHETIC,WORKLOAD.digest,cadence,count,250)


def stamp(ns=1_000_000_000,seconds=0,boot="a"*64):
    return ClockObservation(boot,ns,T+timedelta(seconds=seconds))


class WallSoakTests(unittest.TestCase):
    def test_resumable_exact_cadence_and_independent_checkpoint(self):
        p=plan()
        with TemporaryDirectory() as directory, patch("ai_quant.research_wall_soak.run_soak_fixture",return_value=WORKLOAD):
            path=Path(directory)
            with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(1_100_000_000,.1))):
                first=start_wall_soak(path,p,expected_plan_sha256=p.sha256)
            self.assertEqual(len(first.samples),1)
            self.assertFalse(first.complete)
            self.assertEqual(read_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256),first)
            with patch("ai_quant.research_wall_soak._clock",return_value=stamp(2_000_000_000,1)):
                early=observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
            self.assertEqual(early,first)
            with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(3_000_000_000,2),stamp(3_100_000_000,2.1))):
                second=observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
            self.assertEqual(len(second.samples),2)
            with self.assertRaises(WallSoakError):
                observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
            self.assertEqual(read_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256,
                                           allow_advance=True),second)
            with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(5_000_000_000,4),stamp(5_100_000_000,4.1))):
                last=observe_wall_soak(path,p,expected_checkpoint_sha256=second.checkpoint_sha256)
            self.assertTrue(last.complete)
            self.assertTrue(last.verify())
            self.assertEqual(last.elapsed_ns,4_000_000_000)
            self.assertFalse(last.continuous_uptime_qualified)
            self.assertFalse(last.actual_72h_qualified)
            self.assertFalse(last.actionable)

    def test_missed_reboot_clock_rollback_and_forward_jump_stop(self):
        for clock,reason in (
            (stamp(3_300_000_000,2.3),WallIncident.MISSED_INTERVAL),
            (stamp(1_500_000_000,.5,"b"*64),WallIncident.REBOOT),
            (stamp(900_000_000,.2),WallIncident.MONOTONIC_REGRESSION),
            (stamp(1_500_000_000,-1),WallIncident.WALL_REGRESSION),
            (stamp(1_500_000_000,100),WallIncident.CLOCK_DIVERGENCE),
        ):
            with self.subTest(reason=reason), TemporaryDirectory() as directory, patch(
                    "ai_quant.research_wall_soak.run_soak_fixture",return_value=WORKLOAD):
                p=plan();path=Path(directory)
                with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(1_100_000_000,.1))):
                    first=start_wall_soak(path,p,expected_plan_sha256=p.sha256)
                with patch("ai_quant.research_wall_soak._clock",return_value=clock):
                    result=observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
                self.assertEqual(result.samples[-1].incident,reason)
                self.assertTrue(result.failed)
                self.assertFalse(result.complete)
                self.assertTrue(result.verify())
                self.assertEqual(observe_wall_soak(path,p,expected_checkpoint_sha256=result.checkpoint_sha256),result)

    def test_workload_exception_latches_and_persists_terminal_incident(self):
        p=plan()
        with TemporaryDirectory() as directory:
            path=Path(directory)
            with patch("ai_quant.research_wall_soak.run_soak_fixture",side_effect=RuntimeError("synthetic")):
                with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(1_100_000_000,.1))):
                    first=start_wall_soak(path,p,expected_plan_sha256=p.sha256)
            self.assertTrue(first.failed)
            self.assertTrue(first.verify())
            self.assertEqual(first.samples[0].incident,WallIncident.WORKLOAD_ERROR)
            self.assertEqual(read_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256),first)
            self.assertEqual(observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256),first)
            self.assertIsNone(replace(first,checkpoint_sha256="0"*64).elapsed_ns)

    def test_recover_first_committed_append_after_directory_sync_failure(self):
        import os
        p=plan()
        with TemporaryDirectory() as directory, patch(
                "ai_quant.research_wall_soak.run_soak_fixture",return_value=WORKLOAD):
            path=Path(directory)
            real_sync=os.fsync
            calls=0
            def fail_directory_sync(fd):
                nonlocal calls
                calls+=1
                if calls==2:
                    raise OSError("synthetic directory sync failure")
                return real_sync(fd)
            with patch("ai_quant.research_wall_soak.os.fsync",side_effect=fail_directory_sync):
                with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(1_100_000_000,.1))):
                    with self.assertRaises(WallSoakError):
                        start_wall_soak(path,p,expected_plan_sha256=p.sha256)
            with self.assertRaises(WallSoakError):
                read_wall_soak(path,p,expected_checkpoint_sha256=p.sha256)
            recovered=read_wall_soak(path,p,expected_checkpoint_sha256=p.sha256,allow_advance=True)
            self.assertTrue(recovered.verify())
            self.assertEqual(len(recovered.samples),1)
            self.assertFalse(recovered.complete)

    def test_private_storage_rejects_alias_permissions_and_corrupt_bytes(self):
        import os
        p=plan()
        with TemporaryDirectory() as directory, patch(
                "ai_quant.research_wall_soak.run_soak_fixture",return_value=WORKLOAD):
            path=Path(directory)
            with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(1_100_000_000,.1))):
                first=start_wall_soak(path,p,expected_plan_sha256=p.sha256)
            target=path/"wall-soak.json"
            original=target.read_bytes()
            def read():
                return read_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
            target.chmod(0o644)
            with self.assertRaises(WallSoakError):
                read()
            target.chmod(0o600)
            alias=path/"alias"
            os.link(target,alias)
            with self.assertRaises(WallSoakError):
                read()
            alias.unlink()
            target.write_bytes(original+b" ")
            with self.assertRaises(WallSoakError):
                read()
            target.write_bytes(original)
            self.assertEqual(read(),first)
            target.rename(alias)
            target.symlink_to(alias)
            with self.assertRaises(WallSoakError):
                read()

    def test_failed_replace_preserves_prior_checkpoint_and_resume_is_exact(self):
        p=plan()
        with TemporaryDirectory() as directory, patch(
                "ai_quant.research_wall_soak.run_soak_fixture",return_value=WORKLOAD):
            path=Path(directory)
            with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(1_100_000_000,.1))):
                first=start_wall_soak(path,p,expected_plan_sha256=p.sha256)
            target=path/"wall-soak.json"
            initial=target.read_bytes()
            clocks=(stamp(3_000_000_000,2),stamp(3_100_000_000,2.1))
            with patch("ai_quant.research_wall_soak.os.replace",side_effect=OSError("synthetic failure")):
                with patch("ai_quant.research_wall_soak._clock",side_effect=clocks):
                    with self.assertRaises(WallSoakError):
                        observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
            self.assertEqual(target.read_bytes(),initial)
            self.assertEqual(list(path.glob(".wall-soak-*.tmp")),[])
            with patch("ai_quant.research_wall_soak._clock",side_effect=clocks):
                second=observe_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256)
            self.assertEqual(len(second.samples),2)
            self.assertEqual(read_wall_soak(path,p,expected_checkpoint_sha256=first.checkpoint_sha256,
                                           allow_advance=True),second)

    def test_overrun_is_a_terminal_incident(self):
        p=plan(count=2,cadence=3)
        with TemporaryDirectory() as directory, patch(
                "ai_quant.research_wall_soak.run_soak_fixture",return_value=WORKLOAD):
            with patch("ai_quant.research_wall_soak._clock",side_effect=(stamp(),stamp(5_000_000_000,4))):
                receipt=start_wall_soak(Path(directory),p,expected_plan_sha256=p.sha256)
            self.assertTrue(receipt.failed)
            self.assertEqual(receipt.samples[0].incident,WallIncident.WORKLOAD_OVERRUN)
            self.assertTrue(receipt.verify())

    def test_real_bounded_elapsed_seconds_not_simulated_time(self):
        # Python's branch tracer materially changes the workload's elapsed
        # time. Execute the original three-second real-clock contract in an
        # isolated interpreter, with the same pinned workload and no tracer.
        source=Path(__file__).resolve().parents[1]/"src"
        script=r"""
import json,sys
from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns,sleep
sys.path.insert(0,sys.argv[1])
from ai_quant.research_soak_fixture import SoakPlan
from ai_quant.research_wall_soak import WallSoakPlan,start_wall_soak,observe_wall_soak
work=SoakPlan(73,datetime(2026,1,1,tzinfo=timezone.utc))
plan=WallSoakPlan(work,sys.argv[2],3,2,250)
with TemporaryDirectory() as directory:
    path=Path(directory)
    first=start_wall_soak(path,plan,expected_plan_sha256=plan.sha256)
    if first.failed:
        raise RuntimeError("Initial real-clock fixture failed: "+first.samples[0].incident.value)
    due=first.samples[0].start.monotonic_ns+3_000_000_000
    sleep(max(0,(due-monotonic_ns())/1_000_000_000))
    second=observe_wall_soak(path,plan,expected_checkpoint_sha256=first.checkpoint_sha256)
    print(json.dumps({"complete":second.complete,"elapsed_ns":second.elapsed_ns,
        "actual_72h_qualified":second.actual_72h_qualified,
        "workload_digest":second.samples[-1].workload_digest}))
"""
        result=subprocess.run([sys.executable,"-I","-c",script,str(source),WORKLOAD.digest],
            env={"PATH":os.defpath,"LC_ALL":"C"}, capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)
        receipt=json.loads(result.stdout)
        self.assertTrue(receipt["complete"])
        self.assertGreaterEqual(receipt["elapsed_ns"],3_000_000_000)
        self.assertLess(receipt["elapsed_ns"],3_250_000_001)
        self.assertFalse(receipt["actual_72h_qualified"])
        self.assertEqual(receipt["workload_digest"],WORKLOAD.digest)
