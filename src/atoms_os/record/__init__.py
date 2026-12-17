"""The system of record: typed items and links checked against an ontology, with an audited change history.

    ontology   object and link types as data; a checker that refuses anything that does not fit
    program    a starter ontology for a hardware program (requirements, parts, suppliers, tests, decisions)
    store      SQLite item store; every write says who and why; agents may not write it directly; hash-chained log
    units      exact unit conversion with fractions; different kinds are refused
    impact     deterministic walk of everything a change reaches, with the reason and path for each item
    branches   proposals replayed on an in-memory copy; only a human merges what they reviewed, if it stays clean
    queries    bottleneck queries over the record (open questions blocking long-lead parts, untested requirements...)
"""
from .model import ChangeRecord, Item, Link
from .ontology import Ontology, OntologyError, RecordRefused, validate
from .program import PROGRAM, program_ontology
from .store import ItemStore
from .units import UnitError, convert

__all__ = ["ChangeRecord", "Item", "ItemStore", "Link", "Ontology", "OntologyError", "PROGRAM", "RecordRefused",
           "UnitError", "convert", "program_ontology", "validate"]
