"""Ontology as code: which object types exist, what they hold, and how they may link. Anything else is refused.

An ontology is a plain dict (or a JSON file with the same shape). It is data, so it can be versioned, diffed and
reviewed like code, and the same file drives the store, the loader, branch review and the impact walk::

    {
      "name": "my-program", "version": 1,
      "open": {"field": "status", "values": ["open"], "text_field": "text", "text_markers": ["[TBD"]},
      "objects": {
        "Requirement": {"prefix": "REQ", "fields": {
            "text":   {"type": "text", "required": true},
            "limit":  {"type": "limit", "requires_with": ["owner", "reason"]},
            "owner":  {"type": "text"},
            "reason": {"type": "text"}}},
        "Test": {"prefix": "TST", "fields": {"procedure": {"type": "text"}}}
      },
      "links": {
        "verifies": {"from": ["Test"], "to": ["Requirement"], "impact": "to_source"}
      }
    }

Field types: ``text``, ``number``, ``bool``, ``date`` (ISO ``YYYY-MM-DD``), ``enum`` (``values``; ``multi`` for a
list), ``quantity`` (``{"value", "unit"}``) and ``limit`` (``{"op", "value", "unit"}``). Quantities and limits may
declare a ``kind`` ('mass', 'time', ...) and their unit must be of that kind (see ``units.py``).

``requires_with`` is how a rule such as "a requirement cannot get a number until it has a named owner and a reason"
becomes code: if the field holds a value, every listed field must hold one too, or the item is refused.

Link options: ``from`` / ``to`` (allowed endpoint types), ``props`` (field specs for link properties, e.g. a
required reason), ``acyclic`` (refuse links that would close a loop through the same link type) and ``impact``
(``to_source``, ``to_target`` or ``both``: which way a change travels along this link, used by ``impact.py``;
``impact_fields`` limits that to changes of the listed fields, e.g. only a mass change rolls up an assembly).

Everything here returns lists of plain-English errors; an empty list means the data fits.
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .units import UNITS, UnitError, kind as unit_kind

FIELD_TYPES = ("text", "number", "bool", "date", "enum", "quantity", "limit")
LIMIT_OPS = ("<", "<=", ">", ">=", "==")
IMPACT_DIRECTIONS = ("to_source", "to_target", "both")


class OntologyError(ValueError):
    """The ontology itself is malformed."""


class RecordRefused(ValueError):
    """Data that does not fit the ontology or the store's rules. ``errors`` lists every reason."""

    def __init__(self, errors):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(self.errors))


def is_empty(value: Any) -> bool:
    """None, an empty string and an empty list count as 'no value'. Zero and False are values."""
    return value is None or (isinstance(value, str) and not value.strip()) or (isinstance(value, list) and not value)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class Ontology:
    """A checked ontology. Build it with ``Ontology.from_dict()`` or ``Ontology.load()``."""

    def __init__(self, spec: Dict[str, Any]):
        self.spec = spec
        self.objects: Dict[str, Dict[str, Any]] = spec["objects"]
        self.links: Dict[str, Dict[str, Any]] = spec.get("links", {})

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_dict(cls, spec: Dict[str, Any]) -> "Ontology":
        spec = copy.deepcopy(spec)
        errors = _check_spec(spec)
        if errors:
            raise OntologyError("; ".join(errors))
        return cls(spec)

    @classmethod
    def load(cls, path) -> "Ontology":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def to_dict(self) -> Dict[str, Any]:
        return copy.deepcopy(self.spec)

    def sha256(self) -> str:
        """Content hash of the ontology (key order does not matter)."""
        return hashlib.sha256(json.dumps(self.spec, sort_keys=True).encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ checks

    def prefix(self, type_id: str) -> str:
        return self.objects[type_id].get("prefix", type_id.upper()[:4])

    def check_item(self, type_id: str, values: Dict[str, Any], label: Optional[str] = None) -> List[str]:
        """Every reason this item does not fit its object type (empty list: it fits)."""
        label = label or type_id
        spec = self.objects.get(type_id)
        if spec is None:
            return [f"{label}: unknown object type '{type_id}'"]
        if not isinstance(values, dict):
            return [f"{label}: values must be an object"]
        fields = spec.get("fields", {})
        errors = [f"{label}: unknown field '{k}' for {type_id}" for k in sorted(values) if k not in fields]
        for key, fspec in fields.items():
            v = values.get(key)
            if is_empty(v):
                if fspec.get("required"):
                    errors.append(f"{label}: missing {key}")
                continue
            errors += [f"{label}: {key} {e}" for e in _check_value(fspec, v)]
            missing = [w for w in fspec.get("requires_with", []) if is_empty(values.get(w))]
            if missing:
                errors.append(f"{label}: {key} is set but {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} "
                              f"missing (a {key} needs {', '.join(fspec['requires_with'])})")
        return errors

    def check_link(self, rel: str, source_type: str, target_type: str, props: Optional[Dict[str, Any]] = None,
                   label: Optional[str] = None) -> List[str]:
        """Every reason this link is not allowed (empty list: allowed)."""
        label = label or rel
        spec = self.links.get(rel)
        if spec is None:
            return [f"{label}: unknown link type '{rel}'"]
        errors = []
        if source_type not in spec["from"] or target_type not in spec["to"]:
            errors.append(f"{label}: {rel} is not allowed from {source_type} to {target_type}")
        props = props or {}
        pspec = spec.get("props", {})
        errors += [f"{label}: unknown property '{k}' for {rel}" for k in sorted(props) if k not in pspec]
        for key, fspec in pspec.items():
            v = props.get(key)
            if is_empty(v):
                if fspec.get("required"):
                    errors.append(f"{label}: missing {key}")
            else:
                errors += [f"{label}: {key} {e}" for e in _check_value(fspec, v)]
        return errors

    def is_open(self, values: Dict[str, Any]) -> bool:
        """An item is open when its status field holds an open value, or its text holds an open marker (e.g. [TBD)."""
        o = self.spec.get("open") or {}
        status = str(values.get(o.get("field", "status")) or "").upper()
        text = str(values.get(o.get("text_field", "text")) or "").upper()
        markers = [m.upper() for m in o.get("text_markers", [])]
        return (any(s.upper() == status for s in o.get("values", []))
                or any(m in text or m in status for m in markers))


def _check_value(fspec: Dict[str, Any], v: Any) -> List[str]:
    t = fspec["type"]
    if t == "text":
        return [] if isinstance(v, str) else ["must be text"]
    if t == "number":
        return [] if _is_number(v) else ["must be a finite number"]
    if t == "bool":
        return [] if isinstance(v, bool) else ["must be true or false"]
    if t == "date":
        try:
            datetime.date.fromisoformat(v)
            return []
        except (TypeError, ValueError):
            return [f"must be an ISO date YYYY-MM-DD, got {v!r}"]
    if t == "enum":
        allowed = fspec["values"]
        if fspec.get("multi"):
            if not isinstance(v, list):
                return [f"must be a list drawn from {allowed}"]
            return [f"value {x!r} not in {allowed}" for x in v if x not in allowed]
        return [] if v in allowed else [f"value {v!r} not in {allowed}"]
    # quantity / limit
    if not isinstance(v, dict):
        return ['must be {"value": <number>, "unit": <unit>}' + (', with "op"' if t == "limit" else "")]
    errors = []
    expected = {"value", "unit"} | ({"op"} if t == "limit" else set())
    extra = sorted(set(v) - expected)
    if extra:
        errors.append(f"has unexpected keys {extra}")
    if t == "limit" and v.get("op") not in LIMIT_OPS:
        errors.append(f"needs an operator, one of {list(LIMIT_OPS)}")
    if not _is_number(v.get("value")):
        errors.append("needs a finite number as value")
    try:
        k = unit_kind(v.get("unit"))
        if fspec.get("kind") and k != fspec["kind"]:
            errors.append(f"unit '{v.get('unit')}' is a {k} unit, expected a {fspec['kind']} unit")
    except UnitError as e:
        errors.append(str(e))
    return errors


def _check_fields(owner: str, fields: Any) -> List[str]:
    if not isinstance(fields, dict):
        return [f"{owner}: fields must be an object"]
    errors = []
    for key, f in fields.items():
        if not isinstance(f, dict) or f.get("type") not in FIELD_TYPES:
            errors.append(f"{owner}.{key}: type must be one of {list(FIELD_TYPES)}")
            continue
        if f["type"] == "enum" and not (isinstance(f.get("values"), list) and f["values"]):
            errors.append(f"{owner}.{key}: an enum needs a non-empty list of values")
        if f.get("kind"):
            if f["kind"] not in {k for k, _ in UNITS.values()}:
                errors.append(f"{owner}.{key}: unknown kind '{f['kind']}'")
        for w in f.get("requires_with", []):
            if w not in fields:
                errors.append(f"{owner}.{key}: requires_with names undeclared field '{w}'")
    return errors


def _check_spec(spec: Dict[str, Any]) -> List[str]:
    """Check the ontology itself: every name it uses is declared, every option is known."""
    if not isinstance(spec, dict) or not isinstance(spec.get("objects"), dict) or not spec["objects"]:
        return ["the ontology needs a non-empty 'objects' mapping"]
    errors = []
    prefixes: Dict[str, str] = {}
    for name, o in spec["objects"].items():
        if not isinstance(o, dict):
            errors.append(f"object {name}: must be an object")
            continue
        errors += _check_fields(name, o.get("fields", {}))
        p = o.get("prefix", name.upper()[:4])
        if p in prefixes:
            errors.append(f"object {name}: prefix '{p}' already used by {prefixes[p]}")
        prefixes[p] = name
    for rel, l in spec.get("links", {}).items():
        if not isinstance(l, dict):
            errors.append(f"link {rel}: must be an object")
            continue
        for end in ("from", "to"):
            types = l.get(end)
            if not isinstance(types, list) or not types:
                errors.append(f"link {rel}: '{end}' must list object types")
                continue
            errors += [f"link {rel}: '{end}' names unknown object type '{t}'" for t in types if t not in spec["objects"]]
        errors += _check_fields(f"link {rel}", l.get("props", {}))
        if l.get("impact") is not None and l["impact"] not in IMPACT_DIRECTIONS:
            errors.append(f"link {rel}: impact must be one of {list(IMPACT_DIRECTIONS)}")
        if l.get("impact_fields") and l.get("impact") is None:
            errors.append(f"link {rel}: impact_fields needs an impact direction")
    return errors


def _reaches(adj: Dict[str, List[str]], start: str, goal: str) -> bool:
    seen, todo = set(), [start]
    while todo:
        x = todo.pop()
        if x == goal:
            return True
        if x not in seen:
            seen.add(x)
            todo.extend(adj.get(x, []))
    return False


def validate(onto: Ontology, items: Iterable[Dict[str, Any]], links: Iterable[Dict[str, Any]],
             existing: Optional[Dict[str, str]] = None) -> List[str]:
    """Check a whole bundle of items and links; return every error (empty list: the bundle fits).

    ``items``: ``{"id", "type", "name", "values"}``; ``links``: ``{"source", "target", "rel", "props"}``.
    ``existing`` maps ids already in a store to their type, so a bundle may link to them.
    """
    errors: List[str] = []
    types: Dict[str, str] = dict(existing or {})
    for it in items:
        iid, t = it.get("id"), it.get("type")
        label = f"{t} {iid}"
        if is_empty(iid):
            errors.append(f"{t} item without an id")
            continue
        if is_empty(it.get("name")):
            errors.append(f"{label}: missing name")
        if iid in types:
            errors.append(f"{label}: duplicate id")
        errors += onto.check_item(t, it.get("values", {}), label)
        types[iid] = t
    adj: Dict[Tuple[str, str], List[str]] = {}
    seen_links = set()
    for ln in links:
        s, t, rel = ln.get("source"), ln.get("target"), ln.get("rel")
        label = f"{rel} {s}->{t}"
        if s not in types:
            errors.append(f"{label}: missing start {s}")
        if t not in types:
            errors.append(f"{label}: missing end {t}")
        if s == t:
            errors.append(f"{label}: an item cannot link to itself")
        if (s, t, rel) in seen_links:
            errors.append(f"{label}: duplicate link")
        seen_links.add((s, t, rel))
        if s in types and t in types:
            errors += onto.check_link(rel, types[s], types[t], ln.get("props"), label)
        spec = onto.links.get(rel) or {}
        if spec.get("acyclic") and s != t:
            graph = {k[1]: v for k, v in adj.items() if k[0] == rel}
            if _reaches(graph, t, s):
                errors.append(f"{label}: would close a cycle of {rel} links")
            adj.setdefault((rel, s), []).append(t)
    return errors
