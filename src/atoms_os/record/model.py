"""Plain data classes of the record: items, links between them, and change records of the audit log.

What an item may contain and which links may join which items is not decided here; that is the ontology's job
(``ontology.py``). These classes only carry data and serialise it.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional


def utc_now_iso() -> str:
    """ISO 8601 UTC timestamp, to the second."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_json(value: Any) -> str:
    """One text per value: sorted keys, no spaces, UTF-8 kept. Used for every hash in this module."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def sha256_of(fields: Any) -> str:
    """SHA-256 of the canonical JSON of ``fields`` (a list keeps field boundaries, ``None`` and ``""`` apart)."""
    return hashlib.sha256(canonical_json(fields).encode("utf-8")).hexdigest()


@dataclasses.dataclass
class Item:
    """One object of the record (a requirement, a part, a test...). ``type_id`` names its object type."""
    id: str
    type_id: str
    name: str
    values: Dict[str, Any] = dataclasses.field(default_factory=dict)
    created_at: str = dataclasses.field(default_factory=utc_now_iso)
    updated_at: str = dataclasses.field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "type_id": self.type_id, "name": self.name, "values": self.values,
                "created_at": self.created_at, "updated_at": self.updated_at}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Item":
        return cls(id=data["id"], type_id=data["type_id"], name=data["name"], values=data.get("values", {}),
                   created_at=data.get("created_at", utc_now_iso()), updated_at=data.get("updated_at", utc_now_iso()))


@dataclasses.dataclass
class Link:
    """A typed, directed relationship ``source --rel_type--> target``, with optional properties (``metadata``)."""
    source_id: str
    target_id: str
    rel_type: str
    metadata: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"source_id": self.source_id, "target_id": self.target_id, "rel_type": self.rel_type,
                "metadata": self.metadata or {}}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Link":
        return cls(source_id=data["source_id"], target_id=data["target_id"], rel_type=data["rel_type"],
                   metadata=data.get("metadata", {}))


@dataclasses.dataclass
class ChangeRecord:
    """An append-only, tamper-evident audit record of one store change.

    Records who changed what (a human or an agent) and why. Each record's hash is the SHA-256 of the canonical JSON
    list of its fields and the previous record's hash, so editing a stored record, or removing one that has records
    after it, breaks the chain from that point on. Removing records from the end leaves a valid, shorter chain.
    """
    seq: int
    timestamp: str
    actor: str
    actor_type: str  # 'human' or 'agent'
    action: str      # 'set_ontology', 'create_item', 'update_item', 'delete_item', 'add_link', 'remove_link', ...
    target_id: str
    changes: Dict[str, Any]
    reason: str
    prev_hash: str
    hash: str

    @staticmethod
    def compute_hash(prev_hash: str, timestamp: str, actor: str, actor_type: str,
                     action: str, target_id: str, changes: Dict[str, Any], reason: str) -> str:
        return sha256_of([prev_hash, timestamp, actor, actor_type, action, target_id, changes, reason])

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)
