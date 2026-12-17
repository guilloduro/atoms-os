"""Checks on a stage's outputs, without evaluating arbitrary code.

A check is either a callable ``outputs -> bool`` or one comparison in a tiny grammar::

    <operand> <op> <operand>        op: <  <=  >  >=  ==  !=
    operand: an output name of the stage (letters, digits, underscore) or a number (1e-3, -0.5, 35)

Examples: ``"conv_change <= 0.005"``, ``"balance_error < 1e-9"``, ``"tip_deflection <= limit_mm"``. Anything else
is refused when the check is declared, so a typo fails at definition time, not silently at run time. Nothing is
passed to ``eval``. A check that cannot fail is refused too: the same output on both sides (``"mass == mass"``) or a
number that is not finite (``"stress <= 1e400"`` reads as infinity).
"""
from __future__ import annotations

import math
import operator
import re
from dataclasses import dataclass, field
from typing import Callable

OPS: dict[str, Callable[[float, float], bool]] = {
    "<=": operator.le, ">=": operator.ge, "==": operator.eq, "!=": operator.ne, "<": operator.lt, ">": operator.gt}
_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_EXPR = re.compile(rf"^\s*({_NAME}|{_NUMBER})\s*(<=|>=|==|!=|<|>)\s*({_NAME}|{_NUMBER})\s*$")


def _operand(token: str):
    return float(token) if re.fullmatch(_NUMBER, token) else token


def parse(expr: str) -> tuple[object, str, object]:
    """``"a <= 1e-3"`` -> ``("a", "<=", 0.001)``. Raises ValueError for anything outside the grammar."""
    m = _EXPR.match(expr)
    if not m:
        raise ValueError(f"check {expr!r} is not '<output or number> <op> <output or number>' "
                         f"with op one of {', '.join(OPS)}")
    lhs, op, rhs = _operand(m.group(1)), m.group(2), _operand(m.group(3))
    if not isinstance(lhs, str) and not isinstance(rhs, str):
        raise ValueError(f"check {expr!r} compares two numbers; it must name at least one output")
    if isinstance(lhs, str) and lhs == rhs:
        raise ValueError(f"check {expr!r} compares an output with itself; it cannot fail")
    if any(isinstance(t, float) and not math.isfinite(t) for t in (lhs, rhs)):
        raise ValueError(f"check {expr!r} has a number that is not finite; it cannot fail")
    return lhs, op, rhs


def compare(a: float, op: str, b: float) -> bool:
    """``a op b`` for one of OPS. NaN never passes."""
    if op not in OPS:
        raise ValueError(f"unknown operator {op!r}")
    if any(isinstance(v, float) and math.isnan(v) for v in (a, b)):
        return False
    return OPS[op](a, b)


@dataclass(frozen=True)
class Check:
    """A named pass/fail test on one stage's outputs. ``kind`` is a label for reports: convergence, verification,
    balance, sanity, ..."""
    name: str
    test: str | Callable[[dict], bool]
    kind: str = "sanity"
    parsed: tuple | None = field(default=None, compare=False, repr=False)

    def __post_init__(self):
        if not self.name or not re.fullmatch(_NAME, self.name):
            raise ValueError(f"check name {self.name!r} must be an identifier")
        if isinstance(self.test, str):
            object.__setattr__(self, "parsed", parse(self.test))
        elif not callable(self.test):
            raise TypeError(f"check {self.name}: test must be an expression string or a callable")

    def names(self) -> set[str]:
        """Output names the expression reads (empty for a callable)."""
        if self.parsed is None:
            return set()
        return {t for t in (self.parsed[0], self.parsed[2]) if isinstance(t, str)}

    def evaluate(self, outputs: dict) -> tuple[bool, str]:
        """``(passed, detail)``; detail shows the values compared, e.g. ``"conv_change = 0.0063 <= 0.005"``."""
        if self.parsed is None:
            try:
                ok = bool(self.test(dict(outputs)))
            except Exception as e:          # a failing check function is a failed check, with the reason
                return False, f"check function raised {type(e).__name__}: {e}"
            return ok, "callable"
        lhs, op, rhs = self.parsed
        missing = [t for t in (lhs, rhs) if isinstance(t, str) and t not in outputs]
        if missing:
            return False, f"output {', '.join(missing)} not produced"
        a = outputs[lhs] if isinstance(lhs, str) else lhs
        b = outputs[rhs] if isinstance(rhs, str) else rhs
        try:
            ok = compare(float(a), op, float(b))
        except (TypeError, ValueError):
            return False, f"non-numeric value in {self.test!r}"
        values = ", ".join(f"{t} = {float(outputs[t]):.4g}" for t in (lhs, rhs) if isinstance(t, str))
        return ok, f"{values}; needs {self.test}"
