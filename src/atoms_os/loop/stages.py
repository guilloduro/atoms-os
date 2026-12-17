"""Stages and pipelines: versioned analysis steps that turn design inputs into physical outputs.

A :class:`Stage` is one analysis method at one version: a name, the method it runs (``method`` plus a semantic
``version``), how to call it, what it reads, what it produces (with units) and the checks its outputs must pass.

It is called in one of two ways:

* ``fn``: a Python callable ``inputs dict -> outputs dict``;
* ``command``: a program that reads one JSON object (the inputs) on stdin and writes one JSON object (the outputs)
  on stdout. This is the "glue" pattern for tools that run outside Python: a short wrapper script translates
  between JSON and the tool's own files.

Inputs are declared per name as :class:`Var` (a design or fixed input of the goal), :class:`Wire` (an output of an
upstream stage, ``"stage.output"``) or any other value, taken as a literal (a mesh size, a tolerance).

The method fingerprint is the sha256 of the method's source files (the callable's source file, or every file the
command names, plus any ``sources`` given), with line endings normalised to LF so a Windows and a Linux checkout of
the same code agree, and of what else decides the method's behaviour: for a command, its arguments (files by name,
the program in ``command[0]`` left out because its path differs per machine); for a callable, its qualified name and
the values it closes over or takes as defaults (and a ``functools.partial``'s bound arguments). A value that cannot
be written down as data (an object, a socket) is refused: pass it as a literal input or list its file in ``sources``.
Results are cached and judged by this fingerprint, not by the version label.

A :class:`Pipeline` orders stages as a directed acyclic graph and refuses cycles, wires to unknown stages or outputs,
and unit mismatches on wires.
"""
from __future__ import annotations

import functools
import hashlib
import inspect
import types
import json
import math
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .checks import Check

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class Refused(Exception):
    """A rule of the loop refused the action. The message names the rule."""


def parse_version(text: str) -> tuple[int, int, int]:
    """``"1.10.0"`` -> ``(1, 10, 0)``. Only MAJOR.MINOR.PATCH (no pre-release or build tags)."""
    m = _SEMVER.match(str(text))
    if not m:
        raise Refused(f"version {text!r} is not MAJOR.MINOR.PATCH")
    return tuple(int(g) for g in m.groups())


@dataclass(frozen=True)
class Var:
    """A goal input (design variable or fixed input) by name, with the unit the stage expects."""
    name: str
    unit: str | None = None


@dataclass(frozen=True)
class Wire:
    """The output ``ref = "stage.output"`` of an upstream stage, with the unit the stage expects."""
    ref: str
    unit: str | None = None

    @property
    def stage(self) -> str:
        return self.ref.split(".", 1)[0]

    @property
    def output(self) -> str:
        return self.ref.split(".", 1)[1]


def _lf_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _plain_function(stage: str, fn) -> tuple[types.FunctionType, list, dict]:
    """``(function, bound positional args, bound keyword args)`` for a plain function or a partial of one."""
    args, kwargs = [], {}
    while isinstance(fn, functools.partial):
        args, kwargs = list(fn.args) + args, dict(fn.keywords, **kwargs)
        fn = fn.func
    if not isinstance(fn, types.FunctionType):
        raise Refused(f"stage {stage}: fn must be a plain function (or a functools.partial of one), not "
                      f"{type(fn).__name__}: its state could not be fingerprinted")
    return fn, args, kwargs


def _as_data(stage: str, value, where: str):
    """A value as JSON-able data for the fingerprint, or Refused."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return [_as_data(stage, v, where) for v in value]
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return {k: _as_data(stage, v, where) for k, v in sorted(value.items())}
    if isinstance(value, (types.FunctionType, type)):
        return {"ref": getattr(value, "__qualname__", repr(value))}
    if isinstance(value, types.ModuleType):
        return {"module": value.__name__}
    raise Refused(f"stage {stage}: fn depends on a {type(value).__name__} value ({where}) that cannot be "
                  f"fingerprinted; pass it as a literal input, or as data")


@dataclass
class Stage:
    name: str
    method: str
    version: str
    inputs: dict[str, Any]
    outputs: dict[str, str]
    fn: Callable[[dict], dict] | None = None
    command: list[str] | None = None
    checks: list[Check] = field(default_factory=list)
    high_fidelity: dict[str, Any] | None = None
    sources: list[str | Path] = field(default_factory=list)
    timeout: float = 600.0

    def __post_init__(self):
        errors = []
        for label, value in (("stage name", self.name), ("method name", self.method)):
            if not _IDENT.match(value or ""):
                errors.append(f"{label} {value!r} must be an identifier")
        try:
            parse_version(self.version)
        except Refused as e:
            errors.append(f"stage {self.name}: {e}")
        if (self.fn is None) == (self.command is None):
            errors.append(f"stage {self.name}: give exactly one of fn or command")
        if self.fn is not None and not callable(self.fn):
            errors.append(f"stage {self.name}: fn is not callable")
        if self.command is not None and (not isinstance(self.command, (list, tuple)) or not self.command):
            errors.append(f"stage {self.name}: command must be a non-empty list of arguments")
        if not self.outputs:
            errors.append(f"stage {self.name}: declare its outputs with units")
        for out, unit in self.outputs.items():
            if not _IDENT.match(out) or not isinstance(unit, str) or not unit:
                errors.append(f"stage {self.name}: output {out!r} needs an identifier name and a unit ('1' if none)")
        for name, spec in self.inputs.items():
            if not _IDENT.match(name):
                errors.append(f"stage {self.name}: input {name!r} must be an identifier")
            if isinstance(spec, Wire) and ("." not in spec.ref or spec.stage == self.name):
                errors.append(f"stage {self.name}: wire {spec.ref!r} must be 'other_stage.output'")
        for chk in self.checks:
            unknown = chk.names() - set(self.outputs)
            if unknown:
                errors.append(f"stage {self.name}: check {chk.name} reads undeclared output(s) {sorted(unknown)}")
        for key in (self.high_fidelity or {}):
            if key not in self.inputs or isinstance(self.inputs[key], (Var, Wire)):
                errors.append(f"stage {self.name}: high_fidelity may only override a literal input, not {key!r}")
        if errors:
            raise Refused("; ".join(errors))
        self.identity()                  # refuse at declaration a callable whose state cannot be fingerprinted

    # -- identity ---------------------------------------------------------------------------------------------
    def _file_args(self) -> list[bool]:
        """For each command argument after the program: is it an existing file (hashed, named by file name)?"""
        return [Path(str(a)).is_file() for a in self.command[1:]]

    def identity(self) -> dict:
        """What decides the method's behaviour besides its source files (see the module docstring)."""
        if self.fn is not None:
            fn, args, kwargs = _plain_function(self.name, self.fn)
            cells = {}
            for name, cell in zip(fn.__code__.co_freevars, fn.__closure__ or ()):
                try:
                    value = cell.cell_contents
                except ValueError:          # an empty cell (a name assigned later)
                    value = None
                cells[name] = _as_data(self.name, value, f"closure variable {name}")
            return {"callable": fn.__qualname__,
                    "closure": cells,
                    "defaults": _as_data(self.name, list(fn.__defaults__ or ()), "default arguments"),
                    "kwdefaults": _as_data(self.name, dict(fn.__kwdefaults__ or {}), "keyword defaults"),
                    "partial_args": _as_data(self.name, args, "partial arguments"),
                    "partial_keywords": _as_data(self.name, kwargs, "partial keywords")}
        return {"args": [Path(str(a)).name if f else str(a) for a, f in zip(self.command[1:], self._file_args())]}

    def source_files(self) -> list[Path]:
        files: list[Path] = []
        if self.fn is not None:
            fn = _plain_function(self.name, self.fn)[0]
            try:
                src = inspect.getsourcefile(fn)
            except TypeError:
                src = None
            if src:
                files.append(Path(src))
        else:
            files += [Path(str(a)) for a, f in zip(self.command[1:], self._file_args()) if f]
        files += [Path(s) for s in self.sources]
        seen, out = set(), []
        for f in files:
            r = f.resolve()
            if r not in seen:
                seen.add(r)
                out.append(r)
        if not out:
            raise Refused(f"stage {self.name}: no source file to fingerprint; pass sources=[...]")
        return out

    def file_hashes(self) -> dict[str, str]:
        """``{file name: sha256 of its LF-normalised content}``. File names only: no local paths are stored."""
        out: dict[str, str] = {}
        for f in self.source_files():
            if not f.is_file():
                raise Refused(f"stage {self.name}: source file {f.name} not found")
            if f.name in out:
                raise Refused(f"stage {self.name}: two source files are named {f.name}")
            out[f.name] = _lf_sha256(f)
        return out

    def fingerprint(self, hashes: dict[str, str] | None = None) -> str:
        """sha256 over the sorted (file name, content hash) pairs of the method's source files and its
        :meth:`identity`."""
        hashes = hashes if hashes is not None else self.file_hashes()
        return hashlib.sha256(json.dumps({"files": sorted(hashes.items()), "identity": self.identity()},
                                         sort_keys=True).encode("utf-8")).hexdigest()

    def check_specs(self) -> dict[str, dict]:
        """``{check name: {"kind", "test"}}``; ``test`` is the expression, or ``"callable"``."""
        return {c.name: {"kind": c.kind, "test": c.test if isinstance(c.test, str) else "callable"}
                for c in self.checks}

    # -- execution --------------------------------------------------------------------------------------------
    def call(self, inputs: dict) -> dict:
        """Run the method once on resolved inputs and return its declared outputs (numbers). Raises on any
        problem: an exception in the method, a failed command, a missing or non-finite output."""
        if self.fn is not None:
            result = self.fn(dict(inputs))
        else:
            proc = subprocess.run([str(a) for a in self.command], input=json.dumps(inputs), capture_output=True,
                                  text=True, timeout=self.timeout)
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
                raise RuntimeError(f"command exited with {proc.returncode}: {tail[0][:300]}")
            try:
                result = json.loads(proc.stdout)
            except ValueError:
                raise RuntimeError("command did not write one JSON object on stdout") from None
        if not isinstance(result, dict):
            raise RuntimeError("method did not return a dict of outputs")
        out = {}
        for name in self.outputs:
            if name not in result:
                raise RuntimeError(f"output {name} not produced")
            v = result[name]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise RuntimeError(f"output {name} = {v!r} is not a finite number")
            out[name] = float(v)
        return out

    def describe(self) -> dict:
        return {"name": self.name, "method": self.method, "version": self.version,
                "kind": "callable" if self.fn is not None else "command",
                "outputs": dict(self.outputs), "checks": self.check_specs(),
                "high_fidelity": dict(self.high_fidelity or {})}


class Pipeline:
    """Stages ordered as a DAG. Wires must name an existing stage and one of its declared outputs, with matching
    units when the reading stage states one; cycles are refused."""

    def __init__(self, stages: list[Stage]):
        errors = []
        by: dict[str, Stage] = {}
        for s in stages:
            if s.name in by:
                errors.append(f"two stages are named {s.name}")
            by[s.name] = s
        deps: dict[str, set[str]] = {s.name: set() for s in stages}
        for s in stages:
            for inp, spec in s.inputs.items():
                if not isinstance(spec, Wire):
                    continue
                up = by.get(spec.stage)
                if up is None:
                    errors.append(f"dangling wire {s.name}.{inp} <- {spec.ref}: no stage {spec.stage}")
                elif spec.output not in up.outputs:
                    errors.append(f"dangling wire {s.name}.{inp} <- {spec.ref}: {spec.stage} has no output "
                                  f"{spec.output}")
                else:
                    if spec.unit is not None and spec.unit != up.outputs[spec.output]:
                        errors.append(f"unit mismatch on {s.name}.{inp} <- {spec.ref}: expects {spec.unit}, "
                                      f"gets {up.outputs[spec.output]}")
                    deps[s.name].add(spec.stage)
        if errors:
            raise Refused("; ".join(errors))
        order: list[str] = []
        done: set[str] = set()
        while len(order) < len(stages):
            ready = [s.name for s in stages if s.name not in done and deps[s.name] <= done]
            if not ready:
                cyc = sorted(n for n in deps if n not in done)
                raise Refused(f"the pipeline has a cycle among stages {cyc}")
            order.append(ready[0])
            done.add(ready[0])
        self.stages = [by[n] for n in order]
        self.by_name = by

    def outputs(self) -> dict[str, str]:
        """``{"stage.output": unit}`` for every declared output."""
        return {f"{s.name}.{o}": u for s in self.stages for o, u in s.outputs.items()}

    def variables(self) -> dict[str, set]:
        """``{goal input name: {units stages expect}}`` for every Var a stage reads."""
        out: dict[str, set] = {}
        for s in self.stages:
            for spec in s.inputs.values():
                if isinstance(spec, Var):
                    out.setdefault(spec.name, set()).add(spec.unit)
        return out

    def describe(self) -> list[dict]:
        return [s.describe() for s in self.stages]
