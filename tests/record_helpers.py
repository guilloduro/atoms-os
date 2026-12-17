"""Shared fixtures for the atoms_os.record tests: the synthetic drone program from examples/record."""
from __future__ import annotations

import json
from pathlib import Path

from atoms_os.record import ItemStore, program_ontology

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "record" / "drone_program.json"
HUMAN = dict(actor="lead (test)", actor_type="human")
AGENT = dict(actor="agent (test)", actor_type="agent")


def bundle():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def empty_store(path=":memory:") -> ItemStore:
    store = ItemStore(path)
    store.set_ontology(program_ontology(), reason="test ontology", **HUMAN)
    return store


def drone_store(path=":memory:") -> ItemStore:
    store = empty_store(path)
    store.load_bundle(bundle(), reason="test seed", **HUMAN)
    return store


def requirement(**extra):
    values = {"text": "The thing shall do it.", "status": "agreed", "verification": ["test"], "source": "test"}
    values.update(extra)
    return values
