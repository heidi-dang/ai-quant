"""Read-only synthetic PAPER/DEMO environment isolation tuple contract (WP42).

A fixture compares independently pinned exact data declarations. Route kinds
are inert symbolic labels, not addresses, clients, endpoint allowlists or
transport configuration. Credential classes and references are invented
mock identities, never key material. A matching tuple is not authorization
for exchange demo or live execution, and is not evidence of deployed network,
database, process or account isolation. No access, request or mutation occurs.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
import hmac
import re

from ai_quant.contracts import canonical_hash
from ai_quant.domain import Environment, Scope, utc_time

_FIXTURE = re.compile(r"fixture-[a-z0-9][a-z0-9-]{0,47}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_AGE = timedelta(seconds=60)
_MAX_LIFETIME = timedelta(days=1)
_ENVIRONMENTS = (Environment.PAPER, Environment.DEMO)


def _fixture_id(value: str) -> None:
    if type(value) is not str or _FIXTURE.fullmatch(value) is None:
        raise ValueError("Only bounded invented fixture identifiers are accepted")


def _digest(value: str) -> None:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ValueError("Explicit lowercase SHA-256 fixture evidence required")


def _scope(value: Scope) -> None:
    if type(value) is not Scope:
        raise TypeError("Explicit typed scope required")
    _fixture_id(value.sleeve)


def _scope_wire(value: Scope) -> dict:
    return {"environment": value.environment.value, "sleeve": value.sleeve}


class CredentialClass(Enum):
    PAPER_MOCK = "paper-mock"
    DEMO_MOCK = "demo-mock"
    UNQUALIFIED = "unqualified-mock-class"


class RouteKind(Enum):
    PAPER_LOCAL = "symbolic-local-paper"
    DEMO_SEPARATE = "symbolic-isolated-demo"
    DEMO_SHARED_HOST = "symbolic-shared-host-demo"
    UNQUALIFIED = "unqualified-symbolic-route"


@dataclass(frozen=True, slots=True)
class FixtureBinding:
    """Untrusted tuple observation: even contradictory fixture labels are data.

    Every scope is explicit, including the scope of each individual resource.
    An absent simulated flag is represented by None, never an implicit default.
    Environment labels outside PAPER/DEMO can describe a mismatch but cannot
    be approved or create a route. No endpoint or credential material exists.
    """

    scope: Scope
    account_scope: Scope
    account_id: str
    database_scope: Scope
    database_namespace: str
    route_scope: Scope
    route_id: str
    route_kind: RouteKind
    credential_scope: Scope
    credential_id: str
    credential_class: CredentialClass
    simulated: bool | None

    def __post_init__(self) -> None:
        for scope in (self.scope, self.account_scope, self.database_scope,
                      self.route_scope, self.credential_scope):
            _scope(scope)
        for identity in (self.account_id, self.database_namespace, self.route_id, self.credential_id):
            _fixture_id(identity)
        if type(self.route_kind) is not RouteKind or type(self.credential_class) is not CredentialClass:
            raise TypeError("Explicit symbolic route and mock credential classes required")
        if self.simulated is not None and type(self.simulated) is not bool:
            raise TypeError("Simulation flag must be an explicit boolean or absent")

    def to_dict(self) -> dict:
        return {"scope": _scope_wire(self.scope),
                "account_scope": _scope_wire(self.account_scope), "account_id": self.account_id,
                "database_scope": _scope_wire(self.database_scope), "database_namespace": self.database_namespace,
                "route_scope": _scope_wire(self.route_scope), "route_id": self.route_id,
                "route_kind": self.route_kind.value, "credential_scope": _scope_wire(self.credential_scope),
                "credential_id": self.credential_id, "credential_class": self.credential_class.value,
                "simulated": self.simulated}

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version": 1, "kind": "synthetic-isolation-binding",
                              "binding": self.to_dict()})


def _validate_approved(binding: FixtureBinding, environment: Environment) -> None:
    if type(binding) is not FixtureBinding or binding.scope.environment is not environment:
        raise ValueError("Approved binding must use its exact PAPER or DEMO environment")
    if (binding.account_scope != binding.scope or binding.database_scope != binding.scope
            or binding.route_scope != binding.scope or binding.credential_scope != binding.scope):
        raise ValueError("Approved resource scope must match its binding scope")
    prefix = f"fixture-{environment.value}-"
    for role, identity in (("account", binding.account_id), ("db", binding.database_namespace),
                          ("route", binding.route_id), ("mock", binding.credential_id)):
        role_prefix = prefix + role + "-"
        if not identity.startswith(role_prefix) or identity == role_prefix:
            raise ValueError("Approved resource namespace must match its explicit fixture role and environment")
    if environment is Environment.PAPER:
        routes = (RouteKind.PAPER_LOCAL,)
        credential_class = CredentialClass.PAPER_MOCK
    else:
        routes = (RouteKind.DEMO_SEPARATE, RouteKind.DEMO_SHARED_HOST)
        credential_class = CredentialClass.DEMO_MOCK
    if (binding.route_kind not in routes or binding.credential_class is not credential_class
            or binding.simulated is not True):
        raise ValueError("Approved symbolic route, mock credential class and simulation flag must agree")


@dataclass(frozen=True, slots=True)
class IsolationManifest:
    """Explicit fixture policy preimage, independently pinned by its caller."""

    schema_version: int
    manifest_id: str
    revision: int
    issued_at: datetime
    expires_at: datetime
    paper: FixtureBinding
    demo: FixtureBinding
    evidence_digest: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("Unsupported isolation manifest schema")
        _fixture_id(self.manifest_id)
        if type(self.revision) is not int or not 1 <= self.revision <= 2**63-1:
            raise ValueError("Explicit bounded manifest revision required")
        _digest(self.evidence_digest)
        issued, expires = map(utc_time, (self.issued_at, self.expires_at))
        if not timedelta(0) < expires-issued <= _MAX_LIFETIME:
            raise ValueError("Bounded manifest evidence lifetime required")
        object.__setattr__(self, "issued_at", issued)
        object.__setattr__(self, "expires_at", expires)
        # The role/environment-specific namespaces are disjoint by construction.
        # Labels alone cannot establish physical isolation on a deployed host.
        _validate_approved(self.paper, Environment.PAPER)
        _validate_approved(self.demo, Environment.DEMO)
        if self.evidence_digest in (self.paper.digest,self.demo.digest):
            raise ValueError("Manifest evidence must be independent of its binding preimages")

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version": self.schema_version, "kind": "synthetic-isolation-manifest",
            "manifest_id": self.manifest_id, "revision": self.revision,
            "issued_at": self.issued_at, "expires_at": self.expires_at,
            "paper": self.paper.to_dict(), "demo": self.demo.to_dict(),
            "evidence_digest": self.evidence_digest})


@dataclass(frozen=True, slots=True)
class ObservedBinding:
    manifest_digest: str
    binding: FixtureBinding
    observed_at: datetime
    evidence_digest: str

    def __post_init__(self) -> None:
        _digest(self.manifest_digest)
        _digest(self.evidence_digest)
        if type(self.binding) is not FixtureBinding:
            raise TypeError("Explicit observed fixture binding required")
        object.__setattr__(self, "observed_at", utc_time(self.observed_at))

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version": 1, "kind": "synthetic-isolation-observation",
                              "manifest_digest": self.manifest_digest, "binding": self.binding.to_dict(),
                              "observed_at": self.observed_at, "evidence_digest": self.evidence_digest})


class IsolationReason(Enum):
    PIN_MISMATCH = "independent-pin-mismatch"
    EVIDENCE_ALIAS = "independent-evidence-alias"
    STALE_OR_FUTURE = "stale-or-future-evidence"
    SCOPE_MISMATCH = "scope-mismatch"
    ACCOUNT_MISMATCH = "account-mismatch"
    DATABASE_MISMATCH = "database-namespace-mismatch"
    ROUTE_MISMATCH = "symbolic-route-mismatch"
    CREDENTIAL_MISMATCH = "mock-credential-mismatch"
    SIMULATION_FLAG_MISMATCH = "simulation-flag-mismatch"


@dataclass(frozen=True, slots=True)
class IsolationReceipt:
    expected_scope: Scope
    manifest_digest: str
    observation_digest: str
    checked_at: datetime
    reasons: tuple[IsolationReason, ...]
    expected_manifest_digest: str
    expected_observation_digest: str
    transport_attempted: bool = field(default=False, init=False)
    submit_authorized: bool = field(default=False, init=False)
    deployed_isolation_qualified: bool = field(default=False, init=False)

    @property
    def digest(self) -> str:
        return canonical_hash({"schema_version": 1, "kind": "synthetic-isolation-receipt",
            "expected_scope": _scope_wire(self.expected_scope), "manifest_digest": self.manifest_digest,
            "observation_digest": self.observation_digest, "expected_manifest_digest": self.expected_manifest_digest,
            "expected_observation_digest": self.expected_observation_digest, "checked_at": self.checked_at,
            "reasons": [reason.value for reason in self.reasons], "fixture_matches": self.fixture_matches,
            "incident": self.incident, "transport_attempted": False, "submit_authorized": False,
            "deployed_isolation_qualified": False})

    @property
    def fixture_matches(self) -> bool:
        # A detached receipt must not report success if its own pin evidence
        # contradicts itself. The full evaluator still needs to be reproduced
        # to establish that the supplied reasons are complete.
        pins=(self.manifest_digest,self.observation_digest,
              self.expected_manifest_digest,self.expected_observation_digest)
        return (type(self.reasons) is tuple and not self.reasons
                and all(type(pin) is str and _DIGEST.fullmatch(pin) is not None for pin in pins)
                and hmac.compare_digest(self.manifest_digest,self.expected_manifest_digest)
                and hmac.compare_digest(self.observation_digest,self.expected_observation_digest))

    @property
    def incident(self) -> bool:
        """Synthetic incident indicator, not a report of a real request."""
        return not self.fixture_matches


def assess_isolation(manifest: IsolationManifest, observation: ObservedBinding, *,
                     expected_scope: Scope, expected_manifest_digest: str,
                     expected_observation_digest: str, now: datetime) -> IsolationReceipt:
    """Compare the complete independently pinned symbolic tuple and deny mismatches.

    No actual request path is present, including on a successful fixture
    match. Independent manifest and observation evidence remain asserted,
    not authenticated; real deployment isolation needs separate qualification.
    """
    if type(manifest) is not IsolationManifest or type(observation) is not ObservedBinding:
        raise TypeError("Explicit synthetic isolation manifest and observation required")
    _scope(expected_scope)
    if expected_scope.environment not in _ENVIRONMENTS:
        raise ValueError("Expected scope must explicitly be PAPER or DEMO")
    _digest(expected_manifest_digest)
    _digest(expected_observation_digest)
    checked = utc_time(now)
    actual_manifest_digest = manifest.digest
    actual_observation_digest = observation.digest
    approved = manifest.paper if expected_scope.environment is Environment.PAPER else manifest.demo
    binding = observation.binding
    reasons = set()
    if (not hmac.compare_digest(actual_manifest_digest, expected_manifest_digest)
            or not hmac.compare_digest(actual_observation_digest, expected_observation_digest)
            or not hmac.compare_digest(observation.manifest_digest, actual_manifest_digest)):
        reasons.add(IsolationReason.PIN_MISMATCH)
    if observation.evidence_digest in (manifest.evidence_digest, actual_manifest_digest, manifest.paper.digest,
                                       manifest.demo.digest, binding.digest):
        reasons.add(IsolationReason.EVIDENCE_ALIAS)
    if (not manifest.issued_at <= observation.observed_at <= checked < manifest.expires_at
            or checked-observation.observed_at > _MAX_AGE):
        reasons.add(IsolationReason.STALE_OR_FUTURE)
    if approved.scope != expected_scope or binding.scope != expected_scope:
        reasons.add(IsolationReason.SCOPE_MISMATCH)
    if (binding.account_scope, binding.account_id) != (approved.account_scope, approved.account_id):
        reasons.add(IsolationReason.ACCOUNT_MISMATCH)
    if (binding.database_scope, binding.database_namespace) != (approved.database_scope, approved.database_namespace):
        reasons.add(IsolationReason.DATABASE_MISMATCH)
    if (binding.route_scope, binding.route_id, binding.route_kind) != (
            approved.route_scope, approved.route_id, approved.route_kind):
        reasons.add(IsolationReason.ROUTE_MISMATCH)
    if (binding.credential_scope, binding.credential_id, binding.credential_class) != (
            approved.credential_scope, approved.credential_id, approved.credential_class):
        reasons.add(IsolationReason.CREDENTIAL_MISMATCH)
    if binding.simulated is not True:
        reasons.add(IsolationReason.SIMULATION_FLAG_MISMATCH)
    ordered = tuple(reason for reason in IsolationReason if reason in reasons)
    return IsolationReceipt(expected_scope, actual_manifest_digest, actual_observation_digest, checked,
                            ordered, expected_manifest_digest, expected_observation_digest)



def verify_isolation_receipt(receipt: IsolationReceipt, manifest: IsolationManifest,
                             observation: ObservedBinding, *, expected_scope: Scope,
                             expected_manifest_digest: str, expected_observation_digest: str,
                             expected_receipt_digest: str, now: datetime) -> bool:
    """Reproduce a detached fixture receipt against independently pinned inputs.

    A matching digest alone is insufficient: recompute every scope, resource,
    time, flag and denial reason from the original manifest and observation.
    This verifies faithful synthetic reporting, including denied receipts; it
    never authenticates the declarations or qualifies actual deployment.
    """
    _digest(expected_receipt_digest)
    if type(receipt) is not IsolationReceipt:
        return False
    recomputed=assess_isolation(manifest,observation,expected_scope=expected_scope,
        expected_manifest_digest=expected_manifest_digest,
        expected_observation_digest=expected_observation_digest,now=now)
    if receipt != recomputed:
        return False
    try:
        return (hmac.compare_digest(recomputed.digest,expected_receipt_digest)
                and hmac.compare_digest(receipt.digest,expected_receipt_digest))
    except (TypeError,ValueError,OverflowError):
        return False
