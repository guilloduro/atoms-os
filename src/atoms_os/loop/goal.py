"""A goal: what a person wants from the loop, stated so that code can check it.

A goal has an objective (one stage output to minimize or maximize), constraints, design inputs with ranges, fixed
inputs and a budget of runs. Every constraint carries an owner, a reason, a source and a kind (requirement,
recommendation or assumption). A constraint without an owner or a reason is refused when it is declared: the same
rule as ``atoms_os.record``, where a requirement cannot carry a number until someone can be asked why.

``goal.to_claims()`` turns the constraints into ``atoms_os.claims.Claim`` objects marked as used as hard limits, so
the claims checker reports a recommendation or an assumption that the loop treats as a hard constraint.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field

from ..claims import Claim
from .checks import OPS, compare
from .stages import Pipeline, Refused

CONSTRAINT_KINDS = ("requirement", "recommendation", "assumption")
SENSES = ("minimize", "maximize")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Constraint:
    ref: str            # "stage.output"
    op: str             # <=, >=, <, >, ==
    value: float
    unit: str
    owner: str
    reason: str
    source: str
    kind: str = "requirement"

    def __post_init__(self):
        errors = []
        if not self.owner or not str(self.owner).strip():
            errors.append("no owner: a constraint needs a named owner (a role or a person) who can be asked why")
        if not self.reason or not str(self.reason).strip():
            errors.append("no reason: a constraint needs the reason it exists")
        if not self.source or not str(self.source).strip():
            errors.append("no source: say where the number comes from")
        if self.kind not in CONSTRAINT_KINDS:
            errors.append(f"kind {self.kind!r} is not one of {', '.join(CONSTRAINT_KINDS)}")
        if self.op not in OPS or self.op == "!=":
            errors.append(f"operator {self.op!r} is not one of <=, >=, <, >, ==")
        if "." not in self.ref:
            errors.append(f"ref {self.ref!r} must be 'stage.output'")
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
            errors.append(f"value {self.value!r} must be a finite number")
        if not self.unit:
            errors.append("no unit")
        if errors:
            raise Refused(f"constraint on {self.ref}: " + "; ".join(errors))

    def met(self, actual: float) -> bool:
        return compare(actual, self.op, self.value)

    def text(self) -> str:
        return f"{self.ref} {self.op} {self.value:g} {self.unit}"


@dataclass(frozen=True)
class DesignInput:
    name: str
    low: float
    high: float
    unit: str

    def __post_init__(self):
        if not _IDENT.match(self.name):
            raise Refused(f"design input {self.name!r} must be an identifier")
        if not (math.isfinite(self.low) and math.isfinite(self.high) and self.low < self.high):
            raise Refused(f"design input {self.name}: need finite low < high, got {self.low}..{self.high}")
        if not self.unit:
            raise Refused(f"design input {self.name}: no unit")


@dataclass(frozen=True)
class Goal:
    name: str
    objective: str                      # "stage.output"
    sense: str                          # minimize | maximize
    design_inputs: tuple[DesignInput, ...]
    constraints: tuple[Constraint, ...] = ()
    fixed: dict = field(default_factory=dict)   # {name: [value, unit]}
    budget: int = 10
    seed: int = 0
    statement: str = ""                 # the goal in the words of whoever asked for it
    applies_to: str = ""                # conditions words for the claims checker; default: the goal name

    def __post_init__(self):
        object.__setattr__(self, "design_inputs", tuple(self.design_inputs))
        object.__setattr__(self, "constraints", tuple(self.constraints))
        object.__setattr__(self, "fixed", {k: [float(v[0]), str(v[1])] for k, v in dict(self.fixed).items()})
        errors = []
        if not _NAME.match(self.name or ""):
            errors.append(f"goal name {self.name!r} must be 1-80 letters, digits, '.', '_' or '-'")
        if self.sense not in SENSES:
            errors.append(f"sense must be minimize or maximize, not {self.sense!r}")
        if "." not in self.objective:
            errors.append(f"objective {self.objective!r} must be 'stage.output'")
        if not self.design_inputs:
            errors.append("no design inputs: nothing to search")
        names = [d.name for d in self.design_inputs] + list(self.fixed)
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            errors.append(f"inputs declared twice: {dup}")
        if isinstance(self.budget, bool) or not isinstance(self.budget, int) or self.budget < 1:
            errors.append(f"budget must be a positive integer number of runs, not {self.budget!r}")
        if errors:
            raise Refused(f"goal {self.name}: " + "; ".join(errors))

    # -- checks against a pipeline -----------------------------------------------------------------------------
    def check_pipeline(self, pipeline: Pipeline) -> None:
        """Refuse a pipeline that does not fit the goal: unknown objective or constraint outputs, units that do
        not match, a stage input the goal does not provide, or a design input no stage reads."""
        errors = []
        outs = pipeline.outputs()
        for ref, what in [(self.objective, "objective")] + [(c.ref, "constraint") for c in self.constraints]:
            if ref not in outs:
                errors.append(f"{what} {ref} is not an output of the pipeline")
        for c in self.constraints:
            if c.ref in outs and outs[c.ref] != c.unit:
                errors.append(f"constraint {c.ref} is in {c.unit} but the stage gives {outs[c.ref]}")
        units = {d.name: d.unit for d in self.design_inputs}
        units.update({k: v[1] for k, v in self.fixed.items()})
        for name, wanted in pipeline.variables().items():
            if name not in units:
                errors.append(f"a stage reads input {name} that the goal neither varies nor fixes")
                continue
            for u in wanted - {None}:
                if u != units[name]:
                    errors.append(f"input {name} is in {units[name]} but a stage expects {u}")
        unread = [d.name for d in self.design_inputs if d.name not in pipeline.variables()]
        if unread:
            errors.append(f"design inputs no stage reads: {unread}")
        if errors:
            raise Refused(f"goal {self.name} does not fit the pipeline: " + "; ".join(errors))

    # -- claims ------------------------------------------------------------------------------------------------
    def to_claims(self) -> list[Claim]:
        """One ``Claim`` per constraint, marked as used as a hard limit by this goal."""
        where = self.applies_to or self.name
        return [Claim(id=f"{self.name}/C{i + 1}", quantity=c.ref, applies_to=where, op=c.op, value=float(c.value),
                      unit=c.unit, kind=c.kind, owner=c.owner, source=c.source,
                      used_as=f"hard constraint in loop goal {self.name}", origin=f"loop goal {self.name}")
                for i, c in enumerate(self.constraints)]

    # -- serialisation -----------------------------------------------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        d["design_inputs"] = [asdict(x) for x in self.design_inputs]
        d["constraints"] = [asdict(x) for x in self.constraints]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Goal":
        d = dict(d)
        unknown = set(d) - {f for f in cls.__dataclass_fields__}
        if unknown:
            raise Refused(f"unknown goal fields: {sorted(unknown)}")
        d["design_inputs"] = tuple(DesignInput(**x) for x in d.get("design_inputs", ()))
        d["constraints"] = tuple(Constraint(**x) for x in d.get("constraints", ()))
        return cls(**d)

    def digest(self) -> str:
        """sha256 of the canonical JSON of the goal: an approval is for exactly this content."""
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
                              .encode("utf-8")).hexdigest()
