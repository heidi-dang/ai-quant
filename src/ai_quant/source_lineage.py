"""Pure synthetic lineage quarantine fixture, not an external rights registry.

Callers declare every required purpose and parent explicitly. A missing,
revoked, expired, mismatched or otherwise denied current assertion quarantines
the relevant artifact and its descendants. This does not authenticate lineage,
modify a dataset, delete evidence, authorize training or enable external input.
"""

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import re

from ai_quant.domain import utc_time
from ai_quant.source_policy import RightsRecord, RightsRequest, evaluate_source_rights


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def _identifier(value: str) -> None:
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError("Invalid fixture lineage identity")


@dataclass(frozen=True, slots=True)
class LineageArtifact:
    artifact_id: str
    parents: tuple[str, ...]
    rights: tuple[RightsRequest, ...]

    def __post_init__(self) -> None:
        _identifier(self.artifact_id)
        if type(self.parents) is not tuple or type(self.rights) is not tuple:
            raise TypeError("Immutable parent and rights tuples required")
        for parent in self.parents:
            _identifier(parent)
        if len(set(self.parents)) != len(self.parents):
            raise ValueError("Duplicate lineage parent")
        if any(type(right) is not RightsRequest for right in self.rights):
            raise TypeError("Validated rights requests required")
        if len(set(self.rights)) != len(self.rights):
            raise ValueError("Duplicate lineage right")


def quarantine_artifacts(
    artifacts: tuple[LineageArtifact, ...],
    current: tuple[RightsRecord, ...],
    *,
    checked_at: datetime,
) -> tuple[str, ...]:
    """Return deterministic quarantine IDs; reject incomplete/ambiguous graphs.

    The current snapshot is independently provided for this fixture only;
    no historical record is selected and duplicate scope/purpose assertions are
    rejected. Unknown or denied rights do not authorize even an isolated root.
    Rights bound to a model propagate to descendants, not unrelated siblings.
    A trusted caller must bind every required source/purpose at the correct
    node; this function cannot prove that a deliberately omitted edge is true.
    """
    checked = utc_time(checked_at)
    if type(artifacts) is not tuple or type(current) is not tuple:
        raise TypeError("Immutable artifact and record snapshots required")
    records = {}
    for record in current:
        if type(record) is not RightsRecord:
            raise TypeError("Validated current rights records required")
        key = (record.scope, record.purpose)
        if key in records:
            raise ValueError("Ambiguous current rights snapshot")
        records[key] = record

    nodes = {}
    for node in artifacts:
        if type(node) is not LineageArtifact:
            raise TypeError("Validated artifact lineage required")
        if node.artifact_id in nodes:
            raise ValueError("Duplicate lineage identity")
        if not node.parents and not node.rights:
            raise ValueError("Root artifact has no rights dependency")
        nodes[node.artifact_id] = node

    children: dict[str, list[str]] = {identity: [] for identity in nodes}
    remaining = {}
    for identity, node in nodes.items():
        remaining[identity] = len(node.parents)
        for parent in node.parents:
            if parent not in nodes:
                raise ValueError("Missing lineage parent")
            children[parent].append(identity)

    blocked: set[str] = set()
    pending = deque(identity for identity, count in remaining.items() if count == 0)
    visited = 0
    while pending:
        identity = pending.popleft()
        node = nodes[identity]
        visited += 1
        if any(parent in blocked for parent in node.parents) or any(
            not evaluate_source_rights(right, records.get((right.scope, right.purpose)),
                                       checked_at=checked).allowed
            for right in node.rights
        ):
            blocked.add(identity)
        for child in children[identity]:
            remaining[child] -= 1
            if remaining[child] == 0:
                pending.append(child)
    if visited != len(nodes):
        raise ValueError("Cyclic lineage graph")
    return tuple(sorted(blocked))
