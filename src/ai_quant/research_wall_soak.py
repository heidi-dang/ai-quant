"""Private resumable actual-elapsed synthetic soak observations (WP63/G22).

One local synchronous sample per call; no scheduler, service, trading,
network, or 72-hour/30-day run. The workload itself simulates 72 virtual
hours. Actual sample spacing uses Linux monotonic time, boot identity and
UTC observations, never the simulated clock. A coherent file is not
authenticated time or continuous uptime: a suspended process, a hostile
local owner, or a short incident between samples may escape detection.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from time import monotonic_ns
from uuid import UUID, uuid4

from ai_quant.contracts import canonical_hash, canonical_json
from ai_quant.domain import utc_time
from ai_quant.research_soak_fixture import SoakPlan, run_soak_fixture

_NANO=1_000_000_000
_DRIFT_NS=_NANO
_MAX_SAMPLES=289
_MAX_FILE=512*1024
_DIGEST=re.compile(r"[0-9a-f]{64}")
_FILE="wall-soak.json"
_LOCK=".wall-soak.lock"


class WallSoakError(RuntimeError):
    """Private checkpoint unavailable, inconsistent or concurrently busy."""


class WallIncident(Enum):
    MISSED_INTERVAL="missed-interval"
    REBOOT="boot-identity-changed"
    MONOTONIC_REGRESSION="monotonic-clock-regression"
    WALL_REGRESSION="wall-clock-regression"
    CLOCK_DIVERGENCE="wall-monotonic-divergence"
    WORKLOAD_OVERRUN="workload-overran-cadence"
    WORKLOAD_MISMATCH="workload-did-not-match-pin"
    WORKLOAD_ERROR="workload-error"


def _digest(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _integer(value,minimum,maximum):
    if type(value) is not int or not minimum<=value<=maximum:
        raise ValueError("Explicit bounded integer required")


@dataclass(frozen=True,slots=True)
class WallSoakPlan:
    workload: SoakPlan
    expected_workload_sha256: str
    cadence_seconds: int
    sample_count: int
    grace_ms: int

    def __post_init__(self):
        if type(self.workload) is not SoakPlan or not _digest(self.expected_workload_sha256):
            raise ValueError("Explicit pinned synthetic workload required")
        _integer(self.cadence_seconds,1,3600)
        _integer(self.sample_count,2,_MAX_SAMPLES)
        _integer(self.grace_ms,0,self.cadence_seconds*500)
        if (self.sample_count-1)*self.cadence_seconds>72*3600:
            raise ValueError("Bounded elapsed observation horizon required")

    @property
    def sha256(self):
        return canonical_hash({"kind":"actual-elapsed-synthetic-soak-plan-v1",
            "workload_plan":self.workload.sha256,"workload_receipt":self.expected_workload_sha256,
            "cadence_seconds":self.cadence_seconds,"sample_count":self.sample_count,
            "grace_ms":self.grace_ms,"clock_drift_limit_ns":_DRIFT_NS})


@dataclass(frozen=True,slots=True)
class ClockObservation:
    boot_digest: str
    monotonic_ns: int
    wall_at: datetime

    def __post_init__(self):
        if not _digest(self.boot_digest):
            raise ValueError("Explicit boot identity digest required")
        _integer(self.monotonic_ns,0,2**63-1)
        object.__setattr__(self,"wall_at",utc_time(self.wall_at))


def _clock():
    # Retain only a digest of the kernel's boot UUID, not the identifier.
    raw=Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    parsed=UUID(raw)
    if parsed.int==0 or str(parsed)!=raw:
        raise WallSoakError("Canonical kernel boot identity unavailable")
    return ClockObservation(sha256(raw.encode("ascii")).hexdigest(),monotonic_ns(),
                            datetime.now(timezone.utc))


def _clock_body(value):
    return {"boot_digest":value.boot_digest,"monotonic_ns":value.monotonic_ns,"wall_at":value.wall_at}


@dataclass(frozen=True,slots=True)
class WallSample:
    index: int
    start: ClockObservation
    end: ClockObservation | None
    incident: WallIncident | None
    workload_digest: str | None
    workload_passed: bool | None
    invariant_checks: int | None
    invariant_failures: int | None
    previous_digest: str
    digest: str


def _sample_body(sample):
    return {"index":sample.index,"start":_clock_body(sample.start),
            "end":None if sample.end is None else _clock_body(sample.end),
            "incident":None if sample.incident is None else sample.incident.value,
            "workload_digest":sample.workload_digest,"workload_passed":sample.workload_passed,
            "invariant_checks":sample.invariant_checks,"invariant_failures":sample.invariant_failures,
            "previous_digest":sample.previous_digest}


def _sample_digest(sample):
    return canonical_hash({"kind":"actual-elapsed-synthetic-soak-sample-v1",**_sample_body(sample)})


def _elapsed_wall_ns(delta):
    return (delta.days*86400+delta.seconds)*_NANO+delta.microseconds*1000


def _clock_fault(before,after):
    if before.boot_digest!=after.boot_digest:
        return WallIncident.REBOOT
    delta=after.monotonic_ns-before.monotonic_ns
    if delta<0:
        return WallIncident.MONOTONIC_REGRESSION
    wall=_elapsed_wall_ns(after.wall_at-before.wall_at)
    if wall<0:
        return WallIncident.WALL_REGRESSION
    if abs(wall-delta)>_DRIFT_NS:
        return WallIncident.CLOCK_DIVERGENCE
    return None


def _start_fault(plan,previous,start):
    if not previous:
        return None
    fault=_clock_fault(previous[-1].end,start)
    if fault is not None:
        return fault
    fault=_clock_fault(previous[0].start,start)
    if fault is not None:
        return fault
    due=previous[0].start.monotonic_ns+len(previous)*plan.cadence_seconds*_NANO
    if start.monotonic_ns>due+plan.grace_ms*1_000_000:
        return WallIncident.MISSED_INTERVAL
    return None


def _early(plan,previous,start):
    return bool(previous) and start.monotonic_ns<(
        previous[0].start.monotonic_ns+len(previous)*plan.cadence_seconds*_NANO)


def _end_fault(plan,start,end,workload_digest,passed,checks,failures):
    fault=_clock_fault(start,end)
    if fault is not None:
        return fault
    if end.monotonic_ns-start.monotonic_ns>plan.cadence_seconds*_NANO:
        return WallIncident.WORKLOAD_OVERRUN
    if all(value is None for value in (workload_digest,passed,checks,failures)):
        return WallIncident.WORKLOAD_ERROR
    if (workload_digest!=plan.expected_workload_sha256 or passed is not True
            or type(checks) is not int or checks!=4680 or failures!=0):
        return WallIncident.WORKLOAD_MISMATCH
    return None


@dataclass(frozen=True,slots=True)
class WallSoakReceipt:
    plan: WallSoakPlan
    samples: tuple[WallSample,...]
    checkpoint_sha256: str

    @property
    def failed(self):
        return bool(self.samples) and self.samples[-1].incident is not None

    @property
    def complete(self):
        return self.verify() and not self.failed and len(self.samples)==self.plan.sample_count

    @property
    def elapsed_ns(self):
        # No comparable elapsed time is asserted across boots or monotonic
        # regression; this measures first-to-last sample START, not work time.
        if not self.verify():
            return None
        first=self.samples[0].start
        if any(row.start.boot_digest!=first.boot_digest or row.incident in
                (WallIncident.REBOOT,WallIncident.MONOTONIC_REGRESSION) for row in self.samples):
            return None
        return self.samples[-1].start.monotonic_ns-first.monotonic_ns

    @property
    def continuous_uptime_qualified(self):
        return False

    @property
    def actual_72h_qualified(self):
        return False

    @property
    def actionable(self):
        return False

    def verify(self):
        if (type(self.plan) is not WallSoakPlan or type(self.samples) is not tuple
                or not 1<=len(self.samples)<=self.plan.sample_count or not _digest(self.checkpoint_sha256)):
            return False
        previous=()
        digest=self.plan.sha256
        for index,row in enumerate(self.samples):
            if (type(row) is not WallSample or type(row.index) is not int or row.index!=index
                    or type(row.start) is not ClockObservation or row.previous_digest!=digest
                    or not _digest(row.digest) or (previous and previous[-1].incident is not None)):
                return False
            try:
                fault=_start_fault(self.plan,previous,row.start)
                if fault is not None:
                    if any(value is not None for value in (row.end,row.workload_digest,row.workload_passed,
                                                           row.invariant_checks,row.invariant_failures)):
                        return False
                else:
                    if _early(self.plan,previous,row.start) or type(row.end) is not ClockObservation:
                        return False
                    values=(row.workload_digest,row.workload_passed,row.invariant_checks,row.invariant_failures)
                    if not all(value is None for value in values) and (
                            not _digest(row.workload_digest) or type(row.workload_passed) is not bool
                            or type(row.invariant_checks) is not int or not 0<=row.invariant_checks<=1_000_000
                            or type(row.invariant_failures) is not int
                            or not 0<=row.invariant_failures<=row.invariant_checks):
                        return False
                    fault=_end_fault(self.plan,row.start,row.end,row.workload_digest,row.workload_passed,
                                     row.invariant_checks,row.invariant_failures)
                if row.incident is not fault or row.digest!=_sample_digest(row):
                    return False
            except (TypeError,ValueError,OverflowError):
                return False
            previous=(*previous,row)
            digest=row.digest
        return digest==self.checkpoint_sha256


def _take(plan,previous,start):
    fault=_start_fault(plan,previous,start)
    prior=previous[-1].digest if previous else plan.sha256
    if fault is not None:
        row=WallSample(len(previous),start,None,fault,None,None,None,None,prior,"")
    else:
        try:
            workload=run_soak_fixture(plan.workload,expected_plan_sha256=plan.workload.sha256)
            digest,passed,checks,failures=(workload.digest,workload.passed,workload.invariant_checks,
                                           workload.invariant_failures)
            if (not _digest(digest) or type(passed) is not bool or type(checks) is not int
                    or not 0<=checks<=1_000_000 or type(failures) is not int or not 0<=failures<=checks):
                raise ValueError("Malformed workload receipt")
        except Exception:
            # An observation failed; retain only a bounded incident, never exception text.
            digest=passed=checks=failures=None
        end=_clock()
        fault=_end_fault(plan,start,end,digest,passed,checks,failures)
        row=WallSample(len(previous),start,end,fault,digest,passed,checks,failures,prior,"")
    return WallSample(row.index,row.start,row.end,row.incident,row.workload_digest,row.workload_passed,
                      row.invariant_checks,row.invariant_failures,row.previous_digest,_sample_digest(row))


def _encode(receipt):
    return canonical_json({"schema_version":1,"plan_sha256":receipt.plan.sha256,
        "samples":[{**_sample_body(row),"digest":row.digest} for row in receipt.samples],
        "checkpoint_sha256":receipt.checkpoint_sha256})


def _fields(value,keys):
    if type(value) is not dict or set(value)!=set(keys):
        raise WallSoakError("Unexpected wall-soak checkpoint schema")


def _parse_clock(value):
    _fields(value,("boot_digest","monotonic_ns","wall_at"))
    if type(value["wall_at"]) is not str:
        raise WallSoakError("Expected exact UTC clock observation")
    return ClockObservation(value["boot_digest"],value["monotonic_ns"],
                            datetime.fromisoformat(value["wall_at"]))


def _decode(raw,plan):
    if type(raw) is not bytes or not 0<len(raw)<=_MAX_FILE:
        raise WallSoakError("Wall-soak checkpoint outside supported size")
    try:
        value=json.loads(raw)
        _fields(value,("schema_version","plan_sha256","samples","checkpoint_sha256"))
        if (type(value["schema_version"]) is not int or value["schema_version"]!=1
                or value["plan_sha256"]!=plan.sha256 or type(value["samples"]) is not list
                or not 1<=len(value["samples"])<=plan.sample_count):
            raise WallSoakError("Checkpoint plan or sample bound mismatch")
        rows=[]
        for row in value["samples"]:
            _fields(row,("index","start","end","incident","workload_digest","workload_passed",
                         "invariant_checks","invariant_failures","previous_digest","digest"))
            rows.append(WallSample(row["index"],_parse_clock(row["start"]),
                None if row["end"] is None else _parse_clock(row["end"]),
                None if row["incident"] is None else WallIncident(row["incident"]),
                row["workload_digest"],row["workload_passed"],row["invariant_checks"],
                row["invariant_failures"],row["previous_digest"],row["digest"]))
        receipt=WallSoakReceipt(plan,tuple(rows),value["checkpoint_sha256"])
        if not receipt.verify() or _encode(receipt)!=raw:
            raise WallSoakError("Checkpoint preimage or digest mismatch")
        return receipt
    except (ValueError,TypeError,RecursionError,OverflowError) as error:
        raise WallSoakError("Invalid wall-soak checkpoint") from error


def _private_file(fd,max_bytes):
    info=os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
            or stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1 or info.st_size>max_bytes):
        raise WallSoakError("Expected bounded private owner-only regular file")


@contextmanager
def _locked(directory):
    path=Path(directory)
    if not path.is_absolute() or path.resolve()!=path:
        raise WallSoakError("Explicit canonical private directory required")
    dfd=None;lock=None
    try:
        dfd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        info=os.fstat(dfd)
        if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
            raise WallSoakError("Private wall-soak directory must be mode 0700")
        lock=os.open(_LOCK,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600,dir_fd=dfd)
        _private_file(lock,0)
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        link=os.stat(_LOCK,dir_fd=dfd,follow_symlinks=False)
        if (link.st_dev,link.st_ino)!=(os.fstat(lock).st_dev,os.fstat(lock).st_ino):
            raise WallSoakError("Wall-soak lock identity changed")
        yield dfd
    except OSError as error:
        raise WallSoakError("Private wall-soak storage unavailable or busy") from error
    finally:
        if lock is not None:
            os.close(lock)
        if dfd is not None:
            os.close(dfd)


def _read(dfd,plan):
    fd=os.open(_FILE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=dfd)
    try:
        _private_file(fd,_MAX_FILE)
        with os.fdopen(os.dup(fd),"rb") as file:
            raw=file.read(_MAX_FILE+1)
        return _decode(raw,plan)
    finally:
        os.close(fd)


def _write(dfd,receipt):
    raw=_encode(receipt)
    if not receipt.verify() or len(raw)>_MAX_FILE:
        raise WallSoakError("Refuse invalid wall-soak receipt")
    name=".wall-soak-"+uuid4().hex+".tmp"
    fd=None;created=False
    try:
        fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dfd)
        created=True
        with os.fdopen(os.dup(fd),"wb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        _private_file(fd,_MAX_FILE)
        os.replace(name,_FILE,src_dir_fd=dfd,dst_dir_fd=dfd)
        created=False
        os.fsync(dfd)
    finally:
        if fd is not None:
            os.close(fd)
        if created:
            os.unlink(name,dir_fd=dfd)


def start_wall_soak(directory,plan,*,expected_plan_sha256):
    """Create the first actual observation in an existing private directory."""
    if type(plan) is not WallSoakPlan or expected_plan_sha256!=plan.sha256:
        raise WallSoakError("Independent wall-soak plan pin mismatch")
    with _locked(directory) as dfd:
        try:
            os.stat(_FILE,dir_fd=dfd,follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise WallSoakError("Wall-soak checkpoint already exists")
        row=_take(plan,(),_clock())
        receipt=WallSoakReceipt(plan,(row,),row.digest)
        _write(dfd,receipt)
        return receipt


def read_wall_soak(directory,plan,*,expected_checkpoint_sha256,allow_advance=False):
    """Read a verified exact checkpoint; optionally recover one durable append.

    Recovery of an interrupted return accepts one subsequent sample only when
    the independently supplied pin matches the retained immediate prefix, or
    the original plan pin for a single first committed observation.
    """
    if type(plan) is not WallSoakPlan or not _digest(expected_checkpoint_sha256) or type(allow_advance) is not bool:
        raise WallSoakError("Explicit independent checkpoint pin required")
    with _locked(directory) as dfd:
        receipt=_read(dfd,plan)
        if receipt.checkpoint_sha256!=expected_checkpoint_sha256 and not (
                allow_advance and (
                    (len(receipt.samples)==1 and expected_checkpoint_sha256==plan.sha256)
                    or (len(receipt.samples)>1 and receipt.samples[-2].digest==expected_checkpoint_sha256))):
            raise WallSoakError("Checkpoint pin mismatch")
        return receipt


def observe_wall_soak(directory,plan,*,expected_checkpoint_sha256):
    """Resume one bounded observation; early or terminal calls make no write."""
    if type(plan) is not WallSoakPlan or not _digest(expected_checkpoint_sha256):
        raise WallSoakError("Explicit independent checkpoint pin required")
    with _locked(directory) as dfd:
        receipt=_read(dfd,plan)
        if receipt.checkpoint_sha256!=expected_checkpoint_sha256:
            raise WallSoakError("Checkpoint pin mismatch")
        if receipt.complete or receipt.failed:
            return receipt
        start=_clock()
        if _start_fault(plan,receipt.samples,start) is None and _early(plan,receipt.samples,start):
            return receipt
        row=_take(plan,receipt.samples,start)
        updated=WallSoakReceipt(plan,(*receipt.samples,row),row.digest)
        _write(dfd,updated)
        return updated
