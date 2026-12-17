"""The model engine: load a package of Hamilton blocks, describe its graph, run it.

A model is a Python package. Every file is a block (a folder is a block of blocks) and every public function
is one quantity: the function name is what it produces and the parameter names are what it needs. Apache
Hamilton turns the functions into a directed acyclic graph. Nothing here draws or stores a separate picture:
``describe`` reads the graph from the code each time, so the diagram cannot drift from the model.

Conventions the engine reads (all optional except the functions themselves):

- Docstring line 1 of a function: ``Description [unit]``. The following lines: the equation and its source.
- ``INPUTS = {name: (default, unit, description, source)}`` in the package ``__init__`` or in a block file.
  A block may own its inputs; a name declared twice is an error.
- ``METHODS = {key: (quantity, {method: label}, default_method)}`` in the package ``__init__``. Each method is
  a function ``<quantity>__<method>`` decorated with ``@config.when(<key>="<method>")`` (Hamilton's own
  mechanism for alternatives).
- ``FINAL = "<output name>"`` or a tuple of names: the headline output(s), all highlighted in the viewer.
  Defaults to the first sink.
- ``@tag(kind="tool", tool="<name version>")`` on a function that calls an external program, and
  ``@tag(kind="loop")`` on a function that solves coupled equations inside itself. The run log
  (``toolbridge``) carries what such a function did.
- ``_results(v)`` in a block file returns plots and tables (see ``figures``) for that block's Results window.
  The leading underscore keeps it, and any helper, out of the graph.
"""
from __future__ import annotations

import os

# Hamilton reads these when it is first imported. Telemetry stays off unless the user has set it
# explicitly; extension autoloading is off because these models return floats and dicts and do not need
# Hamilton's dataframe and plotting plugins (which make the import several times slower).
os.environ.setdefault("HAMILTON_TELEMETRY_ENABLED", "false")
os.environ.setdefault("HAMILTON_AUTOLOAD_EXTENSIONS", "0")

import difflib
import importlib
import inspect
import math
import pkgutil
import re
import sys
import time
from pathlib import Path

from . import toolbridge

DOC_RE = re.compile(r"^(.*?)\s*\[([^\]]*)\]\s*$")


def module_name_for(target: str | os.PathLike) -> str:
    """Turn a model reference into an importable module name.

    ``target`` may be a package folder, a single ``.py`` file, or a dotted module name that is already
    importable. For a path, its parent folder is put on ``sys.path`` so the package imports by its folder name.
    """
    p = Path(target)
    if p.exists():
        p = p.resolve()
        if p.is_dir():
            if not (p / "__init__.py").exists():
                raise ValueError(f"{p} is a folder but not a Python package (no __init__.py)")
            name, parent = p.name, p.parent
        elif p.suffix == ".py":
            name, parent = p.stem, p.parent
        else:
            raise ValueError(f"{p} is neither a package folder nor a .py file")
        if str(parent) not in sys.path:
            sys.path.insert(0, str(parent))
        return name
    return str(target)


def unload(name: str) -> None:
    """Forget an imported model package and its submodules, so the next import reads the files again."""
    for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
        del sys.modules[key]


class Model:
    """A model (one module, or a package whose files are blocks) plus a Hamilton driver per method choice."""

    def __init__(self, target: str | os.PathLike):
        from hamilton import driver  # imported here: it is the slow part, and only needed once a model loads

        self._hamilton = driver
        importlib.invalidate_caches()  # a package written moments ago may be missing from the finders' cache
        self.mod = importlib.import_module(module_name_for(target))
        self.methods = getattr(self.mod, "METHODS", {})
        self.modules = [self.mod]
        if hasattr(self.mod, "__path__"):  # a package: every file inside is a block
            self.modules += [importlib.import_module(m.name)
                             for m in pkgutil.walk_packages(self.mod.__path__, self.mod.__name__ + ".")]
        self.inputs = {}
        for mod in self.modules:
            for k, spec in getattr(mod, "INPUTS", {}).items():
                if k in self.inputs:
                    raise ValueError(f"input {k} is declared twice (second time in {mod.__name__})")
                if len(spec) != 4:
                    raise ValueError(f"input {k} must be (default, unit, description, source)")
                self.inputs[k] = spec
        self._drivers = {}

    @property
    def folder(self) -> Path | None:
        """The folder holding the model's files (for watching them), or None for a namespace module."""
        f = getattr(self.mod, "__file__", None)
        return Path(f).resolve().parent if f else None

    def block_of(self, module_name: str) -> str:
        """'pkg.orbit.light' -> 'orbit.light'; '' for the top level."""
        prefix = self.mod.__name__ + "."
        return module_name[len(prefix):] if module_name.startswith(prefix) else ""

    def blocks(self, used):
        """Every block that holds a node, plus its parents, with its label (first docstring line)."""
        out = {}
        for b in used:
            parts = b.split(".") if b else []
            for i in range(1, len(parts) + 1):
                bid = ".".join(parts[:i])
                if bid not in out:
                    mod = importlib.import_module(self.mod.__name__ + "." + bid)
                    label = (mod.__doc__ or parts[i - 1]).strip().splitlines()[0]
                    out[bid] = {"id": bid, "label": label, "parent": ".".join(parts[:i - 1])}
        with_results = {self.block_of(m.__name__) for m in self.modules if hasattr(m, "_results")}
        for bid, b in out.items():  # the block, or a block inside it, has a Results window
            b["results"] = any(r == bid or r.startswith(bid + ".") for r in with_results)
        return list(out.values())

    def config(self, requested=None):
        """The default method for every setting, overridden by valid requested ones."""
        requested = requested or {}
        cfg = {}
        for key, (_, options, default) in self.methods.items():
            cfg[key] = requested.get(key) if requested.get(key) in options else default
        return cfg

    def input_names(self, cfg) -> list[str]:
        """External inputs the graph needs for the chosen methods (method keys are choices, not inputs)."""
        return [v.name for v in self.driver(cfg).list_available_variables()
                if v.is_external_input and v.name not in self.methods]

    def unknown_inputs(self, names, cfg) -> dict[str, list[str]]:
        """Names that are not an input of this model, each with up to three close matches.

        A name is known if a block declares it in ``INPUTS`` or the graph for ``cfg`` needs it. A declared
        input that the chosen methods do not use is known (and ignored by ``run``), so switching a method does
        not turn earlier values into errors."""
        known = set(self.inputs) | set(self.input_names(cfg))
        return {k: difflib.get_close_matches(k, sorted(known), n=3, cutoff=0.6)
                for k in names if k not in known}

    def driver(self, cfg):
        """One Hamilton driver per method choice, built once and reused."""
        key = tuple(sorted(cfg.items()))
        if key not in self._drivers:
            self._drivers[key] = self._hamilton.Builder().with_modules(*self.modules).with_config(cfg).build()
        return self._drivers[key]


def describe(model: Model, cfg: dict) -> dict:
    """The graph for the chosen methods: every node with its deps, depth, description, unit, equation,
    code, block and method choice. Read from the code on every call."""
    dr = model.driver(cfg)
    method_of = {node: key for key, (node, _, _) in model.methods.items()}
    nodes = {}
    for v in dr.list_available_variables():
        if v.name in model.methods:  # Hamilton lists config keys too; they are choices, not inputs
            continue
        n = {"name": v.name, "input": v.is_external_input, "deps": sorted(v.required_dependencies), "block": ""}
        if v.is_external_input:
            default, unit, desc, source = model.inputs.get(v.name, (None, "", "", ""))
            n.update(default=default, unit=unit, desc=desc, source=source, equation="", code="")
        else:
            lines = (v.documentation or "").strip().splitlines()
            m = DOC_RE.match(lines[0]) if lines else None
            n.update(
                desc=m.group(1) if m else (lines[0] if lines else ""),
                unit=m.group(2) if m else "",
                equation="\n".join(line.strip() for line in lines[1:]),
                code=inspect.getsource(v.originating_functions[0]),
                block=model.block_of(v.originating_functions[0].__module__),
                kind=v.tags.get("kind", ""),  # "tool" = calls an external program, "loop" = solved together
                tool=v.tags.get("tool", ""),
            )
        if v.name in method_of:
            key = method_of[v.name]
            _, options, _ = model.methods[key]
            n["method"] = {"key": key, "active": cfg[key], "options": list(options.items())}
        nodes[v.name] = n

    # Inputs keep the order of INPUTS; depth = longest path from an input.
    order = [k for k in model.inputs if k in nodes] + sorted(k for k in nodes if k not in model.inputs)
    depth = {}

    def d(name):
        if name not in depth:
            deps = nodes[name]["deps"]
            depth[name] = 0 if not deps else 1 + max(d(p) for p in deps)
        return depth[name]

    for name in nodes:
        nodes[name]["depth"] = d(name)
        nodes[name]["feeds"] = sorted(k for k, n in nodes.items() if name in n["deps"])
    for n in nodes.values():  # an input lives in the innermost block that holds everything using it
        if n["input"]:
            n["block"] = common_block([nodes[f]["block"] for f in n["feeds"]])
    sinks = [k for k, n in nodes.items() if not n["feeds"] and not n["input"]]
    finals = final_names(model, sinks)
    doc = (model.mod.__doc__ or model.mod.__name__).strip().splitlines()
    return {
        "model": model.mod.__name__,
        "title": doc[0],
        "note": "\n".join(doc[1:]).strip(),
        "config": cfg,
        "blocks": model.blocks({n["block"] for n in nodes.values() if n["block"]}),
        "nodes": [nodes[k] for k in order],
        "final": finals[0] if finals else "",   # the first headline output (kept for single-output models)
        "finals": finals,                        # every headline output
    }


def final_names(model: Model, sinks) -> list[str]:
    """``FINAL`` as a list: a string names one output, a tuple or list several; default the first sink."""
    final = getattr(model.mod, "FINAL", None)
    if final is None:
        return sinks[:1]
    names = [final] if isinstance(final, str) else list(final)
    if not names or not all(isinstance(x, str) and x for x in names):
        raise ValueError("FINAL must be an output name or a tuple of output names")
    return names


def common_block(blocks) -> str:
    """Innermost block containing all the given blocks ('' = the whole system)."""
    parts = [b.split(".") if b else [] for b in blocks]
    if not parts:
        return ""
    out = []
    for level in zip(*parts):
        if len(set(level)) > 1:
            break
        out.append(level[0])
    return ".".join(out)


def unknown_inputs_message(unknown: dict[str, list[str]]) -> str:
    """'Unknown input altitud_km (did you mean altitude_km?)' for every unknown name."""
    parts = []
    for name in sorted(unknown):
        close = unknown[name]
        parts.append(name + (f" (did you mean {' or '.join(close)}?)" if close else " (no input has a similar name)"))
    return ("Unknown input: " if len(parts) == 1 else "Unknown inputs: ") + "; ".join(parts)


def run(model: Model, cfg: dict, values: dict | None = None) -> dict:
    """Execute every node for the chosen methods.

    ``values`` overrides input defaults; only inputs the graph uses are passed. A name that is not an input
    of the model (a typo such as ``altitud_km``) is refused with an error naming close matches, never
    silently ignored; the refused names are listed under ``unknown_inputs``. Returns
    ``{"values": {...}, "runs": [...]}`` or ``{"error": "...", ...}``. Non-numeric outputs (dicts) come
    back as None, because the viewer shows numbers.
    """
    values = values or {}
    unknown = model.unknown_inputs(values, cfg)
    if unknown:
        return {"error": unknown_inputs_message(unknown), "unknown_inputs": sorted(unknown)}
    dr = model.driver(cfg)
    needed = model.input_names(cfg)
    try:
        inputs = {k: float(values.get(k, model.inputs[k][0])) for k in needed}
    except (TypeError, ValueError, KeyError) as e:
        return {"error": f"Bad input: {e}"}
    bad = [k for k, x in inputs.items() if not math.isfinite(x)]
    if bad:
        return {"error": f"Not a number: {', '.join(bad)}"}
    outputs = [v.name for v in dr.list_available_variables()
               if not v.is_external_input and v.name not in model.methods]
    token = toolbridge.start()
    try:
        result = dr.execute(outputs, inputs=inputs)
    except Exception as e:  # show the physics failure (e.g. an asin domain error) instead of hiding it
        return {"error": f"{type(e).__name__}: {e}", "runs": toolbridge.finish(token)}
    out = {k: (float(result[k]) if isinstance(result[k], (int, float)) else None) for k in outputs}
    return {"values": {**inputs, **out}, "runs": toolbridge.finish(token)}


def results(model: Model, cfg: dict, values: dict | None, block: str) -> dict:
    """The Results window of one block: plots and tables from ``_results(v)`` in the block's file and the
    files inside it, computed with the current inputs. Each section reports its own failure."""
    if block not in {model.block_of(m.__name__) for m in model.modules}:
        return {"error": f"unknown block {block!r}"}
    r = run(model, cfg, values)
    if "error" in r:
        return r
    sections = []
    for mod in model.modules:
        b = model.block_of(mod.__name__)
        if not hasattr(mod, "_results") or not (b == block or b.startswith(block + ".") or not block):
            continue
        label = (mod.__doc__ or b).strip().splitlines()[0]
        t0 = time.time()
        try:
            items = mod._results(r["values"])
            sections.append({"block": b, "label": label, "items": items, "seconds": round(time.time() - t0, 2)})
        except Exception as e:
            sections.append({"block": b, "label": label, "error": f"{type(e).__name__}: {e}"})
    depth = {}  # upstream blocks first: order by the shallowest node each block holds
    for n in describe(model, cfg)["nodes"]:
        if not n["input"]:
            depth[n["block"]] = min(depth.get(n["block"], n["depth"]), n["depth"])
    sections.sort(key=lambda sec: depth.get(sec["block"], 0))
    mod = importlib.import_module(model.mod.__name__ + ("." + block if block else ""))
    return {"label": (mod.__doc__ or block).strip().splitlines()[0], "sections": sections, "values": r["values"]}
